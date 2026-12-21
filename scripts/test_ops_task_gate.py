#!/usr/bin/env python3
"""pytest suite for the reference task gate v2 (examples/ops_task_gate.py).

The gate is executed as a subprocess against a temporary fixture directory
(OPS_DIR), so no real ledgers are touched.

Cases:
  1. INBOX: claim moves the row to TASKS.md (move, not copy) and sets a lease
  2. DIRECTIVE: claim moves the row out of ## DIRECTIVES; other sections intact
  3. TASKS queue: first "- [ ]" before "## Last tick" only, no move
  4. POOL fallback: BACKLOG/TASKS-BACKLOG ## POOL only
  5. empty -> exactly {"wakeAgent": false}
  6. active lease -> {"wakeAgent": false, "reason": "NOOP_ACTIVE_LEASE"}
  7. --dry-run writes nothing and creates no lease
  8. [x] on the leased row clears the lease and selects the next task
  9. --heartbeat extends the lease; --release removes it
 10. expired lease -> RESUME of the same row (no duplicate)
 11. invalid/torn lease file is ignored and rebuilt
 12. stale source row left after a crash is reconciled on the next run

Run:
  python3 -m pytest scripts/test_ops_task_gate.py -v -p no:cacheprovider
  OPS_GATE=/path/to/ops_task_gate.py python3 -m pytest scripts/test_ops_task_gate.py
"""
import json
import os
import pathlib
import subprocess
import sys

GATE = pathlib.Path(os.environ.get("OPS_GATE", str(pathlib.Path(__file__).resolve().parent.parent / "examples" / "ops_task_gate.py")))

INBOX = "# INBOX\n- [ ] task from the inbox :: source: OWNER 21.12\n"
PRIORITIES = (
    "# PRIORITIES\n\ntext\n\n## DIRECTIVES\n"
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


def run_gate(root, *args):
    env = os.environ.copy()
    env["OPS_DIR"] = str(root)
    return subprocess.run([sys.executable, str(GATE), *args], env=env, capture_output=True, text=True, timeout=30)


def test_1_inbox_claim_moves_row_and_sets_lease(tmp_path):
    root = make_fixture(tmp_path)
    (root / "INBOX.md").write_text(INBOX, encoding="utf-8")
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "INBOX.md" in out
    assert "task from the inbox" in out
    assert "test directive" not in out
    assert "task from the queue" not in out
    assert "- [ ]" not in (root / "INBOX.md").read_text(encoding="utf-8")
    tt = (root / "TASKS.md").read_text(encoding="utf-8")
    assert tt.index("task from the inbox") < tt.index("done ::")
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease["source"] == "INBOX"


def test_2_directive_claim_moves_from_priorities(tmp_path):
    root = make_fixture(tmp_path)
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / "TASKS-BACKLOG.md").write_text(BACKLOG, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0, r.stderr
    assert "moved from the priorities file" in r.stdout
    assert "test directive" in r.stdout
    assert "task from the queue" not in r.stdout
    pri = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    assert "test directive" not in pri
    assert "## CRON PROPOSALS" in pri and "(test) entry" in pri
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease["source"] == "DIRECTIVE"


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


def test_6_active_lease_blocks_second_dispatch(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    r1 = run_gate(root)
    assert r1.returncode == 0 and "task from the queue" in r1.stdout
    r2 = run_gate(root)
    assert r2.returncode == 0
    payload = json.loads([ln for ln in r2.stdout.splitlines() if ln.strip()][-1])
    assert payload["wakeAgent"] is False and payload["reason"] == "NOOP_ACTIVE_LEASE"


def test_7_dry_run_writes_nothing(tmp_path):
    root = make_fixture(tmp_path)
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    before_p = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    before_t = (root / "TASKS.md").read_text(encoding="utf-8")
    r = run_gate(root, "--dry-run")
    assert r.returncode == 0
    assert "[DRY-RUN]" in r.stdout and "test directive" in r.stdout
    assert (root / "PRIORITIES.md").read_text(encoding="utf-8") == before_p
    assert (root / "TASKS.md").read_text(encoding="utf-8") == before_t
    assert not (root / ".gate_lease.json").exists()


def test_8_done_row_clears_lease_and_moves_on(tmp_path):
    root = make_fixture(tmp_path)
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    assert run_gate(root).returncode == 0
    tt = (root / "TASKS.md").read_text(encoding="utf-8").replace(
        "- [ ] task from the queue", "- [x] task from the queue", 1)
    (root / "TASKS.md").write_text(tt, encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0 and "test directive" in r.stdout
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease["source"] == "DIRECTIVE"


def test_9_heartbeat_and_release(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    assert run_gate(root).returncode == 0
    until0 = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))["lease_until"]
    rh = run_gate(root, "--heartbeat")
    assert rh.returncode == 0 and "renewed" in rh.stdout
    until1 = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))["lease_until"]
    assert until1 >= until0
    rr = run_gate(root, "--release")
    assert rr.returncode == 0 and "released" in rr.stdout
    assert not (root / ".gate_lease.json").exists()


def test_10_expired_lease_resumes_same_row(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    assert run_gate(root).returncode == 0
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    lease["lease_until"] = "2020-01-01T00:00:00Z"
    (root / ".gate_lease.json").write_text(json.dumps(lease), encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0 and "RESUME" in r.stdout and "task from the queue" in r.stdout
    lease2 = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease2["resumes"] == 1
    r2 = run_gate(root)
    assert "NOOP_ACTIVE_LEASE" in r2.stdout


def test_11_corrupt_lease_is_rebuilt(tmp_path):
    root = make_fixture(tmp_path)
    (root / "TASKS.md").write_text(TASKS, encoding="utf-8")
    (root / ".gate_lease.json").write_text("{not json", encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0 and "task from the queue" in r.stdout
    lease = json.loads((root / ".gate_lease.json").read_text(encoding="utf-8"))
    assert lease["source"] == "TASKS"


def test_12_stale_source_row_is_reconciled(tmp_path):
    root = make_fixture(tmp_path)
    (root / "PRIORITIES.md").write_text(PRIORITIES, encoding="utf-8")
    (root / "TASKS.md").write_text("# TASKS\n\n## Last tick\n—\n", encoding="utf-8")
    assert run_gate(root).returncode == 0  # directive moved to TASKS, lease active
    # simulate a crash after the lease write but before the source row was removed
    pri = (root / "PRIORITIES.md").read_text(encoding="utf-8")
    (root / "PRIORITIES.md").write_text(
        pri.replace("## DIRECTIVES\n", "## DIRECTIVES\n- [ ] [21.12] **test directive** :: source: STAFF 2026-12-21\n", 1),
        encoding="utf-8")
    r = run_gate(root)
    assert r.returncode == 0 and "NOOP_ACTIVE_LEASE" in r.stdout
    assert "test directive" not in (root / "PRIORITIES.md").read_text(encoding="utf-8")
    tt = (root / "TASKS.md").read_text(encoding="utf-8")
    assert tt.count("**test directive**") == 1
