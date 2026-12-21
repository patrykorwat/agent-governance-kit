#!/usr/bin/env python3
"""pytest suite for the reference task gate (examples/ops_task_gate.py).

The gate is executed as a subprocess against a temporary fixture directory
(OPS_DIR), so no real ledgers are touched.

Cases:
  1. INBOX wins over directives and the task queue
  2. a directive in PRIORITIES.md ## DIRECTIVES jumps the queue
  3. the queue yields the first "- [ ]" before "## Last tick" only
  4. fallback to BACKLOG.md ## POOL (and ignores items outside POOL)
  5. empty queue -> {"wakeAgent": false}

Run:
  python3 -m pytest scripts/test_ops_task_gate.py -v -p no:cacheprovider
  OPS_GATE=/path/to/ops_task_gate.py python3 -m pytest scripts/test_ops_task_gate.py
"""
import os
import pathlib
import subprocess
import sys

import pytest

GATE = pathlib.Path(os.environ.get("OPS_GATE", str(pathlib.Path(__file__).resolve().parent.parent / "examples" / "ops_task_gate.py")))

INBOX = "# INBOX\n- [ ] task from the inbox :: source: OWNER 21.12\n"
PRIORITIES = (
    "# PRIORITIES\n\n## DIRECTIVES\n"
    "- [ ] [21.12] **test directive** :: source: STAFF 2026-12-21\n\n"
    "## CRON PROPOSALS\n- (test) entry\n"
)
TASKS = (
    "# TASKS\n\n"
    "- [x] done :: artifact: out/x.md\n\n"
    "- [ ] task from the queue :: source: STAFF\n\n"
    "## Last tick\n2026-12-20 — entry\n\n"
    "- [ ] task AFTER ## Last tick (the gate must ignore it)\n"
)
BACKLOG = "# BACKLOG\n\n## POOL\n- [ ] task from the owner pool :: source: OWNER\n\n## OTHER\n- [ ] outside the pool\n"


def make_fixture(tmp_path):
    root = tmp_path / "ops"
    root.mkdir()
    for name in ("INBOX.md", "PRIORITIES.md", "TASKS.md", "TASKS-BACKLOG.md"):
        (root / name).write_text("", encoding="utf-8")
    return root


def run_gate(root):
    env = os.environ.copy()
    env["OPS_DIR"] = str(root)
    return subprocess.run([sys.executable, str(GATE)], env=env, capture_output=True, text=True, timeout=30)


def test_1_inbox_wins_over_directive_and_queue(tmp_path):
    root = make_fixture(tmp_path)
    (root / "INBOX.md").write_text(INBOX, encoding="utf-8")
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0
    assert "INBOX.md" in r.stdout
    assert "task from the inbox" in r.stdout
    assert "test directive" not in r.stdout
    assert "task from the queue" not in r.stdout


def test_2_directive_wins_over_queue(tmp_path):
    root = make_fixture(tmp_path)
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0
    assert "## DIRECTIVES" in r.stdout
    assert "test directive" in r.stdout
    assert "task from the queue" not in r.stdout


def test_3_queue_first_open_item_only(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0
    assert "task from the queue" in r.stdout
    assert "TASKS.md" in r.stdout
    assert "done ::" not in r.stdout
    assert "## Last tick" not in r.stdout
    assert "task AFTER ## Last tick" not in r.stdout
    assert "task from the owner pool" not in r.stdout


def test_4_pool_fallback(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text("# TASKS\n\n## Last tick\n—\n", encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0
    assert "task from the owner pool" in r.stdout
    assert "TASKS-BACKLOG.md" in r.stdout
    assert "outside the pool" not in r.stdout


def test_5_empty_queue_wakeagent_false(tmp_path):
    root = make_fixture(tmp_path)
    r = run_gate(root)
    assert r.returncode == 0
    assert r.stdout.strip() == '{"wakeAgent": false}'
