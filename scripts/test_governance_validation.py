#!/usr/bin/env python3
"""Governance test suite: validator, prompt contracts, cron registry, scanner, run metrics.

All tests run the real scripts as subprocesses against temporary fixtures.

Run:
  python3 -m pytest scripts/test_governance_validation.py -v -p no:cacheprovider
"""
import hashlib
import json
import os
import pathlib
import sqlite3
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
VALIDATE = HERE / "validate_cron_governance.py"
CONTRACTS = HERE / "validate_prompt_contracts.py"
REGISTRY = HERE / "cron_registry.py"
SCANNER = HERE / "scan_cron_secrets.py"
METRICS = HERE / "cron_run_metrics.py"


def run(script, *args, cwd=None):
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, timeout=60, cwd=cwd)


def job(jid, name, *, enabled=True, sched=None, prompt="do work", paused=False, script=None):
    j = {"id": jid, "name": name, "enabled": enabled, "prompt": prompt,
         "schedule": sched or {"kind": "interval", "minutes": 60}}
    if paused:
        j["paused_at"] = "2026-12-01T00:00:00Z"
        j["state"] = "paused"
    if script:
        j["script"] = script
    return j


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def make_fleet(tmp_path):
    """Mini fleet: default (staff protected + utility) and second profile (domain job)."""
    root = tmp_path / "fleet"
    default = root / "default_jobs.json"
    second = root / "second_jobs.json"
    write_json(default, {"jobs": [
        job("s1", "staff", sched={"kind": "cron", "expr": "0 6,10,14,18,22 * * *"}),
        job("u1", "utility"),
    ]})
    write_json(second, {"jobs": [job("d1", "domain-worker")]})
    gate = root / "ops_task_gate.py"
    gate.write_text("# gate stub\n", encoding="utf-8")
    caps = root / "caps.json"
    write_json(caps, {
        "agents": [
            {"agent_id": "staff", "owner": "owner", "read_paths": ["ledgers/"], "write_paths": ["ledgers/PRIORITIES.md", "ledgers/LOG.md"],
             "owned_ledgers": ["ledgers/PRIORITIES.md"], "allowed_actions": ["update"], "forbidden_actions": ["publish"],
             "approval_required": ["publish"], "managed_jobs": ["u1"], "protected_jobs": ["s1"],
             "read_paths": ["ledgers/"]},
            {"agent_id": "auditor", "owner": "owner", "read_paths": ["ledgers/"], "write_paths": ["ledgers/LOG.md"],
             "owned_ledgers": ["ledgers/OVERSIGHT.md"], "allowed_actions": ["audit"], "forbidden_actions": [],
             "approval_required": [], "managed_jobs": [], "protected_jobs": ["s1"]},
        ],
        "shared_append": {"ledgers/LOG.md": "append-only shared log"},
    })
    cfg = root / "governance.json"
    write_json(cfg, {
        "jobs": {"default": "default_jobs.json", "second": "second_jobs.json"},
        "required_profiles": ["default", "second"],
        "cap": 12,
        "protected": {"s1": "staff"},
        "utility": {"u1": "utility"},
        "domain_profiles": ["second"],
        "strict_classification": True,
        "exemptions": {},
        "expected_schedules": {
            "s1": {"kind": "cron", "expr": "0 6,10,14,18,22 * * *"},
            "u1": {"kind": "interval", "minutes": 60},
            "d1": {"kind": "interval", "minutes": 60},
        },
        "capabilities": "caps.json",
        "cron_creators_allowed": {"s1": "staff lane manages campaign jobs (test fixture)"},
        "gate_paths": ["ops_task_gate.py"],
    })
    return root, cfg, default, second, caps, gate


# ---------------------------------------------------------------- validator

def test_validator_pass(tmp_path):
    root, cfg, *_ = make_fleet(tmp_path)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 0, r.stdout
    for tag in ("PROFILE COVERAGE", "DUPLICATE IDS", "CAP", "JOB INVENTORY", "PROTECTED",
                "SCHEDULE DRIFT", "AUTHORITY", "GATE"):
        assert tag in r.stdout
    assert "RESULT: PASS" in r.stdout


def test_validator_schedule_drift_fails(tmp_path):
    root, cfg, *_ = make_fleet(tmp_path)
    data = json.loads(cfg.read_text())
    data["expected_schedules"]["s1"] = {"kind": "cron", "expr": "0 7 * * *"}
    write_json(cfg, data)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "SCHEDULE DRIFT" in r.stdout and "FAIL" in r.stdout


def test_validator_strict_unclassified_and_exemption(tmp_path):
    root, cfg, default, *_ = make_fleet(tmp_path)
    data = json.loads(default.read_text())
    data["jobs"].append(job("x1", "mystery"))
    write_json(default, data)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "x1 mystery" in r.stdout and "JOB INVENTORY" in r.stdout
    # exemption with a reason -> PASS
    c = json.loads(cfg.read_text())
    c["exemptions"] = {"x1": "temporary owner-approved pilot"}
    write_json(cfg, c)
    r2 = run(VALIDATE, "--config", str(cfg))
    assert r2.returncode == 0, r2.stdout
    # exemption without a reason -> FAIL
    c["exemptions"] = {"x1": "  "}
    write_json(cfg, c)
    r3 = run(VALIDATE, "--config", str(cfg))
    assert r3.returncode == 1


def test_validator_missing_profile_and_duplicate_ids(tmp_path):
    root, cfg, default, second, *_ = make_fleet(tmp_path)
    c = json.loads(cfg.read_text())
    c["required_profiles"] = ["default", "second", "third"]
    write_json(cfg, c)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "PROFILE COVERAGE" in r.stdout and "third" in r.stdout
    # duplicate id across profiles
    c["required_profiles"] = ["default", "second"]
    write_json(cfg, c)
    d = json.loads(second.read_text())
    d["jobs"].append(job("s1", "dup"))
    write_json(second, d)
    r2 = run(VALIDATE, "--config", str(cfg))
    assert r2.returncode == 1 and "DUPLICATE IDS" in r2.stdout


def test_validator_protected_inactive_fails(tmp_path):
    root, cfg, default, *_ = make_fleet(tmp_path)
    d = json.loads(default.read_text())
    d["jobs"][0]["paused_at"] = "2026-12-01T00:00:00Z"
    write_json(default, d)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "PROTECTED" in r.stdout


def test_validator_capability_conflicts(tmp_path):
    root, cfg, default, second, caps, _ = make_fleet(tmp_path)
    base = json.loads(caps.read_text())

    # 1) agent manages a protected job
    bad = json.loads(json.dumps(base))
    bad["agents"][0]["managed_jobs"] = ["u1", "s1"]
    write_json(caps, bad)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "protected job" in r.stdout

    # 2) two owners of one ledger without shared_append
    bad = json.loads(json.dumps(base))
    bad["agents"][1]["owned_ledgers"].append("ledgers/PRIORITIES.md")
    write_json(caps, bad)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "single-writer conflict" in r.stdout

    # 3) shared write path, but shared_append entry without a reason
    bad = json.loads(json.dumps(base))
    bad["shared_append"] = {"ledgers/LOG.md": " "}
    write_json(caps, bad)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "shared_append entry without a reason" in r.stdout

    # 4) missing capability field
    bad = json.loads(json.dumps(base))
    del bad["agents"][0]["forbidden_actions"]
    write_json(caps, bad)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "missing field" in r.stdout

    # 5) unknown managed job
    bad = json.loads(json.dumps(base))
    bad["agents"][0]["managed_jobs"] = ["nope"]
    write_json(caps, bad)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "does not exist" in r.stdout

    write_json(caps, base)
    assert run(VALIDATE, "--config", str(cfg)).returncode == 0


# ---------------------------------------------------------- prompt contracts

def make_prompt_fixture(tmp_path):
    root = tmp_path / "pc"
    root.mkdir()
    jobs = root / "jobs.json"
    write_json(jobs, {"jobs": [job("s1", "staff")]})
    prompt = root / "prompt.md"
    prompt.write_text(
        "# staff\n\nCadence: 5x/day: 06:00, 10:00, 14:00, 18:00, 22:00\n\n"
        "## STRATEGY\nAnchor: docs/strategy.md (B11)\n\n## Bans\nNever publish.\n", encoding="utf-8")
    cfg = root / "contracts.json"
    write_json(cfg, {"jobs": {"default": "jobs.json"}, "contracts": [{
        "agent": "staff", "job_id": "s1", "prompt_file": "prompt.md",
        "schedule_patterns": ["5x/day: 06:00, 10:00, 14:00, 18:00, 22:00"],
        "forbidden_patterns": ["every 2 h"],
        "required_sections": ["STRATEGY", "Bans"],
        "must_mention": ["docs/strategy.md"],
    }]})
    return root, cfg, prompt


def test_prompt_contracts_pass_and_hash_pin(tmp_path):
    root, cfg, prompt = make_prompt_fixture(tmp_path)
    r = run(CONTRACTS, "--config", str(cfg))
    assert r.returncode == 0, r.stdout
    ph = run(CONTRACTS, "--config", str(cfg), "--print-hashes")
    hashes = json.loads(ph.stdout)
    h = hashes[str(prompt.resolve())]
    c = json.loads(cfg.read_text())
    c["contracts"][0]["sha256"] = h
    write_json(cfg, c)
    assert run(CONTRACTS, "--config", str(cfg)).returncode == 0
    # pin mismatch after editing the prompt
    prompt.write_text(prompt.read_text() + "\nnew line\n", encoding="utf-8")
    r2 = run(CONTRACTS, "--config", str(cfg))
    assert r2.returncode == 1 and "sha256 drift" in r2.stdout


def test_prompt_contracts_detect_forbidden_and_missing_sections(tmp_path):
    root, cfg, prompt = make_prompt_fixture(tmp_path)
    prompt.write_text(prompt.read_text().replace("## Bans", "## Rules") + "\nevery 2 h\n", encoding="utf-8")
    r = run(CONTRACTS, "--config", str(cfg))
    assert r.returncode == 1
    assert "forbidden pattern present" in r.stdout
    assert "required section missing: '## Bans'" in r.stdout
    # unknown job id
    c = json.loads(cfg.read_text())
    c["contracts"][0]["job_id"] = "nope"
    write_json(cfg, c)
    r2 = run(CONTRACTS, "--config", str(cfg))
    assert r2.returncode == 1 and "not found in the jobs manifest" in r2.stdout


# ------------------------------------------------------------- cron registry

def test_registry_snapshot_verify_and_log(tmp_path):
    root, cfg, default, second, *_ = make_fleet(tmp_path)
    reg = root / "registry.jsonl"
    snap = root / "snapshots.json"
    profs = ["--profiles", f"default={default}", "--profiles", f"second={second}"]
    r = run(REGISTRY, "snapshot", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 0 and "SNAPSHOT" in r.stdout
    r = run(REGISTRY, "verify", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout

    # unlogged change -> FAIL
    d = json.loads(default.read_text())
    d["jobs"][1]["prompt"] = "changed without logging"
    write_json(default, d)
    r = run(REGISTRY, "verify", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 1 and "changed without a registry event" in r.stdout

    # log the change -> PASS again
    r = run(REGISTRY, "log", "--registry", str(reg), "--snapshots", str(snap), *profs,
            "--profile", "default", "--job-id", "u1", "--actor", "staff", "--action", "prompt_update",
            "--reason", "test change", "--approval-ref", "D-1")
    assert r.returncode == 0 and "LOGGED" in r.stdout
    r = run(REGISTRY, "verify", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 0, r.stdout

    # new job without a create event -> FAIL
    d = json.loads(second.read_text())
    d["jobs"].append(job("new1", "new-job"))
    write_json(second, d)
    r = run(REGISTRY, "verify", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 1 and "new job with no create event" in r.stdout

    # malformed registry line -> FAIL
    with open(reg, "a", encoding="utf-8") as f:
        f.write("{broken json\n")
    r = run(REGISTRY, "verify", "--registry", str(reg), "--snapshots", str(snap), *profs)
    assert r.returncode == 1 and "invalid JSON" in r.stdout


# ------------------------------------------------------------------- scanner

def test_scanner_hits_in_prompt_and_script(tmp_path):
    root = tmp_path / "scan"
    (root / "scripts").mkdir(parents=True)
    secret_prompt = "use token ghp_" + "A" * 36
    (root / "scripts" / "helper.sh").write_text("export KEY=sk-" + "B" * 24 + "\n", encoding="utf-8")
    jobs = root / "jobs.json"
    write_json(jobs, {"jobs": [job("j1", "job-one", prompt=secret_prompt, script="helper.sh")]})
    r = run(SCANNER, "--jobs", str(jobs))
    assert r.returncode == 1
    assert "field=prompt" in r.stdout and "github_classic" in r.stdout
    assert "field=script:helper.sh" in r.stdout and "openai_sk" in r.stdout
    assert "A" * 20 not in r.stdout and "B" * 20 not in r.stdout  # values redacted
    assert "sha256:" in r.stdout


def test_scanner_missing_jobs_file_fails_by_default(tmp_path):
    missing = tmp_path / "nope.json"
    r = run(SCANNER, "--jobs", str(missing))
    assert r.returncode == 1 and "MISSING FILE" in r.stdout
    r2 = run(SCANNER, "--jobs", str(missing), "--allow-missing")
    assert r2.returncode == 0


# -------------------------------------------------------------- run metrics

def test_run_metrics_outcomes_and_overlaps(tmp_path):
    db = tmp_path / "executions.db"
    con = sqlite3.connect(db)
    con.execute("create table executions (job_id text, status text, started_at text, finished_at text, error text)")
    rows = [
        ("j1", "completed", "2026-12-20T10:00:00+00:00", "2026-12-20T10:00:00.200000+00:00", None),   # NOOP
        ("j1", "completed", "2026-12-20T11:00:00+00:00", "2026-12-20T11:05:00+00:00", None),           # SUCCESS
        ("j1", "failed", "2026-12-20T11:02:00+00:00", "2026-12-20T11:06:00+00:00", "Fire claim ownership lost"),  # overlap + stale
        ("j1", "failed", "2026-12-20T12:00:00+00:00", "2026-12-20T12:01:00+00:00", "request timeout"),  # TIMEOUT
        ("j1", "failed", "2026-12-20T13:00:00+00:00", "2026-12-20T13:00:01+00:00", "boom"),           # FAILED
        ("j2", "completed", "2026-12-20T14:00:00+00:00", "2026-12-20T14:00:00.500000+00:00", None),   # NOOP
    ]
    con.executemany("insert into executions values (?,?,?,?,?)", rows)
    con.commit()
    con.close()
    out_json = tmp_path / "metrics.json"
    r = run(METRICS, "--db", str(db), "--days", "3650", "--json", str(out_json))
    assert r.returncode == 0, r.stderr
    m = json.loads(out_json.read_text())
    j1 = m["jobs"]["j1"]
    assert j1["runs"] == 5
    assert j1["outcomes"]["NOOP_SILENT"] == 1
    assert j1["outcomes"]["SUCCESS"] == 1
    assert j1["outcomes"]["STALE_RESULT_DISCARDED"] == 1
    assert j1["outcomes"]["TIMEOUT"] == 1
    assert j1["outcomes"]["FAILED"] == 1
    assert j1["overlaps"] == 1
    assert m["jobs"]["j2"]["overlaps"] == 0


# ----------------------------------------------------------- ledger_write

LEDGER = HERE / "ledger_write.py"


def test_ledger_write_roundtrip_and_restore(tmp_path):
    led = tmp_path / "ledger.md"
    reg = tmp_path / "registry.jsonl"
    bdir = tmp_path / "backups"
    v1 = tmp_path / "v1.md"; v2 = tmp_path / "v2.md"
    v1.write_text("# plan\nv1\n", encoding="utf-8")
    v2.write_text("# plan\nv2\n", encoding="utf-8")
    r1 = run(LEDGER, "write", "--path", str(led), "--content-file", str(v1), "--registry", str(reg),
             "--backup-dir", str(bdir), "--actor", "curator", "--reason", "init", "--revision", "r1")
    assert r1.returncode == 0, r1.stdout
    assert led.read_text() == "# plan\nv1\n"
    r2 = run(LEDGER, "write", "--path", str(led), "--content-file", str(v2), "--registry", str(reg),
             "--backup-dir", str(bdir), "--actor", "curator", "--reason", "weekly", "--revision", "r2")
    assert r2.returncode == 0
    assert led.read_text() == "# plan\nv2\n"
    v = run(LEDGER, "verify", "--path", str(led), "--registry", str(reg))
    assert v.returncode == 0 and "PASS" in v.stdout
    hist = run(LEDGER, "history", "--path", str(led), "--registry", str(reg))
    assert "r1" in hist.stdout and "r2" in hist.stdout
    # restore to r1
    rr = run(LEDGER, "restore", "--path", str(led), "--to", "r1", "--registry", str(reg),
             "--backup-dir", str(bdir), "--actor", "owner", "--reason", "rollback")
    assert rr.returncode == 0, rr.stdout
    assert led.read_text() == "# plan\nv1\n"
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 0
    # restore to an unknown hash fails and leaves the file untouched
    bad = run(LEDGER, "restore", "--path", str(led), "--to", "sha256:" + "0" * 64, "--registry", str(reg),
              "--backup-dir", str(bdir), "--actor", "owner", "--reason", "bad")
    assert bad.returncode == 1
    assert led.read_text() == "# plan\nv1\n"


def test_ledger_write_validation_and_concurrency(tmp_path):
    led = tmp_path / "ledger.md"
    reg = tmp_path / "registry.jsonl"
    led.write_text("original\n", encoding="utf-8")
    empty = tmp_path / "empty.md"; empty.write_text("", encoding="utf-8")
    # empty content refused, file untouched
    r = run(LEDGER, "write", "--path", str(led), "--registry", str(reg), "--actor", "a", "--reason", "x",
            "--content-file", str(empty))
    assert r.returncode == 1 and led.read_text() == "original\n"
    # tamper detection
    r = run(LEDGER, "write", "--path", str(led), "--registry", str(reg), "--actor", "a", "--reason", "x",
            "--content-file", str(empty), "--allow-empty")
    assert r.returncode == 0
    led.write_text("manual edit outside the tool\n", encoding="utf-8")
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 1
    # concurrent writers serialize: final file is exactly one of the payloads, 4 registry events
    payloads = []
    for i in range(4):
        f = tmp_path / f"p{i}.md"; f.write_text(f"payload-{i}\n" * 50, encoding="utf-8"); payloads.append(str(f))
    env_base = os.environ.copy()
    procs = [subprocess.Popen([sys.executable, str(LEDGER), "write", "--path", str(led), "--registry", str(reg),
                               "--actor", "w", "--reason", "race", "--content-file", f],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_base) for f in payloads]
    for pr in procs:
        pr.communicate(timeout=60)
    final = led.read_text()
    assert any(final == f"payload-{i}\n" * 50 for i in range(4)), final[:80]
    assert len(reg.read_text().strip().splitlines()) == 5


def test_validator_recursion_whitelist(tmp_path):
    root, cfg, default, second, caps, gate = make_fleet(tmp_path)
    d = json.loads(default.read_text())
    d["jobs"][1]["prompt"] = "You may run: /opt/hermes/bin/hermes cron create '0 9 * * *' ..."
    write_json(default, d)
    c = json.loads(cfg.read_text())
    c["cron_creators_allowed"] = []
    write_json(cfg, c)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "NO-RECURSION" in r.stdout and "u1" in r.stdout
    c["cron_creators_allowed"] = ["u1"]
    write_json(cfg, c)
    r2 = run(VALIDATE, "--config", str(cfg))
    assert r2.returncode == 0 and "NO-RECURSION" in r2.stdout, r2.stdout


def test_validator_recursion_fail_closed_and_reasons(tmp_path):
    root, cfg, *_ = make_fleet(tmp_path)
    c = json.loads(cfg.read_text())
    # missing config = FAIL (fail-closed)
    c.pop("cron_creators_allowed", None)
    c.pop("cron_creators_policy", None)
    write_json(cfg, c)
    r = run(VALIDATE, "--config", str(cfg))
    assert r.returncode == 1 and "NO-RECURSION" in r.stdout and "fail-closed" in r.stdout
    # explicit disable is the only way to skip
    c["cron_creators_policy"] = "disabled"
    write_json(cfg, c)
    r2 = run(VALIDATE, "--config", str(cfg))
    assert r2.returncode == 0 and "explicitly disabled" in r2.stdout, r2.stdout
    # dict whitelist requires non-empty reasons
    c.pop("cron_creators_policy", None)
    c["cron_creators_allowed"] = {"s1": "  "}
    write_json(cfg, c)
    r3 = run(VALIDATE, "--config", str(cfg))
    assert r3.returncode == 1 and "has no reason" in r3.stdout


def test_ledger_write_crash_failpoints_and_recover(tmp_path):
    led = tmp_path / "ledger.md"; reg = tmp_path / "registry.jsonl"; bdir = tmp_path / "backups"
    v1 = tmp_path / "v1.md"; v2 = tmp_path / "v2.md"
    v1.write_text("v1\n"); v2.write_text("v2\n")
    assert run(LEDGER, "write", "--path", str(led), "--content-file", str(v1), "--registry", str(reg),
               "--backup-dir", str(bdir), "--actor", "a", "--reason", "init", "--revision", "r1").returncode == 0
    # expected-sha guard: wrong hash refuses, right hash allows
    wrong = run(LEDGER, "write", "--path", str(led), "--content-file", str(v2), "--registry", str(reg),
                "--backup-dir", str(bdir), "--actor", "a", "--reason", "x",
                "--expected-sha256", "sha256:" + "0" * 64)
    assert wrong.returncode == 1 and led.read_text() == "v1\n"
    cur_sha = "sha256:" + hashlib.sha256(b"v1\n").hexdigest()
    assert run(LEDGER, "write", "--path", str(led), "--content-file", str(v2), "--registry", str(reg),
               "--backup-dir", str(bdir), "--actor", "a", "--reason", "x",
               "--expected-sha256", cur_sha, "--revision", "r2").returncode == 0
    assert led.read_text() == "v2\n"
    # crash after replace, before registry: file=new, registry behind -> verify FAIL -> recover restores registered v1
    env = os.environ.copy(); env["LEDGER_WRITE_FAILPOINT"] = "after_replace"
    crash = subprocess.run([sys.executable, str(LEDGER), "write", "--path", str(led), "--content-file", str(v1),
                            "--registry", str(reg), "--backup-dir", str(bdir), "--actor", "a", "--reason", "crash"],
                           capture_output=True, text=True, env=env)
    assert crash.returncode == 70
    assert led.read_text() == "v1\n"  # replace happened
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 1
    rec = run(LEDGER, "recover", "--path", str(led), "--registry", str(reg), "--backup-dir", str(bdir),
              "--actor", "a", "--reason", "crash recovery")
    assert rec.returncode == 0, rec.stdout
    assert led.read_text() == "v2\n"  # restored last registered state
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 0
    # crash after backup: target and registry unchanged
    env["LEDGER_WRITE_FAILPOINT"] = "after_backup"
    crash2 = subprocess.run([sys.executable, str(LEDGER), "write", "--path", str(led), "--content-file", str(v1),
                             "--registry", str(reg), "--backup-dir", str(bdir), "--actor", "a", "--reason", "crash"],
                            capture_output=True, text=True, env=env)
    assert crash2.returncode == 70 and led.read_text() == "v2\n"
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 0
    # crash after tmp fsync (before replace): target unchanged, leftover tmp ignored
    env["LEDGER_WRITE_FAILPOINT"] = "after_tmp_fsync"
    crash3 = subprocess.run([sys.executable, str(LEDGER), "write", "--path", str(led), "--content-file", str(v1),
                             "--registry", str(reg), "--backup-dir", str(bdir), "--actor", "a", "--reason", "crash"],
                            capture_output=True, text=True, env=env)
    assert crash3.returncode == 70 and led.read_text() == "v2\n"
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 0
    # crash before registry (after replace): recover restores registered state
    env["LEDGER_WRITE_FAILPOINT"] = "before_registry"
    crash4 = subprocess.run([sys.executable, str(LEDGER), "write", "--path", str(led), "--content-file", str(v1),
                             "--registry", str(reg), "--backup-dir", str(bdir), "--actor", "a", "--reason", "crash"],
                            capture_output=True, text=True, env=env)
    assert crash4.returncode == 70 and led.read_text() == "v1\n"
    assert run(LEDGER, "recover", "--path", str(led), "--registry", str(reg), "--backup-dir", str(bdir),
               "--actor", "a", "--reason", "rec").returncode == 0
    assert led.read_text() == "v2\n"
    # crash after registry: fully consistent
    env["LEDGER_WRITE_FAILPOINT"] = "after_registry"
    crash5 = subprocess.run([sys.executable, str(LEDGER), "write", "--path", str(led), "--content-file", str(v1),
                             "--registry", str(reg), "--backup-dir", str(bdir), "--actor", "a", "--reason", "crash",
                             "--revision", "r3"], capture_output=True, text=True, env=env)
    assert crash5.returncode == 70 and led.read_text() == "v1\n"
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 0
    # corrupt registry line -> verify FAIL
    with open(reg, "a", encoding="utf-8") as f: f.write("{broken\n")
    assert run(LEDGER, "verify", "--path", str(led), "--registry", str(reg)).returncode == 1
