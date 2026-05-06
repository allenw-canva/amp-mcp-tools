# ai-bridge-mcp

MCP server that lets a moderating agent (Amp) talk to **Claude Code** and **Codex CLI** — for live multi-agent discussion, parallel delegation, or warm multi-turn iteration on a single topic.

Why bother? Two reasons:
1. **Different model = different perspective.** Code review, architecture critique, "is this approach sane" — running the same task through Claude and Codex in parallel surfaces things either model alone would miss.
2. **Separate context window = token savings.** When you delegate a bounded task, only the structured summary returns to your Amp thread. The exploration tokens stay in the subagent's context.

This server is one Python file using uv inline-script-metadata. No package, no virtualenv. Run via the `uv run --script` invocation in your Amp settings (see top-level [`README.md`](../README.md#install)).

## Two interaction modes

### Discussion Mode — verbatim dialogue

For when you want the user to literally watch Claude and Codex talk.

| Tool | What it does |
|------|--------------|
| `ask_claude(prompt, cwd?, timeout_sec?, with_tools?)` | One-shot Claude Code call. Returns Claude's full reply text. |
| `ask_codex(prompt, cwd?, timeout_sec?, with_tools?)`  | One-shot Codex CLI call. Returns Codex's full reply text. |

**Hard rules** (also enforced by the docstrings, the orchestrator should follow them):

1. **Sequential turns only.** Never call `ask_claude` and `ask_codex` in parallel during a discussion — that breaks the back-and-forth.
2. **Echo each reply verbatim** in the orchestrator's own message *before* the next call. The user reads the chat output, not the raw tool-result block (which renders as collapsed JSON in most UIs):
   ```
   > **🟦 Claude (T3):** <full reply text>
   > **🟧 Codex  (T3):** <full reply text>
   ```
3. **Stateless** — both tools are one-shot. Each prompt must include the prior transcript verbatim. Continuity is the moderator's job, not the agents'.
4. **`with_tools` toggle** — default `False` (lean chat, ~30% faster). Set `True` for the specific turn where the agent needs WebSearch / file reads / shell access.

### Delegation Mode — bounded work, structured summary

For when you want to offload a self-contained task and only get the conclusion back.

| Tool | What it does |
|------|--------------|
| `delegate_to_claude(task, cwd?, timeout_sec?, include_raw?)` | Hands a task to Claude Code; returns `{summary, artifacts[], confidence, followups[], raw?}`. |
| `delegate_to_codex(task, cwd?, timeout_sec?, include_raw?)`  | Same contract via Codex CLI. |

The orchestrator should inline **only** the `summary` field into its reply to the user. Mention artifact count and confidence in passing if relevant. Never paste `raw` unless the user explicitly asks. This is the OPPOSITE of Discussion Mode's display rule — verbatim echo would defeat the purpose of delegating.

For diverse perspectives, fan out: call `delegate_to_claude` and `delegate_to_codex` in parallel on the same task.

### Stateful chat sessions — warm multi-turn iteration

For when you're going back-and-forth with one model on one topic across 3+ turns.

| Tool | What it does |
|------|--------------|
| `chat_codex_start(prompt, cwd?, timeout_sec?, with_tools?)` | Open a Codex session; returns `{session_id, reply}`. Subsequent turns are warm. |
| `chat_codex_send(session_id, prompt, timeout_sec?)`         | Continue the session. Codex caches model context server-side, so prior turns are not reprocessed. |
| `chat_codex_end(session_id)`                                | Forget the session locally (Codex retains its own cache per its rules). |
| `chat_codex_list()`                                         | List tracked Codex sessions. |
| `chat_claude_start / send / end / list`                     | Same shape for Claude. Claude's session cache is on-disk; we resume via `--resume <id>`. |

Use these instead of repeated `ask_*` calls when iterating on one topic. Each turn in the orchestrator's thread is just `{prompt, reply}` — the full transcript lives in the external model's session, not in Amp.

## How to choose

```diagram
                    ╭───────────────────────────╮
                    │  What are you doing?      │
                    ╰─────────────┬─────────────╯
                                  │
       ┌──────────────────────────┼──────────────────────────┐
       │                          │                          │
       ▼                          ▼                          ▼
  user wants to          self-contained             one model, one
  watch them debate?     work, return a             topic, 3+ turns?
  → ask_*                summary?                   → chat_*_start
  (Discussion Mode,      → delegate_*               → chat_*_send × N
   echo verbatim)        (inline summary only)      (warm cache)
```

## Implementation notes

- Both `ask_*` and `delegate_*` are stateless one-shots. They invoke the underlying CLI with `--no-session-persistence` (Claude) and a fresh thread (Codex), then capture stdout.
- `chat_*` wrappers track session IDs locally so the orchestrator can refer to a session by id without re-sending context. The model state itself lives in the underlying CLI's cache.
- Codex session IDs are extracted from the JSONL stream; Claude session IDs come from the CLI's `--print-session-id`-style output. If extraction fails, the wrapper reports it instead of silently dropping the session.
- The `delegation` summary parser is forgiving — it will accept output that's mostly prose with a `Summary:` line, but works best when the subagent returns a strict structured block (the prompt template encourages this).
- All blocking I/O happens inside `_run`, which uses `subprocess.run` with stdin closed (one of the bugs fixed during development — earlier versions hung waiting for stdin).

## Limitations

- Requires the `claude` and/or `codex` CLI on `PATH`. The wrapper does not bundle them.
- Cold-start cost on the first call to each CLI is real (1–3s depending on model warm state). For sub-100-line tasks, prefer Amp's builtin tools or the `Task` subagent.
- "Sessions" are best-effort: if the underlying CLI rotates its session cache, follow-ups may cold-start. The wrapper does not try to reconstruct conversation state from disk.

## License

MIT — see top-level [`LICENSE`](../LICENSE).
