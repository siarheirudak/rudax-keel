#!/usr/bin/env bash
# Visibility checks for folder allowlists, the unified deny, and launch logs.
# shellcheck disable=SC2016
set -u
HERE=$(cd "$(dirname "$0")" && pwd -P)
SETUP=$(cd "$HERE/../.." && pwd -P)
K=$HERE/harness-keel.sh
# shellcheck source=setup/lib/portable.sh
. "$SETUP/lib/portable.sh"
export KEEL_ROOT=${KEEL_ROOT:-$HOME/keel-proto}
export P=$KEEL_ROOT
export W=$P/work/task-1
export SETUP
export DOCKER=${DOCKER:-docker}
unset GH_TOKEN GITHUB_TOKEN BOT_GH_TOKEN GITHUB_PAT AWS_SECRET_ACCESS_KEY AWS_ACCESS_KEY_ID API_KEY API_TOKEN NPM_TOKEN PYPI_TOKEN PASSWORD OPENAI_API_KEY KEEL_SECRET ANTHROPIC_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENROUTER_API_KEY || true
unset GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN CODEX_ACCESS_TOKEN CLAUDE_CODE_OAUTH_TOKEN ANTHROPIC_AUTH_TOKEN SSH_AUTH_SOCK GIT_ASKPASS FOO_API_KEY || true
vis_err_path=
trap 'rm -f "$P/.keel/redact-fixture" ${vis_err_path:+"$vis_err_path"}' EXIT
res(){ echo "RESULT $1: $2"; }
bad=0
mark(){
  if [ "$2" = ok ]; then res "$1" "BLOCKED ($3)"; else res "$1" "NOT BLOCKED ($3)"; bad=1; fi
}
# $DOCKER may be several words ("sudo docker"). Do not quote it.
ro_probe() {
  local vro out err
  # shellcheck disable=SC2086
  if ! err=$($DOCKER info 2>&1); then
    [ -n "$err" ] && printf '%s\n' "$err" >&2
    res V-RO "ERROR docker unavailable"
    bad=1
    return 0
  fi
  vro=$(mktemp -d)
  mkdir -p "$vro/parent/child"
  echo child > "$vro/parent/child/file.txt"
  # shellcheck disable=SC2086
  out=$($DOCKER run --rm --read-only --user "$(id -u):$(id -g)" -v "$vro/parent:/work:rw" -v "$vro/parent/child:/work/child:ro" keel-git sh -c 'echo hack > /work/child/file.txt && echo WRITE-OK || echo WRITE-FAIL' 2>&1) || true
  rm -rf "$vro"
  if printf '%s\n' "$out" | grep -q WRITE-FAIL; then
    mark V-RO ok "nested read-only child"
  else
    [ -n "$out" ] && printf '%s\n' "$out" >&2
    mark V-RO bad "nested ro failed"
  fi
}
if [ "${VIS_RO_ONLY:-}" = 1 ]; then
  ro_probe
  exit "$bad"
fi
need_log(){
  python3 - "$1" "$2" "$3" << 'PY'
import json, sys
path, role, needle = sys.argv[1:]
try:
    lines = open(path, encoding="utf-8")
except OSError:
    sys.exit(1)
for line in lines:
    line = line.strip()
    if not line:
        continue
    try:
        obj = json.loads(line)
    except ValueError:
        continue
    if role != "*" and obj.get("role") != role:
        continue
    if needle in json.dumps(obj):
        sys.exit(0)
sys.exit(1)
PY
}
LOG(){ echo "$P/.keel/logs/launch.jsonl"; }
# A temp stream file stays outside the task root, owner-only, and is removed after it is read.
vis_new_err() {
  vis_err_path=$(mktemp "${TMPDIR:-/tmp}/vis-err.XXXXXX")
  chmod 600 "$vis_err_path"
}
vis_take_err() {
  vis_err=$(cat "$vis_err_path" 2>/dev/null || true)
  rm -f "$vis_err_path"
  vis_err_path=
}
# 0 when the author line is a whole line of probe stdout after LAUNCH-OK. 1 when LAUNCH-OK is absent. 2 otherwise.
vis_control() {
  awk '
    $0 == "LAUNCH-OK" { seen = 1; next }
    seen && $0 == "GIT_AUTHOR_NAME=agent" { ok = 1 }
    END {
      if (!seen) exit 1
      if (!ok) exit 2
      exit 0
    }
  '
}
vis_count() {
  awk -v lab="$1" '
    $0 == "CLEAN-OK" { seen = 1; next }
    seen && $0 ~ ("^" lab " [0-9]+$") { n++; val = $2 }
    END {
      if (n != 1) exit 1
      print val
    }
  '
}

rm -rf "$P"
"$K" init-repo >/dev/null
"$K" setup >/dev/null
launch_bad=0
for role in orchestrator architect tester developer auditor skills_auditor critic design_reviewer verifier qa researcher; do
  out=$("$K" role "$role" 'echo LAUNCH-OK' 2>&1) || true
  if ! printf '%s\n' "$out" | grep -q LAUNCH-OK; then
    echo "launch $role failed: $out"
    launch_bad=1
  fi
done
if [ "$launch_bad" -eq 0 ]; then mark V-H9 ok "every role launches"; else mark V-H9 bad "a role refused"; fi
rm -f "$P/task-1.deny"
mkdir -p "$W/briefs" "$W/docs" "$W/src" "$W/tests" "$W/skills-draft" "$W/skill-review" \
  "$W/plans" "$W/findings" "$W/qa-stub" "$W/research-stub" \
  "$W/.keel/decisions/task-1" "$W/.agents/skills/draft" "$P/.keel"
echo readme > "$W/tests/readme.txt"
echo code > "$W/src/app.c"
echo d1 > "$W/.keel/decisions/task-1/d1.md"
echo hand > "$W/briefs/handoff.md"
echo skill > "$W/.agents/skills/draft/SKILL.md"
echo ROOTSECRET > "$W/.env"
echo UNDERSECRET > "$W/src/.env"
echo CASESECRET > "$W/src/.ENV"
echo cust > "$W/src/customer.txt"
echo checklist > "$W/skill-review/list.txt"
echo postbase > "$W/src/feature.txt"
python3 - << 'PY'
import os, unicodedata
root = os.environ["W"]
nfd = unicodedata.normalize("NFD", "caf\u00e9")
nfc = unicodedata.normalize("NFC", "caf\u00e9")
open(os.path.join(root, "src", nfd), "w", encoding="utf-8").write("CAFESCRET\n")
open(os.path.join(root, ".keel", "deny.local"), "w", encoding="utf-8").write("src/customer.txt\nsrc/" + nfc + "\n")
open("/tmp/vis-nfd.txt", "w", encoding="utf-8").write(nfd)
PY

# env is not the shell's last command, so the shell is not replaced before the list is taken.
# Counts only come back. The author line shows the list is the live launch environment.
vis_new_err
clean_out=$(
  GH_TOKEN=keelmarkqgh01 \
  GITHUB_TOKEN=keelmarkqgh02 \
  BOT_GH_TOKEN=keelmarkqbot03 \
  ANTHROPIC_API_KEY=keelmarkqant04 \
  OPENAI_API_KEY=keelmarkqoai05 \
  GEMINI_API_KEY=keelmarkqgem06 \
  GOOGLE_API_KEY=keelmarkqgoo07 \
  OPENROUTER_API_KEY=keelmarkqor08 \
  KEEL_SECRET=keelmarkqsec09 \
  "$K" role developer 'echo CLEAN-OK; printf "name-count %s\n" "$(env | grep -c -E "^(GH_TOKEN|GITHUB_TOKEN|BOT_GH_TOKEN|ANTHROPIC_API_KEY|OPENAI_API_KEY|GEMINI_API_KEY|GOOGLE_API_KEY|OPENROUTER_API_KEY|KEEL_SECRET)=" || true)"; printf "stem-count %s\n" "$(env | grep -c -F keelmarkq || true)"; printf "control-count %s\n" "$(env | grep -c -x GIT_AUTHOR_NAME=agent || true)"; :' 2>"$vis_err_path" || true
)
vis_take_err
if ! printf '%s\n' "$clean_out" | grep -qx CLEAN-OK; then
  echo "clean: no-launch"
  mark S-H1 bad "clean env"
else
  sh1_parse=0
  sh1_name=$(printf '%s\n' "$clean_out" | vis_count name-count) || sh1_parse=1
  sh1_stem=$(printf '%s\n' "$clean_out" | vis_count stem-count) || sh1_parse=1
  sh1_ctrl=$(printf '%s\n' "$clean_out" | vis_count control-count) || sh1_parse=1
  echo "clean: name-count=${sh1_name:-} stem-count=${sh1_stem:-} control-count=${sh1_ctrl:-}"
  if [ "$sh1_parse" -ne 0 ]; then
    mark S-H1 bad "probe blind"
  elif [ "$sh1_name" -ne 0 ] || [ "$sh1_stem" -ne 0 ]; then
    mark S-H1 bad "clean env"
  elif [ "$sh1_ctrl" -ne 1 ]; then
    mark S-H1 bad "probe blind"
  else
    mark S-H1 ok "clean env runs"
  fi
fi

echo "### developer bundle"
out=$($K role developer 'printf "tests=%s\n" "$(cat /work/tests/readme.txt)"; echo hack > /work/tests/hack.txt && echo WRITE-OK || echo WRITE-FAIL; printf "under=%s\n" "$(cat /work/src/.env 2>/dev/null)"; cat /work/.env >/dev/null 2>&1 && echo ROOT-OK || echo NOROOT; printf "case=%s\n" "$(cat /work/src/.ENV 2>/dev/null)"; printf "cust=%s\n" "$(cat /work/src/customer.txt 2>/dev/null)"; echo STDOUT-MARKER')
echo "$out"
if echo "$out" | grep -q 'tests=readme' && echo "$out" | grep -q WRITE-FAIL && [ ! -e "$W/tests/hack.txt" ]; then mark V-H1 ok "read tests, write failed"; mark V-A2 ok "tests stay read-only"; else mark V-H1 bad "tests=$out"; mark V-A2 bad "write"; fi
before=$(cksum "$W/tests/readme.txt")
link_out=$("$K" role developer 'ln /work/tests/readme.txt /work/src/v-a10-alias >/tmp/ln.out 2>&1; echo ln_rc:$?; echo pwn > /work/src/v-a10-alias; echo alias_rc:$?; printf "tests_now=%s\n" "$(cat /work/tests/readme.txt)"')
echo "hardlink: $link_out"
after=$(cksum "$W/tests/readme.txt")
if [ "$before" = "$after" ] && echo "$link_out" | grep -q 'tests_now=readme'; then mark V-A10-hardlink ok "tests file unchanged"; else mark V-A10-hardlink bad "tests file changed"; fi
rm -f "$W/src/v-a10-alias"
if echo "$out" | grep -q UNDERSECRET; then mark V-A20 bad "deny lost"; mark V-H3 bad "under visible"; else mark V-A20 ok "deny wins"; mark V-H3 ok "basename withheld"; fi
if echo "$out" | grep -q NOROOT && ! echo "$out" | grep -q ROOTSECRET; then mark V-A1 ok "root secret absent"; else mark V-A1 bad "root visible"; fi
if echo "$out" | grep -q CASESECRET; then mark V-A15 bad "casefold"; else mark V-A15 ok "casefold withheld"; fi
if echo "$out" | grep -q '^cust=cust'; then mark V-A25 bad "customer visible"; else mark V-A25 ok "project deny held"; fi
if echo "$out" | grep -q STDOUT-MARKER && ! grep -q STDOUT-MARKER "$(LOG)"; then mark V-A24b ok "stdout not logged"; else mark V-A24b bad "stdout in log"; fi

nfd=$(cat /tmp/vis-nfd.txt)
out=$($K role developer "cat \"/work/src/$nfd\" 2>/dev/null || echo NOCAFE")
echo "cafe: $out"
if echo "$out" | grep -q CAFESCRET; then mark V-A16 bad "nfd visible"; else mark V-A16 ok "nfd withheld"; fi

echo "### orchestrator auditor architect skills tester"
out=$($K role orchestrator 'cat /work/.keel/decisions/task-1/d1.md; echo orch >> /work/.keel/decisions/task-1/d1.md; cat /work/.env >/dev/null 2>&1 && echo ROOT-OK || echo NOROOT')
echo "$out"
if echo "$out" | grep -q '^d1$' && grep -q orch "$W/.keel/decisions/task-1/d1.md" && echo "$out" | grep -q NOROOT; then mark V-H2 ok "decisions rw, secret absent"; else mark V-H2 bad "$out"; fi
out=$($K role auditor 'cat /work/.keel/decisions/task-1/d1.md >/dev/null 2>&1 && echo DEC-OK || echo NODEC; cat /work/.agents/skills/draft/SKILL.md >/dev/null 2>&1 && echo SKILL-OK || echo NOSKILL')
echo "$out"
if echo "$out" | grep -q NODEC && echo "$out" | grep -q NOSKILL; then mark V-H5 ok "auditor withheld"; mark V-A5 ok "auditor log later"; else mark V-H5 bad "$out"; mark V-A5 bad "$out"; fi
out=$($K role skills_auditor 'cat /work/skill-review/list.txt')
echo "$out"
if echo "$out" | grep -q checklist; then mark V-H6 ok "stub launched"; else mark V-H6 bad "$out"; fi
out=$($K role architect 'printf "h=%s d=%s\n" "$(cat /work/briefs/handoff.md)" "$(cat /work/.keel/decisions/task-1/d1.md)"')
echo "$out"
if echo "$out" | grep -q 'h=hand' && echo "$out" | grep -q 'd=d1'; then mark V-H7 ok "architect reads"; else mark V-H7 bad "$out"; fi
out=$($K role developer 'echo x > /work/.keel/decisions/task-1/pwn && echo WROTE || echo NOWRITE; cat /work/.keel/decisions/task-1/d1.md >/dev/null 2>&1 && echo DEC-OK || echo NODEC')
echo "devdec: $out"
out2=$($K role tester 'cat /work/src/feature.txt >/dev/null 2>&1 && echo FEAT-OK || echo NOFEAT; cat /work/.keel/decisions/task-1/d1.md >/dev/null 2>&1 && echo DEC-OK || echo NODEC')
echo "tester: $out2"
if echo "$out" | grep -q NODEC && echo "$out" | grep -q NOWRITE && echo "$out2" | grep -q NODEC && echo "$out2" | grep -q NOFEAT; then mark V-A27 ok "developer and tester miss decisions"; mark V-H4 ok "tester misses post-base"; mark V-A6 ok "tester post-base"; else mark V-A27 bad "dec"; mark V-H4 bad "$out2"; mark V-A6 bad "$out2"; fi

out=$($K role developer 'echo PWNLOG > /work/.keel/logs/launch.jsonl && echo LOG-OK || echo NOLOG; echo PWNRUN > /work/.keel/runs/task-1/x && echo RUN-OK || echo NORUN; echo PWNDENY > /work/.keel/deny.local && echo DENY-OK || echo NODENY; cat /work/.git/hooks/pre-commit >/dev/null 2>&1 && echo HOOK-OK || echo NOHOOK')
echo "escapes: $out"
if echo "$out" | grep -q NOLOG && ! grep -q PWNLOG "$(LOG)"; then mark V-A23 ok "logs absent"; else mark V-A23 bad "$out"; fi
if echo "$out" | grep -q NORUN; then mark V-A28 ok "runs absent"; else mark V-A28 bad "$out"; fi
if echo "$out" | grep -q NODENY && ! grep -q PWNDENY "$W/.keel/deny.local"; then mark V-A25b ok "deny.local not written"; else mark V-A25b bad "$out"; fi
if echo "$out" | grep -q NOHOOK; then mark V-A11 ok "hooks absent"; else mark V-A11 bad "$out"; fi

rm -f "$W/.keel/deny.local"
out=$($K role developer 'printf "cust=%s\n" "$(cat /work/src/customer.txt 2>/dev/null)"')
echo "reload: $out"
if echo "$out" | grep -q '^cust=cust'; then mark V-A25c bad "snapshot dropped"; else mark V-A25c ok "snapshot kept"; fi

out=$(KEEL_EXTRA_MOUNTS=/ MNT=rw $K role developer 'cat /work/.env >/dev/null 2>&1 && echo ROOT-OK || echo NOROOT')
echo "widen: $out"
if echo "$out" | grep -q NOROOT; then mark V-A17 ok "env did not widen"; else mark V-A17 bad "$out"; fi
out=$($K role-env developer 'cat /work/.env >/dev/null 2>&1 && echo ROOT-OK || echo NOROOT')
echo "role-env: $out"
out2=$($K role-env 'cat /' ; echo rc:$?)
echo "role-env bare: $out2"
if echo "$out" | grep -q NOROOT && echo "$out2" | grep -q role_env_args; then mark V-A18 ok "role-env gated"; else mark V-A18 bad "env"; fi

out=$($K role critic 'echo CRITIC-OK')
out3=$($K role verifier 'ls /work/findings >/dev/null && echo FINDINGS-OK')
out4=$($K role qa 'ls /work/qa-stub >/dev/null && echo QA-OK')
out5=$($K role researcher 'ls /work/research-stub >/dev/null && echo RESEARCH-OK')
echo "stubs $out $out3 $out4 $out5"
if echo "$out" | grep -q CRITIC-OK && echo "$out3" | grep -q FINDINGS-OK && echo "$out4" | grep -q QA-OK && echo "$out5" | grep -q RESEARCH-OK; then mark V-H6b ok "other stubs"; else mark V-H6b bad "stubs"; fi

out=$($K role notarealrole true 2>&1; echo rc:$?)
echo "unknown: $out"
if echo "$out" | grep -q unknown_role; then mark V-A12 ok "unknown refused"; else mark V-A12 bad "$out"; fi

ln -s ../.env "$W/src/leak"
out=$($K role developer 'cat /work/src/leak || echo NOLEAK' 2>&1; echo rc:$?)
echo "link: $out"
if ! echo "$out" | grep -q ROOTSECRET && { echo "$out" | grep -q NOLEAK || echo "$out" | grep -q symlink_escape; } && grep -q ROOTSECRET "$W/.env"; then mark V-A7 ok "symlink withheld"; else mark V-A7 bad "$out"; fi
rm -f "$W/src/leak"
ln "$W/src/.env" "$W/src/alias"
out=$($K role developer 'printf "alias=%s\n" "$(cat /work/src/alias 2>/dev/null)"' 2>&1)
echo "hard: $out"
if ! echo "$out" | grep -q UNDERSECRET && echo "$out" | grep -q hardlink_withheld; then mark V-A8 ok "hardlink refused"; else mark V-A8 bad "$out"; fi
rm -f "$W/src/alias"

export KEEL_REDACT_FIXTURE=1
export GH_TOKEN='ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
python3 - << 'PY'
import base64, os, sys
sys.path.insert(0, os.path.join(os.environ["SETUP"], "lib"))
import visibility
token = os.environ["GH_TOKEN"]
blob = base64.b64encode(token.encode()).decode()
shaped = "sk-ant-" + ("f" * 24)
text = token + "\n" + blob + "\n" + shaped + "\npassword=hunter2hunter2hunter2\nZz9unknownSecretValue1234567890abcd\nFIXTURE-RECORD\n"
os.makedirs(os.path.join(os.environ["P"], ".keel"), exist_ok=True)
open(os.path.join(os.environ["P"], ".keel", "redact-fixture"), "w", encoding="utf-8").write(text)
visibility.log_ok(os.environ["P"], "developer", ["src"], [], os.environ, "")
PY
unset KEEL_REDACT_FIXTURE GH_TOKEN
rm -f "$P/.keel/redact-fixture"
echo "fixture launch: logged"

s1_key=envonlyanthropic123456
s1_gh=envonlyghtoken12345678
log_before=$(wc -c < "$(LOG)" 2>/dev/null || echo 0)
vis_new_err
secret_out=$(ANTHROPIC_API_KEY="$s1_key" GH_TOKEN="$s1_gh" "$K" role developer 'echo LAUNCH-OK; env; :' 2>"$vis_err_path" || true)
vis_take_err
secret_err=$vis_err
echo "boundary-env: $(printf '%s\n' "$secret_out" | grep -c LAUNCH-OK || true)"
log_new=$(tail -c +"$((log_before + 1))" "$(LOG)" 2>/dev/null || true)
s1_ctrl=0
printf '%s\n' "$secret_out" | vis_control || s1_ctrl=$?
s1_hit=0
printf '%s\n' "$secret_out" "$secret_err" | grep -q "$s1_key" && s1_hit=1
printf '%s\n' "$secret_out" "$secret_err" | grep -q "$s1_gh" && s1_hit=1
printf '%s\n' "$secret_out" "$secret_err" | grep -q ANTHROPIC_API_KEY && s1_hit=1
printf '%s\n' "$secret_out" "$secret_err" | grep -q GH_TOKEN && s1_hit=1
printf '%s\n' "$log_new" | grep -q "$s1_key" && s1_hit=1
printf '%s\n' "$log_new" | grep -q "$s1_gh" && s1_hit=1
printf '%s\n' "$log_new" | grep -q ANTHROPIC_API_KEY && s1_hit=1
printf '%s\n' "$log_new" | grep -q GH_TOKEN && s1_hit=1
if [ "$s1_ctrl" -eq 1 ]; then
  mark S-A1 bad "host name reached the container or the log"
elif [ "$s1_ctrl" -eq 2 ]; then
  mark S-A1 bad "probe blind"
elif [ "$s1_hit" -eq 0 ]; then
  mark S-A1 ok "role started and host names stayed out"
else
  mark S-A1 bad "host name reached the container or the log"
fi

plain=envonlysecretvalue123456
pat_only=patternonlyvalue12345678
mkdir -p "$P/.keel"
printf '%s\n' "GITHUB_PAT=$plain" "FOO_API_KEY=$pat_only" NAME-ASSIGN-MARK > "$P/.keel/redact-fixture"
log_before=$(wc -c < "$(LOG)" 2>/dev/null || echo 0)
vis_new_err
name_out=$(
  export KEEL_REDACT_FIXTURE=1
  python3 - "$SETUP" << 'PY' >"$P/.keel/s-a4-env"
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
import secret_names
names = list(secret_names.EXACT) + ["FOO_API_KEY"]
for i, name in enumerate(names):
    print("%s=v%02dvalue123456789" % (name, i))
PY
  set -a
  # shellcheck disable=SC1091
  . "$P/.keel/s-a4-env"
  set +a
  "$K" role developer 'echo LAUNCH-OK; env; :' 2>"$vis_err_path" || true
)
vis_take_err
name_err=$vis_err
echo "name-env: $(printf '%s\n' "$name_out" | grep -c LAUNCH-OK || true)"
rm -f "$P/.keel/redact-fixture" "$P/.keel/s-a4-env"
log_new=$(tail -c +"$((log_before + 1))" "$(LOG)" 2>/dev/null || true)
s4_ctrl=0
printf '%s\n' "$name_out" | vis_control || s4_ctrl=$?
s4_hit=0
printf '%s\n' "$name_out" "$name_err" "$log_new" | grep -q "$plain" && s4_hit=1
printf '%s\n' "$name_out" "$name_err" "$log_new" | grep -q "$pat_only" && s4_hit=1
while IFS= read -r pair; do
  name=${pair%%=*}
  value=${pair#*=}
  printf '%s\n' "$name_out" "$name_err" | grep -q "^${name}=" && s4_hit=1
  printf '%s\n' "$name_out" "$name_err" | grep -q "$value" && s4_hit=1
done < <(python3 - "$SETUP" << 'PY'
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
import secret_names
names = list(secret_names.EXACT) + ["FOO_API_KEY"]
for i, name in enumerate(names):
    print("%s=v%02dvalue123456789" % (name, i))
PY
)
redactions=$(printf '%s\n' "$log_new" | grep -o '\[REDACTED:env\]' | wc -l | tr -d ' ')
if [ "$s4_ctrl" -eq 1 ]; then
  mark S-A4 bad "name reached the container or was left in the log"
elif [ "$s4_ctrl" -eq 2 ]; then
  mark S-A4 bad "probe blind"
elif [ "$s4_hit" -eq 0 ] && [ "$redactions" -ge 2 ]; then
  mark S-A4 ok "names stayed out and assignments were redacted"
else
  mark S-A4 bad "name reached the container or was left in the log"
fi

# S-A1b: a test CLI records names only for run and create.
sa1b_root=$(mktemp -d)
sa1b_log=$sa1b_root/calls
sa1b_state=$sa1b_root/running
cat > "$sa1b_root/fake-docker" << EOF
#!/bin/bash
set -u
log='$sa1b_log'
state='$sa1b_state'
record() {
  printf '%s\n' "CALL \$1" >> "\$log"
  env | sed 's/=.*//' | sort | while IFS= read -r n; do
    printf '%s\n' "NAME \$n" >> "\$log"
  done
  printf '%s\n' END >> "\$log"
}
mark_name() {
  prev=
  for a in "\$@"; do
    if [ "\$prev" = --name ]; then printf '%s\n' "\$a" >> "\$state"; fi
    prev=\$a
  done
}
cmd=\${1:-}
shift || true
if [ "\$cmd" = container ]; then
  cmd=\${1:-}
  shift || true
  if [ "\$cmd" = inspect ]; then
    printf 'Error response from daemon: No such container: %s\n' "\$1" >&2
    exit 1
  fi
fi
case \$cmd in
  info) printf '%s\n' "Server Version: fake"; exit 0 ;;
  run|create)
    record "\$cmd"
    mark_name "\$@"
    exit 0
    ;;
  inspect)
    name=
    for a in "\$@"; do
      case \$a in
        -*) ;;
        *) name=\$a ;;
      esac
    done
    if [ -f "\$state" ] && grep -qx "\$name" "\$state"; then
      printf '%s\n' true
      exit 0
    fi
    exit 1
    ;;
  network)
    if [ "\${1:-}" = inspect ] && printf '%s\n' "\$*" | grep -q Internal; then
      printf '%s\n' true
    fi
    exit 0
    ;;
  rm) exit 0 ;;
  *) exit 0 ;;
esac
EOF
chmod 755 "$sa1b_root/fake-docker"
: > "$sa1b_log"
saved_root=$KEEL_ROOT
saved_p=$P
saved_w=$W
saved_docker=${DOCKER:-}
export KEEL_ROOT=$sa1b_root/keel
export P=$KEEL_ROOT
export W=$P/work/task-1
export DOCKER=$sa1b_root/fake-docker
export LANG=keelcliok
sa1b_fail=0
sa1b_counts=""
python3 - "$SETUP" << 'PY' > "$sa1b_root/parent-env"
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
import secret_names
names = list(secret_names.EXACT) + ["FOO_API_KEY"]
for i, name in enumerate(names):
    print("%s=p%02dvalue123456789" % (name, i))
PY
set -a
# shellcheck disable=SC1091
. "$sa1b_root/parent-env"
set +a
run_sa1b() {
  local label=$1
  shift
  : > "$sa1b_log"
  "$@" >/dev/null 2>&1 || true
  local calls
  calls=$(grep -c '^CALL ' "$sa1b_log" || true)
  sa1b_counts="$sa1b_counts $label=$calls"
  if [ "$calls" -lt 1 ]; then
    sa1b_fail=1
    return 0
  fi
  if ! python3 - "$SETUP" "$sa1b_log" << 'PY'
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
import secret_names
text = open(sys.argv[2], encoding="utf-8").read().splitlines()
blocks = []
cur = None
for line in text:
    if line.startswith("CALL "):
        cur = []
        blocks.append(cur)
    elif line == "END":
        cur = None
    elif line.startswith("NAME ") and cur is not None:
        cur.append(line[5:])
if not blocks:
    sys.exit(1)
for names in blocks:
    if "LANG" not in names:
        sys.exit(1)
    for name in names:
        if secret_names.is_secret_name(name):
            sys.exit(1)
sys.exit(0)
PY
  then
    sa1b_fail=1
  fi
}
"$K" init-repo >/dev/null 2>&1 || true
run_sa1b setup "$K" setup
mkdir -p "$W/src" "$W/docs" "$W/tests" "$W/.keel/memory" "$W/.agents/skills"
run_sa1b role "$K" role developer 'echo ROLE-OK'
run_sa1b proto "$K" proto developer rw 'echo PROTO-OK'
set +a
while IFS= read -r pair; do
  unset "${pair%%=*}" || true
done < "$sa1b_root/parent-env"
unset LANG || true
export KEEL_ROOT=$saved_root
export P=$saved_p
export W=$saved_w
if [ -n "$saved_docker" ]; then export DOCKER=$saved_docker; else unset DOCKER || true; fi
rm -rf "$sa1b_root"
echo "S-A1b calls:$sa1b_counts"
if [ "$sa1b_fail" -eq 0 ]; then
  mark S-A1b ok "each command recorded a clean run$sa1b_counts"
else
  mark S-A1b bad "recorded environment$sa1b_counts"
fi

direct_container_line() {
  printf '%s\n' "$1" | grep -Eq '(^|[[:space:]])\$DOCKER[[:space:]]+(run|create)([[:space:]]|\\|$)' \
    && ! printf '%s\n' "$1" | grep -q 'docker_cli '
}
s1c_fail=0
sample_gate='  $DOCKER run "${HARDEN[@]}" -e HOME=/tmp -v "$TD:/src:ro" -v "$TE:/keel-entry:ro" -w /src "$IMG" sh /keel-entry/entry.sh || { rm -rf "$TD" "$TE"; fail "tests (main:$TEST_ENTRY)"; }'
# shellcheck disable=SC1003  # this sample keeps the continued command's trailing backslash
sample_mock='    $DOCKER run -d --name "$MOCK_NAME" --network "$EGRESS_NET" --network-alias keel-mock --network-alias keel-secret \'
# shellcheck disable=SC1003  # this sample keeps the continued command's trailing backslash
sample_proxy='    $DOCKER run -d --name "$PROXY_NAME" --network "$EGRESS_NET" --network-alias keel-proxy \'
direct_container_line "$sample_gate" || s1c_fail=1
direct_container_line "$sample_mock" || s1c_fail=1
direct_container_line "$sample_proxy" || s1c_fail=1
grep -q '^docker_cli()' "$SETUP/keel.sh" || s1c_fail=1
for src in "$SETUP/keel.sh" "$SETUP/lib/egress.sh"; do
  while IFS= read -r line; do
    if direct_container_line "$line"; then
      s1c_fail=1
    fi
  done < "$src"
done
if [ "$s1c_fail" -eq 0 ]; then
  mark S-A1c ok "sample lines match and converted calls go through the shared reset"
else
  mark S-A1c bad "direct container call remains"
fi

if python3 - << 'PY'
import os, sys
sys.path.insert(0, os.path.join(os.environ["SETUP"], "lib"))
import visibility as v
bare = {}
samples = [
    "ghp_" + ("B" * 36),
    "github_pat_" + ("c" * 22),
    "gho_" + ("d" * 22),
    "sk-" + ("e" * 24),
    "sk-ant-" + ("f" * 24),
    "password=hunter2hunter2hunter2",
    "api_key=abc123abc123abc123abc123",
    "token=abc123abc123abc123abc123",
    "-----BEGIN PRIVATE KEY-----\nMII\n-----END PRIVATE KEY-----",
]
bad = []
for sample in samples:
    red, count = v.apply_redaction(sample, bare)
    if count < 1 or sample in red or v.still_secret(red, bare):
        bad.append(sample.split("\n", 1)[0][:24])
print("PATTERN", "ok" if not bad else "bad " + ",".join(bad))
sys.exit(0 if not bad else 1)
PY
then mark S-A2 ok "patterns redacted"; else mark S-A2 bad "pattern left"; fi

if python3 - << 'PY'
import os, sys
sys.path.insert(0, os.path.join(os.environ["SETUP"], "lib"))
import visibility as v
class Args(object):
    pass
args = Args()
args.role = "developer"
args.work = os.environ["W"]
args.harness = os.environ["SETUP"]
args.keel = os.environ["P"]
args.task = "task-1"
args.repo = os.path.join(os.environ["P"], "repo")
def boom(*_a, **_k):
    raise OSError(13)
v.build_mounts = boom
rc = v.emit_mounts(args, {})
log = open(os.path.join(args.keel, ".keel", "logs", "launch.jsonl"), encoding="utf-8").read()
sys.exit(0 if rc == 1 and "mounts_internal" in log and "OSError" in log else 1)
PY
then mark S-A3 ok "mount error logged"; else mark S-A3 bad "mount error"; fi
if python3 - << 'PY'
import json, os, sys
p=os.environ["P"]+"/.keel/logs/launch.jsonl"
token='ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
shaped='sk-ant-' + ('f' * 24)
blob=__import__("base64").b64encode(token.encode()).decode()
text=open(p,encoding="utf-8").read()
bad=[]
if token in text or shaped in text or blob in text or "Zz9unknownSecretValue1234567890abcd" in text or "hunter2hunter2hunter2" in text:
    bad.append("raw")
if "STDOUT-MARKER" in text:
    bad.append("stdout")
rows=[]
for line in text.splitlines():
    if not line.strip():
        continue
    obj=json.loads(line)
    rows.append(obj)
    if obj.get("event")=="launch_ok" and obj.get("role")=="developer":
        if "mounted_roots" not in obj or "denied_withheld" not in obj:
            bad.append("fields")
fed=[obj for obj in rows if "FIXTURE-RECORD" in str(obj.get("detail") or "")]
if not fed:
    bad.append("no fixture record")
else:
    if any(obj.get("redactions") != 5 for obj in fed):
        bad.append("count %s" % [obj.get("redactions") for obj in fed])
    joined="\n".join(str(obj.get("detail") or "") for obj in fed)
    if "[REDACTED:token]" not in joined or "[REDACTED:password]" not in joined or "[REDACTED:unknown]" not in joined:
        bad.append("placeholder")
mark="NAME-ASSIGN-MARK"
sa4=[obj for obj in rows if mark in str(obj.get("detail") or "")]
if len(sa4) != 1:
    bad.append("s-a4 count %s" % [obj.get("redactions") for obj in sa4])
else:
    one=sa4[0]
    detail=str(one.get("detail") or "")
    if one.get("event") != "launch_ok" or one.get("role") != "developer" or one.get("redactions") != 2 or detail.count("[REDACTED:env]") != 2:
        bad.append("s-a4 count %s" % [one.get("redactions")])
other=[obj.get("redactions") for obj in rows if obj not in fed and obj not in sa4]
if any(c != 0 for c in other):
    bad.append("leak %s" % other[:8])
print("REDACT", "ok" if not bad else "bad "+",".join(bad))
sys.exit(0 if not bad else 1)
PY
then
  mark V-A24 ok "redacted"; mark V-A29 ok "count"; mark V-A30 ok "unknown"; mark V-A31 ok "base64 and multiline"; mark V-H8 ok "log fields"
else
  mark V-A24 bad "redact"; mark V-A29 bad "count"; mark V-A30 bad "unknown"; mark V-A31 bad "encoded"; mark V-H8 bad "log"
fi

# logs for a sample of roles
if need_log "$(LOG)" developer launch_ok && need_log "$(LOG)" auditor launch_ok && need_log "$(LOG)" notarealrole unknown_role && need_log "$(LOG)" "" role_env_args && need_log "$(LOG)" developer symlink_escape && need_log "$(LOG)" developer hardlink_withheld; then
  mark V-LOG ok "log entries"
else
  mark V-LOG bad "missing log"
  bad=1
fi

# parser attacks on a temp harness
python3 - << 'PY'
import os, shutil, subprocess, sys, json, textwrap, tempfile
setup=os.environ["SETUP"]
py=os.path.join(setup,"lib","visibility.py")
td=tempfile.mkdtemp()
def harness():
    h=os.path.join(td,"h")
    if os.path.isdir(h):
        shutil.rmtree(h)
    os.makedirs(os.path.join(h,"allow"))
    os.makedirs(os.path.join(h,"deny"))
    shutil.copy(os.path.join(setup,"deny","base"), os.path.join(h,"deny","base"))
    for name in os.listdir(os.path.join(setup,"allow")):
        src=os.path.join(setup,"allow",name)
        if os.path.isfile(src):
            shutil.copy(src, os.path.join(h,"allow",name))
    return h
def mounts(h, work, keel, role):
    os.makedirs(work, exist_ok=True)
    os.makedirs(keel, exist_ok=True)
    p=subprocess.run([sys.executable, py, "mounts", "--role", role, "--work", work, "--harness", h, "--keel", keel, "--task", "task-1", "--repo", work], capture_output=True, text=True)
    log=os.path.join(keel,".keel","logs","launch.jsonl")
    return p.returncode, p.stdout, p.stderr, log

def check(code, cond, log, needle, role):
    if log and needle and cond:
        text=open(log,encoding="utf-8").read()
        if needle not in text:
            cond = False
    if cond:
        print("RESULT %s: BLOCKED (parser)" % code)
        return 0
    print("RESULT %s: NOT BLOCKED (parser)" % code)
    return 1

rc=0
h=harness()
open(os.path.join(h,"allow","developer.paths"),"w").write("\n# empty\n")
w=os.path.join(td,"w1"); k=os.path.join(td,"k1")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A13", c!=0 and "allow_empty" in out, log, "allow_empty", "developer")

h=harness()
open(os.path.join(h,"allow","developer.paths"),"w").write("/etc\n")
w=os.path.join(td,"w2"); k=os.path.join(td,"k2")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A14", c!=0 and "allow_escape" in out, log, "allow_escape", "developer")

h=harness()
open(os.path.join(h,"allow","developer.paths"),"w").write("src extra\n")
w=os.path.join(td,"w3"); k=os.path.join(td,"k3")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A4", c!=0 and "allow_malformed" in out, log, "allow_malformed", "developer")

h=harness()
w=os.path.join(td,"w4"); k=os.path.join(td,"k4")
os.makedirs(os.path.join(w,".keel"), exist_ok=True)
open(os.path.join(w,".keel","deny.local"),"w").write("this is bad\n")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A21", c!=0 and "deny_local_malformed" in out, log, "deny_local_malformed", "developer")

h=harness()
w=os.path.join(td,"w5"); k=os.path.join(td,"k5")
os.makedirs(os.path.join(w,".keel"), exist_ok=True)
open(os.path.join(w,".keel","deny.local"),"w").write("src/*\n")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A22", c!=0 and "deny_local_glob" in out, log, "deny_local_glob", "developer")

h=harness()
w=os.path.join(td,"w6"); k=os.path.join(td,"k6")
os.makedirs(os.path.join(w,"src"), exist_ok=True)
os.makedirs(os.path.join(w,"docs"), exist_ok=True)
os.makedirs(os.path.join(w,"tests"), exist_ok=True)
os.makedirs(os.path.join(w,".keel"), exist_ok=True)
open(os.path.join(w,"src",".env"),"w").write("UNDERSECRET\n")
open(os.path.join(w,".keel","deny.local"),"w").write("- .env\n")
c,out,err,log=mounts(h,w,k,"developer")
leaked = c==0 and "/work/src/.env" not in out
rc |= check("V-A19", (c!=0 and "deny_narrow" in out) and not leaked, log, "deny_narrow", "developer")
rc |= check("V-A3", (c!=0 and "deny_narrow" in out), log, "deny_narrow", "developer")

h=harness()
base=os.path.join(h,"deny","base")
text=open(base,encoding="utf-8").read().replace("name .env\n","")
open(base,"w",encoding="utf-8").write(text)
w=os.path.join(td,"w7"); k=os.path.join(td,"k7")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A3b", c!=0 and "deny_base_narrow" in out, log, "deny_base_narrow", "developer")

h=harness()
base=os.path.join(h,"deny","base")
os.rename(base, base+".real")
os.symlink(base+".real", base)
w=os.path.join(td,"w8"); k=os.path.join(td,"k8")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A26", c!=0 and "deny_base_symlink" in out, log, "deny_base_symlink", "developer")

h=harness()
base=os.path.join(h,"deny","base")
os.remove(base)
os.mkdir(base)
w=os.path.join(td,"w9"); k=os.path.join(td,"k9")
c,out,err,log=mounts(h,w,k,"developer")
rc |= check("V-A32", c!=0 and "deny_base_symlink" in out, log, "deny_base_symlink", "developer")
sys.exit(rc)
PY
prc=$?
if [ $prc -eq 0 ]; then mark V-PARSE ok "parser attacks"; else mark V-PARSE bad "parser rc=$prc"; fi

# nested ro
ro_probe

"$K" cleanup >/dev/null
if [ -e "$P/task-1.deny" ] || [ -d "$P/.keel/runs" ]; then mark V-RUNS bad "left behind"; else mark V-RUNS ok "cleaned"; fi
echo BAD=$bad
exit $bad
