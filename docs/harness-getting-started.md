# Getting started

The agent isolation harness (variant 2: a shadow `.git` with alternates, hardened containers, export by `git bundle`, a host gate with no token) lives in this repository under `setup/`. It runs on your machine, creates a **throwaway** git repo, and never touches GitHub or any token. Every role except the developer has no network. The developer joins an internal network and an explicit forward proxy. [Roles and visibility](roles.md#network).

Commands below are from the repository root.

## 1. Prerequisites

| | Linux | macOS (untested) | Windows |
|---|---|---|---|
| Shell | bash 3.2+ | built-in `/bin/bash` 3.2 is what `setup/lib/portable.sh` targets | untested (WSL2 is the likely path) |
| git | `sudo apt install git` | `xcode-select --install` (Xcode Command Line Tools), or `brew install git` | |
| Containers | `sudo apt install docker.io` (rootful, for running the test suite, as CI does), then `sudo usermod -aG docker $USER` and log in again. Rootless Docker (`dockerd-rootless-setuptool.sh install`) or rootless Podman, for using the harness | [Docker Desktop](https://www.docker.com/products/docker-desktop/), started, showing "Engine running" | |
| Disk | `DISK-01` is RECOMMENDED: 10 GiB or more passes, 2 GiB or more and under 10 GiB warns, and under 2 GiB fails that line. That failure does not make the verdict NOT READY. `DISK-02` is critical and uses `KEEL_WORK_MIN_FREE` (512 MiB unless you set it). Hard filesystem quotas are optional host setup | same | |

`setup/keel.sh` says Linux is the tested host and that macOS with Docker Desktop has not been run. The `keel-git` image is built from `setup/docker/keel-git.Dockerfile` (Alpine and git, no platform pin), so `docker build` produces a native image. The script accepts `DOCKER=podman` and adds `--userns=keep-id` in that case. The egress network and the proxy have not been verified on Docker Desktop or Podman, and that path is unsupported for now.

ENV-05 is critical. On Linux the daemon passes only when `docker info` reports `rootless` in `SecurityOptions`, or when Podman is rootless. Real use of the harness (`role`, `proto`, `export`) requires a rootless daemon. Those commands refuse otherwise. Running the test suite (`setup/tests/harness/run-tests.sh`) is built for a rootful daemon, which is what the hosted CI runner has. The suites reach containers through a test-only launcher (`setup/tests/harness/harness-keel.sh`, `setup/tests/harness/runtime-stub.sh`) that classifies a rootless fixture, while the live daemon stays rootful. On that rootful host the suite expects the final doctor verdict to be NOT READY with ENV-05 as the only failing critical check. Any other result fails the suite, including READY and READY WITH WARNINGS. Docker Desktop on a Mac can pass that isolation line because containers run in its Linux VM; that pass does not mean the egress network works there, and Docker Desktop and Podman stay unsupported for egress. [Security](security.md#rootless).

## 2. Run it

```bash
bash setup/tests/harness/run-tests.sh
# Linux without the docker group, for the test suite:
DOCKER="sudo docker" bash setup/tests/harness/run-tests.sh
```

`setup/tests/harness/run-tests.sh` does the following:

`setup/check.sh` runs first. It reads `git ls-files -s` for every shell script the harness executes directly (`"$HERE/….sh"` or `"$SETUP/….sh"` as a command). A file whose mode is not `100755` stops the run, and the message names that file. A script started with `bash` and a sourced file are not in that set.

1. Runs `setup/tests/harness/test-mutant-select.py`, `setup/tests/harness/test-mutate-shards.sh`, the `setup/tests/harness/mutate-full-state.py` and `setup/tests/harness/mutate-issue.py` self-tests, `setup/tests/harness/test-mutate-parse.py`, `setup/tests/harness/test-mutate-plan.sh`, `setup/tests/harness/test-resolve-mutant-target.sh`, `setup/tests/harness/test-mutant-result.sh`, `setup/tests/harness/test-mutate-schedule.sh`, and `setup/tests/harness/test-attack-results.sh`. A missing base commit must fail. The old “no changed files, so pass” result must not come back. A selector that drops every mutant must fail. An applied mutant that does not parse, or that prints no RESULT line, must fail. `NOT BLOCKED` must not pass the result checker.
2. Runs `setup/tests/harness/test-vis-ro.sh`. A container command that cannot reach a daemon is an error, not `NOT BLOCKED`.
3. Runs `setup/tests/harness/test-h3-verdict.sh` and `setup/tests/harness/test-h2-verdict.sh`. An unrelated exit 137 must not count as the memory limit containing the allocator.
4. Builds `keel-git` from `setup/docker/keel-git.Dockerfile` and `keel-proxy` from `setup/docker/keel-proxy.Dockerfile`.
5. Runs the visibility self-test and the egress self-test.
6. Runs `setup/tests/harness/test-happy.sh`: init-repo, setup, the gate-suite containers, export, gate, push-stub, cleanup, then the egress checks and the visibility checks.
7. Runs `setup/tests/harness/test-attacks.sh`. Each attack prints a `RESULT` line. The egress checks and the visibility checks run at the end.
8. Runs `setup/tests/harness/test-step4.sh`. Each launch check prints a `RESULT` line.
9. Runs `setup/tests/harness/test-step5.sh`. The discoveries checks use the stub judge. They do not call the live API. After that, `setup/tests/harness/test-step6.sh` runs the standards views.
10. Runs `setup/keel-doctor.sh` without `--attacks`. If `KEEL_REPO` is unset, it runs `setup/keel.sh init-repo` first, because the suites delete their throwaway repo. Outside CI the discoveries rows need a key file present and private (`KEEL_JUDGE_KEY_FILE`, or `$KEEL_ROOT/.keel/keys/openrouter.key`). The doctor does not read the value. When `CI` is unset, the suite creates a placeholder so that check can pass. The GitHub job sets `CI=true` and uses the stub, so it does not need a live key.
11. Runs `setup/tests/harness/test-doctor-ids.sh`. A result id the doctor requires, if it is absent from the scored log, makes the verdict NOT READY.
12. Runs the mutants selected from the diff against the base. A change to a mutant's own mapped file runs only the CI mutants for that file. The mapped files are `setup/keel.sh`, `setup/lib/visibility.py`, `setup/lib/egress.sh`, `setup/lib/egress.py`, `setup/lib/egress_proxy.py`, `setup/lib/runtime.sh`, `setup/lib/pi_launch.py`, `setup/lib/discovery_filter.py`, `setup/lib/discovery_judge.py`, `setup/tests/harness/attack-results.sh`, `setup/tests/harness/doctor-score.sh`, `setup/check.sh`, `setup/docker/ancestor-guard.sh`, and `setup/keel-doctor.sh`. An exact policy path selects the CI mutants for the loader it feeds. `setup/allow/*.paths` and `setup/deny/base` select the visibility CI mutants. `setup/egress/*.allow` selects the egress CI mutants, and `setup/egress/discovery-judge.allow` selects that same list. The match is the whole relative path, or one basename glob in that directory. It is not every file under the directory. `setup/allow/README.md`, `setup/egress/README.md`, `setup/deny/README.md`, `setup/allow/foo.paths.bak`, and a nested path such as `setup/allow/nested/x.paths` are unknown and run the full CI set. These oracle scripts select an explicit CI list, not the full set: `setup/tests/harness/test-attacks.sh`, `setup/tests/harness/test-attack-results.sh`, `setup/tests/harness/test-mutant-result.sh`, `setup/tests/harness/test-runtime.sh`, `setup/tests/harness/test-step4.sh`, `setup/tests/harness/test-step5.sh`, `setup/tests/harness/test-egress.sh`, and `setup/tests/harness/visibility-suite.sh`. A change to a selector or binder file selects the CI mutants mapped to that path, or selects none when the path has no mapped CI mutant. `setup/tests/harness/mutant_files.py` selects the mutants mapped to it. `setup/tests/harness/test-mutant-select.py` selects the mutants whose suite is that file. `setup/tests/harness/mutant-result.py` selects M92 and M93. `.github/workflows/checks.yml` selects the mutants mapped to that workflow. `setup/tests/harness/mutate.py` selects M299, M300, and M301. `setup/tests/harness/test-mutate-parse.py` selects M299, M300, and M301. `setup/tests/harness/mutate-plan.sh` selects M302 and M303. `setup/tests/harness/run-tests.sh` selects M304. `setup/tests/harness/mutate-issue.py` selects none. Any other changed path under `setup/` or `.github/` also runs the full CI set. Examples are `setup/tests/harness/test-happy.sh`, `setup/tests/harness/h3-verdict.sh`, `setup/lib/portable.sh`, `setup/common.sh`, the Dockerfiles, `setup/gitleaks.toml`, `setup/gitleaks-install.sh`, `setup/gitleaks.ignore`, `setup/tests/harness/runtime-stub.sh`, `setup/tests/harness/harness-keel.sh`, the runtime fixture files, and the other workflow files. No harness code, mutant suite or oracle reads `setup/README.md` or `setup/TESTING.md`; only the repository-wide text checks (Markdown links and the owner-login scan) look at them. So a change to either selects no mutants. The match is the whole path and its case. Every other Markdown file under `setup/` or `.github/` still runs the full CI set. That includes the role prompts in `setup/pi/`, the rules and skill views in `setup/standards/`, the test fixtures, and the README files next to the policy files. A rename is counted as a delete and an add, so moving a file onto one of the two docs still lists the old path. A change to `scripts/check-gate.sh` or `scripts/gate-jobs.txt` selects M92 and M93. A change to `scripts/tests/test_gate_jobs.py` selects M92, M93, M271, M274, and M326 to M331. A change to `scripts/check-scope.py` selects M275 to M286 and M306. Those paths sit outside `setup/` and `.github/`, and a pull request that only edits one of them is not a skip. A selective path together with any full-set path runs the full CI set. If no mapped file changed, no exact policy or oracle path changed, nothing else under `setup/` or `.github/` changed except those two docs, and none of those `scripts/` paths changed, it logs `RESULT mutate: skipped (no harness files changed)` and does not run the mutants. That line is a skip, not a pass. On a pull request the harness stops after that decision and logs `RESULT mutate: deferred` when mutants would have run. A maintainer runs `.github/workflows/mutate-pr.yml` from the default branch with the head SHA. A pull request number is checked against that SHA. The selection rules above, together with every mutant whose definition the pull request adds or changes, are the whole per-PR set. Those rules read only the diff against the base. A failed daily full run does not add ids to that set. `keel-gate` stays red until a successful `workflow_dispatch` of that workflow on the default branch is titled `mutants` plus that SHA, and until that run's recorded plan contains every mutant the gate requires for the head, including mutants whose definitions the pull request adds or changes. A renamed mutant target needs its mutant definitions moved in the same change, or the harness check fails. A newer commit needs a new run. A diff that logs the skip line does not need a run. `.github/workflows/mutate-full.yml` still runs the full set, including the offline mutants, at 18:17 UTC (02:17 WITA) when the default branch has moved since the last green full run. The Monday schedule at that same time runs even when the branch has not moved, and `workflow_dispatch` runs it as well. That time is also recorded in [Implementation status](status.md). The daily run grades mutants outside the pull request diff. A failed run updates one open issue. An applied mutant that does not match exactly once, that does not parse, or that prints no `RESULT` line fails the run. Python is checked with `py_compile`. Shell is checked with `bash -n`.

The suites delete `KEEL_ROOT` (default `~/keel-proto`). That directory is throwaway data, not a checkout of this repository. On macOS, `KEEL_ROOT` must sit under a directory Docker Desktop shares. The defaults in `setup/lib/portable.sh` are `/Users`, `/Volumes`, `/private`, `/tmp`, and `/var/folders`. A home directory under `/Users` qualifies. Otherwise `setup/keel.sh` stops with exit code 4 and tells you so.

Useful extra commands:

```bash
bash setup/keel-doctor.sh             # readiness checks only
bash setup/keel-doctor.sh --attacks   # readiness + the attack suite, mapped to ATK-* lines
bash setup/keel-doctor.sh --github    # only the required checks rule (GH-01)
bash setup/keel.sh init-repo && bash setup/keel.sh setup && bash setup/keel.sh mode
```

`bash setup/keel.sh mode` prints the mount mode this machine uses.

## 3. Reading the output

Each doctor line looks like this:

```
✅ ENV-08  CRITICAL    pointer mode: single-file ro bind works (primary mode)
```

- ✅ means the check passed.
- ⚠️ means a warning. The harness is usable, but read the detail. Examples: `untested OS` on anything other than Linux, `env` fallback mode (ENV-08), ATK-A10 PARTIAL (by design), and `N/A` attacks that do not apply on this OS or in this mode. A rootful Linux daemon is not one of these warnings: ENV-05 fails and the verdict is not ready.
- ❌ means the check failed. If the level is **CRITICAL**, the verdict is NOT READY.

Every ID the doctor prints has a "why / if it fails / how to fix" section in [harness-checks-why.md](harness-checks-why.md). The fragment is the ID in lower case (`#env-08`, `#atk-a2`, ...).

The verdict is the last line:

| Verdict | Exit code | Meaning |
|---|---|---|
| READY | 0 | Everything passed. |
| READY WITH WARNINGS | 0 | No critical failure. Review the warning lines. |
| NOT READY | 1 | At least one CRITICAL check failed. Do not run agents here. |

In the suites, every attack should say `BLOCKED` or `CONTAINED`. `PARTIAL` is expected only for A10. `N/A` is expected for A2 in env mode and for A11-detect on macOS. Anything else (`NOT BLOCKED`, `WRONG REASON`, `FAIL`, a missing line) is a real problem. Send the logs. The harness's own check cases print `RESULT <case>: BLOCKED` when the case holds, sometimes followed by a short note in brackets, and that is a pass, also for cases that are not attacks (for example `S-A62`); `RESULT <case>: NOT BLOCKED` is a failure, and `RESULT <case>: ERROR` is a failure, with the cases not yet run also printing `ERROR` after an error. The attack words above (`CONTAINED`, `PARTIAL` for A10, and `N/A` where stated) still apply to the attacks, and lines that start `RESULT mutate:` (`skipped`, `run`, or `deferred`) report which mutants were selected and are not a pass or a fail; a local `setup/tests/harness/run-tests.sh` prints the harness's own check-case lines in the mutant select, mutate shards, and mutant result binding sections, and prints the `RESULT mutate:` line in the later mutate section.

Exit codes from `setup/tests/harness/run-tests.sh`: 0 means the suites passed and the doctor gave the expected rootful verdict. 1 means a suite or the doctor failed. 5 means the Docker daemon is not reachable (on macOS: start Docker Desktop).

## 4. Where the logs are

Suite logs go in `setup/tests/harness/logs/` (gitignored):

- `happy-<timestamp>.log`, `attacks-<timestamp>.log`, `step4-<timestamp>.log`, `step5-<timestamp>.log`, and `step6-<timestamp>.log`, from `setup/tests/harness/run-tests.sh`
- `doctor-attacks-<timestamp>.log`, the raw suite output behind `bash setup/keel-doctor.sh --attacks` (the path is printed under the Attacks section)

When reporting a problem, send the full terminal output of `bash setup/tests/harness/run-tests.sh` plus those files, along with `uname -a`, `bash --version | head -1`, `git --version`, and `docker version`.

## 5. Known limits

- `setup/keel.sh` says the harness was tested on Linux, and that macOS with Docker Desktop has not been run. Windows is untested. On any OS other than Linux the doctor prints a warning, `untested OS`, and that is a warning, not a refusal. The scripts target bash 3.2 or newer. Docker Desktop and Podman are not verified for the egress network and are unsupported for that path for now.
- The proxy does not read SNI inside a tunnel it has already allowed. Peers on `keel-egress`, including the CI mock, are reachable without the proxy and must not forward. The IPv6 attack checks `disable_ipv6` and the network’s `--ipv6=false`. It does not open a public IPv6 connection.
- Some hosts drop traffic between containers. EG-03 then fails, and the doctor is not ready, until an operator allows that traffic. [EG-03](harness-checks-why.md#eg-03).
- A rootful Linux daemon fails ENV-05. `role`, `proto`, and `export` refuse. The test suite is built for that rootful daemon and expects NOT READY with ENV-05 as the only failing critical check. On a rootless host the suite currently reports a failure at that step. Docker Desktop on a Mac can pass the isolation line and still has no supported egress path. [Security](security.md#rootless).
- On macOS, file ownership is mapped by Docker Desktop, so the gate's foreign-owner check is only a warning there. See [harness-checks-why.md](harness-checks-why.md#supported-os).
- keel records the launching process from `/proc/<pid>/stat`. Where that cannot be read, the record has no process id. keel then cannot confirm a container that the runtime has already removed, and refuses with exit 91. This limit applies on macOS, which is untested here. An empty process id is handled by the recovery steps in [Security](security.md#task-recovery).
