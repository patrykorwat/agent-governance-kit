#!/usr/bin/env python3
"""Validator for job-cap / protected-job guardrails (agent-governance kit).

Reads a JSON config (default: examples/governance.example.json) pointing at one or
more jobs.json files and checks:

  1. CAP: active campaign jobs <= cap (default 12).
  2. PROTECTED: each protected job exists and is active (enabled and not paused).
  3. GATE (optional): every configured gate copy exists and all copies have the
     same sha256 (guards against drift between script directories).
  4. INFO: active jobs outside the cap (utility / domain / unclassified) for review.

Campaign classification is deterministic: job id in `protected`, or its prompt
matches `campaign_prompt_regex`; profiles listed in `domain_profiles` are domain
jobs and sit outside the cap; ids in `utility` are utility jobs.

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


def active(job):
    return bool(job.get("enabled")) and not job.get("paused_at")


def load_jobs(jobs_map, base_dir):
    entries = []
    for profile, rel in jobs_map.items():
        p = pathlib.Path(rel)
        if not p.is_absolute():
            p = base_dir / p
        if not p.exists():
            entries.append({"profile": profile, "file": str(p), "missing": True})
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        arr = data.get("jobs", []) if isinstance(data, dict) else data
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validator for cap / protected jobs / gate copies")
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
    domain_profiles = set(cfg.get("domain_profiles", []) or [])
    gate_paths = cfg.get("gate_paths", []) or []
    campaign_rx = re.compile(cfg.get("campaign_prompt_regex") or r"IMPOSSIBLE_NO_MATCH")

    def classify(job, profile):
        jid = job.get("id") or ""
        if jid in protected:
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
    ok = True

    for e in entries:
        if e["missing"]:
            out.append(f"[FAIL] missing jobs.json: {e['file']}")
            ok = False

    by_id = {}
    counts = {"campaign": 0, "utility": 0, "unclassified": 0, "domain": 0}
    active_by_profile = {}
    for e in entries:
        if e["missing"]:
            continue
        j = e["job"]
        by_id[j.get("id")] = (e["profile"], j)
        if not active(j):
            continue
        active_by_profile[e["profile"]] = active_by_profile.get(e["profile"], 0) + 1
        counts[classify(j, e["profile"])] += 1

    cap_ok = counts["campaign"] <= cap
    out.append(f"[{'PASS' if cap_ok else 'FAIL'}] CAP: active campaign jobs = {counts['campaign']} / {cap}")
    ok = ok and cap_ok

    out.append("  Active campaign jobs:")
    for e in entries:
        if e["missing"] or not active(e["job"]) or classify(e["job"], e["profile"]) != "campaign":
            continue
        j = e["job"]
        out.append(f"    - {j.get('id')} {j.get('name')} [{e['profile']}]")

    for pid, pname in protected.items():
        if pid not in by_id:
            out.append(f"[FAIL] PROTECTED: missing job {pname} ({pid})")
            ok = False
            continue
        prof, j = by_id[pid]
        jok = active(j)
        out.append(f"[{'PASS' if jok else 'FAIL'}] PROTECTED: {pname} ({pid}) exists, profile={prof}, active={jok}")
        ok = ok and jok

    if gate_paths:
        gate_ok, grows, hashes = check_gate(gate_paths, base_dir)
        out.append(f"[{'PASS' if gate_ok else 'FAIL'}] GATE: {len(gate_paths)} copies exist and share one sha256"
                   f" ({hashes[0][:16] + '…' if hashes else 'none'})")
        for gp, h, st in grows:
            out.append(f"    - {st} {gp} {h[:16] + '…' if h else ''}")
        ok = ok and gate_ok
    else:
        out.append("[SKIP] GATE: no gate_paths configured")

    out.append(f"  INFO: outside the cap — utility={counts['utility']}, domain={counts['domain']}, "
               f"unclassified={counts['unclassified']}")
    for e in entries:
        if e["missing"] or not active(e["job"]):
            continue
        c = classify(e["job"], e["profile"])
        if c in ("utility", "unclassified"):
            j = e["job"]
            out.append(f"    - {c}: {j.get('id')} {j.get('name')} [{e['profile']}]")

    out.append("")
    out.append("RESULT: " + ("PASS — CAP and protected jobs match the guardrails" if ok else "FAIL — see above"))
    report = "\n".join(out)
    print(report)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(report + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps({
            "ok": ok,
            "cap": {"limit": cap, "active_campaign": counts["campaign"], "pass": cap_ok},
            "profiles": active_by_profile,
            "protected": {pid: {"name": n, "present": pid in by_id,
                                "active": active(by_id[pid][1]) if pid in by_id else False}
                          for pid, n in protected.items()},
            "gate": ({"pass": gate_ok, "copies": [{"path": g, "sha256": h, "status": s} for g, h, s in grows]}
                     if gate_paths else {"skipped": True}),
            "counts": counts,
        }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
