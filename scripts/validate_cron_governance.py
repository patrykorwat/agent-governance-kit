#!/usr/bin/env python3
"""Validator for cron governance (agent-governance kit v2).

Reads a JSON config (default: examples/governance.example.json) pointing at one or
more jobs.json files and checks:

  1. PROFILE COVERAGE: every configured profile file loads; `required_profiles` all present.
  2. CAP: active campaign jobs <= cap (config parameter, not a universal rule).
  3. PROTECTED: each protected job exists and is active (enabled and not paused).
  4. JOB INVENTORY: classification is explicit — with `strict_classification: true`
     any unclassified job is a FAIL unless listed in `exemptions` with a reason.
  5. DUPLICATE IDS: no job id collisions across profiles.
  6. AUTHORITY (optional `capabilities`): agent capability contracts —
     managed_jobs exist, never include protected jobs, required fields present,
     owned_ledgers/write_paths have a single writer unless in `shared_append` with a reason.
  7. SCHEDULE DRIFT (optional `expected_schedules`): actual job schedule == manifest.
  8. GATE (optional): every configured gate copy exists and all copies share one sha256.

Campaign classification is deterministic: job id in `protected`/`campaign_ids`, or its
prompt matches `campaign_prompt_regex`; profiles in `domain_profiles` are domain jobs;
ids in `utility` are utility jobs.

Exit 0 when every check passes, 1 otherwise.

Usage:
  python3 validate_cron_governance.py --config examples/governance.example.json
  python3 validate_cron_governance.py --config my.json --text out.txt --json out.json
"""
import argparse
import hashlib
import json
import pathlib
import re
import sys

CAP_FIELDS = (
    "agent_id", "owner", "read_paths", "write_paths", "owned_ledgers",
    "allowed_actions", "forbidden_actions", "approval_required",
    "managed_jobs", "protected_jobs",
)


def active(job):
    return bool(job.get("enabled")) and not job.get("paused_at")


def norm_sched(job):
    s = job.get("schedule") or {}
    kind = s.get("kind")
    if kind == "interval":
        try:
            return {"kind": "interval", "minutes": int(s.get("minutes"))}
        except Exception:
            return {"kind": "interval", "minutes": None}
    if kind == "cron":
        expr = s.get("expr") or s.get("cron") or s.get("display") or ""
        return {"kind": "cron", "expr": re.sub(r"\s+", " ", str(expr).strip())}
    return {"kind": kind, "raw": s}


def load_jobs(jobs_map, base_dir):
    entries = []
    for profile, rel in jobs_map.items():
        p = pathlib.Path(rel)
        if not p.is_absolute():
            p = base_dir / p
        if not p.exists():
            entries.append({"profile": profile, "file": str(p), "missing": True})
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            entries.append({"profile": profile, "file": str(p), "missing": True, "error": str(exc)})
            continue
        arr = data.get("jobs", []) if isinstance(data, dict) else data
        if not arr:
            entries.append({"profile": profile, "file": str(p), "missing": False, "empty": True})
        for j in arr:
            entries.append({"profile": profile, "file": str(p), "missing": False, "job": j})
    return entries


def check_gate(gate_paths, base_dir):
    rows = []
    hashes = []
    for rel in gate_paths:
        p = pathlib.Path(rel)
        if not p.is_absolute():
            p = base_dir / p
        if not p.exists():
            rows.append((rel, None, "MISSING"))
            continue
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        hashes.append(h)
        rows.append((rel, h, "OK"))
    ok = len(hashes) == len(gate_paths) and len(set(hashes)) == 1
    return ok, rows, hashes


def check_capabilities(cfg, base_dir, by_id, protected_ids):
    """Returns (ok, lines, details). Missing `capabilities` -> skipped."""
    cap_rel = cfg.get("capabilities")
    if not cap_rel:
        return True, ["[SKIP] AUTHORITY: no capabilities manifest configured"], {"skipped": True}
    cap_path = pathlib.Path(cap_rel)
    if not cap_path.is_absolute():
        cap_path = base_dir / cap_path
    lines, fails = [], []
    if not cap_path.exists():
        return False, [f"[FAIL] AUTHORITY: capabilities manifest missing: {cap_path}"], {"missing": True}
    try:
        doc = json.loads(cap_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, [f"[FAIL] AUTHORITY: capabilities manifest unreadable: {exc}"], {"error": str(exc)}

    agents = doc.get("agents", []) if isinstance(doc, dict) else []
    shared = doc.get("shared_append", {}) or {}
    if not isinstance(agents, list) or not agents:
        fails.append("capabilities manifest has no agents")

    for path, reason in shared.items():
        if not isinstance(reason, str) or not reason.strip():
            fails.append(f"shared_append entry without a reason: {path}")

    seen_ids = set()
    ledger_owners, write_owners = {}, {}
    details = {"agents": len(agents), "shared_append": len(shared)}
    for a in agents:
        aid = a.get("agent_id")
        for f in CAP_FIELDS:
            if f not in a:
                fails.append(f"agent {aid or '?'}: missing field `{f}`")
        if aid in seen_ids:
            fails.append(f"duplicate agent_id: {aid}")
        seen_ids.add(aid)
        managed = a.get("managed_jobs") or []
        own_protected = set(a.get("protected_jobs") or [])
        for jid in managed:
            if jid not in by_id:
                fails.append(f"agent {aid}: managed job {jid} does not exist in the fleet inventory")
            if jid in protected_ids:
                fails.append(f"agent {aid}: managed job {jid} is a protected job (owner-only)")
            if jid in own_protected:
                fails.append(f"agent {aid}: managed job {jid} is listed in its own protected_jobs")
        for p in a.get("owned_ledgers") or []:
            ledger_owners.setdefault(p, []).append(aid)
        for p in a.get("write_paths") or []:
            write_owners.setdefault(p, []).append(aid)
        for p in a.get("read_paths") or []:
            if p in (a.get("owned_ledgers") or []):
                continue

    for label, owners_map in (("ledger", ledger_owners), ("write_path", write_owners)):
        for p, owners in owners_map.items():
            if len(set(owners)) > 1 and p not in shared:
                fails.append(f"single-writer conflict on {label} {p}: written by {sorted(set(owners))}"
                             f" (declare it in shared_append with a reason or fix ownership)")

    ok = not fails
    lines.append(f"[{'PASS' if ok else 'FAIL'}] AUTHORITY: capability contracts — "
                 f"{len(agents)} agents, {len(ledger_owners)} owned ledgers, {len(shared)} shared_append")
    for f in fails:
        lines.append(f"    FAIL: {f}")
    details["failures"] = fails
    return ok, lines, details


def check_recursion(cfg, entries):
    """NO-RECURSION POLICY (fail-closed).

    Jobs whose prompt/script can create/modify cron jobs must be whitelisted with a reason:
      "cron_creators_allowed": {"<job_id>": "<why this job may mutate cron jobs>"}
    A plain list of ids is accepted for backward compatibility (reason warning is reported as FAIL
    only in strict mode via `cron_creators_require_reason: true`).
    Missing configuration is a FAIL unless the policy is explicitly disabled:
      "cron_creators_policy": "disabled"
    This is a static check (prompt/script surface) — runtime enforcement still requires permission
    control on the cron-mutating interface.
    """
    if (cfg.get("cron_creators_policy") or "").lower() == "disabled":
        return True, ["[SKIP] NO-RECURSION: policy explicitly disabled (cron_creators_policy=disabled)"], {"disabled": True}
    if "cron_creators_allowed" not in cfg:
        return False, ["[FAIL] NO-RECURSION: missing `cron_creators_allowed` — fail-closed "
                       "(configure a whitelist with reasons, or set cron_creators_policy=disabled explicitly)"], {"missing_config": True}
    raw = cfg.get("cron_creators_allowed")
    strict_reason = bool(cfg.get("cron_creators_require_reason", False))
    if isinstance(raw, dict):
        allowed = {str(k): str(v or "").strip() for k, v in raw.items()}
        require_reason = True
    else:
        allowed = {str(x): "" for x in (raw or [])}
        require_reason = strict_reason
    rx = re.compile(cfg.get("cron_mutation_regex") or
                    r"(?i)(hermes\s+cron\s+(?:create|edit|remove|pause|resume|delete)|cron\s+(?:create|remove|delete|pause|resume)\b)")
    violations = []
    for jid, reason in allowed.items():
        if require_reason and not reason:
            violations.append(f"whitelisted job {jid} has no reason in cron_creators_allowed")
    for e in entries:
        if e["missing"] or "job" not in e:
            continue
        j = e["job"]
        text = (j.get("prompt") or "") + "\n" + (j.get("script") or "")
        if rx.search(text) and (j.get("id") not in allowed):
            violations.append(f"job {j.get('id')} ({j.get('name')}) can mutate cron jobs but is not in cron_creators_allowed")
    ok = not violations
    lines = [f"[{'PASS' if ok else 'FAIL'}] NO-RECURSION: {len(allowed)} whitelisted cron-capable job(s), {len(violations)} violation(s)"]
    for v in violations:
        lines.append(f"    FAIL: {v}")
    return ok, lines, {"allowed": allowed, "violations": violations, "fail_closed": True}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validator for cron governance (cap / protected / authority / drift / gate)")
    ap.add_argument("--config", default=str(pathlib.Path(__file__).resolve().parent.parent / "examples" / "governance.example.json"),
                    help="JSON config path")
    ap.add_argument("--json", dest="json_out", help="write JSON result")
    ap.add_argument("--text", dest="text_out", help="write text report")
    args = ap.parse_args(argv)

    config_path = pathlib.Path(args.config).resolve()
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    base_dir = config_path.parent

    cap = int(cfg.get("cap", 12))
    protected = cfg.get("protected", {}) or {}
    utility = cfg.get("utility", {}) or {}
    campaign_ids = set(cfg.get("campaign_ids", []) or [])
    domain_profiles = set(cfg.get("domain_profiles", []) or [])
    gate_paths = cfg.get("gate_paths", []) or []
    gate_sha = cfg.get("gate_sha256")
    strict = bool(cfg.get("strict_classification", False))
    exemptions = cfg.get("exemptions", {}) or {}
    expected_schedules = cfg.get("expected_schedules", {}) or {}
    required_profiles = cfg.get("required_profiles", []) or []
    campaign_rx = re.compile(cfg.get("campaign_prompt_regex") or r"IMPOSSIBLE_NO_MATCH")

    def classify(job, profile):
        jid = job.get("id") or ""
        if jid in protected or jid in campaign_ids:
            return "campaign"
        if profile in domain_profiles:
            return "domain"
        if jid in utility:
            return "utility"
        if campaign_rx.search(job.get("prompt") or ""):
            return "campaign"
        return "unclassified"

    entries = load_jobs(cfg.get("jobs", {}), base_dir)
    out = []
    failures = []
    ok = True

    # 1) profile coverage
    loaded_profiles = {e["profile"] for e in entries if not e["missing"]}
    missing = [e for e in entries if e["missing"]]
    for e in missing:
        msg = f"PROFILE COVERAGE: missing/unreadable jobs.json for profile `{e['profile']}`: {e['file']}"
        failures.append(msg)
    req_missing = [p for p in required_profiles if p not in loaded_profiles]
    prof_ok = not missing and not req_missing
    out.append(f"[{'PASS' if prof_ok else 'FAIL'}] PROFILE COVERAGE: {len(loaded_profiles)}/{len(cfg.get('jobs', {}))} profiles loaded"
               + (f"; required missing: {req_missing}" if req_missing else ""))
    for e in missing:
        out.append(f"    FAIL: {e['file']}")
    for p in req_missing:
        out.append(f"    FAIL: required profile `{p}` not present in jobs map")
    ok = ok and prof_ok

    by_id = {}
    dup_ids = []
    counts = {"campaign": 0, "utility": 0, "unclassified": 0, "domain": 0}
    active_by_profile = {}
    for e in entries:
        if e["missing"]:
            continue
        for j in ([e["job"]] if "job" in e else []):
            jid = j.get("id")
            if jid in by_id:
                dup_ids.append((jid, by_id[jid][0], e["profile"]))
            by_id[jid] = (e["profile"], j)
            if not active(j):
                continue
            active_by_profile[e["profile"]] = active_by_profile.get(e["profile"], 0) + 1
            counts[classify(j, e["profile"])] += 1

    dup_ok = not dup_ids
    out.append(f"[{'PASS' if dup_ok else 'FAIL'}] DUPLICATE IDS: {len(dup_ids)} collision(s) across profiles")
    for jid, pa, pb in dup_ids:
        out.append(f"    FAIL: job id {jid} appears in `{pa}` and `{pb}`")
    ok = ok and dup_ok

    cap_ok = counts["campaign"] <= cap
    out.append(f"[{'PASS' if cap_ok else 'FAIL'}] CAP: active campaign jobs = {counts['campaign']} / {cap}")
    ok = ok and cap_ok

    out.append("  Active campaign jobs:")
    for e in entries:
        if e["missing"] or "job" not in e or not active(e["job"]) or classify(e["job"], e["profile"]) != "campaign":
            continue
        j = e["job"]
        out.append(f"    - {j.get('id')} {j.get('name')} [{e['profile']}]")

    # inventory / classification strictness
    unclassified_all = []
    for e in entries:
        if e["missing"] or "job" not in e:
            continue
        if classify(e["job"], e["profile"]) == "unclassified":
            unclassified_all.append((e["job"].get("id"), e["job"].get("name"), e["profile"], active(e["job"])))
    unexempt = []
    for jid, name, prof, act in unclassified_all:
        if jid in exemptions and str(exemptions[jid]).strip():
            continue
        unexempt.append((jid, name, prof, act))
    inv_ok = (not strict) or not unexempt
    out.append(f"[{'PASS' if inv_ok else 'FAIL'}] JOB INVENTORY: unclassified active jobs = "
               f"{sum(1 for x in unclassified_all if x[3])} (all={len(unclassified_all)}), strict={strict}, "
               f"unexempt={len(unexempt)}")
    for jid, name, prof, act in unclassified_all:
        ex = exemptions.get(jid)
        out.append(f"    - unclassified: {jid} {name} [{prof}] active={act}"
                   + (f" — exempt: {ex}" if ex and str(ex).strip() else ""))
    for jid, name, prof, act in unexempt:
        if strict:
            out.append(f"    FAIL: {jid} {name} [{prof}] has no explicit classification (add to protected/campaign_ids/"
                       f"utility/exemptions with a reason)")
    ok = ok and inv_ok

    for pid, pname in protected.items():
        if pid not in by_id:
            out.append(f"[FAIL] PROTECTED: missing job {pname} ({pid})")
            failures.append(f"protected job missing: {pname} ({pid})")
            ok = False
            continue
        prof, j = by_id[pid]
        jok = active(j)
        out.append(f"[{'PASS' if jok else 'FAIL'}] PROTECTED: {pname} ({pid}) exists, profile={prof}, active={jok}")
        if not jok:
            failures.append(f"protected job not active: {pname} ({pid})")
        ok = ok and jok

    # schedule drift
    if expected_schedules:
        drift = []
        for jid, exp in expected_schedules.items():
            if jid not in by_id:
                drift.append(f"{jid}: expected schedule but job not found")
                continue
            prof, j = by_id[jid]
            got = norm_sched(j)
            want = exp if isinstance(exp, dict) and "kind" in exp else norm_sched({"schedule": exp})
            if got != want:
                drift.append(f"{jid} ({j.get('name')}): actual {got} != expected {want}")
        drift_ok = not drift
        out.append(f"[{'PASS' if drift_ok else 'FAIL'}] SCHEDULE DRIFT: {len(expected_schedules)} pinned schedules, {len(drift)} drift")
        for d in drift:
            out.append(f"    FAIL: {d}")
        ok = ok and drift_ok
    else:
        out.append("[SKIP] SCHEDULE DRIFT: no expected_schedules configured")

    # authority / capabilities
    cap_ok2, cap_lines, cap_details = check_capabilities(cfg, base_dir, by_id, set(protected.keys()))
    out.extend(cap_lines)
    ok = ok and cap_ok2

    # no-recursion policy (prompts/scripts that can mutate cron jobs must be whitelisted)
    rec_ok, rec_lines, rec_details = check_recursion(cfg, entries)
    out.extend(rec_lines)
    ok = ok and rec_ok

    if gate_paths:
        gate_ok, grows, hashes = check_gate(gate_paths, base_dir)
        if gate_sha and hashes and hashes[0] != gate_sha:
            gate_ok = False
        out.append(f"[{'PASS' if gate_ok else 'FAIL'}] GATE: {len(gate_paths)} copies exist and share one sha256"
                   f" ({hashes[0][:16] + '…' if hashes else 'none'})")
        for gp, h, st in grows:
            out.append(f"    - {st} {gp} {h[:16] + '…' if h else ''}")
        if gate_sha and hashes and hashes[0] != gate_sha:
            out.append(f"    FAIL: pinned gate_sha256 {gate_sha[:16]}… differs from actual copies")
        ok = ok and gate_ok
    else:
        out.append("[SKIP] GATE: no gate_paths configured")
        gate_ok, grows, hashes = True, [], []

    out.append(f"  INFO: outside the cap — utility={counts['utility']}, domain={counts['domain']}, "
               f"unclassified={counts['unclassified']}")
    for e in entries:
        if e["missing"] or "job" not in e or not active(e["job"]):
            continue
        c = classify(e["job"], e["profile"])
        if c in ("utility", "unclassified"):
            j = e["job"]
            out.append(f"    - {c}: {j.get('id')} {j.get('name')} [{e['profile']}]")

    out.append("")
    out.append("RESULT: " + ("PASS — cron governance checks match the guardrails" if ok else "FAIL — see above"))
    report = "\n".join(out)
    print(report)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(report + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps({
            "ok": ok,
            "profiles": active_by_profile,
            "loaded_profiles": sorted(loaded_profiles),
            "missing_profiles": [e["profile"] for e in missing],
            "duplicates": dup_ids,
            "cap": {"limit": cap, "active_campaign": counts["campaign"], "pass": cap_ok},
            "classification": {"strict": strict, "counts": counts,
                               "unclassified": [{"id": a, "name": b, "profile": c, "active": d} for a, b, c, d in unclassified_all],
                               "unexempt": [a for a, _, _, _ in unexempt]},
            "protected": {pid: {"name": n, "present": pid in by_id,
                                "active": active(by_id[pid][1]) if pid in by_id else False}
                          for pid, n in protected.items()},
            "schedule_drift": {"configured": len(expected_schedules), "pinned": bool(expected_schedules)},
            "authority": cap_details,
            "recursion": rec_details,
            "gate": ({"pass": gate_ok, "copies": [{"path": g, "sha256": h, "status": s} for g, h, s in grows]}
                     if gate_paths else {"skipped": True}),
            "counts": counts,
        }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
