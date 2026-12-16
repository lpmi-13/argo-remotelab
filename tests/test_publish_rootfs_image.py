"""Exercise publish ordering without pushing images or changing a playground."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CURRENT_TAG = re.search(
    r'^readonly DEFAULT_FIRST_PARTY_IMAGE_TAG="([^"]+)"',
    (ROOT / "scripts/lib/versions.sh").read_text(),
    re.MULTILINE,
).group(1)
TAG = "publish-smoke" if CURRENT_TAG != "publish-smoke" else "publish-smoke-2"
PLAYGROUND_NAME = re.search(
    r"^name:\s+(\S+)",
    (ROOT / "playground/iximiuz/manifest.yaml").read_text(),
    re.MULTILINE,
).group(1)


class PublishRootfsImageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="argo-publish-test-")
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name)
        self.repo = self.fixture / "repo"
        self.bin_dir = self.fixture / "bin"
        self.repo.mkdir()
        self.bin_dir.mkdir()

        for directory in ("scripts", "argocd-apps", "manifests", "playground"):
            shutil.copytree(ROOT / directory, self.repo / directory)
        for directory in ("chart", "platform"):
            shutil.copytree(
                ROOT / "sample-django-app" / directory,
                self.repo / "sample-django-app" / directory,
            )

        self._write_executable("docker", """#!/usr/bin/env bash
set -euo pipefail
printf 'docker %s\\n' "$*" >> "$CALL_LOG"
if [[ "$1 $2" == 'image inspect' ]]; then
  image="${!#}"
  if [[ "${MISMATCH_IMAGE:-}" == "$image" && ! -f "$PULLED_MARKER" ]]; then
    printf '/\\n'
  else
    printf 'linux/amd64\\n'
  fi
  exit 0
fi
if [[ "$1" == pull && ( "${MISMATCH_IMAGE:-}" == "${4:-}" || "${UNAVAILABLE_EXPORT_IMAGE:-}" == "${4:-}" ) ]]; then : > "$PULLED_MARKER"; fi
if [[ "$1" == save ]]; then
  if [[ -n "${UNAVAILABLE_EXPORT_IMAGE:-}" && ! -f "$PULLED_MARKER" ]]; then
    echo 'no suitable export target found: image does not provide linux/amd64' >&2
    exit 53
  fi
  : > "$5"
fi
if [[ "$1" == build && "${FAIL_FIRST_BUILD:-0}" == 1 ]]; then exit 53; fi
if [[ "$1" == push && "${AUTH_REJECTED:-0}" == 1 ]]; then
  echo 'error from registry: unauthenticated: User cannot be authenticated with the token provided.' >&2
  exit 53
fi
if [[ "$1" == push && "$2" == *-rootfs:* && "${FAIL_ROOTFS_PUSH:-0}" == 1 ]]; then exit 53; fi
""")
        self._write_executable("labctl", """#!/usr/bin/env bash
set -euo pipefail
printf 'labctl %s\\n' "$*" >> "$CALL_LOG"
case "$1 $2" in
  'auth whoami') test -f "$AUTH_MARKER" ;;
  'auth login') : > "$AUTH_MARKER" ;;
  'playground update')
    test "$3" = "$PLAYGROUND_NAME"
    test "$4" = --file
    grep -Fq "source: oci://ghcr.io/lpmi-13/argo-remotelab-k3s-rootfs:${TEST_TAG}" "$5"
    test "${FAIL_REMOTE_UPDATE:-0}" != 1
    ;;
  *) exit 2 ;;
esac
""")
        self.log = self.fixture / "calls.log"
        self.auth_marker = self.fixture / "authenticated"
        self.pulled_marker = self.fixture / "pulled"
        self.publish_tag_file = self.repo / "scripts/lib/publish-target-tag"
        self.env = os.environ.copy()
        self.env.update(
            PATH=f"{self.bin_dir}:/usr/bin:/bin",
            CALL_LOG=str(self.log),
            AUTH_MARKER=str(self.auth_marker),
            PULLED_MARKER=str(self.pulled_marker),
            PLAYGROUND_NAME=PLAYGROUND_NAME,
            TEST_TAG=TAG,
        )

    def _write_executable(self, name, contents):
        path = self.bin_dir / name
        path.write_text(contents)
        path.chmod(0o755)

    def _run(self, *arguments, **environment):
        return subprocess.run(
            ["bash", str(self.repo / "scripts/publish-rootfs-image.sh"), *arguments],
            cwd=self.repo,
            env={**self.env, **environment},
            text=True,
            capture_output=True,
            check=False,
        )

    def _calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_login_precedes_build_and_remote_update_uses_new_manifest(self):
        result = self._run(TAG)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        self.assertEqual(calls[:3], [
            "labctl auth whoami", "labctl auth login", "labctl auth whoami",
        ])
        self.assertTrue(calls[3].startswith("docker build "))
        self.assertTrue(calls[-1].startswith("labctl playground update "))
        self.assertIn(
            f"argo-remotelab-k3s-rootfs:{TAG}",
            (self.repo / "playground/iximiuz/manifest.yaml").read_text(),
        )

    def test_failed_rootfs_push_does_not_change_manifest_or_update_playground(self):
        result = self._run(TAG, FAIL_ROOTFS_PUSH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.publish_tag_file.read_text().strip(), TAG)
        self.assertIn(f"docker push ghcr.io/lpmi-13/argo-remotelab-k3s-rootfs:{TAG}", self._calls())
        self.assertFalse(any(call.startswith("labctl playground update") for call in self._calls()))
        self.assertNotIn(
            f"argo-remotelab-k3s-rootfs:{TAG}",
            (self.repo / "playground/iximiuz/manifest.yaml").read_text(),
        )

        self.log.write_text("")
        retry = self._run()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertIn(f"docker push ghcr.io/lpmi-13/argo-remotelab-k3s-rootfs:{TAG}", self._calls())
        self.assertIn(
            f"argo-remotelab-k3s-rootfs:{TAG}",
            (self.repo / "playground/iximiuz/manifest.yaml").read_text(),
        )

    def test_rejected_ghcr_credentials_stop_before_retry_or_manifest_update(self):
        result = self._run(TAG, AUTH_REJECTED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("write:packages", result.stderr)
        pushes = [call for call in self._calls() if call.startswith("docker push ")]
        self.assertEqual(pushes, [
            f"docker push ghcr.io/lpmi-13/argo-remotelab-scenario-controller:{TAG}"
        ])
        self.assertFalse(any(call.startswith("labctl playground update") for call in self._calls()))
        self.assertNotIn(
            f"argo-remotelab-k3s-rootfs:{TAG}",
            (self.repo / "playground/iximiuz/manifest.yaml").read_text(),
        )

    def test_no_argument_retry_reuses_tag_after_build_failure(self):
        first = self._run(TAG, FAIL_FIRST_BUILD="1")
        self.assertNotEqual(first.returncode, 0)
        self.assertEqual(self.publish_tag_file.read_text().strip(), TAG)

        self.log.write_text("")
        retry = self._run()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertIn(
            f"docker push ghcr.io/lpmi-13/argo-remotelab-scenario-controller:{TAG}",
            self._calls(),
        )

    def test_publish_uses_amd64_for_builds_pull_and_archive(self):
        runtime_image = "public.ecr.aws/docker/library/postgres:18.6"
        result = self._run(TAG, UNAVAILABLE_EXPORT_IMAGE=runtime_image, PULL_RUNTIME_IMAGES="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        builds = [call for call in calls if call.startswith("docker build ")]
        self.assertEqual(len(builds), 7)
        self.assertTrue(all(call.startswith("docker build --platform linux/amd64 ") for call in builds))
        self.assertTrue(any(
            call.startswith("docker image inspect --platform linux/amd64 --format ")
            and call.endswith(runtime_image) for call in calls
        ))
        self.assertIn(f"docker pull --platform linux/amd64 {runtime_image}", calls)
        self.assertTrue(any(call.startswith("docker save --platform linux/amd64 -o ") for call in calls))
        self.assertIn(
            f"docker image inspect --platform linux/amd64 --format {{{{.Os}}}}/{{{{.Architecture}}}} ghcr.io/lpmi-13/argo-remotelab-k3s-rootfs:{TAG}",
            calls,
        )

    def test_standalone_push_rejects_an_arm64_only_image(self):
        image = f"ghcr.io/lpmi-13/argo-remotelab-scenario-controller:{TAG}"
        result = subprocess.run(
            ["bash", str(self.repo / "scripts/push-images.sh")],
            cwd=self.repo,
            env={**self.env, "IMAGE_TAG": TAG, "MISMATCH_IMAGE": image},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("linux/amd64", result.stderr)
        self.assertFalse(any(call.startswith("docker push ") for call in self._calls()))

    def test_missing_labctl_fails_before_build(self):
        (self.bin_dir / "labctl").unlink()
        result = self._run(TAG)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("labctl is required", result.stderr)
        self.assertEqual(self._calls(), [])

    def _set_current_tag(self, tag):
        versions = self.repo / "scripts/lib/versions.sh"
        text = re.sub(
            r'^(readonly DEFAULT_FIRST_PARTY_IMAGE_TAG=")[^"]+(")',
            rf"\g<1>{tag}\g<2>", versions.read_text(), flags=re.MULTILINE,
        )
        text = re.sub(
            r'^(readonly DEFAULT_IXIMIUZ_ROOTFS_IMAGE="[^:"]+:)[^"]+(")',
            rf"\g<1>{tag}\g<2>", text, flags=re.MULTILINE,
        )
        versions.write_text(text)

    def test_without_tag_uses_pinned_version_everywhere(self):
        self._set_current_tag("v09")
        self.publish_tag_file.write_text("v10\n")
        result = self._run(TEST_TAG="v10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.publish_tag_file.read_text().strip(), "v10")
        calls = self._calls()
        for repo in ("scenario-controller", "argocd-tools", "django",
                     "learning-service", "lab-gateway", "lab-terminal", "k3s-rootfs"):
            self.assertIn(f"docker push ghcr.io/lpmi-13/argo-remotelab-{repo}:v10", calls)
        self.assertTrue(calls[-1].startswith("labctl playground update "))
        versions = (self.repo / "scripts/lib/versions.sh").read_text()
        self.assertIn('DEFAULT_FIRST_PARTY_IMAGE_TAG="v10"', versions)
        self.assertIn("argo-remotelab-k3s-rootfs:v10", versions)
        self.assertIn(
            "ghcr.io/lpmi-13/argo-remotelab-scenario-controller:v10",
            (self.repo / "manifests/applications/scenario-controller.yaml").read_text(),
        )

    def test_without_tag_requires_pinned_target_file(self):
        self.publish_tag_file.unlink()
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pass a new image tag explicitly", result.stderr)
        self.assertEqual(self._calls(), [])

    def test_without_tag_after_success_does_nothing(self):
        self._set_current_tag("v09")
        self.publish_tag_file.write_text("v10\n")
        first = self._run(TEST_TAG="v10")
        self.assertEqual(first.returncode, 0, first.stderr)

        self.log.write_text("")
        retry = self._run(TEST_TAG="v10")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self._calls(), [])
        self.assertEqual(self.publish_tag_file.read_text().strip(), "v10")

    def test_remote_failure_can_be_retried_without_rebuilding(self):
        result = self._run(TAG, FAIL_REMOTE_UPDATE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--sync-remote", result.stderr)
        self.assertIn(
            f"argo-remotelab-k3s-rootfs:{TAG}",
            (self.repo / "playground/iximiuz/manifest.yaml").read_text(),
        )

        self.log.write_text("")
        retry = self._run("--sync-remote")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(len(self._calls()), 2)
        self.assertEqual(self._calls()[0], "labctl auth whoami")
        self.assertTrue(self._calls()[1].startswith("labctl playground update "))


if __name__ == "__main__":
    unittest.main()
