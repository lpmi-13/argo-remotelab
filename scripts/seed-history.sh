#!/usr/bin/env bash
set -euo pipefail

gitea_url="${1:?pass the reachable Gitea base URL}"
mode="${2:-}"
if [[ -n "${mode}" && "${mode}" != "--wait-only" ]]; then
  echo "usage: seed-history.sh GITEA_URL [--wait-only]" >&2
  exit 2
fi
repo_url="${gitea_url%/}/remotelab/django-app.git"
case "$repo_url" in
  http://*) repo_url="http://remotelab:remotelab@${repo_url#http://}" ;;
  https://*) repo_url="https://remotelab:remotelab@${repo_url#https://}" ;;
  *) echo "Gitea URL must use HTTP or HTTPS" >&2; exit 1 ;;
esac
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT

git clone -q "$repo_url" "$work_dir"
git -C "$work_dir" config user.email baseline@remotelab.local
git -C "$work_dir" config user.name "Release Manager"

apps=(shop-web-prod shop-web-staging platform-config release-policy ingress-config)

wait_for_revision() {
  local wanted="$1" status_json="" deadline=$((SECONDS + 300))
  while (( SECONDS < deadline )); do
    # One snapshot avoids fifteen kubectl processes per poll and checks every
    # Application at the same revision before the next release is pushed.
    status_json="$(kubectl -n argocd get applications "${apps[@]}" -o json 2>/dev/null || true)"
    if [[ -n "$status_json" ]] && jq -e --arg wanted "$wanted" --argjson count "${#apps[@]}" '
      (.items | length) == $count and
      all(.items[]; .status.sync.revision == $wanted and
                    .status.health.status == "Healthy" and
                    .status.sync.status == "Synced")
    ' <<< "$status_json" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "baseline history did not sync at ${wanted}" >&2
  if [[ -n "$status_json" ]]; then
    jq -r '.items[]? | "  \(.metadata.name): revision=\(.status.sync.revision // "unknown") health=\(.status.health.status // "unknown") sync=\(.status.sync.status // "unknown")"' \
      <<< "$status_json" >&2 || true
  fi
  return 1
}

current="$(git -C "$work_dir" rev-parse HEAD)"
kubectl -n argocd annotate application "${apps[@]}" argocd.argoproj.io/refresh=hard --overwrite >/dev/null
wait_for_revision "$current"
if [[ "${mode}" == "--wait-only" ]]; then
  echo "  OK: All lab Applications are Healthy and Synced at ${current:0:10}"
  exit 0
fi

for number in 1 2; do
  for chart in django-app django-app-staging; do
    file="$work_dir/chart/$chart/values.yaml"
    sed -E -i.bak "s/MAX_CONNECTIONS: \"[0-9]+\"/MAX_CONNECTIONS: \"$((100 + number))\"/" "$file"
    rm -f "$file.bak"
  done
  for file in "$work_dir"/platform/*/configmap.yaml; do
    if grep -q 'baseline-revision:' "$file"; then
      sed -E -i.bak "s/baseline-revision: \"[0-9]+\"/baseline-revision: \"${number}\"/" "$file"
      rm -f "$file.bak"
    else
      printf '  baseline-revision: "%s"\n' "$number" >> "$file"
    fi
  done
  git -C "$work_dir" add chart platform
  git -C "$work_dir" commit -q -m "chore: baseline release $number"
  git -C "$work_dir" push -q origin main
  current="$(git -C "$work_dir" rev-parse HEAD)"
  kubectl -n argocd annotate application "${apps[@]}" argocd.argoproj.io/refresh=hard --overwrite >/dev/null
  wait_for_revision "$current"
done

git -C "$work_dir" tag -f baseline
git -C "$work_dir" push -q --force origin baseline
