# 06 — Agent capability contracts (who may do what)

A prompt says what an agent *intends*; a capability contract says what it is *allowed* to do.
Without a manifest, conflicts stay invisible until two lanes write the same ledger or one lane
edits a job it does not own (both happened in the production audit).

## Manifest shape

[`examples/agent-capabilities.example.json`](../examples/agent-capabilities.example.json):

```json
{
  "schema": "agent-capabilities/1",
  "agents": [
    {
      "agent_id": "staff",
      "owner": "owner",
      "read_paths": ["ledgers/", "research/"],
      "write_paths": ["ledgers/PRIORITIES.md", "ledgers/REJESTR-CRONOW.md"],
      "owned_ledgers": ["ledgers/PRIORITIES.md"],
      "allowed_actions": ["update_priorities", "issue_directives", "manage_campaign_jobs"],
      "forbidden_actions": ["publish_external", "edit_tasks_ledger"],
      "approval_required": ["external_publish", "edit_protected_job"],
      "managed_jobs": ["ddd000111444"],
      "protected_jobs": ["aaa111222333", "bbb444555666", "ccc777888999"]
    }
  ],
  "shared_append": {
    "ledgers/REJESTR-CRONOW.md": "append-only human log; machine truth is the locked JSONL registry",
    "ledgers/cron-registry.jsonl": "written only through cron_registry.py under an exclusive lock"
  }
}
```

| Field | Meaning |
|---|---|
| `agent_id` | stable identifier |
| `owner` | accountable owner |
| `read_paths` | allowed sources (documentation) |
| `write_paths` | paths this agent writes |
| `owned_ledgers` | ledgers where this agent is the single writer |
| `allowed_actions` / `forbidden_actions` | action vocabulary |
| `approval_required` | actions needing the owner's approval |
| `managed_jobs` | scheduled jobs this agent may change |
| `protected_jobs` | jobs it must never change |

## What `validate_cron_governance.py` enforces

With `"capabilities": "agent-capabilities.json"` in the governance config the validator FAILS when:

- any required field is missing, `agent_id` duplicates, or the manifest is empty;
- a `managed_jobs` entry does not exist in the fleet inventory;
- a `managed_jobs` entry is a **protected** job (owner-only), or is listed in the agent's own
  `protected_jobs`;
- two agents list the same ledger in `owned_ledgers`, or the same path in `write_paths`, unless
  the path is in `shared_append`;
- a `shared_append` entry has no reason.

Output is a single `AUTHORITY: capability contracts` PASS/FAIL line with one bullet per failure.

## Runtime enforcement — honest boundary

There is no kernel-level sandbox here: the validator checks the **declared** contract, the prompts
are expected to follow it, and the gate/tools enforce the queue mechanics. What is enforced in code:

- conflicts in the capability manifest (static, every validation run);
- protected-job ownership (validator + protected-job check);
- single-flight and move-not-copy for the task queue (gate v2).

What stays procedural: an agent with write access to the filesystem can technically write any
file. Close that gap with OS permissions/containers if you need hard isolation; the manifest keeps
the *intent* unambiguous and makes conflicts fail a check instead of surfacing as data loss.
