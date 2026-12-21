#!/usr/bin/env python3
"""Concurrency / crash tests for the reference task gate v2 (single-flight lease).

Covers what the selection tests cannot:
  A. 8 gate processes started at the same time against one queue -> exactly one
     claims the task, the rest get NOOP_ACTIVE_LEASE;
  B. crash between the TASKS write and the lease write (lease lost, source row
     still present) -> next run re-claims without duplicating the queue row;
  C. crash between the lease write and the source cleanup -> next run reconciles
     the stale source row and still returns NOOP (no double dispatch);
  D. two distinct directives -> strict FIFO, never both at once.

Run:
  python3 -m pytest scripts/test_ops_task_gate_concurrency.py -v -p no:cacheprovider
"""
import json
import os
import pathlib
import subprocess
import sys
import time

GATE = pathlib.Path(os.environ.get("OPS_GATE", str(pathlib.Path(__file__).resolve().parent.parent / "examples" / "ops_task_gate.py")))

PRIORITIES = (
    "# PRIORITIES\n\n## DIRECTIVES\n"
    "- [ ] directive one :: source: STAFF\n"
    "- [ ] directive two :: source: STAFF\n\n"
    "## PROPOSALS\n- x\n"
)
TASKS = "# TASKS\n\n- [ ] queued task :: source: STAFF\n\n## Last tick\n—\n"


def fixture(tmp_path, priorities="", tasks=""):
    root = tmp_path / "ops"
    root.mkdir()
    (root / "INBOX.md").write_text("", encoding="utf-8")
    (root / "PRIORITIES.md").write_text(priorities, encoding="utf-8")
    (root / "TASKS.md").write_text(tasks, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text("# BACKLOG\n\n## POOL\n", encoding="utf-8")
    return root


def run_gate(root, *args):
    env = os.environ.copy()
    env["OPS_DIR"] = str(root)
    return subprocess.run([sys.executable, str(GATE), *args], env=env, capture_output=True, text=True, timeout=30)


def test_a_concurrent_gates_produce_one_claim(tmp_path):
    root = fixture(tmp_path, priorities=PRIORITIES, tasks=TASKS)
    env = os.environ.copy()
    env["OPS_DIR"] = str(root)
    procs = [subprocess.Popen([sys.executable, str(GATE)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(8)]
    outs = [p.communicate(timeout=30) for p in procs]
    assert all(p.returncode == 0 for p in procs), [o[1] for o in outs]
    claims = [o[0] for o in outs if "TASK:" in o[0]]
    noops = [o[0] for o in outs if "NOOP_ACTIVE_LEASE" in o[0]]
    assert len(claims) == 1, outs
    assert len(noops) == 7, outs
    assert "directive one" in claims[0]
    tt = (root / "TASKS.md").read_text(encoding="utf-8")
    assert tt.count("directive one") == 1
    pri = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    assert "directive one" not in pri and "directive two" in pri


def test_b_crash_before_lease_reclaims_without_duplicate(tmp_path):
    root = fixture(tmp_path, priorities=PRIORITIES, tasks="# TASKS\n\n## Last tick\n—\n")
    r1 = run_gate(root)
    assert "directive one" in r1.stdout
    # crash window: TASKS row written, but lease lost and source row still there
    (root / ".gate_lease.json").unlink()
    pri = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    (root / "PRIORITIES.md").write_text(
        pri.replace("## DIRECTIVES\n", "## DIRECTIVES\n- [ ] directive one :: source: STAFF\n", 1),
        encoding="utf-8")
    r2 = run_gate(root)
    assert "directive one" in r2.stdout
    tt = (root / "TASKS.md").read_text(encoding="utf-8")
    assert tt.count("directive one") == 1
    assert "directive one" not in (root / "PRIORITIES.md").read_text(encoding="utf-8")
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease["source"] == "DIRECTIVE"


def test_c_crash_before_source_cleanup_reconciles(tmp_path):
    root = fixture(tmp_path, priorities=PRIORITIES, tasks="# TASKS\n\n## Last tick\n—\n")
    assert "directive one" in run_gate(root).stdout
    # crash window: lease present, TASKS row present, source row left behind
    pri = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    (root / "PRIORITIES.md").write_text(
        pri.replace("## DIRECTIVES\n", "## DIRECTIVES\n- [ ] directive one :: source: STAFF\n", 1),
        encoding="utf-8")
    r2 = run_gate(root)
    assert "NOOP_ACTIVE_LEASE" in r2.stdout
    assert "directive one" not in (root / "PRIORITIES.md").read_text(encoding="utf-8")
    assert (root / "TASKS.md").read_text(encoding="utf-8").count("directive one") == 1


def test_d_two_directives_strict_fifo(tmp_path):
    root = fixture(tmp_path, priorities=PRIORITIES, tasks="# TASKS\n\n## Last tick\n—\n")
    r1 = run_gate(root)
    assert "directive one" in r1.stdout and "directive two" not in r1.stdout
    # finish directive one -> [x]
    tt = (root / "TASKS.md").read_text(encoding="utf-8").replace("- [ ] directive one", "- [x] directive one", 1)
    (root / "TASKS.md").write_text(tt, encoding="utf-8")
    r2 = run_gate(root)
    assert "directive two" in r2.stdout and "directive one" not in r2.stdout
    assert (root / "TASKS.md").read_text(encoding="utf-8").count("directive two") == 1
