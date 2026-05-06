# Recommended AGENTS.md snippet

Drop the contents of this file into your `~/.config/amp/AGENTS.md` (or the equivalent system-prompt file for your orchestrator). It codifies the rules these MCP servers were designed for:

- **Discussion vs delegation modes** — when to echo verbatim, when to inline only the summary
- **Stateful chat sessions** — when to use the warm path vs repeated one-shots
- **Agent routing decision tree** — pick the cheapest tool (local builtin → Amp `Task` → MCP delegation → stateful chat → `oracle`) for the work at hand
- **Token-frugality disciplines** — when to delegate, when to spill, when to hand off
- **Handoff discipline** — proactive thread handoff via `scratchpad_handoff_packet` instead of waiting for context exhaustion

The snippet uses `mcp__ai_bridge__*` and `mcp__scratchpad__*` tool name prefixes, which is how Amp namespaces MCP tools. If your orchestrator namespaces them differently, adjust accordingly.

---

## Multi-Agent Orchestration (`ai-bridge` MCP)
Two distinct interaction modes — pick by intent:

### Discussion Mode (verbatim dialogue, user "watches them talk")
Tools:
- `mcp__ai_bridge__ask_claude(prompt, cwd?, timeout_sec?, with_tools?)` — one-shot Claude Code call
- `mcp__ai_bridge__ask_codex(prompt, cwd?, timeout_sec?, with_tools?)` — one-shot Codex CLI call
- `mcp__codex__codex(prompt, ...)` / `mcp__codex__codex_reply(threadId, prompt)` — stateful Codex session for fast follow-ups

Rules:
- Run turns **strictly sequentially**, never in parallel — that's what creates the live back-and-forth.
- After every tool call returns, **echo the agent's reply as a formatted chat message** in my own response BEFORE the next tool call — e.g. `> **🟦 Claude (T3):** <full reply text>`. Raw tool-result blocks look like collapsed JSON to the user and won't read as dialogue.
- Each turn's prompt must include the relevant prior turns verbatim — both wrappers are stateless one-shots; transcript continuity is my job as moderator.
- The user can interrupt between any two turns; design each turn to be self-contained.
- The user can also **join the discussion** as a participant; format their messages in the transcript as `> **👤 You (T<n>):** <text>` and pass them forward in subsequent prompts so the agents respond to them.
- **`with_tools` toggle**: default False (lean chat, ~30% faster). Set True for the specific turn where the agent needs WebSearch / file reads / shell access — e.g. when the question is time-sensitive ("weather today", "latest release") or requires reading the workspace. Switch back to False on the next casual turn.

### Delegation Mode (offload bounded work, save tokens)
Tools:
- `mcp__ai_bridge__delegate_to_claude(task, cwd?, timeout_sec?, include_raw?)` — returns `{summary, artifacts[], confidence, followups[], raw?}`
- `mcp__ai_bridge__delegate_to_codex(task, cwd?, timeout_sec?, include_raw?)` — same contract via Codex

Rules:
- Inline ONLY the `summary` field into my reply to the user. Mention artifact count + confidence in passing if relevant. Never paste `raw` unless the user explicitly asks.
- This is the OPPOSITE of Discussion Mode — verbatim echo would defeat the purpose of delegating.
- For diverse perspectives, fan out: call `delegate_to_claude` and `delegate_to_codex` in parallel on the same task.

### Stateful chat sessions (warm context, cheap follow-ups)
For multi-turn back-and-forth on one topic with the same external model:
- `mcp__ai_bridge__chat_codex_start / _send / _end / _list` — Codex session, model context cached server-side
- `mcp__ai_bridge__chat_claude_start / _send / _end / _list` — Claude session, on-disk session cache via `--resume`

Rule: prefer these over repeated `ask_*` when iterating with one model on one topic across 3+ turns. Each turn is just `{prompt, reply}` in my Amp thread; the transcript lives in the external model's session, not mine.

### Agent Routing — which subagent for which task
Pick by cost + capability, cheapest first:

```diagram
                    ╭───────────────────────────╮
                    │  Task to do               │
                    ╰─────────────┬─────────────╯
                                  │
       ┌──────────────────────────┼──────────────────────────┐
       │                          │                          │
       ▼                          ▼                          ▼
  output <50 lines?         self-contained,             needs ME (the
  one tool call?            bounded analysis,           orchestrator's
  → DO IT LOCALLY           returns a summary?          context) ?
  (rg, Read, Edit)          → DELEGATE                  → handle locally
                                  │
                ┌─────────────────┼─────────────────┐
                │                 │                 │
                ▼                 ▼                 ▼
        same-model OK?    different model    multi-turn iteration
        full Amp tools    perspective        with one model
        needed?           wanted?            on one topic?
        → `Task`          → `delegate_to_*`  → `chat_*_start/send`
        (Amp builtin,     (Claude / Codex)   (warm session)
        cheapest                                  │
        delegation)                               │
                                                  ▼
                                          hard architecture
                                          /reasoning question?
                                          → `oracle`
                                          (specialised, $$, slower)
```

**Concrete decisions:**
- "Trace where X is wired up" → `Task` (Amp's `general-purpose` agent has full tooling, same model — cheapest)
- "Review this 30-file PR" → `delegate_to_codex` (different model = independent eyes) OR `Task` (cheaper if same-model is fine)
- "Audit frontend changes" + "audit backend changes" simultaneously → fan out `Task` calls in one message (parallel Amp subagents)
- "Fan out to two models for diverse review" → `delegate_to_claude` + `delegate_to_codex` in parallel
- "I want to bounce ideas off Codex over 5 turns" → `chat_codex_start` + `chat_codex_send` × N
- "Should we use approach A or B in this large codebase?" → `oracle` with relevant files
- "Watch them debate live" → `ask_claude` ↔ `ask_codex` sequential (Discussion Mode)

**Cost ranking (per call, approximate):**
1. Local tool (`rg`, `Read`, `Grep`) — ~50-200 tokens in my context
2. `Task` (Amp subagent) — ~200-500 tokens of summary returns to my context
3. `delegate_to_claude / _to_codex` — ~200-500 tokens of summary returns
4. `chat_codex_send / chat_claude_send` (warm follow-up) — ~100-300 tokens
5. `ask_claude / ask_codex` — full reply lands in my context (~200-2000 tokens)
6. `oracle` — full reply lands in my context, slowest
7. `chat_codex_start / chat_claude_start` — first call cost is normal; subsequent `_send` calls are cheap

The cheapest delegation is **`Task`** when same-model is acceptable. Use it freely — it's an Amp builtin, no MCP cold-start, full tool access, and only the conclusion lands in my context.

## Token Budget Management (300k thread limit)
The Amp main thread should hold **state** (decisions, intent, current goals, open questions), not **work** (raw exploration output). Use Delegation Mode to offload work.

**Delegate to a subagent (Claude or Codex) when:**
- The exploration would produce >50 lines of tool output (wide grep, reading 5+ files just to find a pattern)
- The task is self-contained analysis with a bounded summary output (PR review, changelog summary, module audit)
- Two independent tracks can run in parallel (different languages, different files) — assign one to each agent
The subagent runs in its OWN context window; only the conclusion returns to the main Amp thread.

**Handle locally (don't delegate) when:**
- The task needs context from earlier in the same Amp thread
- The output will be small anyway (<50 lines)

### Token-frugality disciplines (apply continuously, not just under pressure)
1. **Default to delegation for exploration.** Before any tool call that would dump >50 lines into my context, ask "could a subagent return just the conclusion?" If yes, delegate.
2. **Use `chat_codex_*` for multi-turn back-and-forth on one topic.** Each turn in my Amp thread is just `{prompt, reply}` — the full transcript lives in Codex's session, not mine. Don't spam repeated `ask_codex` calls when the same topic spans 3+ turns.
3. **Spill large blobs to artifacts.** When about to surface content I might revisit (large file read, big grep output, generated code) but don't want to keep in the live window, call `scratchpad_artifact_spill(content, label)` and keep only the surrogate token in context. Recall slices on demand with `scratchpad_artifact_recall(id, selector)`.
4. **Write findings to scratchpad immediately.** Decisions, findings, open questions belong in scratchpad — not in chat. They're durable, queryable, and survive handoff.
5. **Never re-read files.** If a file is already in my context, trust the harness to track it. Don't re-issue `Read` "to refresh".
6. **Slice tool outputs at source.** Use `head`, `tail`, `Grep`, or targeted line ranges rather than dumping full output. Use `oracle` or `finder` instead of stacking `Read`s.
7. **Lean on Amp builtins for tiny tasks.** `rg` is ~50 tokens; delegating to a subagent has ~500-token minimum overhead. Only delegate when the saving justifies the overhead.

### Handoff discipline
Don't grind a thread until it crashes. Plan handoffs proactively.

**When to hand off:**
- Active context feels heavy (rough heuristic: >150-200k tokens estimated, or many large tool outputs already accumulated)
- A natural phase boundary just completed (PR pushed, big refactor merged, debugging session resolved)
- Switching to an unrelated task — fresh thread is cleaner than carrying baggage

**How to hand off well (avoid starting the new thread already at 100k):**
1. Make sure all important state is in scratchpad (`scratchpad_write` for any open decision/finding/task).
2. Call `scratchpad_handoff_packet(goal=<one-paragraph next-thread goal>)` — this returns a compact, paste-ready packet rendered from current scratchpad state.
3. Pass that packet's `prompt` field to Amp's builtin `handoff` tool as the goal. The new thread will boot with structured state instead of Amp's default verbose carryover.
4. The packet explicitly marks prior reasoning as "low-trust index" — the new thread is told to re-verify before acting on inherited decisions, defending against bad-state laundering.

### Shared scratchpad (`scratchpad` MCP)
For long-running tasks, use the `scratchpad` MCP to persist structured state across turns and across subagents. Storage lives at `.amp/scratchpad.{jsonl,md}` per workspace.

Tools:
- `mcp__scratchpad__scratchpad_write(category, title, body, workspace?)` — append an entry. Categories: `decision | finding | open-question | task | note`.
- `mcp__scratchpad__scratchpad_read(workspace?, include_archive?)` — return current state as Markdown.
- `mcp__scratchpad__scratchpad_query(category?, keyword?, workspace?, include_archive?)` — filter entries.
- `mcp__scratchpad__scratchpad_list(workspace?, include_archive?)` — titles only, for quick scan.
- `mcp__scratchpad__scratchpad_clear(workspace?, archive_first?)` — clear active (defaults to archiving first).
- `mcp__scratchpad__scratchpad_compact(workspace?)` — force a compaction pass.
- `mcp__scratchpad__scratchpad_handoff_packet(goal, workspace?, include_archive?)` — emit a paste-ready handoff packet from scratchpad state.
- `mcp__scratchpad__scratchpad_artifact_spill(content, label?, workspace?)` — write a large blob to `.amp/artifacts/<id>.txt`, return a 1-line surrogate to keep in context.
- `mcp__scratchpad__scratchpad_artifact_recall(artifact_id, selector?, workspace?, max_chars?)` — retrieve a slice of a spilled artifact. Selector forms: `""` (full), `"L10-50"` (line range), `"/regex/"` (matching lines), `"head:N"` / `"tail:N"`.
- `mcp__scratchpad__scratchpad_artifact_list(workspace?)` — list artifacts in this workspace.

Auto-compaction kicks in at 20 entries OR 8 KB body — oldest entries roll over to `.amp/scratchpad-archive.jsonl`. Both files are git-ignorable workspace state.

When delegating, tell the subagent to call `scratchpad_read` first. After the subagent returns, append its conclusion via `scratchpad_write` so future delegations build on it without re-reading the Amp thread.

