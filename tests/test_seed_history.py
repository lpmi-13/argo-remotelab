"""Verify that release history advances only after every Argo Application syncs."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/seed-history.sh"
SOURCE = SCRIPT.read_text()
WAIT_FUNCTION = "wait_for_revision() {" + SOURCE.split("wait_for_revision() {", 1)[1].split(
    "\n}\n\ncurrent=", 1
)[0] + "\n}"
APPS = ("shop-web-prod", "shop-web-staging", "platform-config", "release-policy", "ingress-config")


def snapshot(*, revision="target", unhealthy=(), missing=()):
    return {"items": [{"metadata": {"name": name}, "status": {
        "sync": {"revision": "old" if name in unhealthy else revision, "status": "Synced"},
        "health": {"status": "Healthy"},
    }} for name in APPS if name not in missing]}


class SeedHistoryTests(unittest.TestCase):
    def run_wait(self, first, second=None):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "first.json").write_text(json.dumps(first))
            (base / "second.json").write_text(json.dumps(second or first))
            (base / "polls").write_text("0")
            harness = f"""set -euo pipefail
apps=({' '.join(APPS)})
{WAIT_FUNCTION}
kubectl() {{
  local count
  count="$(cat "$TEST_DIR/polls")"
  count=$((count + 1))
  printf '%s\\n' "$count" > "$TEST_DIR/polls"
  if (( count == 1 )); then cat "$TEST_DIR/first.json"; else cat "$TEST_DIR/second.json"; fi
}}
sleep() {{
  if [[ "$TEST_TIMEOUT" == 1 ]]; then SECONDS=$((SECONDS + 301));
  else SECONDS=$((SECONDS + 1)); fi
}}
wait_for_revision target
"""
            result = subprocess.run(
                ["bash", "-c", harness], env={**os.environ, "TEST_DIR": str(base),
                                             "TEST_TIMEOUT": "1" if second is None else "0"},
                text=True, capture_output=True, timeout=5, check=False,
            )
            return result, int((base / "polls").read_text())

    def test_waits_for_every_application_at_the_target_revision(self):
        result, polls = self.run_wait(snapshot(unhealthy=("ingress-config",)), snapshot())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(polls, 2)

    def test_missing_application_cannot_look_ready(self):
        result, polls = self.run_wait(snapshot(missing=("ingress-config",)))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(polls, 1)
        self.assertIn("baseline history did not sync", result.stderr)


if __name__ == "__main__":
    unittest.main()
