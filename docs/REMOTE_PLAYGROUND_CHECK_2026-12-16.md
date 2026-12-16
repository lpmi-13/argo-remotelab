# Published playground check — 16 December 2026

Published playground: `argo-remotelab-3bf4e8fb` (rootfs `v17`). Verification ran on a fresh iximiuz VM, `6b21f930bc65df05020f870e`, through its public `argocd` port. The published `coach.js` matched the checked-out source byte for byte. The `/argocd/codicon.ttf` route returned HTTP 200 with `font/ttf`.

The Playwright CLI opened the launcher for each mission, selected the environment, followed the visible Demonstration through Argo CD and Gitea, and required both a debrief and a `COMPLETED` controller run. Git repair missions also had to visit the deployed commit in Gitea; `missing-configmap` had to show the broken source first.

| Level | Mission | Production | Staging |
| --- | --- | --- | --- |
| 1 | `console-orientation` | Completed | Completed |
| 1 | `console-unhealthy-version` | Completed | Completed |
| 1 | `console-resources` | Completed | Completed |
| 1 | `console-history` | Completed | Completed |
| 2 | `missing-configmap` | Completed | Completed |
| 2 | `stuck-sync` | Completed | Completed |
| 3 | `stale-job` | Completed | Completed |
| 3 | `orphaned-resource` | Completed | Completed |
| 4 | `sops-decrypt-failure` | Completed | Completed |
| 4 | `sops-global-mac-mismatch` | Completed | Completed |
| 4 | `hmac-mismatch` | Completed | Completed |
| 4 | `wrong-type-sops` | Completed | Completed after replay |
| 5 | `env-drift` | Completed | Completed |
| 5 | `repo-auth` | Completed | Completed |

A separate browser run exercised `missing-configmap` in Guided and Challenge modes. In both modes the learner inspected the failing Pod Events in Argo CD, pushed a Git repair through the docked terminal, verified the new deployed revision in History, and submitted an incident note. Guided completed all three evidence checks; Challenge completed with a 100/100 debrief.

The first staging `wrong-type-sops` attempt encountered Chrome `ERR_NETWORK_IO_SUSPENDED` on Argo CD and coach requests while the gateway health endpoint remained available. Refreshing the page resumed that run to a completed debrief; an independent replay completed without interruption. Earlier interrupted runs exceeded the controller's 75 minute lifetime and were replaced with clean runs.

Local checks: 64 repository Python tests, 45 learning service tests, the Go suite, 10 coach JavaScript tests, coach type checks, and shell syntax checks passed. The Go repair plan replay test skips on macOS when BusyBox is unavailable; the published browser runs exercised those repair plans remotely.
