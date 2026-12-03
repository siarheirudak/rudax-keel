"""Dispatcher library for the keel command.

Verbs are start, wait, status, and cancel. start reports that it is not ready.
State for a task lives in the private workspace. Helper programs are started
with an explicit environment. The root lookup is the only git command.
"""

import sys

sys.dont_write_bytecode = True

import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import time

_LIB_DIR = os.path.dirname(os.path.abspath(__file__))
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import secret_names

# Mutant switches. Each marker occurs once.
inherit_parent = 0  # child-env-clean
start_ready = 0  # start-ready
fsm_edge_check = 1  # fsm-edge-check
schema_check = 1  # schema-check
apply_invalidates = 1  # apply-invalidates
replay_skip = 1  # replay-skip
reconcile_check = 1  # reconcile-check
budget_ref_required = 1  # budget-ref-required
take_lock = 1  # take-lock
task_id_check = 1  # task-id-check
exclude_first = 1  # exclude-first
wipe_check = 1  # wipe-check
l9b_skip = 1  # l9b-skip
status_hide_payload = 1  # status-hide-payload
key_uses_payload = 1  # key-uses-payload
exit_classify = 1  # exit-classify
symlink_refuse = 1  # symlink-refuse
git_hardened = 1  # git-hardened
redact_records = 1  # redact-records
record_before_commit = 1  # record-before-commit
cancel_before_commit = 1  # cancel-before-commit
drop_torn_tail = 1  # drop-torn-tail
refusal_reason_only = 1  # refusal-reason-only

LOCK_WAIT_SECONDS = 2.0
EFFECT_DELAY = 0.0
REDACTED = "[redacted]"
EXCLUDE_LINE = "/.keel/workspace/"
MARKER_NAME = "keel-workspace-id"
ID_RE = re.compile(r"T-[0-9]{8}-[a-z0-9]{4}")
ALLOW_ENV = (
    "PATH",
    "HOME",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
)
KINDS = (
    "ask_d2",
    "brief_upsert",
    "record_d1",
    "propose_split",
    "advance",
    "return_to",
    "run_role",
    "wait_user",
    "dossier",
    "record_decision",
)
KIND_TO_EDGE = {
    "advance": "forward",
    "return_to": "back",
    "run_role": "side_effect",
    "wait_user": "forward",
    "ask_d2": "forward",
    "brief_upsert": "forward",
    "record_d1": "forward",
    "propose_split": "forward",
    "dossier": "terminal",
    "record_decision": "forward",
}
EDGE_KINDS = ("forward", "back", "terminal", "reject", "side_effect")
TOP_KEYS = (
    "schema_version",
    "format",
    "doc_ref",
    "failure_categories",
    "initiators",
    "budget_refs",
    "stages",
    "edges",
    "v1_skip_stages",
)
EDGE_KEYS = (
    "id",
    "from",
    "to",
    "kind",
    "initiator",
    "when",
    "invalidates",
    "budget_ref",
    "note",
    "deep_reset",
    "shallow_keep_worktree",
    "spends_submission",
)
_MACHINE = None
_HALT = 0


class Refuse(Exception):
    def __init__(self, reason, message, code=1, detail=None):
        Exception.__init__(self, message)
        self.reason = reason
        self.message = message
        self.code = code
        self.detail = detail


def parent_env():
    # allowed-env-read
    return os.environ


def build_child_env(own):
    """Environment for one child. Allowlist only, unless the switch is open."""
    parent = parent_env()
    env = {}
    if inherit_parent:
        for key in list(parent):
            env[key] = parent[key]
    else:
        for name in ALLOW_ENV:
            if name in parent and not secret_names.is_secret_name(name):
                env[name] = parent[name]
    env["LANG"] = "C"
    env["LC_ALL"] = "C"
    if isinstance(own, dict):
        for key, value in own.items():
            if (
                isinstance(key, str)
                and key.startswith("KEEL_")
                and not secret_names.is_secret_name(key)
                and isinstance(value, str)
            ):
                env[key] = value
    return env


def run_child(argv, own=None):
    env = build_child_env({} if own is None else own)
    return subprocess.run(
        list(argv),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def redact(value):
    if not redact_records:
        return value
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and secret_names.is_secret_name(key):
                out[key] = REDACTED
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def safe_task_id(text):
    return isinstance(text, str) and ID_RE.fullmatch(text) is not None


def _require_task_id(task_id):
    if not task_id_check:
        return
    if not safe_task_id(task_id):
        raise Refuse("task-id", "keel: refused: task id")


def now_stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def machine_file():
    return os.path.normpath(
        os.path.join(_LIB_DIR, "..", "dispatcher", "transitions.v1.yaml")
    )


def load_machine_text(text):
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise Refuse("machine", "keel: refused: machine") from exc
    if not isinstance(data, dict):
        raise Refuse("machine", "keel: refused: machine")
    for key in data:
        if key not in TOP_KEYS:
            raise Refuse("machine", "keel: refused: machine")
    for key in TOP_KEYS:
        if key == "v1_skip_stages":
            continue
        if key not in data:
            raise Refuse("machine", "keel: refused: machine")
    stages = data["stages"]
    if not isinstance(stages, list) or not all(isinstance(item, str) for item in stages):
        raise Refuse("machine", "keel: refused: machine")
    stage_set = set(stages)
    skip = data.get("v1_skip_stages", [])
    if not isinstance(skip, list) or not all(isinstance(item, str) for item in skip):
        raise Refuse("machine", "keel: refused: machine")
    for item in skip:
        if item not in stage_set:
            raise Refuse("machine", "keel: refused: machine")
    edges = data["edges"]
    if not isinstance(edges, list):
        raise Refuse("machine", "keel: refused: machine")
    seen = set()
    initiators = set(data["initiators"]) if isinstance(data["initiators"], list) else set()
    budgets = set(data["budget_refs"]) if isinstance(data["budget_refs"], list) else set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise Refuse("machine", "keel: refused: machine")
        for key in edge:
            if key not in EDGE_KEYS:
                raise Refuse("machine", "keel: refused: machine")
        for key in ("id", "from", "to", "kind", "initiator", "when", "invalidates", "budget_ref"):
            if key not in edge:
                raise Refuse("machine", "keel: refused: machine")
        ident = edge["id"]
        if not isinstance(ident, str) or ident in seen:
            raise Refuse("machine", "keel: refused: machine")
        seen.add(ident)
        for end in (edge["from"], edge["to"]):
            if end != "*" and end not in stage_set:
                raise Refuse("machine", "keel: refused: machine")
        if edge["kind"] not in EDGE_KINDS:
            raise Refuse("machine", "keel: refused: machine")
        if edge["initiator"] not in initiators:
            raise Refuse("machine", "keel: refused: machine")
        if not isinstance(edge["when"], dict) or not isinstance(edge["invalidates"], list):
            raise Refuse("machine", "keel: refused: machine")
        for stage in edge["invalidates"]:
            if stage not in stage_set:
                raise Refuse("machine", "keel: refused: machine")
        if edge["kind"] == "back" and edge["budget_ref"] is None and budget_ref_required:
            raise Refuse("machine", "keel: refused: machine")
        if edge["budget_ref"] is not None and edge["budget_ref"] not in budgets:
            raise Refuse("machine", "keel: refused: machine")
    data["v1_skip_stages"] = skip
    return data


def load_machine():
    global _MACHINE
    if _MACHINE is None:
        with open(machine_file(), "r", encoding="ascii") as handle:
            _MACHINE = load_machine_text(handle.read())
    return _MACHINE


def make_key(task, stage, attempt, kind, payload):
    body = {
        "attempt": attempt,
        "kind": kind,
        "stage": stage,
        "task": task,
    }
    if key_uses_payload:
        body["payload"] = payload
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _open_dir(path):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY)


def _lstat_at(parent, name):
    info = os.lstat(name, dir_fd=parent)
    if stat.S_ISLNK(info.st_mode):
        if symlink_refuse:
            raise Refuse("symlink", "keel: refused: symlink")
        return os.stat(name, dir_fd=parent)
    return info


def _open_at(parent, name, flags, mode=0o600):
    if symlink_refuse:
        flags = flags | os.O_NOFOLLOW
    return os.open(name, flags, mode, dir_fd=parent)


def _read_fd(fd, limit=1048576):
    chunks = []
    total = 0
    while total < limit:
        part = os.read(fd, min(65536, limit - total))
        if not part:
            break
        chunks.append(part)
        total += len(part)
    return b"".join(chunks)


def _write_new(parent, name, payload):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = _open_at(parent, name, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)


def _append(parent, name, payload):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = _open_at(parent, name, flags, 0o600)
    try:
        info = os.fstat(fd)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        if info.st_mode & 0o177:
            raise Refuse("mode", "keel: refused: mode")
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)


def _rewrite(parent, name, payload):
    fd = _open_checked(parent, name, os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        if info.st_mode & 0o177:
            raise Refuse("mode", "keel: refused: mode")
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)


def _open_checked(parent, name, flags, mode=0o600):
    try:
        return _open_at(parent, name, flags, mode)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EPERM):
            raise Refuse("symlink", "keel: refused: symlink") from exc
        raise


def _read_file(parent, name):
    fd = _open_checked(parent, name, os.O_RDONLY, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        if info.st_mode & 0o177:
            raise Refuse("mode", "keel: refused: mode")
        return _read_fd(fd)
    finally:
        os.close(fd)


def _read_loose(parent, name):
    fd = _open_checked(parent, name, os.O_RDONLY, 0o644)
    try:
        return _read_fd(fd)
    finally:
        os.close(fd)


def _ensure_dir(parent, name):
    try:
        info = _lstat_at(parent, name)
    except FileNotFoundError:
        os.mkdir(name, 0o700, dir_fd=parent)
        info = _lstat_at(parent, name)
    if stat.S_ISLNK(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    if not stat.S_ISDIR(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    if info.st_mode & 0o077:
        raise Refuse("mode", "keel: refused: mode")
    fd = _open_at(parent, name, os.O_RDONLY | os.O_DIRECTORY, 0o700)
    os.fchmod(fd, 0o700)
    return fd


def _tree_problem(dir_fd):
    for name in os.listdir(dir_fd):
        info = _lstat_at(dir_fd, name)
        if stat.S_ISLNK(info.st_mode):
            if symlink_refuse:
                return "symlink"
            continue
        if stat.S_ISDIR(info.st_mode):
            if info.st_mode & 0o077:
                return "mode"
            sub = _open_at(dir_fd, name, os.O_RDONLY | os.O_DIRECTORY, 0o700)
            try:
                found = _tree_problem(sub)
            finally:
                os.close(sub)
            if found:
                return found
        elif stat.S_ISREG(info.st_mode):
            if info.st_mode & 0o177:
                return "mode"
        else:
            return "symlink"
    return None


def _exists_at(parent, name):
    try:
        _lstat_at(parent, name)
    except FileNotFoundError:
        return False
    return True


def lookup_root(clone):
    """One read-only git query for the top level, git directory, and exclude path."""
    clone = os.path.realpath(clone)
    parent = os.path.dirname(clone)
    env = build_child_env({})
    argv = ["git", "-C", clone]
    if git_hardened:
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        env["GIT_CEILING_DIRECTORIES"] = parent
        argv.extend(
            [
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "safe.bareRepository=explicit",
            ]
        )
    argv.extend(
        [
            "rev-parse",
            "--show-toplevel",
            "--absolute-git-dir",
            "--git-path",
            "info/exclude",
        ]
    )
    proc = subprocess.run(
        argv,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise Refuse("repository", "keel: refused: repository")
    lines = proc.stdout.decode("utf-8", "replace").splitlines()
    if len(lines) != 3:
        raise Refuse("repository", "keel: refused: repository")
    top = os.path.realpath(lines[0].strip())
    git_dir = os.path.realpath(lines[1].strip())
    exclude = lines[2].strip()
    if not os.path.isabs(exclude):
        exclude = os.path.join(top, exclude)
    if top != clone:
        raise Refuse("repository", "keel: refused: repository")
    link = os.path.join(clone, ".git")
    try:
        info = os.lstat(link)
    except FileNotFoundError as exc:
        raise Refuse("repository", "keel: refused: repository") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise Refuse("repository", "keel: refused: repository")
    if os.path.realpath(link) != git_dir:
        raise Refuse("repository", "keel: refused: repository")
    return {
        "clone": clone,
        "git_dir": git_dir,
        "exclude": os.path.realpath(exclude) if os.path.exists(exclude) else exclude,
    }


def _clone_fd(root):
    return _open_dir(root["clone"])


def _git_fd(root):
    clone_fd = _clone_fd(root)
    try:
        info = _lstat_at(clone_fd, ".git")
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise Refuse("repository", "keel: refused: repository")
        return _open_at(clone_fd, ".git", os.O_RDONLY | os.O_DIRECTORY, 0o755)
    finally:
        os.close(clone_fd)


def _marker_bytes(root):
    git_fd = _git_fd(root)
    try:
        try:
            info = _lstat_at(git_fd, MARKER_NAME)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        return _read_file(git_fd, MARKER_NAME)
    finally:
        os.close(git_fd)


def _write_marker(root, payload):
    git_fd = _git_fd(root)
    try:
        try:
            info = _lstat_at(git_fd, MARKER_NAME)
        except FileNotFoundError:
            _write_new(git_fd, MARKER_NAME, payload)
            return
        if stat.S_ISLNK(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        raise Refuse("mode", "keel: refused: mode")
    finally:
        os.close(git_fd)


def _exclude_has_line(root):
    git_fd = _git_fd(root)
    try:
        try:
            info_fd = _ensure_existing_dir(git_fd, "info")
        except FileNotFoundError as exc:
            raise Refuse("exclude", "keel: refused: exclude line") from exc
        try:
            try:
                info = _lstat_at(info_fd, "exclude")
            except FileNotFoundError:
                return False
            if stat.S_ISLNK(info.st_mode):
                raise Refuse("symlink", "keel: refused: symlink")
            text = _read_loose(info_fd, "exclude").decode("utf-8", "replace")
            return EXCLUDE_LINE in text.splitlines()
        finally:
            os.close(info_fd)
    finally:
        os.close(git_fd)


def _ensure_existing_dir(parent, name):
    info = _lstat_at(parent, name)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    return _open_at(parent, name, os.O_RDONLY | os.O_DIRECTORY, 0o755)


def write_exclude(root):
    git_fd = _git_fd(root)
    try:
        info_fd = _ensure_existing_dir(git_fd, "info")
        try:
            try:
                info = _lstat_at(info_fd, "exclude")
            except FileNotFoundError:
                info = None
            if info is not None and stat.S_ISLNK(info.st_mode):
                raise Refuse("symlink", "keel: refused: symlink")
            flags = os.O_RDWR | os.O_CREAT
            try:
                fd = _open_at(info_fd, "exclude", flags, 0o644)
            except OSError as exc:
                raise Refuse("exclude", "keel: refused: exclude line") from exc
            try:
                text = _read_fd(fd).decode("utf-8", "replace")
                if EXCLUDE_LINE not in text.splitlines():
                    if text and not text.endswith("\n"):
                        os.write(fd, b"\n")
                    os.write(fd, (EXCLUDE_LINE + "\n").encode("ascii"))
                    os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(info_fd)
    finally:
        os.close(git_fd)


def _workspace_fd(root, create):
    """Return (keel_fd, work_fd) or (None, None) when the workspace is absent."""
    clone_fd = _clone_fd(root)
    try:
        if not _exists_at(clone_fd, ".keel"):
            if not create:
                return None, None
            keel_fd = _ensure_dir(clone_fd, ".keel")
        else:
            info = _lstat_at(clone_fd, ".keel")
            if stat.S_ISLNK(info.st_mode):
                raise Refuse("symlink", "keel: refused: symlink")
            keel_fd = _ensure_dir(clone_fd, ".keel")
        try:
            if not _exists_at(keel_fd, "workspace"):
                if not create:
                    os.close(keel_fd)
                    return None, None
                work_fd = _ensure_dir(keel_fd, "workspace")
            else:
                info = _lstat_at(keel_fd, "workspace")
                if stat.S_ISLNK(info.st_mode):
                    raise Refuse("symlink", "keel: refused: symlink")
                work_fd = _ensure_dir(keel_fd, "workspace")
        except Refuse:
            os.close(keel_fd)
            raise
        return keel_fd, work_fd
    finally:
        os.close(clone_fd)


def _child_dir(parent, name, create):
    if not _exists_at(parent, name):
        if not create:
            return None
        return _ensure_dir(parent, name)
    return _ensure_dir(parent, name)


def create_layout(root):
    if exclude_first:
        write_exclude(root)
        _make_tree(root)
    else:
        _make_tree(root)
        write_exclude(root)
    token = hashlib.sha256(os.urandom(32)).hexdigest().encode("ascii") + b"\n"
    _write_id(root, token)
    _write_marker(root, token)


def _make_tree(root):
    keel_fd, work_fd = _workspace_fd(root, True)
    try:
        for name in ("state", "tasks", "logs"):
            fd = _child_dir(work_fd, name, True)
            if fd is not None:
                os.close(fd)
    finally:
        os.close(work_fd)
        os.close(keel_fd)


def _state_fd(root, create):
    keel_fd, work_fd = _workspace_fd(root, create)
    if work_fd is None:
        return None, None, None
    try:
        state_fd = _child_dir(work_fd, "state", create)
        tasks_fd = _child_dir(work_fd, "tasks", create)
        logs_fd = _child_dir(work_fd, "logs", create)
    except Refuse:
        os.close(work_fd)
        os.close(keel_fd)
        raise
    if state_fd is None or tasks_fd is None or logs_fd is None:
        for fd in (state_fd, tasks_fd, logs_fd, work_fd, keel_fd):
            if fd is not None:
                os.close(fd)
        return None, None, None
    os.close(work_fd)
    os.close(keel_fd)
    return state_fd, tasks_fd, logs_fd


def _write_id(root, token):
    state_fd, tasks_fd, logs_fd = _state_fd(root, True)
    try:
        if _exists_at(state_fd, "id"):
            raise Refuse("mode", "keel: refused: mode")
        _write_new(state_fd, "id", token)
    finally:
        os.close(state_fd)
        os.close(tasks_fd)
        os.close(logs_fd)


def _read_id(state_fd):
    if not _exists_at(state_fd, "id"):
        return None
    info = _lstat_at(state_fd, "id")
    if stat.S_ISLNK(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    return _read_file(state_fd, "id")


def _bad_task_name(tasks_fd):
    if not task_id_check:
        return False
    for name in os.listdir(tasks_fd):
        if not safe_task_id(name):
            return True
    return False


def inspect_layout(root):
    """Read-only layout check. Returns absent, wipe, or ok. Raises on symlink or mode."""
    marker = _marker_bytes(root)
    state_fd, tasks_fd, logs_fd = _state_fd(root, False)
    if state_fd is None:
        if marker is not None and wipe_check:
            raise Refuse("wipe", "keel: refused: workspace wiped")
        return "absent"
    try:
        problem = None
        for fd in (state_fd, tasks_fd, logs_fd):
            found = _tree_problem(fd)
            if found and problem is None:
                problem = found
        if problem == "symlink":
            raise Refuse("symlink", "keel: refused: symlink")
        if problem == "mode":
            raise Refuse("mode", "keel: refused: mode")
        if _bad_task_name(tasks_fd):
            raise Refuse("task-folder", "keel: refused: task folder")
        stored = _read_id(state_fd)
        if marker is None:
            return "absent"
        if stored is None or stored != marker:
            if wipe_check:
                raise Refuse("wipe", "keel: refused: workspace wiped")
            return "absent"
        if not _exclude_has_line(root):
            raise Refuse("exclude", "keel: refused: exclude line")
        return "ok"
    finally:
        os.close(state_fd)
        os.close(tasks_fd)
        os.close(logs_fd)


def _audit(root, record):
    if root is None:
        sys.stderr.write(json.dumps(redact(record), sort_keys=True) + "\n")
        return
    state_fd, tasks_fd, logs_fd = _state_fd(root, False)
    if state_fd is None:
        for fd in (tasks_fd, logs_fd):
            if fd is not None:
                os.close(fd)
        sys.stderr.write(json.dumps(redact(record), sort_keys=True) + "\n")
        return
    try:
        line = (json.dumps(redact(record), sort_keys=True) + "\n").encode("utf-8")
        _append(state_fd, "audit.jsonl", line)
    finally:
        os.close(state_fd)
        os.close(tasks_fd)
        os.close(logs_fd)


def _journal_pieces(raw):
    if raw == b"":
        return []
    ended = raw.endswith(b"\n")
    parts = raw.split(b"\n")
    if ended:
        parts = parts[:-1]
    last = len(parts) - 1
    pieces = []
    for index, part in enumerate(parts):
        pieces.append((part, ended or index != last))
    return pieces


def _wal_lines(state_fd):
    if not _exists_at(state_fd, "wal.jsonl"):
        return []
    info = _lstat_at(state_fd, "wal.jsonl")
    if stat.S_ISLNK(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    raw = _read_file(state_fd, "wal.jsonl")
    if not drop_torn_tail:
        rows = []
        for line in raw.decode("utf-8", "replace").splitlines():
            if line:
                rows.append(json.loads(line))
        return rows
    pieces = _journal_pieces(raw)
    rows = []
    kept = []
    torn = None
    for index, (part, terminated) in enumerate(pieces):
        last = index == len(pieces) - 1
        if part == b"":
            continue
        parsed = None
        broken = False
        try:
            parsed = json.loads(part.decode("utf-8"))
        except (UnicodeError, ValueError):
            broken = True
        if broken or not isinstance(parsed, dict):
            if last:
                torn = len(part)
                break
            raise Refuse("journal", "keel: refused: journal")
        if not terminated:
            torn = len(part)
            break
        rows.append(parsed)
        kept.append(part + b"\n")
    if torn is not None:
        _rewrite(state_fd, "wal.jsonl", b"".join(kept))
        _audit_fd(state_fd, {"reason": "torn-journal", "length": torn})
    return rows


def _wal_append(state_fd, record):
    line = (json.dumps(redact(record), sort_keys=True) + "\n").encode("utf-8")
    _append(state_fd, "wal.jsonl", line)


def _lock(state_fd, hold):
    if not _exists_at(state_fd, "lock"):
        _write_new(state_fd, "lock", b"")
    fd = _open_at(state_fd, "lock", os.O_RDWR, 0o600)
    if not take_lock:
        os.close(fd)
        return None
    import fcntl

    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise Refuse("lock", "keel: refused: lock busy")
            time.sleep(0.02)
    if hold is None:
        return fd
    try:
        hold()
    except Exception:
        os.close(fd)
        raise
    return fd


def _release(fd):
    if fd is not None:
        os.close(fd)


def _load_task(tasks_fd, task_id):
    _require_task_id(task_id)
    if not _exists_at(tasks_fd, task_id):
        return None
    info = _lstat_at(tasks_fd, task_id)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise Refuse("symlink", "keel: refused: symlink")
    task_fd = _open_at(tasks_fd, task_id, os.O_RDONLY | os.O_DIRECTORY, 0o700)
    try:
        if not _exists_at(task_fd, "task.json"):
            return None
        info = _lstat_at(task_fd, "task.json")
        if stat.S_ISLNK(info.st_mode):
            raise Refuse("symlink", "keel: refused: symlink")
        raw = _read_file(task_fd, "task.json")
        return json.loads(raw.decode("utf-8"))
    finally:
        os.close(task_fd)


def _store_task(tasks_fd, task):
    task_id = task["task_id"]
    _require_task_id(task_id)
    if not safe_task_id(task_id):
        raise Refuse("task-id", "keel: refused: task id")
    if not _exists_at(tasks_fd, task_id):
        os.mkdir(task_id, 0o700, dir_fd=tasks_fd)
    task_fd = _ensure_dir(tasks_fd, task_id)
    try:
        payload = (json.dumps(redact(task), sort_keys=True) + "\n").encode("utf-8")
        if _exists_at(task_fd, "task.json"):
            info = _lstat_at(task_fd, "task.json")
            if stat.S_ISLNK(info.st_mode):
                raise Refuse("symlink", "keel: refused: symlink")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = _open_checked(task_fd, "task.json", flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(task_fd)


def _effect_count(tasks_fd, task_id, key):
    _require_task_id(task_id)
    if not _exists_at(tasks_fd, task_id):
        return 0
    task_fd = _ensure_dir(tasks_fd, task_id)
    try:
        if not _exists_at(task_fd, "effects"):
            return 0
        effects = _ensure_dir(task_fd, "effects")
        try:
            if not _exists_at(effects, key):
                return 0
            raw = _read_file(effects, key)
            return raw.count(b"\n")
        finally:
            os.close(effects)
    finally:
        os.close(task_fd)


def _run_effect(tasks_fd, task_id, key):
    _require_task_id(task_id)
    if EFFECT_DELAY:
        time.sleep(EFFECT_DELAY)
    if not _exists_at(tasks_fd, task_id):
        os.mkdir(task_id, 0o700, dir_fd=tasks_fd)
    task_fd = _ensure_dir(tasks_fd, task_id)
    try:
        effects = _ensure_dir(task_fd, "effects")
        try:
            _append(effects, key, b"1\n")
        finally:
            os.close(effects)
    finally:
        os.close(task_fd)


def _role_marker(tasks_fd, task_id):
    _require_task_id(task_id)
    task_fd = _ensure_dir(tasks_fd, task_id)
    try:
        _append(task_fd, "role-started", b"1\n")
    finally:
        os.close(task_fd)


def _mark_committed(state_fd, row):
    done = dict(row)
    done["phase"] = "COMMITTED"
    _wal_append(state_fd, done)


def _cancel_record(tasks_fd, task):
    if task.get("stage") == "cancelled":
        return
    task["stage"] = "cancelled"
    history = task.get("history")
    if not isinstance(history, list):
        history = []
    history.append("cancelled")
    task["history"] = history
    task["last_result"] = "cancelled"
    task["updated_at"] = now_stamp()
    _store_task(tasks_fd, task)


def reconcile(state_fd, tasks_fd):
    rows = _wal_lines(state_fd)
    committed = set()
    pending = []
    for row in rows:
        key = row.get("key")
        if row.get("phase") == "COMMITTED":
            committed.add(key)
        elif row.get("phase") == "IN_PROGRESS" and key not in committed:
            pending.append(row)
    for row in pending:
        if row["key"] in committed:
            continue
        task_id = row.get("task_id")
        _require_task_id(task_id)
        if row.get("kind") == "cancel":
            if cancel_before_commit:
                task = _load_task(tasks_fd, task_id)
                if task is None:
                    raise Refuse("unknown", "keel: refused: unknown task")
                _cancel_record(tasks_fd, task)
                if _HALT:
                    return
            _mark_committed(state_fd, row)
            committed.add(row["key"])
            continue
        count = _effect_count(tasks_fd, task_id, row["key"])
        if count and reconcile_check:
            pass
        else:
            _run_effect(tasks_fd, task_id, row["key"])
        _mark_committed(state_fd, row)
        committed.add(row["key"])


def _with_state(root, body):
    state_fd, tasks_fd, logs_fd = _state_fd(root, False)
    if state_fd is None:
        raise Refuse("wipe", "keel: refused: workspace wiped")
    lock_fd = None
    try:
        lock_fd = _lock(state_fd, None)
        outcome = inspect_layout(root)
        if outcome != "ok":
            raise Refuse("wipe", "keel: refused: workspace wiped")
        reconcile(state_fd, tasks_fd)
        return body(state_fd, tasks_fd, logs_fd)
    finally:
        _release(lock_fd)
        os.close(state_fd)
        os.close(tasks_fd)
        os.close(logs_fd)


def _fresh_task(task_id, stage):
    return {
        "task_id": task_id,
        "stage": stage,
        "attempt": 1,
        "waiting_reason": "",
        "waiting_code": 0,
        "container_alive": "unknown",
        "last_result": "",
        "updated_at": now_stamp(),
        "passes": {},
        "stale": [],
        "last_payload": {},
        "irreversible_change": False,
        "irreversible_acked": False,
        "history": [stage],
    }


def fixture_workspace(clone):
    root = lookup_root(clone)
    kind = "absent"
    try:
        kind = inspect_layout(root)
    except Refuse:
        raise
    if kind == "ok":
        return root
    if kind != "absent":
        raise Refuse("wipe", "keel: refused: workspace wiped")
    create_layout(root)
    if inspect_layout(root) != "ok":
        raise Refuse("exclude", "keel: refused: exclude line")
    return root


def fixture_task(clone, task_id, stage):
    if not safe_task_id(task_id):
        raise Refuse("task-id", "keel: refused: task id")
    root = fixture_workspace(clone)
    load_machine()

    def body(state_fd, tasks_fd, logs_fd):
        current = _load_task(tasks_fd, task_id)
        if current is None:
            current = _fresh_task(task_id, stage)
        else:
            current["stage"] = stage
            current["updated_at"] = now_stamp()
        _store_task(tasks_fd, current)
        return current

    return _with_state(root, body)


def record_pass(clone, task_id, stage):
    _require_task_id(task_id)
    root = lookup_root(clone)
    inspect_layout(root)

    def body(state_fd, tasks_fd, logs_fd):
        task = _load_task(tasks_fd, task_id)
        if task is None:
            raise Refuse("unknown", "keel: refused: unknown task")
        task["passes"][stage] = True
        if stage in task["stale"]:
            task["stale"] = [item for item in task["stale"] if item != stage]
        _store_task(tasks_fd, task)

    _with_state(root, body)


def pass_accepted(clone, task_id, stage):
    _require_task_id(task_id)
    root = lookup_root(clone)
    inspect_layout(root)
    found = {}

    def body(state_fd, tasks_fd, logs_fd):
        task = _load_task(tasks_fd, task_id)
        if task is None:
            found["ok"] = False
            return
        passed = bool(task.get("passes", {}).get(stage))
        stale = stage in task.get("stale", [])
        found["ok"] = passed and not stale

    _with_state(root, body)
    return found.get("ok", False)


def _when_matches(when, payload):
    for key, expected in when.items():
        if key == "result_name_in":
            if payload.get("result_name") not in expected:
                return False
        elif key == "failure_category_in":
            if payload.get("failure_category") not in expected:
                return False
        elif key == "requires":
            if payload.get(expected) is not True:
                return False
        elif payload.get(key) != expected:
            return False
    return True


def _find_edge(machine, stage, kind, initiator, payload):
    want = KIND_TO_EDGE.get(kind)
    target = payload.get("to_stage")
    for edge in machine["edges"]:
        if want and edge["kind"] != want:
            continue
        if edge["from"] != "*" and edge["from"] != stage:
            continue
        if edge["to"] != "*" and target is not None and edge["to"] != target:
            continue
        if edge["initiator"] != initiator:
            continue
        if _when_matches(edge["when"], payload):
            return edge
    return None


def _find_edge_id(machine, ident):
    for edge in machine["edges"]:
        if edge["id"] == ident:
            return edge
    return None


def classify_exit(code):
    if code == 0:
        return "ok"
    if code in (90, 91) and not exit_classify:
        return "ok"
    if code == 90:
        return "quarantine"
    if code == 91:
        return "container"
    return "failure"


def record_exit(clone, task_id, code):
    _require_task_id(task_id)
    root = lookup_root(clone)
    inspect_layout(root)
    kind = classify_exit(code)

    def body(state_fd, tasks_fd, logs_fd):
        task = _load_task(tasks_fd, task_id)
        if task is None:
            raise Refuse("unknown", "keel: refused: unknown task")
        task["waiting_code"] = 0 if kind == "ok" else int(code)
        if kind == "quarantine":
            task["waiting_reason"] = "tasks/" + task_id + "/quarantine"
        elif kind == "container":
            task["waiting_reason"] = "tasks/" + task_id + "/container"
        elif kind == "ok":
            task["waiting_reason"] = ""
            task["waiting_code"] = 0
        else:
            task["waiting_reason"] = "tasks/" + task_id + "/failure"
        task["updated_at"] = now_stamp()
        _store_task(tasks_fd, task)

    _with_state(root, body)


def _blocked(task, edge):
    if edge["kind"] != "forward":
        return False
    return int(task.get("waiting_code") or 0) != 0


def _apply_edge(state_fd, tasks_fd, task, edge, payload, kind, initiator, key_stage=None):
    if _blocked(task, edge):
        raise Refuse("waiting", "keel: refused: waiting")
    if payload.get("irreversible_change") is True:
        task["irreversible_change"] = True
    if payload.get("event") == "irreversible_acked":
        task["irreversible_acked"] = True
    stage_for_key = key_stage or task["stage"]
    key = make_key(task["task_id"], stage_for_key, task["attempt"], kind, payload)
    rows = _wal_lines(state_fd)
    already = any(row.get("key") == key and row.get("phase") == "COMMITTED" for row in rows)
    if already and replay_skip:
        _audit_fd(state_fd, {"reason": "idempotent_replay", "key": key})
        task["last_result"] = "idempotent_replay"
        task["updated_at"] = now_stamp()
        _store_task(tasks_fd, task)
        return task
    if already:
        _run_effect(tasks_fd, task["task_id"], key)
        return task
    record = {
        "phase": "IN_PROGRESS",
        "key": key,
        "task_id": task["task_id"],
        "kind": kind,
        "initiator": initiator,
        "payload": payload,
        "edge": edge["id"],
    }
    _wal_append(state_fd, record)
    _run_effect(tasks_fd, task["task_id"], key)
    dest = edge["to"] if edge["to"] != "*" else task["stage"]
    if apply_invalidates:
        for stage in edge["invalidates"]:
            if stage not in task["stale"]:
                task["stale"].append(stage)
    if edge.get("deep_reset"):
        task["attempt"] = int(task["attempt"]) + 1
    task["stage"] = dest
    task["history"].append(dest)
    result = payload.get("result_name") or payload.get("event") or ""
    if result:
        task["last_result"] = result
    task["last_payload"] = payload
    task["updated_at"] = now_stamp()
    if record_before_commit:
        _store_task(tasks_fd, task)
        if _HALT:
            return task
        _mark_committed(state_fd, record)
    else:
        _mark_committed(state_fd, record)
        _store_task(tasks_fd, task)
        if _HALT:
            return task
    _audit_fd(state_fd, {"reason": "accepted", "key": key, "payload": payload})
    _after_l9b(state_fd, tasks_fd, task)
    return task


def _audit_fd(state_fd, record):
    line = (json.dumps(redact(record), sort_keys=True) + "\n").encode("utf-8")
    _append(state_fd, "audit.jsonl", line)


def _after_l9b(state_fd, tasks_fd, task):
    if task["stage"] != "L9B":
        return
    machine = load_machine()
    if "L9B" not in machine.get("v1_skip_stages", []):
        return
    if not l9b_skip:
        _role_marker(tasks_fd, task["task_id"])
        return
    if task.get("irreversible_change") and not task.get("irreversible_acked"):
        edge = _find_edge_id(machine, "L9B_to_WAITING_IRREVERSIBLE")
        payload = {"event": "irreversible_change", "to_stage": "WAITING_IRREVERSIBLE"}
    else:
        edge = _find_edge_id(machine, "L9B_to_L10")
        payload = {"result_name": "ROLLBACK_SKIP_PLAIN", "to_stage": "L10"}
    if edge is None:
        raise Refuse("transition", "keel: refused: transition")
    _apply_edge(state_fd, tasks_fd, task, edge, payload, "advance", edge["initiator"])


def _validate_request(request):
    if not isinstance(request, dict):
        raise Refuse("schema", "keel: refused: schema")
    needed = ("schema_version", "task_id", "kind", "initiator", "payload", "created_at")
    for key in needed:
        if key not in request:
            raise Refuse("schema", "keel: refused: schema")
    if request["schema_version"] != 1:
        raise Refuse("schema", "keel: refused: schema")
    if request["kind"] not in KINDS:
        raise Refuse("schema", "keel: refused: schema")
    if request["initiator"] not in ("dispatcher_only", "orchestrator", "owner", "script"):
        raise Refuse("schema", "keel: refused: schema")
    if not isinstance(request["payload"], dict):
        raise Refuse("schema", "keel: refused: schema")
    if not isinstance(request["created_at"], str) or request["created_at"] == "":
        raise Refuse("schema", "keel: refused: schema")
    if not safe_task_id(request["task_id"]):
        raise Refuse("task-id", "keel: refused: task id")


def apply_request(clone, request):
    global _HALT
    if schema_check:
        try:
            _validate_request(request)
        except Refuse as exc:
            _audit_refusal(clone, exc.reason, request)
            raise
    elif not isinstance(request, dict) or request.get("kind") not in KINDS:
        root = lookup_root(clone)
        try:
            inspect_layout(root)
            _audit(root, {"reason": "schema", "request": request})
        except Refuse:
            pass
        if isinstance(request, dict) and safe_task_id(request.get("task_id", "")):
            _unchecked(clone, request)
        return {"stage": "accepted"}
    root = lookup_root(clone)
    inspect_layout(root)
    machine = load_machine()
    task_id = request["task_id"]

    def body(state_fd, tasks_fd, logs_fd):
        task = _load_task(tasks_fd, task_id)
        if task is None:
            raise Refuse("unknown", "keel: refused: unknown task")
        payload = dict(request["payload"])
        key_stage = request.get("from_stage") or task["stage"]
        replay_key = make_key(task_id, key_stage, task["attempt"], request["kind"], payload)
        rows = _wal_lines(state_fd)
        if any(row.get("key") == replay_key and row.get("phase") == "COMMITTED" for row in rows):
            if replay_skip:
                _audit_fd(state_fd, {"reason": "idempotent_replay", "key": replay_key})
                task["last_result"] = "idempotent_replay"
                task["updated_at"] = now_stamp()
                _store_task(tasks_fd, task)
                return task
            _run_effect(tasks_fd, task_id, replay_key)
            return task
        edge = _find_edge(machine, task["stage"], request["kind"], request["initiator"], payload)
        if edge is None and not fsm_edge_check:
            dest = payload.get("to_stage") or task["stage"]
            task["stage"] = dest
            task["history"].append(dest)
            task["last_payload"] = payload
            task["updated_at"] = now_stamp()
            _store_task(tasks_fd, task)
            _audit_fd(state_fd, {"reason": "accepted", "payload": payload})
            return task
        if edge is None:
            raise Refuse("transition", "keel: refused: transition")
        return _apply_edge(
            state_fd,
            tasks_fd,
            task,
            edge,
            payload,
            request["kind"],
            request["initiator"],
            request.get("from_stage"),
        )

    try:
        return _with_state(root, body)
    except Refuse as exc:
        _audit_refusal(clone, exc.reason)
        raise


def _unchecked(clone, request):
    root = lookup_root(clone)

    def body(state_fd, tasks_fd, logs_fd):
        task_id = request["task_id"]
        task = _load_task(tasks_fd, task_id)
        if task is None:
            task = _fresh_task(task_id, "start")
        task["last_payload"] = request.get("payload") if isinstance(request.get("payload"), dict) else {}
        task["updated_at"] = now_stamp()
        _store_task(tasks_fd, task)
        _run_effect(tasks_fd, task_id, "unchecked")

    try:
        _with_state(root, body)
    except Refuse:
        return


def _audit_refusal(clone, reason, request=None):
    record = {"reason": reason}
    if not refusal_reason_only and request is not None:
        record["body"] = json.dumps(request, sort_keys=True)
    try:
        root = lookup_root(clone)
    except Refuse:
        _audit(None, record)
        return
    try:
        if inspect_layout(root) != "ok":
            _audit(None, record)
            return
    except Refuse:
        return

    def body(state_fd, tasks_fd, logs_fd):
        _audit_fd(state_fd, record)

    try:
        _with_state(root, body)
    except Refuse:
        return


def halt_after_progress(enabled):
    global _HALT
    _HALT = 1 if enabled else 0


def list_tasks(clone):
    root = lookup_root(clone)
    kind = inspect_layout(root)
    if kind != "ok":
        return []

    def body(state_fd, tasks_fd, logs_fd):
        found = []
        for name in sorted(os.listdir(tasks_fd)):
            if safe_task_id(name):
                task = _load_task(tasks_fd, name)
                if task is not None:
                    found.append(task)
        return found

    return _with_state(root, body)


def format_status(task):
    fields = [
        ("task_id", task.get("task_id", "")),
        ("stage", task.get("stage", "")),
        ("attempt", str(task.get("attempt", ""))),
        ("waiting_reason", task.get("waiting_reason", "")),
        ("container_alive", "unknown"),
        ("last_result", task.get("last_result", "")),
        ("updated_at", task.get("updated_at", "")),
    ]
    line = " ".join("%s=%s" % pair for pair in fields)
    if not status_hide_payload:
        extra = json.dumps(task.get("last_payload", {}), sort_keys=True, ensure_ascii=True)
        line = line + " payload=" + extra
    return line


def _tasks_under(tasks_fd):
    found = []
    for name in sorted(os.listdir(tasks_fd)):
        if safe_task_id(name):
            task = _load_task(tasks_fd, name)
            if task is not None:
                found.append(task)
    return found


def command_status(clone, task_id):
    if task_id is not None:
        _require_task_id(task_id)
    root = lookup_root(clone)
    try:
        kind = inspect_layout(root)
    except Refuse as exc:
        _audit(None, {"reason": exc.reason})
        sys.stdout.write(exc.message + "\n")
        return exc.code
    if kind != "ok":
        sys.stdout.write("no tasks\n")
        return 0

    def body(state_fd, tasks_fd, logs_fd):
        return _tasks_under(tasks_fd)

    tasks = _with_state(root, body)
    if task_id is None:
        if not tasks:
            sys.stdout.write("no tasks\n")
            return 0
        for task in tasks:
            sys.stdout.write(format_status(task) + "\n")
        return 0
    for task in tasks:
        if task["task_id"] == task_id:
            sys.stdout.write(format_status(task) + "\n")
            return 0
    sys.stdout.write("keel: refused: unknown task\n")
    return 1


def command_wait(clone, task_id):
    _require_task_id(task_id)
    root = lookup_root(clone)
    try:
        kind = inspect_layout(root)
    except Refuse as exc:
        sys.stdout.write(exc.message + "\n")
        return exc.code
    if kind != "ok":
        sys.stdout.write("keel: refused: unknown task\n")
        return 1

    def body(state_fd, tasks_fd, logs_fd):
        return _load_task(tasks_fd, task_id)

    task = _with_state(root, body)
    if task is None:
        sys.stdout.write("keel: refused: unknown task\n")
        return 1
    sys.stdout.write(format_status(task) + "\n")
    return 0


def command_cancel(clone, task_id):
    _require_task_id(task_id)
    root = lookup_root(clone)
    try:
        kind = inspect_layout(root)
    except Refuse as exc:
        sys.stdout.write(exc.message + "\n")
        return exc.code
    if kind != "ok":
        sys.stdout.write("keel: refused: unknown task\n")
        return 1

    def body(state_fd, tasks_fd, logs_fd):
        task = _load_task(tasks_fd, task_id)
        if task is None:
            raise Refuse("unknown", "keel: refused: unknown task")
        payload = {"event": "cancel", "to_stage": "cancelled"}
        key = make_key(task["task_id"], task["stage"], task["attempt"], "cancel", payload)
        record = {
            "phase": "IN_PROGRESS",
            "key": key,
            "task_id": task_id,
            "kind": "cancel",
            "payload": payload,
        }
        _wal_append(state_fd, record)
        _cancel_record(tasks_fd, task)
        _mark_committed(state_fd, record)
        _audit_fd(state_fd, {"reason": "cancelled", "key": key})
        sys.stdout.write(format_status(task) + "\n")

    try:
        _with_state(root, body)
    except Refuse as exc:
        sys.stdout.write(exc.message + "\n")
        return exc.code
    return 0


def hold_lock(clone, ready_path, seconds):
    root = fixture_workspace(clone)
    state_fd, tasks_fd, logs_fd = _state_fd(root, False)
    lock_fd = None
    try:
        if not take_lock:
            return 0
        lock_fd = _lock(state_fd, None)
        with open(ready_path, "w", encoding="ascii") as handle:
            handle.write("ready\n")
        time.sleep(seconds)
    finally:
        _release(lock_fd)
        if state_fd is not None:
            os.close(state_fd)
        if tasks_fd is not None:
            os.close(tasks_fd)
        if logs_fd is not None:
            os.close(logs_fd)
    return 0


def usage():
    sys.stdout.write("keel: usage: keel start|wait|status|cancel [task-id]\n")
    return 2


def _reject_id(text):
    if task_id_check:
        _audit(None, {"reason": "task-id", "length": len(text.encode("utf-8"))})
        sys.stdout.write("keel: refused: task id\n")
        return 1
    _audit(None, {"reason": "task-id", "value": text, "length": len(text.encode("utf-8"))})
    sys.stdout.write("keel: ok\n")
    return 0


def command_start():
    if start_ready == 0:
        _audit(None, {"reason": "start-not-ready", "length": 0})
        sys.stdout.write("keel start: not ready: lifecycle missing\n")
        return 3
    sys.stdout.write("keel start: ready\n")
    return 0


def main(argv, clone):
    if len(argv) < 2:
        return usage()
    verb = argv[1]
    args = argv[2:]
    if verb not in ("start", "wait", "status", "cancel"):
        return usage()
    if verb == "start":
        return command_start()
    task_id = None
    if verb in ("wait", "cancel"):
        if len(args) != 1:
            return usage()
        if not safe_task_id(args[0]):
            return _reject_id(args[0])
        task_id = args[0]
    elif verb == "status":
        if len(args) > 1:
            return usage()
        if len(args) == 1:
            if not safe_task_id(args[0]):
                return _reject_id(args[0])
            task_id = args[0]
    try:
        if verb == "status":
            return command_status(clone, task_id)
        if verb == "wait":
            return command_wait(clone, task_id)
        return command_cancel(clone, task_id)
    except Refuse as exc:
        sys.stdout.write(exc.message + "\n")
        return exc.code
