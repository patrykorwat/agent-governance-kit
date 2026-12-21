#!/usr/bin/env python3
"""Secret-pattern scanner for scheduled-job prompts (agent-governance kit).

Reads one or more jobs.json files (default: ~/.hermes/cron/jobs.json and
~/.hermes/profiles/*/cron/jobs.json), scans each job's `prompt` field for token/key
patterns (sk-, ghp_/github_pat_, glpat-, AKIA, AIza, xox*, hf_, contextual
PAT/token/api_key= assignments, and base64 blocks) and reports HITS.

SAFETY: the scanner NEVER prints a secret value — it reports the job, field,
line/column, pattern name, match length and an 8-character sha256 prefix.
Output: human-readable report + optional JSON. Exit 1 on hits (disable with
--no-fail), 0 when clean.

Usage:
  python3 scan_cron_secrets.py
  python3 scan_cron_secrets.py --jobs path/to/jobs.json --json out.json --text out.txt
  python3 scan_cron_secrets.py --all-fields
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import pathlib
import re
import sys

# Pattern tokens/keys. (id, description, regex)
PATTERNS = [
    ("openai_sk", "OpenAI-style key (sk-...)", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}")),
    ("github_classic", "GitHub classic PAT (ghp_/gho_/ghu_/ghs_/ghr_)",
     re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github_pat", "GitHub fine-grained PAT (github_pat_...)", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("gitlab_pat", "GitLab PAT (glpat-...)", re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}")),
    ("aws_access_key", "AWS access key (AKIA...)", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", "Google API key (AIza...)", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("slack_token", "Slack token (xox...)", re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}")),
    ("hf_token", "HuggingFace token (hf_...)", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("bearer_literal", "Literal Bearer header with a token",
     re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("secret_assignment", "PAT/token/api_key/secret/password = value assignment",
     re.compile(r"(?i)\b(?:pat|api[_-]?key|token|secret|password|passwd)\b\s*[=:]\s*[\"']?([A-Za-z0-9_\-./+]{16,})")),
]

B64_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=_-])")

PLACEHOLDER_PREFIXES = ("$", "{", "<", "(", "[", "env:", "ENV:")
PLACEHOLDER_WORDS = {"REDACTED", "PLACEHOLDER", "CHANGEME", "CHANGE_ME", "YOUR_TOKEN", "YOUR_KEY"}


def default_jobs_paths():
    hermes_home = pathlib.Path(os.environ.get("HERMES_HOME", str(pathlib.Path.home() / ".hermes")))
    paths = [hermes_home / "cron" / "jobs.json"]
    paths += sorted((hermes_home / "profiles").glob("*/cron/jobs.json"))
    return [str(p) for p in paths]


def _line_col(text, pos):
    line = text.count("\n", 0, pos) + 1
    last_nl = text.rfind("\n", 0, pos)
    return line, pos - last_nl


def _redact(value):
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:8]


def _is_placeholder(val):
    up = val.upper()
    if up.startswith(PLACEHOLDER_PREFIXES) or any(w in up for w in PLACEHOLDER_WORDS):
        return True
    if set(val) <= set("xX*.-_"):
        return True
    return False


def _base64_candidates(text):
    """Return (start, value) of blocks that look like base64 keys (not hex, decodes to text)."""
    out = []
    for m in B64_RE.finditer(text):
        s = m.group(0)
        if re.fullmatch(r"[0-9a-fA-F]+", s):
            continue  # hex (sha256/md5) — not a base64 key
        if _is_placeholder(s):
            continue
        padded = s + "=" * ((4 - len(s) % 4) % 4)
        try:
            dec = base64.b64decode(padded, validate=False)
        except Exception:
            continue
        if len(dec) < 24:
            continue
        printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in dec) / len(dec)
        if printable >= 0.9:
            out.append((m.start(), s))
    return out


def scan_text(text):
    """Return hits: list of dict(pattern, description, line, col, length, hash8)."""
    hits = []
    seen_spans = []

    def overlap(pos, end):
        return any(not (end <= a or pos >= b) for a, b in seen_spans)

    for pid, desc, rx in PATTERNS:
        for m in rx.finditer(text):
            grp = m.group(1) if m.groups() and m.group(1) else m.group(0)
            if pid == "secret_assignment" and _is_placeholder(grp):
                continue
            if overlap(m.start(), m.end()):
                continue
            seen_spans.append((m.start(), m.end()))
            line, col = _line_col(text, m.start())
            hits.append({
                "pattern": pid, "description": desc, "line": line, "col": col,
                "length": len(grp), "value": grp,
            })
    for pos, s in _base64_candidates(text):
        if overlap(pos, pos + len(s)):
            continue
        line, col = _line_col(text, pos)
        hits.append({
            "pattern": "base64_key", "description": "base64 block decoding to text (>=40 chars, key?)",
            "line": line, "col": col, "length": len(s), "value": s,
        })
    hits.sort(key=lambda h: (h["line"], h["col"]))
    for h in hits:
        h["hash8"] = _redact(h.pop("value"))
    return hits


def scan_jobs(jobs_path, all_fields=False):
    rows = []
    p = pathlib.Path(jobs_path)
    data = json.loads(p.read_text())
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    for j in jobs:
        fields = ["prompt"] if not all_fields else [
            k for k, v in j.items() if isinstance(v, str)
        ]
        for field in fields:
            val = j.get(field)
            if not isinstance(val, str) or not val:
                continue
            for h in scan_text(val):
                rows.append({
                    "profile_file": str(p),
                    "job_id": j.get("id"),
                    "job_name": j.get("name"),
                    "field": field,
                    "enabled": bool(j.get("enabled")),
                    "prompt_chars": len(val) if field == "prompt" else None,
                    **h,
                })
    return jobs, rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="Secret scanner for scheduled-job prompts (jobs.json)")
    ap.add_argument("--jobs", action="append", default=None,
                    help="job file path (repeatable; default: ~/.hermes/cron/jobs.json + profile jobs)")
    ap.add_argument("--all-fields", action="store_true",
                    help="scan all string fields of a job (default: only `prompt`)")
    ap.add_argument("--json", dest="json_out", help="write JSON result to file")
    ap.add_argument("--text", dest="text_out", help="write text report to file")
    ap.add_argument("--no-fail", action="store_true", help="exit 0 even when there are hits")
    args = ap.parse_args(argv)

    paths = args.jobs or default_jobs_paths()
    results = []
    totals = {"jobs": 0, "prompts": 0, "chars": 0, "hits": 0, "files": 0}
    lines = []
    lines.append("SCAN-SECRETS — secret scanner for scheduled-job prompts (agent-governance kit)")
    lines.append("")
    for jp in paths:
        p = pathlib.Path(jp)
        if not p.exists():
            lines.append(f"[MISSING FILE] {jp}")
            totals["files"] += 1
            continue
        jobs, rows = scan_jobs(jp, all_fields=args.all_fields)
        prompt_chars = sum(len(j.get("prompt") or "") for j in jobs)
        with_prompt = sum(1 for j in jobs if (j.get("prompt") or "").strip())
        totals["files"] += 1
        totals["jobs"] += len(jobs)
        totals["prompts"] += with_prompt
        totals["chars"] += prompt_chars
        totals["hits"] += len(rows)
        lines.append(f"{jp}: jobs={len(jobs)} (with prompt={with_prompt}, prompt chars={prompt_chars}) hits={len(rows)}")
        for r in rows:
            lines.append(
                "  HIT: job={job_name} ({job_id}) field={field} pattern={pattern} "
                "line={line} col={col} length={length} {hash8}".format(**r)
            )
        results.append({"jobs_file": str(p), "jobs": len(jobs), "prompts_with_text": with_prompt,
                        "prompt_chars": prompt_chars, "hits": rows})
    lines.append("")
    lines.append(f"TOTAL: files={totals['files']} jobs={totals['jobs']} prompts={totals['prompts']} "
                 f"chars={totals['chars']} hits={totals['hits']}")
    lines.append("VERDICT: " + ("CLEAN — 0 secret-pattern hits in prompts"
                                if totals["hits"] == 0 else f"WARNING — {totals['hits']} hits to review (values redacted)"))
    report = "\n".join(lines)
    print(report)
    if args.text_out:
        pathlib.Path(args.text_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.text_out).write_text(report + "\n")
    if args.json_out:
        pathlib.Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.json_out).write_text(json.dumps({
            "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "scanned_files": paths, "totals": totals, "per_file": results,
        }, ensure_ascii=False, indent=2))
    if totals["hits"] and not args.no_fail:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
