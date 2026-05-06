# scratchpad-mcp

Per-workspace structured state store for [Amp](https://ampcode.com), with auto-compaction, handoff-packet generation, and large-blob "artifact spilling".

The premise: Amp's main thread should hold **state** (decisions, intent, current goals, open questions), not **work** (raw exploration output). This server gives the orchestrator three things:

1. **Durable structured entries** the orchestrator can write/query across turns (decisions, findings, open questions, tasks, notes).
2. **Artifact spilling** — write a big blob to disk in exchange for a one-line surrogate token, recall slices on demand.
3. **Handoff packets** — when a thread gets heavy, emit a paste-ready prompt that boots the next thread with structured state instead of Amp's verbose default carryover.

Storage lives at `<workspace>/.amp/scratchpad.{jsonl,md}` and `<workspace>/.amp/artifacts/<id>.txt` — workspace-local, git-ignorable.

## Tools

### Structured entries

| Tool | What it does |
|------|--------------|
| `scratchpad_write(category, title, body, workspace?)` | Append an entry. Categories: `decision \| finding \| open-question \| task \| note`. |
| `scratchpad_read(workspace?, include_archive?)`       | Return the current scratchpad as Markdown. |
| `scratchpad_query(category?, keyword?, workspace?, include_archive?)` | Filter entries. |
| `scratchpad_list(workspace?, include_archive?)`       | Titles only — quick scan without bodies. |
| `scratchpad_clear(workspace?, archive_first?)`        | Clear active (defaults to archiving first, not deleting). |
| `scratchpad_compact(workspace?)`                      | Force a compaction pass even if under the auto-compact thresholds. |

Auto-compaction kicks in at **20 entries** OR **8 KB** of body content — oldest entries roll over to `.amp/scratchpad-archive.jsonl`. Both files are workspace state, intended to be git-ignored.

### Artifact spilling

| Tool | What it does |
|------|--------------|
| `scratchpad_artifact_spill(content, label?, workspace?)` | Save a blob to `.amp/artifacts/<id>.txt`. Returns `{artifact_id, surrogate, line_count, byte_size, path}`. The `surrogate` is a single-line string suitable for keeping in context. |
| `scratchpad_artifact_recall(artifact_id, selector?, workspace?, max_chars?)` | Retrieve a slice. Selector forms: `""` (full), `"L10-50"` (line range), `"/regex/"` (matching lines), `"head:N"` / `"tail:N"`. |
| `scratchpad_artifact_list(workspace?)` | List artifacts in this workspace. |

The pattern: when about to surface content into context that you might want to revisit but don't want to keep in the live window — large file dumps, big grep output, generated code — spill it, keep the surrogate, recall slices on demand.

### Handoff packet

| Tool | What it does |
|------|--------------|
| `scratchpad_handoff_packet(goal, workspace?, include_archive?)` | Emit a paste-ready handoff packet rendered from current scratchpad state. Returns `{prompt, byte_size, active_count, archive_count, artifact_count}`. |

Pass the returned `prompt` field to Amp's builtin `handoff` tool, or paste it into a new thread manually. The packet treats prior reasoning as a **low-trust index** into materialised artifacts and scratchpad entries — the new thread is encouraged to re-derive any conclusion that affects upcoming work, not to take the packet as authoritative replay. This is a deliberate defense against bad-state laundering across thread boundaries.

## When to use

Use this server when:
- The task spans many turns (multi-file refactor, multi-phase debugging, iterative spec building) and you want a durable state store outside the thread context.
- You're delegating work to subagents that should pick up where prior delegations left off — point them at the scratchpad first, have them append findings on completion.
- You want the user to see a running log of decisions/findings while you work, separate from the chat transcript (the Markdown mirror at `.amp/scratchpad.md` opens cleanly in any editor).

Don't use it for:
- Things you can hold in working memory for the next 1–2 turns.
- Code or large outputs — use real files for those, or `scratchpad_artifact_spill` if it's transient. Add a `finding` entry pointing at them.

## Workflow recipes

### Long-running task, periodic checkpointing

```
1. scratchpad_write(category="decision", title="Use approach X", body="...")
2. ... do work ...
3. scratchpad_write(category="finding", title="X breaks on edge case Y", body="path/to/file.ts:42")
4. ... do more work ...
5. scratchpad_read()  # before context gets heavy, snapshot state
```

### Delegating to a subagent

```
1. Orchestrator: scratchpad_write the goal + relevant findings
2. Orchestrator: delegate_to_claude(task="...; first read .amp/scratchpad.md for context")
3. Subagent: reads scratchpad, does work, returns summary
4. Orchestrator: scratchpad_write the subagent's conclusion
```

### Pre-handoff to a fresh thread

```
1. scratchpad_write any final state
2. scratchpad_handoff_packet(goal="<one-paragraph next-thread goal>")
3. Pass `prompt` to the builtin handoff tool
4. New thread boots with structured state, re-verifies before acting
```

### Spilling a large file read

```
1. content = Read("/path/to/huge.log")
2. art = scratchpad_artifact_spill(content, label="huge.log @ 2025-05-06")
3. # Keep `art["surrogate"]` in context; the full content is on disk
4. # Later: scratchpad_artifact_recall(art["artifact_id"], selector="/ERROR/")
```

## Implementation notes

- `_resolve_workspace` defaults to `os.getcwd()` if no workspace is passed. The orchestrator should explicitly pass `workspace` when running cross-repo work.
- JSONL is the source of truth; the Markdown mirror is regenerated on every write. If you edit the Markdown by hand, the next write overwrites your edits — edit the JSONL if you must hand-edit.
- Artifact IDs are zero-padded sequential (`a0001`, `a0002`, ...) per workspace. They're never re-used even after deletion.
- Compaction only moves entries to the archive; nothing is ever lost unless the user explicitly calls `scratchpad_clear(archive_first=False)`.

## License

MIT — see top-level [`LICENSE`](../LICENSE).
