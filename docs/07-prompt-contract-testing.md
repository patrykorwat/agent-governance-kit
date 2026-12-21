# 07 — Prompt contract testing

Prompts drift: a schedule is changed in the scheduler while the prompt still says "every 2 h", a
strategy file path is dropped, a forbidden instruction survives a refactor. A prompt is not a test —
so keep only the checks that can be automated.

## `scripts/validate_prompt_contracts.py`

Config: [`examples/prompt-contracts.example.json`](../examples/prompt-contracts.example.json).

```json
{
  "jobs": {"default": "jobs.example.json"},
  "contracts": [
    {
      "agent": "staff",
      "job_id": "aaa111222333",
      "prompt_file": "prompts/staff.md",
      "schedule_patterns": ["5x/day: 06:00, 10:00, 14:00, 18:00, 22:00"],
      "forbidden_patterns": ["every 2 h"],
      "required_sections": ["STRATEGY", "Bans"],
      "must_mention": ["docs/strategy.md"],
      "sha256": "…"
    }
  ]
}
```

Checks per contract:

| Check | Fails when |
|---|---|
| job exists | `job_id` is not in the jobs manifest |
| prompt exists | `prompt_file` missing/unreadable |
| schedule text | any `schedule_patterns` substring is absent |
| forbidden text | any `forbidden_patterns` substring is present |
| sections | `## <name>` heading from `required_sections` is absent |
| anchors | any `must_mention` substring is absent |
| hash | `sha256` is pinned and differs from the file |

`--print-hashes` prints `{absolute_path: sha256}` for pasting into the config; pin the hash when a
prompt change should be a conscious, reviewed act. `--text/--json` write reports.

## What to put in a contract

- **Schedule** — one exact string that appears in the prompt header (avoid loose formats like
  "daily": if the cadence is not needed for the task, delete it from the prompt instead of pinning
  it).
- **Required sections** — `STRATEGY` / `Ban` / `Zakazy` — the sections whose removal is a
  regression.
- **Must-mention** — absolute path of the strategy document (or other source of truth) the agent
  must anchor its output to.
- **Forbidden** — phrases that describe old behaviour ("every 2 h", "cut the directive yourself",
  "emergency seed") after the mechanism moved into the gate.

## Standards for agent prompts (from the audit)

- Every output (ranking, directive, idea, artifact, flag) names the strategy section it serves.
- One owner per ledger, and exceptions (shared append) are named together with the reason.
- The prompt documents how to finish: completion criterion, artifact path, lease release/heartbeat.
- Runtime outcome vocabulary is shared (see `08-runtime-observability.md`), so "the tick finished"
  can never be confused with "the task is done".
