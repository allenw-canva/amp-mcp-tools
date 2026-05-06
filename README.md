# amp-mcp-tools

MCP servers that extend [Amp](https://ampcode.com) with multi-agent orchestration and persistent shared state. Built to push past Amp's 300k-token thread limit by offloading work to other models and spilling large blobs out of the live context window.

Two servers, used together:

| Server          | Purpose                                                                                              |
|-----------------|------------------------------------------------------------------------------------------------------|
| `ai-bridge-mcp` | Wraps the `claude` and `codex` CLIs so Amp can call other agents — for live discussion, parallel delegation, or stateful chat sessions. |
| `scratchpad-mcp`| Per-workspace structured state store (`decision`/`finding`/`open-question`/`task`/`note`) with auto-compaction, handoff-packet generation, and large-blob "artifact spilling". |

See each subdirectory's README for tool-by-tool reference.

## Why these exist

Amp threads have a hard ~300k token limit. The naive failure mode is: a single thread does too much exploration, accumulates too much raw tool output, and dies mid-task. These two servers attack that problem from two sides:

- **`ai-bridge-mcp`** lets the orchestrator delegate bounded work (analysis, code review, repetitive scans) to Claude or Codex running in their own context windows. Only a structured summary returns to the Amp thread. For multi-turn iteration on one topic, stateful chat sessions keep the model context warm without re-sending the transcript every turn.
- **`scratchpad-mcp`** lets the orchestrator persist durable state (decisions, findings, TODOs) across turns and across delegations, and spill large outputs (file dumps, grep results, generated code) to disk in exchange for a one-line surrogate token. When a thread does need to hand off, `scratchpad_handoff_packet` builds a paste-ready prompt that boots the next thread with structured state instead of Amp's default verbose carryover.

## Install

Both servers are single-file Python scripts using [uv's inline-script-metadata](https://docs.astral.sh/uv/guides/scripts/#declaring-script-dependencies). No virtualenv setup needed — `uv` resolves dependencies on first run.

Prerequisites:
- [`uv`](https://docs.astral.sh/uv/) (any recent version)
- For `ai-bridge-mcp`: the `claude` and/or `codex` CLIs on `PATH` (whichever you want to call)

Clone somewhere stable:

```sh
git clone https://github.com/allenw-canva/amp-mcp-tools.git ~/tools/amp-mcp-tools
```

Then add to `~/.config/amp/settings.json`:

```json
{
  "amp.mcpServers": {
    "ai-bridge": {
      "command": "/usr/local/bin/uv",
      "args": [
        "run",
        "--quiet",
        "--script",
        "/Users/you/tools/amp-mcp-tools/ai-bridge-mcp/server.py"
      ]
    },
    "scratchpad": {
      "command": "/usr/local/bin/uv",
      "args": [
        "run",
        "--quiet",
        "--script",
        "/Users/you/tools/amp-mcp-tools/scratchpad-mcp/server.py"
      ]
    }
  }
}
```

Adjust paths to match your `uv` install and clone location.

## Recommended orchestrator config

Drop the contents of [`docs/agents-snippet.md`](./docs/agents-snippet.md) into your `~/.config/amp/AGENTS.md` (or equivalent). It includes:

- Discussion-mode vs delegation-mode rules
- Display protocol (echo agent replies verbatim) so the user sees a real conversation, not collapsed JSON tool results
- Token-frugality disciplines (when to delegate, when to spill, when to hand off)
- An "Agent Routing" decision tree that picks the cheapest tool — local `rg`, Amp's builtin `Task`, MCP delegation, stateful chat, or `oracle` — based on what you actually need

## Layout

```
amp-mcp-tools/
├── ai-bridge-mcp/
│   ├── server.py
│   └── README.md
├── scratchpad-mcp/
│   ├── server.py
│   └── README.md
└── docs/
    └── agents-snippet.md
```

## License

MIT — see [`LICENSE`](./LICENSE).
