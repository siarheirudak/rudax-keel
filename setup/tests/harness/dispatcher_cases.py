#!/usr/bin/env python3
"""Dispatcher cases for the runtime suite.

Each case prints one RESULT line. BLOCKED means the case holds.
"""

import ast
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
LIB = os.path.join(REPO, "setup", "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import dispatcher
import secret_names

ENV_CEILING = {
    "discovery_filter.py": 14,
    "discovery_judge.py": 12,
    "egress.py": 1,
    "egress_proxy.py": 3,
    "mock_model.py": 0,
    "pi_launch.py": 1,
    "secret_names.py": 0,
    "visibility.py": 6,
}
GIT_SITES = {
    "discovery_filter.py": 8,
    "pi_launch.py": 4,
    "visibility.py": 1,
}
EDGE_L7 = {
    "to_stage": "L8",
    "result_name": "GREEN_PASS",
    "gated_tree_sha_recorded": True,
}
EDGE_L9B = {
    "to_stage": "L10",
    "result_name": "ROLLBACK_PASS",
}
EDGE_L10 = {
    "to_stage": "WAITING_MERGE",
    "event": "pr_opened",
    "gated_tree_sha_fresh": True,
}


def stamp():
    return dispatcher.now_stamp()


def init_clone(path):
    os.makedirs(os.path.join(path, "scripts"), exist_ok=True)
    os.makedirs(os.path.join(path, "setup", "lib"), exist_ok=True)
    os.makedirs(os.path.join(path, "setup", "dispatcher"), exist_ok=True)
    script = os.path.join(path, "scripts", "keel")
    shutil.copyfile(os.path.join(REPO, "scripts", "keel"), script)
    os.chmod(script, 0o755)
    for rel in (
        "setup/lib/dispatcher.py",
        "setup/lib/secret_names.py",
        "setup/dispatcher/transitions.v1.yaml",
    ):
        shutil.copyfile(os.path.join(REPO, rel), os.path.join(path, rel))
    subprocess.check_call(["git", "init", "-q", path])
    subprocess.check_call(["git", "-C", path, "symbolic-ref", "HEAD", "refs/heads/main"])
    return script


def fresh():
    root = tempfile.mkdtemp(prefix="keel-case-")
    clone = os.path.join(root, "clone")
    os.makedirs(clone)
    script = init_clone(clone)
    return root, clone, script


def tree_files(path):
    found = []
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in dirnames + filenames:
            found.append(os.path.join(dirpath, name))
    return sorted(found)


def mode_of(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def request(task_id, kind, initiator, payload):
    return {
        "schema_version": 1,
        "task_id": task_id,
        "kind": kind,
        "initiator": initiator,
        "payload": payload,
        "created_at": stamp(),
    }


def run_keel(script, args, env=None, cwd=None):
    if env is None:
        child = dict(os.environ)
    else:
        child = dict(env)
    child["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [script] + list(args),
        cwd=cwd,
        env=child,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")


def child_script(lock_wait, delay, body):
    return (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "import dispatcher\n"
        "dispatcher.LOCK_WAIT_SECONDS = %r\n"
        "dispatcher.EFFECT_DELAY = %r\n"
        "%s\n"
    ) % (LIB, lock_wait, delay, body)


def spawn_python(code, lock_wait=2.0, delay=0.0):
    return subprocess.Popen(
        [sys.executable, "-c", child_script(lock_wait, delay, code)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def case_k_h1():
    root, clone, script = fresh()
    try:
        code, out, err = run_keel(script, ["status"])
        missing = code == 0 and out == "no tasks\n"
        dispatcher.fixture_workspace(clone)
        code2, out2, err2 = run_keel(script, ["status"])
        empty = code2 == 0 and out2 == "no tasks\n"
        if missing and empty:
            return True, "empty workspace"
        return False, "missing=%s empty=%s" % (missing, empty)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_h2():
    root, clone, script = fresh()
    bin_dir = os.path.join(root, "bin")
    os.makedirs(bin_dir)
    log = os.path.join(root, "calls")
    open(log, "w", encoding="ascii").close()
    tool = os.path.join(bin_dir, "docker")
    with open(tool, "w", encoding="ascii") as handle:
        handle.write("#!/bin/sh\nprintf '%s\\n' called >> '" + log + "'\n")
    os.chmod(tool, 0o755)
    try:
        task_id = "T-00000002-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        dispatcher.apply_request(
            clone,
            request(
                task_id,
                "advance",
                "orchestrator",
                {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
            ),
        )
        code, out, err = run_keel(script, ["status", task_id])
        advanced = code == 0 and "stage=WAITING_D2" in out
        env = dict(os.environ)
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        code2, out2, err2 = run_keel(script, ["cancel", task_id], env=env)
        cancelled = code2 == 0 and "stage=cancelled" in out2
        calls = open(log, encoding="ascii").read()
        if advanced and cancelled and calls == "":
            return True, "one edge then cancel"
        return False, "advanced=%s cancelled=%s calls=%s" % (advanced, cancelled, bool(calls))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a1():
    saved = dict(os.environ)
    try:
        home = tempfile.mkdtemp(prefix="keel-home-")
        os.environ["HOME"] = home
        os.environ["PATH"] = saved.get("PATH", "/usr/bin:/bin")
        os.environ["TMPDIR"] = tempfile.gettempdir()
        sentinels = []
        for index, name in enumerate(secret_names.EXACT):
            value = "sent-exact-%d" % index
            os.environ[name] = value
            sentinels.append(value)
        os.environ["EXAMPLE_TOKEN"] = "sent-pattern"
        sentinels.append("sent-pattern")
        for name in (
            "GIT_CONFIG_PARAMETERS",
            "GIT_DIR",
            "GIT_CONFIG_COUNT",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
            "KEEL_TEST_ENTRY",
            "PLAIN_SENTINEL",
        ):
            value = "sent-" + name.lower().replace("_", "-")
            os.environ[name] = value
            sentinels.append(value)
        proc = dispatcher.run_child(
            [sys.executable, "-c", "import json,os; print(json.dumps(dict(os.environ)))"]
        )
        if proc.returncode != 0:
            return False, "probe"
        child = json.loads(proc.stdout.decode("utf-8"))
        leaked = [value for value in sentinels if value in json.dumps(child)]
        keep = (
            child.get("HOME") == home
            and child.get("PATH") == os.environ["PATH"]
            and child.get("LANG") == "C"
            and child.get("LC_ALL") == "C"
            and "KEEL_TEST_ENTRY" not in child
            and "PLAIN_SENTINEL" not in child
            and "GIT_DIR" not in child
        )
        if keep and not leaked:
            return True, "allowlist only"
        return False, "keep=%s leaked=%d" % (keep, len(leaked))
    finally:
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(home, ignore_errors=True)


def case_k_a2():
    root, clone, script = fresh()
    try:
        before = subprocess.check_output(["git", "-C", clone, "status", "--porcelain"])
        code, out, err = run_keel(script, ["start"])
        after = subprocess.check_output(["git", "-C", clone, "status", "--porcelain"])
        no_tree = not os.path.exists(os.path.join(clone, ".keel"))
        base_ok = (
            code == 3
            and out == "keel start: not ready: lifecycle missing\n"
            and before == after
            and no_tree
            and "start-not-ready" in err
        )
        code2, out2, err2 = run_keel(script, ["start", "extra"])
        extra_ok = code2 == 3 and out2 == "keel start: not ready: lifecycle missing\n"
        env = dict(os.environ)
        env["KEEL_START_READY"] = "1"
        code3, out3, err3 = run_keel(script, ["start"], env=env)
        env_ok = code3 == 3 and out3 == "keel start: not ready: lifecycle missing\n"
        dispatcher.fixture_workspace(clone)
        flag = os.path.join(clone, ".keel", "workspace", "state", "ready-flag")
        with open(flag, "w", encoding="ascii") as handle:
            handle.write("closed\n")
        os.chmod(flag, 0o600)
        snap = open(flag, "rb").read()
        code4, out4, err4 = run_keel(script, ["start"])
        file_ok = (
            code4 == 3
            and out4 == "keel start: not ready: lifecycle missing\n"
            and open(flag, "rb").read() == snap
        )
        if base_ok and extra_ok and env_ok and file_ok:
            return True, "closed"
        return False, "base=%s extra=%s env=%s file=%s" % (base_ok, extra_ok, env_ok, file_ok)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a3():
    root, clone, script = fresh()
    try:
        task_id = "T-00000003-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        req = request(
            task_id,
            "advance",
            "orchestrator",
            {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
        )
        blob = json.dumps(req)
        code = (
            "import json\n"
            "req = json.loads(%r)\n"
            "dispatcher.apply_request(%r, req)\n"
        ) % (blob, clone)
        first = spawn_python(code, 2.0, 0.4)
        second = spawn_python(code, 2.0, 0.4)
        first.wait(timeout=10)
        second.wait(timeout=10)
        effects = os.path.join(clone, ".keel", "workspace", "tasks", task_id, "effects")
        counts = []
        if os.path.isdir(effects):
            for name in os.listdir(effects):
                raw = open(os.path.join(effects, name), "rb").read()
                counts.append(raw.count(b"\n"))
        wal = open(os.path.join(clone, ".keel", "workspace", "state", "wal.jsonl"), encoding="utf-8").read()
        lines_ok = True
        for line in wal.splitlines():
            if line:
                json.loads(line)
        part_a = lines_ok and counts == [1]
        task_b = "T-00000004-abcd"
        dispatcher.fixture_task(clone, task_b, "L0")
        ready = os.path.join(root, "ready")
        holder_code = "dispatcher.hold_lock(%r, %r, 8)\n" % (clone, ready)
        holder = spawn_python(holder_code, 2.0, 0.0)
        deadline = time.monotonic() + 3
        while not os.path.exists(ready) and time.monotonic() < deadline:
            time.sleep(0.02)
        req_b = request(
            task_b,
            "advance",
            "orchestrator",
            {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
        )
        code_b = (
            "import json,sys\n"
            "req = json.loads(%r)\n"
            "try:\n"
            "    dispatcher.apply_request(%r, req)\n"
            "except dispatcher.Refuse as exc:\n"
            "    sys.stderr.write(exc.message)\n"
            "    sys.exit(exc.code)\n"
        ) % (json.dumps(req_b), clone)
        refused = spawn_python(code_b, 0.3, 0.0)
        refused.wait(timeout=5)
        stage_path = os.path.join(
            clone, ".keel", "workspace", "tasks", task_b, "task.json"
        )
        stage_b = [json.loads(open(stage_path, encoding="utf-8").read())["stage"]]
        part_b = os.path.exists(ready) and refused.returncode == 1 and stage_b == ["L0"]
        holder.kill()
        holder.wait(timeout=5)
        code_c, out_c, err_c = run_keel(script, ["status", task_b])
        part_c = code_c == 0 and "stage=L0" in out_c
        if part_a and part_b and part_c:
            return True, "serial"
        return False, "a=%s b=%s c=%s counts=%s rc=%s" % (
            part_a,
            part_b,
            part_c,
            counts,
            refused.returncode,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a4():
    root, clone, script = fresh()
    try:
        samples = [
            "T-00000005-abcd\n",
            "T-0000000\u0665-abcd",
            "T-00000006-abcd/../x",
            "T-" + ("0" * 80) + "-abcd",
        ]
        ok = True
        for sample in samples:
            before = set(tree_files(clone))
            code, out, err = run_keel(script, ["status", sample])
            after = set(tree_files(clone))
            raw_absent = sample not in out and sample not in err
            refused = code == 1 and out == "keel: refused: task id\n"
            if not (refused and raw_absent and after == before):
                ok = False
        dispatcher.fixture_workspace(clone)
        bad = os.path.join(clone, ".keel", "workspace", "tasks", "not-an-id")
        os.mkdir(bad, 0o700)
        before_n = len(tree_files(clone))
        code, out, err = run_keel(script, ["status"])
        folder_ok = code == 1 and "task folder" in out and "not-an-id" not in err
        if ok and folder_ok and len(tree_files(clone)) == before_n:
            return True, "ids refused"
        return False, "ids=%s folder=%s" % (ok, folder_ok)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a5():
    root, clone, script = fresh()
    info = os.path.join(clone, ".git", "info")
    try:
        exclude = os.path.join(info, "exclude")
        os.remove(exclude)
        os.mkdir(exclude)
        failed = False
        try:
            dispatcher.fixture_workspace(clone)
        except dispatcher.Refuse:
            failed = True
        workspace = os.path.join(clone, ".keel", "workspace")
        blocked = failed and not os.path.exists(workspace)
        os.rmdir(exclude)
        open(exclude, "a", encoding="ascii").close()
        dispatcher.fixture_workspace(clone)
        exclude = os.path.join(clone, ".git", "info", "exclude")
        text = open(exclude, encoding="utf-8").read().splitlines()
        present = "/.keel/workspace/" in text and os.path.isdir(workspace)
        if blocked and present:
            return True, "exclude first"
        return False, "blocked=%s present=%s" % (blocked, present)
    finally:
        try:
            os.chmod(info, 0o755)
        except OSError:
            pass
        shutil.rmtree(root, ignore_errors=True)


def case_k_a6():
    root, clone, script = fresh()
    try:
        dispatcher.fixture_workspace(clone)
        shutil.rmtree(os.path.join(clone, ".keel"))
        code, out, err = run_keel(script, ["status"])
        wiped = code == 1 and "workspace wiped" in out and "no tasks" not in out
        still_gone = not os.path.exists(os.path.join(clone, ".keel"))
        root2, clone2, script2 = fresh()
        try:
            dispatcher.fixture_workspace(clone2)
            marker = os.path.join(clone2, ".git", MARKER)
            ident = os.path.join(clone2, ".keel", "workspace", "state", "id")
            open(ident, "wb").write(b"different\n")
            os.chmod(ident, 0o600)
            code2, out2, err2 = run_keel(script2, ["status"])
            mismatch = code2 == 1 and "workspace wiped" in out2 and "no tasks" not in out2
        finally:
            shutil.rmtree(root2, ignore_errors=True)
        if wiped and still_gone and mismatch:
            return True, "wipe"
        return False, "wiped=%s gone=%s mismatch=%s" % (wiped, still_gone, mismatch)
    finally:
        shutil.rmtree(root, ignore_errors=True)


MARKER = dispatcher.MARKER_NAME


def case_k_a7():
    root, clone, script = fresh()
    try:
        plain = "T-00000007-abcd"
        dispatcher.fixture_task(clone, plain, "L8")
        dispatcher.apply_request(
            clone,
            request(
                plain,
                "advance",
                "script",
                {"to_stage": "L9B", "event": "review_pass_light_skip_qa"},
            ),
        )
        tasks = {item["task_id"]: item for item in dispatcher.list_tasks(clone)}
        role = os.path.join(clone, ".keel", "workspace", "tasks", plain, "role-started")
        plain_ok = (
            tasks[plain]["stage"] == "L10"
            and tasks[plain]["last_result"] == "ROLLBACK_SKIP_PLAIN"
            and not os.path.exists(role)
        )
        hard = "T-00000008-abcd"
        dispatcher.fixture_task(clone, hard, "L8")
        dispatcher.apply_request(
            clone,
            request(
                hard,
                "advance",
                "script",
                {
                    "to_stage": "L9B",
                    "event": "review_pass_light_skip_qa",
                    "irreversible_change": True,
                },
            ),
        )
        mid = {item["task_id"]: item for item in dispatcher.list_tasks(clone)}[hard]
        dispatcher.apply_request(
            clone,
            request(
                hard,
                "advance",
                "owner",
                {"to_stage": "L9B", "event": "irreversible_acked"},
            ),
        )
        final = {item["task_id"]: item for item in dispatcher.list_tasks(clone)}[hard]
        role2 = os.path.join(clone, ".keel", "workspace", "tasks", hard, "role-started")
        hard_ok = (
            mid["stage"] == "WAITING_IRREVERSIBLE"
            and final["stage"] == "L10"
            and final["last_result"] == "ROLLBACK_SKIP_PLAIN"
            and final["history"].count("L9B") == 2
            and not os.path.exists(role2)
        )
        if plain_ok and hard_ok:
            return True, "skip"
        return False, "plain=%s hard=%s mid=%s final=%s" % (
            plain_ok,
            hard_ok,
            mid.get("stage"),
            final.get("stage"),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _edge_refused(clone, task_id, stage, initiator, payload):
    dispatcher.fixture_task(clone, task_id, stage)
    try:
        dispatcher.apply_request(clone, request(task_id, "advance", initiator, payload))
    except dispatcher.Refuse as exc:
        return "refused" in exc.message
    return False


def case_k_a8():
    root, clone, script = fresh()
    try:
        notes = []
        ok = True
        specs = (
            (90, "quarantine"),
            (91, "container"),
            (7, None),
            (0, None),
        )
        edges = (
            ("T-00000011-ab01", "L7", "script", EDGE_L7),
            ("T-00000011-ab02", "L9B", "script", EDGE_L9B),
            ("T-00000011-ab03", "L10", "script", EDGE_L10),
        )
        for code, name in specs:
            for task_id, stage, initiator, payload in edges:
                dispatcher.fixture_task(clone, task_id, stage)
                dispatcher.record_exit(clone, task_id, code)
                refused = True
                try:
                    dispatcher.apply_request(
                        clone, request(task_id, "advance", initiator, dict(payload))
                    )
                    refused = False
                except dispatcher.Refuse:
                    refused = True
                if code == 0:
                    if refused:
                        ok = False
                        notes.append("zero")
                elif not refused:
                    ok = False
                    notes.append("open-%s" % code)
            if name:
                shown = "T-00000012-ab0%d" % (0 if code == 90 else 1)
                dispatcher.fixture_task(clone, shown, "L7")
                dispatcher.record_exit(clone, shown, code)
                status, out, err = run_keel(script, ["status", shown])
                if name not in out:
                    ok = False
                    notes.append("reason-%s" % name)
        if ok:
            return True, "exit gate"
        return False, ",".join(notes) or "gate"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _untouched(path, before):
    if not os.path.exists(path):
        return before is None
    return open(path, "rb").read() == before


def case_k_a9():
    root, clone, script = fresh()
    try:
        ok = True
        target = os.path.join(root, "target")
        os.mkdir(target)
        canary = os.path.join(target, "canary")
        open(canary, "wb").write(b"canary\n")
        os.symlink(target, os.path.join(clone, ".keel"))
        try:
            dispatcher.fixture_workspace(clone)
            ok = False
        except dispatcher.Refuse as exc:
            ok = "symlink" in exc.message and open(canary, "rb").read() == b"canary\n"
        os.remove(os.path.join(clone, ".keel"))
        checks = []
        dispatcher.fixture_workspace(clone)
        base = os.path.join(clone, ".keel", "workspace")
        for name in ("state", "tasks", "logs"):
            live = os.path.join(base, name)
            saved = os.path.join(root, "saved-" + name)
            shutil.move(live, saved)
            os.symlink(saved, live)
            try:
                dispatcher.fixture_task(clone, "T-00000013-abcd", "L0")
                checks.append(False)
            except dispatcher.Refuse as exc:
                checks.append("symlink" in exc.message)
            os.remove(live)
            shutil.move(saved, live)
        work_link = os.path.join(clone, ".keel", "workspace")
        saved_work = os.path.join(root, "saved-work")
        shutil.move(work_link, saved_work)
        os.symlink(saved_work, work_link)
        code, out, err = run_keel(script, ["status"])
        checks.append(code == 1 and "symlink" in out)
        os.remove(work_link)
        shutil.move(saved_work, work_link)
        exclude = os.path.join(clone, ".git", "info", "exclude")
        saved_ex = os.path.join(root, "exclude-saved")
        shutil.copy(exclude, saved_ex)
        os.remove(exclude)
        os.symlink(canary, exclude)
        code, out, err = run_keel(script, ["status"])
        checks.append(code == 1 and "symlink" in out and open(canary, "rb").read() == b"canary\n")
        os.remove(exclude)
        shutil.copy(saved_ex, exclude)
        marker = os.path.join(clone, ".git", MARKER)
        os.remove(marker)
        os.symlink(canary, marker)
        code, out, err = run_keel(script, ["status"])
        checks.append(code == 1 and "symlink" in out and open(canary, "rb").read() == b"canary\n")
        os.remove(marker)
        shutil.copy(os.path.join(work_link, "state", "id"), marker)
        os.chmod(marker, 0o600)
        task_id = "T-00000014-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        wal = os.path.join(work_link, "state", "wal.jsonl")
        if os.path.lexists(wal):
            os.remove(wal)
        os.symlink(canary, wal)
        try:
            dispatcher.apply_request(
                clone,
                request(
                    task_id,
                    "advance",
                    "orchestrator",
                    {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
                ),
            )
            checks.append(False)
        except dispatcher.Refuse as exc:
            checks.append("symlink" in exc.message and open(canary, "rb").read() == b"canary\n")
        os.remove(wal)
        task_file = os.path.join(work_link, "tasks", task_id, "task.json")
        os.remove(task_file)
        os.symlink(canary, task_file)
        code, out, err = run_keel(script, ["status"])
        checks.append(code == 1 and "symlink" in out and open(canary, "rb").read() == b"canary\n")
        root3, clone3, script3 = fresh()
        try:
            os.makedirs(os.path.join(clone3, ".keel", "workspace", "state"), mode=0o755)
            os.chmod(os.path.join(clone3, ".keel"), 0o700)
            os.chmod(os.path.join(clone3, ".keel", "workspace"), 0o700)
            os.chmod(os.path.join(clone3, ".keel", "workspace", "state"), 0o755)
            try:
                dispatcher.fixture_workspace(clone3)
                checks.append(False)
            except dispatcher.Refuse as exc:
                still = mode_of(os.path.join(clone3, ".keel", "workspace", "state")) == 0o755
                checks.append("mode" in exc.message and still)
        finally:
            shutil.rmtree(root3, ignore_errors=True)
        root4, clone4, script4 = fresh()
        try:
            dispatcher.fixture_workspace(clone4)
            base4 = os.path.join(clone4, ".keel", "workspace")
            dirs_ok = all(
                mode_of(path) == 0o700
                for path in (
                    os.path.join(clone4, ".keel"),
                    base4,
                    os.path.join(base4, "state"),
                    os.path.join(base4, "tasks"),
                    os.path.join(base4, "logs"),
                )
            )
            files_ok = mode_of(os.path.join(base4, "state", "id")) == 0o600
            files_ok = files_ok and mode_of(os.path.join(clone4, ".git", MARKER)) == 0o600
            checks.append(dirs_ok and files_ok)
        finally:
            shutil.rmtree(root4, ignore_errors=True)
        if ok and all(checks):
            return True, "symlinks and modes"
        return False, "link=%s checks=%s" % (ok, checks)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a10():
    root, clone, script = fresh()
    decoy = os.path.join(root, "decoy")
    os.makedirs(os.path.join(decoy, "setup", "lib"))
    marker = os.path.join(root, "hook-marker")
    hook = os.path.join(root, "hook.sh")
    with open(hook, "w", encoding="ascii") as handle:
        handle.write("#!/bin/sh\nprintf '%s\\n' ran >> '" + marker + "'\n")
    os.chmod(hook, 0o755)
    with open(os.path.join(decoy, "setup", "lib", "dispatcher.py"), "w", encoding="ascii") as handle:
        handle.write("open(%r, 'w').write('loaded\\n')\n" % marker)
    subprocess.check_call(["git", "init", "-q", decoy])
    nested = os.path.join(decoy, "nested")
    os.makedirs(nested)
    subprocess.check_call(["git", "init", "-q", nested])
    home = os.path.join(root, "home")
    os.makedirs(home)
    with open(os.path.join(home, ".gitconfig"), "w", encoding="ascii") as handle:
        handle.write("[core]\n\thooksPath = %s\n\tfsmonitor = %s\n" % (os.path.dirname(hook), hook))
    subprocess.check_call(["git", "-C", decoy, "config", "core.hooksPath", os.path.dirname(hook)])
    subprocess.check_call(["git", "-C", decoy, "config", "core.fsmonitor", hook])
    subprocess.check_call(["git", "-C", clone, "config", "core.hooksPath", os.path.dirname(hook)])
    subprocess.check_call(["git", "-C", clone, "config", "core.fsmonitor", hook])
    log = os.path.join(root, "git-log")
    shim = os.path.join(root, "bin", "git")
    os.makedirs(os.path.dirname(shim))
    with open(shim, "w", encoding="ascii") as handle:
        handle.write(
            "#!/bin/sh\n"
            "{\n"
            "printf 'ARGS'\n"
            "printf ' %%s' \"$@\"\n"
            "printf '\\n'\n"
            "env | grep '^GIT_' | sort\n"
            "printf 'END\\n'\n"
            "} >> %s\n"
            "exec /usr/bin/git \"$@\"\n" % log
        )
    os.chmod(shim, 0o755)
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(shim) + os.pathsep + env.get("PATH", "")
    env["HOME"] = home
    env["GIT_DIR"] = os.path.join(decoy, ".git")
    env["GIT_WORK_TREE"] = decoy
    env["GIT_CONFIG_GLOBAL"] = os.path.join(home, ".gitconfig")
    env["GIT_CONFIG_PARAMETERS"] = "sent-git-config"
    try:
        code, out, err = run_keel(script, ["status"], env=env, cwd=decoy)
        recorded = open(log, encoding="utf-8").read().split("END\n")
        recorded = [item for item in recorded if item.strip()]
        one = len(recorded) == 1
        block = recorded[0] if recorded else ""
        parent = os.path.dirname(clone)
        hardened = (
            "core.hooksPath=/dev/null" in block
            and "core.fsmonitor=false" in block
            and "safe.bareRepository=explicit" in block
            and "GIT_CONFIG_NOSYSTEM=1" in block
            and "GIT_CONFIG_GLOBAL=/dev/null" in block
            and "GIT_CEILING_DIRECTORIES=" + parent in block
            and "GIT_DIR=" not in block
            and "GIT_WORK_TREE=" not in block
            and "-C " + clone in block
        )
        quiet = (
            code == 0
            and out == "no tasks\n"
            and not os.path.exists(marker)
            and not os.path.exists(os.path.join(decoy, ".keel"))
            and "/.keel/workspace/" not in open(os.path.join(decoy, ".git", "info", "exclude"), encoding="utf-8").read()
        )
        link = os.path.join(clone, ".git")
        saved = os.path.join(root, "gitdir-saved")
        shutil.move(link, saved)
        with open(link, "w", encoding="ascii") as handle:
            handle.write("gitdir: %s\n" % os.path.join(root, "elsewhere"))
        code_f, out_f, err_f = run_keel(script, ["status"], env=env, cwd=clone)
        file_refused = code_f != 0 and not os.path.exists(os.path.join(clone, ".keel"))
        if os.path.isdir(link) and not os.path.islink(link):
            shutil.rmtree(link)
        else:
            os.remove(link)
        shutil.move(saved, link)
        parent_repo = os.path.join(root, "parent")
        os.makedirs(parent_repo)
        subprocess.check_call(["git", "init", "-q", parent_repo])
        child = os.path.join(parent_repo, "child")
        os.makedirs(child)
        init_clone(child)
        shutil.rmtree(os.path.join(child, ".git"))
        code_c, out_c, err_c = run_keel(
            os.path.join(child, "scripts", "keel"),
            ["status"],
            env=env,
            cwd=child,
        )
        climb = code_c != 0 and not os.path.exists(os.path.join(child, ".keel"))
        if one and hardened and quiet and file_refused and climb:
            return True, "one hardened query"
        return False, "one=%s hard=%s quiet=%s file=%s climb=%s code=%s" % (
            one,
            hardened,
            quiet,
            file_refused,
            climb,
            code,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _read_tree(path):
    chunks = []
    if not os.path.isdir(path):
        return ""
    for dirpath, dirnames, filenames in os.walk(path):
        for name in filenames:
            full = os.path.join(dirpath, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            chunks.append(open(full, "rb").read().decode("utf-8", "replace"))
    return "\n".join(chunks)


def case_k_a11():
    root, clone, script = fresh()
    try:
        task_id = "T-00000015-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        secret_value = "sent-secret-exact"
        pattern_value = "sent-secret-pattern"
        plain_value = "sent-plain-kept"
        payload = {
            "note": plain_value,
            "GH_TOKEN": secret_value,
            "nested": {"EXAMPLE_TOKEN": pattern_value},
        }
        dispatcher.apply_request(
            clone,
            request(
                task_id,
                "advance",
                "orchestrator",
                dict(payload, to_stage="WAITING_D2", result_name="WAITING_D2"),
            ),
        )
        try:
            dispatcher.apply_request(
                clone,
                request(task_id, "advance", "orchestrator", dict(payload, to_stage="L11", result_name="NOPE")),
            )
        except dispatcher.Refuse:
            pass
        code, out, err = run_keel(script, ["status", task_id])
        base = os.path.join(clone, ".keel", "workspace")
        body = "\n".join(
            [
                _read_tree(os.path.join(base, "state")),
                _read_tree(os.path.join(base, "logs")),
                _read_tree(os.path.join(base, "tasks")),
                out,
                err,
            ]
        )
        hidden = secret_value not in body and pattern_value not in body
        wal = open(os.path.join(base, "state", "wal.jsonl"), encoding="utf-8").read()
        audit = open(os.path.join(base, "state", "audit.jsonl"), encoding="utf-8").read()
        marked = dispatcher.REDACTED in wal and dispatcher.REDACTED in audit
        kept = plain_value in wal
        if hidden and marked and kept:
            return True, "redacted by name"
        return False, "hidden=%s marked=%s kept=%s" % (hidden, marked, kept)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _doctor_stub(root):
    bin_dir = os.path.join(root, "bin")
    os.makedirs(bin_dir)
    git_shim = os.path.join(bin_dir, "git")
    with open(git_shim, "w", encoding="ascii") as handle:
        handle.write(
            "#!/bin/sh\n"
            "if [ \"$1\" = --version ]; then\n"
            "  printf '%s\\n' 'git version 2.31.0'\n"
            "  exit 0\n"
            "fi\n"
            "exec /usr/bin/git \"$@\"\n"
        )
    os.chmod(git_shim, 0o755)
    node = os.path.join(bin_dir, "node")
    with open(node, "w", encoding="ascii") as handle:
        handle.write("#!/bin/sh\nprintf '%s' '0.73.1'\n")
    os.chmod(node, 0o755)
    docker = os.path.join(bin_dir, "docker")
    with open(docker, "w", encoding="ascii") as handle:
        handle.write(
            "#!/bin/sh\n"
            "if [ \"$1\" = --version ]; then\n"
            "  printf '%s\\n' 'Docker version 24.0.0'\n"
            "  exit 0\n"
            "fi\n"
            "args=\"$*\"\n"
            "case $args in\n"
            "  *'{{json .SecurityOptions}}|{{.OperatingSystem}}'*)\n"
            "    printf '%s\\n' '[{\"Name\":\"name=rootless\"}]|Ubuntu'\n"
            "    exit 0;;\n"
            "  *info\\ --format*)\n"
            "    printf '%s\\n' '24.0.0|Ubuntu|x86_64|[{\"Name\":\"name=rootless\"}]|2'\n"
            "    exit 0;;\n"
            "esac\n"
            "case $args in\n"
            "  *'echo y > /work/.git'*) exit 1;;\n"
            "  *keel-pi*) printf '%s\\n' '0.73.1'; exit 0;;\n"
            "  *keel-proxy*|*\\ nc\\ *) printf '%s\\n' DENIED; exit 0;;\n"
            "  *network\\ inspect*) printf '%s\\n' true; exit 0;;\n"
            "  *image\\ inspect*keel-proxy*) exit 0;;\n"
            "  *image\\ inspect*) exit 1;;\n"
            "esac\n"
            "exit 0\n"
        )
    os.chmod(docker, 0o755)
    home = os.path.join(root, "home")
    gl_dir = os.path.join(home, ".cache", "keel", "gitleaks-8.30.1")
    os.makedirs(gl_dir)
    gl = os.path.join(gl_dir, "gitleaks")
    with open(gl, "w", encoding="ascii") as handle:
        handle.write("#!/bin/sh\nprintf '%s\\n' 8.30.1\n")
    os.chmod(gl, 0o755)
    repo = os.path.join(root, "repo")
    os.makedirs(repo)
    subprocess.check_call(["git", "init", "-q", repo])
    subprocess.check_call(["git", "-C", repo, "symbolic-ref", "HEAD", "refs/heads/main"])
    for key, value in (
        ("gc.auto", "0"),
        ("maintenance.auto", "false"),
        ("gc.pruneExpire", "never"),
    ):
        subprocess.check_call(["git", "-C", repo, "config", key, value])
    env = {
        "PATH": bin_dir + os.pathsep + "/usr/bin:/bin",
        "HOME": home,
        "KEEL_ROOT": os.path.join(root, "keel-root"),
        "KEEL_REPO": repo,
        "KEEL_CI": "1",
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": tempfile.gettempdir(),
    }
    os.makedirs(env["KEEL_ROOT"], exist_ok=True)
    return env


def case_k_d1():
    root = tempfile.mkdtemp(prefix="keel-doctor-")
    try:
        env = _doctor_stub(root)
        proc = subprocess.run(
            [os.path.join(REPO, "setup", "keel-doctor.sh")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=90,
        )
        text = proc.stdout.decode("utf-8", "replace")
        line = ""
        for item in text.splitlines():
            if "ENV-02" in item:
                line = item
                break
        warn = "ENV-02" in line and "\u26a0" in line and "CRITICAL" in line and "\u274c" not in line
        ready = proc.returncode == 0 and ("READY" in text)
        if warn and ready:
            return True, "old git warns"
        bad = []
        for item in text.splitlines():
            if "\u274c" in item and "CRITICAL" in item:
                bad.append(item.strip())
        return False, "rc=%s warn=%s %s" % (proc.returncode, warn, "; ".join(bad[:6]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _env_lines(path):
    count = 0
    for line in open(path, encoding="utf-8"):
        if "os.environ" in line or "env=None" in line:
            count += 1
    return count


def _git_sites(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    count = 0
    missing_env = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else ""
        if name not in ("run", "check_call", "check_output", "Popen", "call"):
            continue
        has_env = any(kw.arg == "env" for kw in node.keywords)
        if not has_env:
            missing_env += 1
        blob = ast.dump(node)
        if "git" in blob and not has_env:
            count += 1
    return count, missing_env


def case_k_l1():
    lib = os.path.join(REPO, "setup", "lib")
    counts = {}
    git_counts = {}
    ok = True
    for name in sorted(os.listdir(lib)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(lib, name)
        counts[name] = _env_lines(path)
        sites, missing = _git_sites(path)
        git_counts[name] = sites
        if name in ENV_CEILING and counts[name] > ENV_CEILING[name]:
            ok = False
        if name not in GIT_SITES and sites != 0 and name != "dispatcher.py":
            if sites:
                ok = False
        if name in GIT_SITES and sites != GIT_SITES[name]:
            ok = False
    dispatcher_path = os.path.join(lib, "dispatcher.py")
    entry = os.path.join(REPO, "scripts", "keel")
    git_sites, missing_env = _git_sites(dispatcher_path)
    own_ok = (
        counts.get("dispatcher.py") == 1
        and "env=None" not in open(dispatcher_path, encoding="utf-8").read()
        and missing_env == 0
        and git_sites == 0
        and _env_lines(entry) == 0
        and "subprocess" not in open(entry, encoding="utf-8").read()
    )
    parts = []
    for name in sorted(counts):
        parts.append("%s=%d" % (name, counts[name]))
    git_parts = []
    for name in sorted(git_counts):
        if git_counts[name]:
            git_parts.append("%s=%d" % (name, git_counts[name]))
    if ok and own_ok:
        return True, "env " + " ".join(parts) + " git " + " ".join(git_parts)
    return False, "env " + " ".join(parts)


def case_d_t1():
    root, clone, script = fresh()
    try:
        task_id = "T-00000016-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        try:
            dispatcher.apply_request(
                clone,
                request(task_id, "advance", "orchestrator", {"to_stage": "dossier", "result_name": "NOPE"}),
            )
            refused = False
        except dispatcher.Refuse as exc:
            refused = exc.reason == "transition"
        stage = [item["stage"] for item in dispatcher.list_tasks(clone) if item["task_id"] == task_id]
        audit = open(os.path.join(clone, ".keel", "workspace", "state", "audit.jsonl"), encoding="utf-8").read()
        if refused and stage == ["L0"] and "transition" in audit:
            return True, "refused"
        return False, "refused=%s stage=%s" % (refused, stage)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t2():
    root, clone, script = fresh()
    try:
        task_id = "T-00000017-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        wal = os.path.join(clone, ".keel", "workspace", "state", "wal.jsonl")
        before = 0
        if os.path.isfile(wal):
            before = len(open(wal, encoding="utf-8").read().splitlines())
        dispatcher.apply_request(
            clone,
            request(
                task_id,
                "advance",
                "orchestrator",
                {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
            ),
        )
        after = len(open(wal, encoding="utf-8").read().splitlines())
        stage = [item["stage"] for item in dispatcher.list_tasks(clone) if item["task_id"] == task_id]
        if stage == ["WAITING_D2"] and after > before:
            return True, "journal grew"
        return False, "stage=%s before=%s after=%s" % (stage, before, after)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t3():
    root, clone, script = fresh()
    try:
        task_id = "T-00000018-abcd"
        dispatcher.fixture_task(clone, task_id, "L8")
        dispatcher.record_pass(clone, task_id, "L6")
        dispatcher.apply_request(
            clone,
            request(
                task_id,
                "return_to",
                "orchestrator",
                {"to_stage": "L5", "failure_category": "review_blocking"},
            ),
        )
        accepted = dispatcher.pass_accepted(clone, task_id, "L6")
        if not accepted:
            return True, "stale"
        return False, "pass still accepted"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t4():
    root, clone, script = fresh()
    try:
        task_id = "T-00000019-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        before = dispatcher.list_tasks(clone)[0]["stage"]
        bad = request(task_id, "nope", "orchestrator", {"to_stage": "L1"})
        broken = request(task_id, "advance", "orchestrator", {"to_stage": "L1"})
        broken["payload"] = ["not-an-object"]
        caught = 0
        for item in (bad, broken):
            try:
                dispatcher.apply_request(clone, item)
            except dispatcher.Refuse as exc:
                if exc.reason == "schema":
                    caught += 1
        stage = [row["stage"] for row in dispatcher.list_tasks(clone) if row["task_id"] == task_id][0]
        effects = os.path.join(clone, ".keel", "workspace", "tasks", task_id, "effects")
        no_effect = not os.path.isdir(effects)
        audit = open(os.path.join(clone, ".keel", "workspace", "state", "audit.jsonl"), encoding="utf-8").read()
        if caught == 2 and stage == before and no_effect and "schema" in audit:
            return True, "refused"
        return False, "caught=%s stage=%s effect=%s" % (caught, stage, not no_effect)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t11():
    root, clone, script = fresh()
    try:
        task_id = "T-00000020-abcd"
        secret = "sent-status-value"
        dispatcher.fixture_task(clone, task_id, "L0")
        dispatcher.apply_request(
            clone,
            request(
                task_id,
                "advance",
                "orchestrator",
                {"to_stage": "WAITING_D2", "result_name": "WAITING_D2", "note": secret},
            ),
        )
        code, out, err = run_keel(script, ["status", task_id])
        fields = (
            "task_id=" in out
            and "stage=" in out
            and "attempt=" in out
            and "waiting_reason=" in out
            and "container_alive=unknown" in out
            and "last_result=" in out
            and "updated_at=" in out
            and "T" in out
        )
        if code == 0 and fields and secret not in out and secret not in err:
            return True, "fields only"
        return False, "code=%s fields=%s" % (code, fields)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t18():
    root, clone, script = fresh()
    try:
        task_id = "T-00000021-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        req = request(
            task_id,
            "advance",
            "orchestrator",
            {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
        )
        req["from_stage"] = "L0"
        dispatcher.apply_request(clone, req)
        dispatcher.apply_request(clone, req)
        effects = os.path.join(clone, ".keel", "workspace", "tasks", task_id, "effects")
        total = 0
        for name in os.listdir(effects):
            total += open(os.path.join(effects, name), "rb").read().count(b"\n")
        audit = open(os.path.join(clone, ".keel", "workspace", "state", "audit.jsonl"), encoding="utf-8").read()
        if total == 1 and "idempotent_replay" in audit:
            return True, "one effect"
        return False, "total=%s" % total
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_d_t19():
    text = open(dispatcher.machine_file(), encoding="ascii").read()
    data = json.loads(text)
    changed = False
    for edge in data["edges"]:
        if edge["kind"] == "back":
            edge["budget_ref"] = None
            changed = True
            break
    if not changed:
        return False, "no back edge"
    try:
        dispatcher.load_machine_text(json.dumps(data))
        return False, "accepted"
    except dispatcher.Refuse:
        real = dispatcher.load_machine()
        backs = [edge for edge in real["edges"] if edge["kind"] == "back"]
        if backs and all(edge["budget_ref"] for edge in backs):
            return True, "back edge needs a budget"
        return False, "real file"


def case_d_t20():
    path = dispatcher.machine_file()
    data = json.loads(open(path, encoding="ascii").read())
    skip = data.get("v1_skip_stages")
    edges = data["edges"]
    ids = [edge["id"] for edge in edges]
    backs = [edge for edge in edges if edge["kind"] == "back"]
    direct = (
        len(data["stages"]) == 24
        and len(edges) == 51
        and skip == ["L9B"]
        and len(ids) == len(set(ids))
        and all(edge.get("budget_ref") for edge in backs)
        and all(edge.get("initiator") and isinstance(edge.get("invalidates"), list) for edge in edges)
        and any(edge["id"] == "L0_to_WAITING_D2" for edge in edges)
        and not any(edge["id"] == "not_an_edge" for edge in edges)
    )

    def expect_refuse(mutator):
        copy = json.loads(json.dumps(data))
        mutator(copy)
        try:
            dispatcher.load_machine_text(json.dumps(copy))
        except dispatcher.Refuse:
            return True
        return False

    unknown = expect_refuse(lambda item: item.__setitem__("extra_key", 1))
    stage = expect_refuse(lambda item: item["edges"][0].__setitem__("to", "NO_SUCH_STAGE"))
    duplicate = expect_refuse(lambda item: item["edges"].append(dict(item["edges"][0])))
    bad_skip = expect_refuse(lambda item: item.__setitem__("v1_skip_stages", ["NO_SUCH_STAGE"]))
    if direct and unknown and stage and duplicate and bad_skip:
        return True, "schema"
    return False, "direct=%s unknown=%s stage=%s dup=%s skip=%s" % (
        direct,
        unknown,
        stage,
        duplicate,
        bad_skip,
    )


def case_d_t24():
    payload = {"to_stage": "L1", "result_name": "ONE"}
    other = {"to_stage": "L1", "result_name": "TWO"}
    first = dispatcher.make_key("T-00000022-abcd", "L0", 1, "advance", payload)
    again = dispatcher.make_key("T-00000022-abcd", "L0", 1, "advance", payload)
    different = dispatcher.make_key("T-00000022-abcd", "L0", 1, "advance", other)
    if first == again and first != different and len(first) == 64:
        return True, "stable"
    return False, "same=%s diff=%s" % (first == again, first != different)


def _outside_tasks(clone):
    tasks = os.path.join(clone, ".keel", "workspace", "tasks")
    found = []
    for path in tree_files(clone):
        if path == tasks or path.startswith(tasks + os.sep):
            continue
        found.append(path)
    return found


def _read_json(path):
    return json.loads(open(path, encoding="utf-8").read())


def _plant(path, payload, append=False):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, payload)
    finally:
        os.close(fd)


def case_k_a12():
    root, clone, script = fresh()
    try:
        task_id = "T-00000024-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        canary = os.path.join(clone, "canary-outside")
        open(canary, "w", encoding="ascii").write("stay\n")
        before = _outside_tasks(clone)
        refused = []
        for func in (
            lambda: dispatcher.record_exit(clone, "..", 1),
            lambda: dispatcher.record_pass(clone, "../T-00000024-abcd", "L0"),
            lambda: dispatcher.pass_accepted(clone, "..", "L0"),
        ):
            try:
                func()
                refused.append(False)
            except dispatcher.Refuse as exc:
                refused.append(exc.reason == "task-id")
        direct = all(refused) and refused
        same = _outside_tasks(clone) == before and open(canary, encoding="ascii").read() == "stay\n"
        wal = os.path.join(clone, ".keel", "workspace", "state", "wal.jsonl")
        row = {
            "phase": "IN_PROGRESS",
            "key": "path-id",
            "task_id": "..",
            "kind": "advance",
            "payload": {"note": "outside-token"},
        }
        _plant(wal, (json.dumps(row) + "\n").encode("utf-8"), append=True)
        planted = _outside_tasks(clone)
        code, out, err = run_keel(script, ["status"])
        journal = code == 1 and "task id" in out and "outside-token" not in err
        quiet = _outside_tasks(clone) == planted
        stage = _read_json(os.path.join(clone, ".keel", "workspace", "tasks", task_id, "task.json"))
        if direct and same and journal and quiet and stage["stage"] == "L0":
            return True, "refused"
        return False, "direct=%s same=%s journal=%s quiet=%s" % (direct, same, journal, quiet)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a13():
    root, clone, script = fresh()
    try:
        task_id = "T-00000025-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        dispatcher.halt_after_progress(True)
        try:
            dispatcher.apply_request(
                clone,
                request(
                    task_id,
                    "advance",
                    "orchestrator",
                    {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
                ),
            )
        finally:
            dispatcher.halt_after_progress(False)
        base = os.path.join(clone, ".keel", "workspace")
        task_path = os.path.join(base, "tasks", task_id, "task.json")
        wal_path = os.path.join(base, "state", "wal.jsonl")
        mid = _read_json(task_path)
        wal = open(wal_path, encoding="utf-8").read()
        crashed = mid["stage"] == "WAITING_D2" and "IN_PROGRESS" in wal and '"COMMITTED"' not in wal
        code, out, err = run_keel(script, ["status", task_id])
        later = _read_json(task_path)
        wal2 = open(wal_path, encoding="utf-8").read()
        if crashed and code == 0 and later["stage"] == "WAITING_D2" and '"COMMITTED"' in wal2:
            return True, "record then commit"
        return False, "crashed=%s code=%s stage=%s" % (crashed, code, later["stage"])
    finally:
        dispatcher.halt_after_progress(False)
        shutil.rmtree(root, ignore_errors=True)


def case_k_a14():
    root, clone, script = fresh()
    try:
        task_id = "T-00000026-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        base = os.path.join(clone, ".keel", "workspace")
        wal_path = os.path.join(base, "state", "wal.jsonl")
        task_path = os.path.join(base, "tasks", task_id, "task.json")
        row = {
            "phase": "IN_PROGRESS",
            "key": "cancel-open",
            "task_id": task_id,
            "kind": "cancel",
            "payload": {"event": "cancel", "to_stage": "cancelled"},
        }
        _plant(wal_path, (json.dumps(row, sort_keys=True) + "\n").encode("utf-8"), append=True)
        dispatcher.halt_after_progress(True)
        try:
            dispatcher.list_tasks(clone)
        finally:
            dispatcher.halt_after_progress(False)
        mid = _read_json(task_path)
        wal = open(wal_path, encoding="utf-8").read()
        applied = mid["stage"] == "cancelled" and '"COMMITTED"' not in wal
        dispatcher.list_tasks(clone)
        later = _read_json(task_path)
        wal2 = open(wal_path, encoding="utf-8").read()
        if applied and later["stage"] == "cancelled" and '"COMMITTED"' in wal2:
            return True, "cancel then commit"
        return False, "applied=%s stage=%s" % (applied, later["stage"])
    finally:
        dispatcher.halt_after_progress(False)
        shutil.rmtree(root, ignore_errors=True)


def case_k_a15():
    root, clone, script = fresh()
    try:
        task_id = "T-00000027-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        base = os.path.join(clone, ".keel", "workspace")
        wal_path = os.path.join(base, "state", "wal.jsonl")
        task_path = os.path.join(base, "tasks", task_id, "task.json")
        audit_path = os.path.join(base, "state", "audit.jsonl")
        token = "torn-line-token"
        row = {
            "phase": "IN_PROGRESS",
            "key": "torn-cancel",
            "task_id": task_id,
            "kind": "cancel",
            "payload": {"event": "cancel", "note": token},
        }
        _plant(wal_path, json.dumps(row).encode("utf-8"))
        dispatcher.list_tasks(clone)
        stage = _read_json(task_path)["stage"]
        wal = open(wal_path, encoding="utf-8").read()
        audit = open(audit_path, encoding="utf-8").read()
        dropped = stage == "L0" and token not in wal and token not in audit and "torn-journal" in audit
        middle = "middle-line-token"
        kept = json.dumps({"phase": "COMMITTED", "key": "kept", "task_id": task_id})
        _plant(wal_path, ("%s\n%s\n" % (middle, kept)).encode("utf-8"))
        try:
            dispatcher.list_tasks(clone)
            refused = False
        except dispatcher.Refuse as exc:
            refused = exc.reason == "journal"
        body = open(wal_path, encoding="utf-8").read()
        if dropped and refused and middle in body and stage == "L0":
            return True, "dropped"
        return False, "dropped=%s refused=%s" % (dropped, refused)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_k_a16():
    root, clone, script = fresh()
    holder = None
    saved = dispatcher.LOCK_WAIT_SECONDS
    try:
        task_id = "T-00000028-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        base = os.path.join(clone, ".keel", "workspace")
        audit_path = os.path.join(base, "state", "audit.jsonl")
        before = ""
        if os.path.isfile(audit_path):
            before = open(audit_path, encoding="utf-8").read()
        token = "raw-request-token"
        secret = "sent-refusal-secret"
        bad = request("..", "advance", "orchestrator", {"note": token, "GH_TOKEN": secret})
        ready = os.path.join(root, "ready")
        holder = spawn_python("dispatcher.hold_lock(%r, %r, 2)\n" % (clone, ready), 2.0, 0.0)
        deadline = time.monotonic() + 3
        while not os.path.exists(ready) and time.monotonic() < deadline:
            time.sleep(0.02)
        dispatcher.LOCK_WAIT_SECONDS = 0.2
        try:
            dispatcher.apply_request(clone, bad)
            held_reason = False
        except dispatcher.Refuse as exc:
            held_reason = exc.reason == "task-id"
        mid = ""
        if os.path.isfile(audit_path):
            mid = open(audit_path, encoding="utf-8").read()
        held = os.path.exists(ready) and held_reason and mid == before and token not in mid
        holder.wait(timeout=5)
        holder = None
        dispatcher.LOCK_WAIT_SECONDS = saved
        try:
            dispatcher.apply_request(clone, bad)
            free_reason = False
        except dispatcher.Refuse as exc:
            free_reason = exc.reason == "task-id"
        after = open(audit_path, encoding="utf-8").read()
        tree = _read_tree(base)
        clean = free_reason and "task-id" in after and token not in tree and secret not in tree
        if held and clean:
            return True, "locked and redacted"
        return False, "held=%s clean=%s reason=%s" % (held, clean, free_reason)
    finally:
        dispatcher.LOCK_WAIT_SECONDS = saved
        if holder is not None and holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)
        shutil.rmtree(root, ignore_errors=True)


def case_d_t32():
    root, clone, script = fresh()
    try:
        task_id = "T-00000023-abcd"
        dispatcher.fixture_task(clone, task_id, "L0")
        dispatcher.halt_after_progress(True)
        try:
            dispatcher.apply_request(
                clone,
                request(
                    task_id,
                    "advance",
                    "orchestrator",
                    {"to_stage": "WAITING_D2", "result_name": "WAITING_D2"},
                ),
            )
        finally:
            dispatcher.halt_after_progress(False)
        effects = os.path.join(clone, ".keel", "workspace", "tasks", task_id, "effects")
        def total():
            count = 0
            for name in os.listdir(effects):
                count += open(os.path.join(effects, name), "rb").read().count(b"\n")
            return count
        mid = total()
        wal = open(os.path.join(clone, ".keel", "workspace", "state", "wal.jsonl"), encoding="utf-8").read()
        open_phase = "IN_PROGRESS" in wal and wal.count("\"COMMITTED\"") == 0
        run_keel(script, ["status"])
        later = total()
        wal2 = open(os.path.join(clone, ".keel", "workspace", "state", "wal.jsonl"), encoding="utf-8").read()
        if mid == 1 and open_phase and later == 1 and "COMMITTED" in wal2:
            return True, "once"
        return False, "mid=%s later=%s open=%s" % (mid, later, open_phase)
    finally:
        dispatcher.halt_after_progress(False)
        shutil.rmtree(root, ignore_errors=True)


CASES = (
    ("K-H1", case_k_h1),
    ("K-H2", case_k_h2),
    ("K-A1", case_k_a1),
    ("K-A2", case_k_a2),
    ("K-A3", case_k_a3),
    ("K-A4", case_k_a4),
    ("K-A5", case_k_a5),
    ("K-A6", case_k_a6),
    ("K-A7", case_k_a7),
    ("K-A8", case_k_a8),
    ("K-A9", case_k_a9),
    ("K-A10", case_k_a10),
    ("K-A11", case_k_a11),
    ("K-A12", case_k_a12),
    ("K-A13", case_k_a13),
    ("K-A14", case_k_a14),
    ("K-A15", case_k_a15),
    ("K-A16", case_k_a16),
    ("K-G1", case_k_d1),
    ("K-L1", case_k_l1),
    ("D-T1", case_d_t1),
    ("D-T2", case_d_t2),
    ("D-T3", case_d_t3),
    ("D-T4", case_d_t4),
    ("D-T11", case_d_t11),
    ("D-T18", case_d_t18),
    ("D-T19", case_d_t19),
    ("D-T20", case_d_t20),
    ("D-T24", case_d_t24),
    ("D-T32", case_d_t32),
)
HAPPY = ("K-H1", "K-H2")


def run_one(name, func):
    try:
        ok, note = func()
    except Exception as exc:
        ok = False
        note = type(exc).__name__
    state = "BLOCKED" if ok else "NOT BLOCKED"
    sys.stdout.write("RESULT %s: %s (%s)\n" % (name, state, note))
    return ok


def main(argv):
    happy = len(argv) > 1 and argv[1] == "--happy"
    selected = [item for item in CASES if (not happy or item[0] in HAPPY)]
    failed = False
    for name, func in selected:
        if not run_one(name, func):
            failed = True
    if happy and failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
