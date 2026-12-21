#!/usr/bin/env python3
"""Prompt contract validator (agent-governance kit v2).

A prompt states intent; this script checks that the prompt text still matches the
fleet manifest (schedule, required sections, strategy anchors, prompt hash) and that
the job it belongs to actually exists. Catches drift like "prompt says every 2 h,
cron ticks every 30 min" or "strategy file path dropped from the prompt".

Config (--config, default examples/prompt-contracts.example.json):

{
  "jobs": {"default": "jobs.example.json"},
  "contracts": [
    {
      "agent": "staff",
      "job_id": "aaa111222333",
      "prompt_file": "prompts/staff.md",
      "schedule_patterns": ["5x/day"],          # plain substrings that MUST be present
      "forbidden_patterns": ["every 2 h"],      # plain substrings that MUST be absent
      "required_sections": ["STRATEGY", "Ban"],# "## <name>" headings that MUST exist
      "must_mention": ["docs/strategy.md"],    # plain substrings that MUST be present
      "sha256": "…"                             # optional: pin the prompt hash
    }
  ]
}

`--print-hashes` prints {"<prompt_file_abs>": "<sha256>"} for pasting into the config.

Exit 0 when every contract passes, 1 otherwise.

Usage:
  python3 validate_prompt_contracts.py --config examples/prompt-contracts.example.json
  python3 validate_prompt_contracts.py --config fleet.json --json out.json --text out.txt
  python3 validate_prompt_contracts.py --config fleet.json --print-hashes
"""
import argparse
import hashlib
import json
import pathlib
import sys


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_job_ids(jobs_map, base_dir):
    ids, files, errors = {}, [], []
    for profile, rel in (jobs_map or {}).items():
        p = pathlib.Path(rel)
        if not p.is_absolute():
            p = base_dir / p
        if not p.exists():
            errors.append(f"missing jobs file for profile `{profile}`: {p}")
            continue
        files.append(str(p))
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"unreadable jobs file {p}: {exc}")
            continue
        arr = data.get("jobs", []) if isinstance(data, dict) else data
        for j in arr:
            ids[j.get("id")] = (profile, j.get("name"))
    return ids, files, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate prompt contracts against the job manifest")
    ap.add_argument("--config", default=str(pathlib.Path(__file__).resolve().parent.parent / "examples" / "prompt-contracts.example.json"))
    ap.add_argument("--json", dest="json_out")
    ap.add_argument("--text", dest="text_out")
    ap.add_argument("--print-hashes", action="store_true", help="print sha256 for every prompt_file and exit 0")
    args = ap.parse_args(argv)

    config_path = pathlib.Path(args.config).resolve()
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    base = config_path.parent
    contracts = cfg.get("contracts", []) or []

    def resolve(rel):
        p = pathlib.Path(rel)
        return p if p.is_absolute() else base / p

    if args.print_hashes:
        hashes = {}
        for c in contracts:
            pf = resolve(c["prompt_file"])
            if pf.exists():
                hashes[str(pf)] = sha256_text(pf.read_text(encoding="utf-8"))
        print(json.dumps(hashes, ensure_ascii=False, indent=2))
        return 0

    jobs_map = cfg.get("jobs", {})
    job_ids, job_files, load_errors = load_job_ids(jobs_map, base)
    lines, results, ok = [], [], (not load_errors)
    lines.append("PROMPT CONTRACTS — prompt text vs fleet manifest (agent-governance kit)")
    lines.append("")
    for e in load_errors:
        lines.append(f"[FAIL] JOBS: {e}")
    for c in contracts:
        agent = c.get("agent") or "?"
        jid = c.get("job_id") or ""
        pf = resolve(c["prompt_file"])
        problems = []
        if jid not in job_ids:
            problems.append(f"job_id {jid} not found in the jobs manifest")
        if not pf.exists():
            problems.append(f"prompt file missing: {pf}")
        text = pf.read_text(encoding="utf-8") if pf.exists() else ""
        for pat in c.get("schedule_patterns") or []:
            if pat not in text:
                problems.append(f"schedule pattern missing: {pat!r}")
        for pat in c.get("forbidden_patterns") or []:
            if pat in text:
                problems.append(f"forbidden pattern present: {pat!r}")
        for sec in c.get("required_sections") or []:
            heading = f"## {sec}"
            if heading not in text:
                problems.append(f"required section missing: {heading!r}")
        for needle in c.get("must_mention") or []:
            if needle not in text:
                problems.append(f"must-mention missing: {needle!r}")
        actual_hash = sha256_text(text) if pf.exists() else None
        if c.get("sha256") and actual_hash and c["sha256"] != actual_hash:
            problems.append(f"sha256 drift: manifest {c['sha256'][:12]}… != actual {actual_hash[:12]}…")
        status = "PASS" if not problems else "FAIL"
        ok = ok and not problems
        lines.append(f"[{status}] {agent} (job {jid}) — {c.get('prompt_file')}")
        lines.append(f"    sha256={actual_hash[:16] + '…' if actual_hash else 'n/a'}")
        for p in problems:
            lines.append(f"    FAIL: {p}")
        results.append({"agent": agent, "job_id": jid, "prompt_file": c["prompt_file"], "sha256": actual_hash,
                        "problems": problems, "ok": not problems})
    lines.append("")
    lines.append("RESULT: " + ("PASS — prompt contracts hold" if ok else "FAIL — see above"))
    report = "\n".join(lines)
    print(report)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(report + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps({
            "ok": ok, "contracts": len(contracts), "jobs_files": list(jobs_map.values()), "results": results,
        }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
