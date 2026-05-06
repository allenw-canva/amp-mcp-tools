#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=1.0"]
# ///
"""ai-bridge-mcp: MCP server for orchestrating multi-AI-agent discussions.

Exposes `ask_claude` and `ask_codex` so a moderating agent (e.g. Amp) can
have Claude Code and Codex talk to each other, debate topics, or collaborate
on bounded tasks.

═══════════════════════════════════════════════════════════════════════════
ORCHESTRATION PROTOCOL — follow this whenever you run a multi-turn dialogue:
═══════════════════════════════════════════════════════════════════════════

1. SEQUENTIAL TURNS. Never call ask_claude and ask_codex in parallel during a
   discussion — that breaks the back-and-forth. One turn at a time, in order.

2. ECHO EACH REPLY VERBATIM IN YOUR OWN RESPONSE *BEFORE* THE NEXT CALL.
   The user reads YOUR formatted chat output, not the raw tool-result blocks
   (which render as collapsed JSON in most UIs). Use this template:

       > **🟦 Claude (T<n>):** <full reply text>
       > **🟧 Codex  (T<n>):** <full reply text>

   This is the only way the user sees a real-time live dialogue.

3. STATELESS — both tools are one-shot. The prompt you send must include the
   prior transcript (or a structured recap) verbatim. Transcript continuity
   is the moderator's job, not the agents'.

4. SELF-CONTAINED TURNS so the user can interrupt mid-discussion. Don't
   pre-batch multiple turns into one call.

5. After the discussion ends, you MAY add a brief moderator summary, but the
   primary artefact is the streamed dialogue itself, not the recap.
═══════════════════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

DEFAULT_TIMEOUT_SEC = 600  # 10 min — Codex CLI can take 15-30s per short turn
mcp = FastMCP("ai-bridge")

# ─── Cold-start optimisation flags ────────────────────────────────────────
# `claude -p` re-loads its full agent runtime on every call (plugins, hooks,
# CLAUDE.md autodiscovery, tool registry, MCP servers). For a short
# discussion-mode reply, that startup dominates wall-clock time. These flags
# strip everything we don't need so a "chat" turn returns ~2× faster.
#
# NOTE: we do NOT use `--bare` here — that flag skips keychain reads and so
# breaks OAuth login. The flags below preserve auth.
CLAUDE_FAST_FLAGS = [
    "--no-session-persistence",  # don't write the session to disk
    "--strict-mcp-config",       # ignore all MCP configs (none provided => none loaded)
    "--tools", "",               # disable the entire tool registry
    "--disable-slash-commands",  # skip skill / slash-command discovery
]

# Same minor wins, but keep the built-in tool registry (incl. WebSearch).
# We DO add --strict-mcp-config: the user has many MCP servers configured for
# the Claude CLI (Snowflake, Datadog, Sourcegraph, etc.) and Claude tries to
# contact ALL of them at startup. Skipping that saves ~3-5s per call. Built-in
# tools (WebSearch, Bash, Read, Edit) still work without MCP.
CLAUDE_TOOLED_FLAGS = [
    "--no-session-persistence",
    "--disable-slash-commands",
    "--permission-mode", "bypassPermissions",
    "--strict-mcp-config",
]

# Stateful Claude session flags. We DROP --no-session-persistence so the
# session can be resumed via --resume <id>. Otherwise the same lean profile
# as CLAUDE_FAST_FLAGS.
CLAUDE_SESSION_FLAGS = [
    "--strict-mcp-config",
    "--tools", "",
    "--disable-slash-commands",
]

CLAUDE_SESSION_TOOLED_FLAGS = [
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--permission-mode", "bypassPermissions",
]

# Codex baseline overrides — applied to BOTH ask_codex and tooled mode.
# Codex loads all configured MCPs (otter, Slack, Canva, …) into the model
# prompt as tool definitions. That bloats the input to ~15K tokens before
# the user prompt is even seen, making every turn ~7s slower and 50× more
# expensive. Wiping mcp_servers cuts that to ~300 tokens.
CODEX_BASE_OVERRIDES = ["-c", "mcp_servers={}"]

# Adds web_search on top of the base overrides for tooled mode.
CODEX_TOOLED_EXTRA = ["-c", "tools.web_search=true"]


def _run(cmd: list[str], cwd: str | None, timeout: int) -> str:
    """Run a CLI; return stdout, or a structured error string on failure."""
    work_dir = Path(cwd).expanduser() if cwd else None
    if work_dir is not None and not work_dir.is_dir():
        return f"ERROR: cwd does not exist: {work_dir}"
    try:
        result = subprocess.run(
            cmd,
            cwd=str(work_dir) if work_dir else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            # Codex (and Claude in `-p` mode) treat an open stdin as
            # "additional input"; if we don't close it the CLI blocks waiting
            # for an EOF that never comes. Always feed an empty stdin.
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: timed out after {timeout}s"
    except FileNotFoundError as e:
        return f"ERROR: command not found: {e}"

    if result.returncode != 0:
        return (
            f"ERROR: exit {result.returncode}\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
    return result.stdout.strip() or "(empty response)"


@mcp.tool()
def ask_claude(
    prompt: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    with_tools: bool = False,
) -> str:
    """Send a single-shot prompt to Claude Code; returns its text reply.

    Uses `claude -p` (print mode). By default Claude runs in lean chat mode
    (no tools, no MCPs) for fast back-and-forth. Set `with_tools=True` when
    Claude actually needs to read files, run commands, or do web search.

    ━━━ DISPLAY PROTOCOL ━━━
    If this call is part of a multi-agent dialogue, you MUST echo the returned
    reply verbatim in your next message BEFORE calling the next agent:

        > **🟦 Claude (T<n>):** <full reply text>

    Do not rely on raw tool-result blocks — they render as collapsed JSON and
    the user cannot read them as dialogue. See the server docstring for the
    full orchestration protocol.
    ━━━━━━━━━━━━━━━━━━━━━━━━━

    Args:
        prompt: The full prompt to send. For multi-turn discussions, INCLUDE
                the prior transcript verbatim — this tool is stateless.
        cwd: Optional working directory for Claude's context.
        timeout_sec: Hard timeout for the CLI invocation.
        with_tools: If True, leave Claude's tool registry + MCP servers
                    enabled so it can WebSearch, Read files, etc. Default
                    False keeps turns ~30-50% faster for casual chat.
    """
    flags = CLAUDE_TOOLED_FLAGS if with_tools else CLAUDE_FAST_FLAGS
    return _run(["claude", *flags, "-p", prompt], cwd, timeout_sec)


@mcp.tool()
def ask_codex(
    prompt: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    with_tools: bool = False,
) -> str:
    """Send a single-shot prompt to Codex CLI; returns its text reply.

    Uses `codex exec --output-last-message <tmp>` so we capture only the final
    assistant message instead of the noisy session transcript.

    By default Codex runs without web access. Set `with_tools=True` to enable
    web search for this turn (slower but Codex can answer time-sensitive
    questions like \"what's the weather right now\").

    ━━━ DISPLAY PROTOCOL ━━━
    If this call is part of a multi-agent dialogue, you MUST echo the returned
    reply verbatim in your next message BEFORE calling the next agent:

        > **🟧 Codex (T<n>):** <full reply text>

    Do not rely on raw tool-result blocks — they render as collapsed JSON and
    the user cannot read them as dialogue. See the server docstring for the
    full orchestration protocol.
    ━━━━━━━━━━━━━━━━━━━━━━━━━

    NOTE: For faster multi-turn Codex sessions, the built-in `mcp__codex__codex`
    + `mcp__codex__codex_reply` tools (Codex's own MCP server) maintain
    session state and skip warm-up cost on follow-ups. This `ask_codex`
    wrapper is a stateless one-shot — fine for single calls, slower for
    long discussions.

    Args:
        prompt: The full prompt to send. For multi-turn discussions, INCLUDE
                the prior transcript verbatim — this tool is stateless.
        cwd: Optional working directory for Codex's context.
        timeout_sec: Hard timeout for the CLI invocation.
        with_tools: If True, enables Codex's web_search tool for this turn.
                    Use sparingly — adds noticeable latency.
    """
    extra: list[str] = list(CODEX_BASE_OVERRIDES)
    if with_tools:
        extra += CODEX_TOOLED_EXTRA
    with tempfile.NamedTemporaryFile(prefix="codex_msg_", suffix=".txt", delete=False) as tmp:
        out_path = tmp.name
    try:
        result = _run(
            ["codex", "exec", *extra, "--output-last-message", out_path, prompt],
            cwd,
            timeout_sec,
        )
        try:
            final = Path(out_path).read_text().strip()
        except OSError:
            final = ""
        if final:
            return final
        # Fall back to whatever _run returned (errors, or raw stdout)
        return result
    finally:
        try:
            Path(out_path).unlink()
        except OSError:
            pass


# ═══════════════════════════════════════════════════════════════════════════
# DELEGATION MODE — for offloading bounded work to subagents.
# Distinct from ask_*: returns STRUCTURED output instead of raw prose, so the
# orchestrator inlines only the summary into its thread (saves tokens).
# ═══════════════════════════════════════════════════════════════════════════

DELEGATION_PROMPT_TEMPLATE = """You are a subagent running a bounded task on behalf of an orchestrator (Amp).

TASK:
{task}

RESPONSE CONTRACT — your reply MUST end with this exact block, in this order:

```
=== SUMMARY ===
<at most 4 sentences. The orchestrator inlines this verbatim into its thread.
This is the ONLY part the user sees by default.>

=== ARTIFACTS ===
<one per line, format "ref: description". refs are file paths, URLs, command
outputs, or short identifiers. Empty list = "none">

=== CONFIDENCE ===
<one of: high | medium | low>

=== FOLLOWUPS ===
<one per line. Concrete next steps the orchestrator might take. Empty list = "none">
```

You MAY do exploratory work and write detailed notes BEFORE the response block.
Everything before the SUMMARY marker becomes the "raw" tail and is dropped by
default — only included if the orchestrator explicitly asks for include_raw=True.
"""


def _parse_delegation_response(text: str, include_raw: bool) -> dict:
    """Parse the structured response block from a delegation reply.

    Falls back gracefully: if no SUMMARY marker is found, treats the whole reply
    as the summary so the orchestrator still gets useful output.
    """
    marker = "=== SUMMARY ==="
    if marker not in text:
        return {
            "summary": text.strip()[:2000],
            "artifacts": [],
            "confidence": "unknown",
            "followups": [],
            "raw": text if include_raw else None,
            "parse_error": "no SUMMARY marker; returned full text as summary",
        }

    raw_tail_idx = text.index(marker)
    raw_tail = text[:raw_tail_idx].strip()
    block = text[raw_tail_idx:]

    sections = {"SUMMARY": "", "ARTIFACTS": "", "CONFIDENCE": "", "FOLLOWUPS": ""}
    current = None
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("=== ") and stripped.endswith(" ==="):
            name = stripped[4:-4].strip()
            current = name if name in sections else None
            continue
        if current:
            sections[current] += line + "\n"

    def _is_fence(s: str) -> bool:
        # Strip pure code-fence markers (```, ~~~, ```text, ```md, etc.).
        # Subagents often wrap the whole response block in a fence because the
        # contract template above shows ```; the closing fence then leaks into
        # whichever section is last.
        if not s:
            return False
        if s.startswith("```") and len(s) <= 16 and " " not in s:
            return True
        if s.startswith("~~~") and len(s) <= 16 and " " not in s:
            return True
        return False

    def _list(s: str) -> list[str]:
        items = [ln.strip() for ln in s.strip().splitlines() if ln.strip()]
        return [i for i in items if i.lower() != "none" and not _is_fence(i)]

    artifacts = []
    for line in _list(sections["ARTIFACTS"]):
        # Split on ": " (colon + space) so that file:line refs like
        # "src/auth/jwt.ts:42" stay intact as the ref.
        if ": " in line:
            ref, desc = line.split(": ", 1)
            artifacts.append({"ref": ref.strip(), "description": desc.strip()})
        else:
            artifacts.append({"ref": line, "description": ""})

    return {
        "summary": sections["SUMMARY"].strip(),
        "artifacts": artifacts,
        "confidence": sections["CONFIDENCE"].strip().lower() or "unknown",
        "followups": _list(sections["FOLLOWUPS"]),
        "raw": raw_tail if include_raw else None,
    }


@mcp.tool()
def delegate_to_claude(
    task: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    include_raw: bool = False,
) -> dict:
    """Offload a bounded, self-contained task to Claude Code; get a STRUCTURED
    summary back (NOT raw prose). Designed for token-budget management.

    ━━━ INLINE ONLY THE SUMMARY ━━━
    Use this tool when delegating exploration, analysis, or bounded
    implementation work to keep the main thread lean. The reply is shaped as
    `{summary, artifacts[], confidence, followups[], raw?}`. By default,
    INLINE ONLY the `summary` field into your reply to the user. Mention the
    artifact count + confidence in passing if relevant. Do NOT paste the raw
    field unless the user explicitly asks to see it.

    This is the OPPOSITE of `ask_claude`'s display protocol — that tool is
    for live discussions where verbatim echo IS the product. This tool is
    for delegation where compressed structured output IS the product.
    ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    Args:
        task: What you want Claude to do. Be specific about scope and what
              "done" looks like.
        cwd: Optional working directory; Claude will run there and may use
             its file/bash tools within it.
        timeout_sec: Hard timeout. Default 5 min. Lower for quick tasks.
        include_raw: If True, the response includes Claude's full pre-summary
                     reasoning. Default False to keep responses compact.

    Returns:
        dict with keys: summary (str), artifacts (list[{ref, description}]),
        confidence (high|medium|low|unknown), followups (list[str]),
        raw (str | None).
    """
    full_prompt = DELEGATION_PROMPT_TEMPLATE.format(task=task)
    text = _run(["claude", "-p", full_prompt], cwd, timeout_sec)
    if text.startswith("ERROR:"):
        return {
            "summary": text,
            "artifacts": [],
            "confidence": "unknown",
            "followups": [],
            "raw": None,
            "error": True,
        }
    return _parse_delegation_response(text, include_raw)


@mcp.tool()
def delegate_to_codex(
    task: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    include_raw: bool = False,
) -> dict:
    """Offload a bounded, self-contained task to Codex CLI; get a STRUCTURED
    summary back (NOT raw prose). Designed for token-budget management.

    See `delegate_to_claude` for the response contract and display rules.
    Use Codex when you want a different reasoning angle, or in parallel with
    `delegate_to_claude` for diverse perspectives on the same task.

    Args:
        task: What you want Codex to do.
        cwd: Optional working directory.
        timeout_sec: Hard timeout. Default 5 min.
        include_raw: If True, response includes Codex's pre-summary reasoning.

    Returns:
        dict with keys: summary, artifacts, confidence, followups, raw.
    """
    full_prompt = DELEGATION_PROMPT_TEMPLATE.format(task=task)
    with tempfile.NamedTemporaryFile(prefix="codex_msg_", suffix=".txt", delete=False) as tmp:
        out_path = tmp.name
    try:
        fallback = _run(
            ["codex", "exec", *CODEX_BASE_OVERRIDES, "--output-last-message", out_path, full_prompt],
            cwd,
            timeout_sec,
        )
        try:
            text = Path(out_path).read_text().strip()
        except OSError:
            text = ""
        if not text:
            text = fallback
        if text.startswith("ERROR:"):
            return {
                "summary": text,
                "artifacts": [],
                "confidence": "unknown",
                "followups": [],
                "raw": None,
                "error": True,
            }
        return _parse_delegation_response(text, include_raw)
    finally:
        try:
            Path(out_path).unlink()
        except OSError:
            pass


# ═══════════════════════════════════════════════════════════════════════════
# SESSION-MANAGED CODEX CHAT — keeps model context warm across turns.
# ═══════════════════════════════════════════════════════════════════════════
#
# Codex `exec` exits after each call, but `codex exec resume <session-id>`
# resumes a prior session with its model context cached server-side. The CLI
# still cold-starts each turn (~3-5s of process startup), but the model
# doesn't re-process the conversation transcript — that's already in cache.
#
# Net effect: first turn ~12s, subsequent turns ~6-8s. Better than re-sending
# the full transcript verbatim every call.
#
# Usage:
#   chat_codex_start("Hi, let's discuss X.")  → {session_id, reply}
#   chat_codex_send(session_id, "What about Y?")  → {reply}
#   chat_codex_end(session_id)  → {ok}    (just forgets the id; codex has no
#                                          server-side close API)
#   chat_codex_list()  → {sessions: [{session_id, turns, created_at}]}

import re
import time as _time

# In-memory registry of sessions started in this MCP server's lifetime.
_codex_sessions: dict[str, dict] = {}

_SESSION_ID_RE = re.compile(r"session id:\s*([0-9a-f-]{36})", re.IGNORECASE)
_THREAD_ID_RE = re.compile(r'"thread_id"\s*:\s*"([0-9a-f-]{36})"', re.IGNORECASE)


def _extract_session_id(stdout_text: str) -> str | None:
    """Find the codex thread/session id in stdout.

    With `--json`, codex emits `{"type":"thread.started","thread_id":"…"}` as
    its first line. With the human-readable banner it emits `session id: …`.
    Either form works.
    """
    m = _THREAD_ID_RE.search(stdout_text)
    if m:
        return m.group(1)
    m = _SESSION_ID_RE.search(stdout_text)
    return m.group(1) if m else None


def _run_codex_capture(cmd: list[str], cwd: str | None, timeout: int) -> tuple[str, str]:
    """Run a codex command; return (final_message, raw_stdout) so we can
    parse the session id from the raw stream while still returning the
    clean assistant reply via --output-last-message."""
    work_dir = Path(cwd).expanduser() if cwd else None
    if work_dir is not None and not work_dir.is_dir():
        return f"ERROR: cwd does not exist: {work_dir}", ""
    try:
        result = subprocess.run(
            cmd,
            cwd=str(work_dir) if work_dir else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: timed out after {timeout}s", ""
    except FileNotFoundError as e:
        return f"ERROR: command not found: {e}", ""
    if result.returncode != 0:
        return (
            f"ERROR: exit {result.returncode}\n--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}",
            result.stdout,
        )
    return result.stdout, result.stdout


@mcp.tool()
def chat_codex_start(
    prompt: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    with_tools: bool = False,
) -> dict:
    """Start a new long-lived Codex chat session.

    Use this when you want multi-turn back-and-forth with Codex without
    re-sending the entire transcript every call. The session id returned
    can be passed to `chat_codex_send` repeatedly to continue the chat.

    Args:
        prompt: First user message. Codex will reply and the session is
                primed with this exchange.
        cwd: Optional working directory.
        timeout_sec: Hard timeout for this initial call.
        with_tools: If True, enables Codex's web_search tool for the session.

    Returns:
        {ok, session_id, reply}
    """
    extra = list(CODEX_BASE_OVERRIDES)
    if with_tools:
        extra += CODEX_TOOLED_EXTRA
    with tempfile.NamedTemporaryFile(prefix="codex_msg_", suffix=".txt", delete=False) as tmp:
        out_path = tmp.name
    try:
        stdout_full, _ = _run_codex_capture(
            ["codex", "exec", "--json", *extra,
             "--output-last-message", out_path, prompt],
            cwd,
            timeout_sec,
        )
        if stdout_full.startswith("ERROR:"):
            return {"ok": False, "error": stdout_full}
        session_id = _extract_session_id(stdout_full)
        try:
            reply = Path(out_path).read_text().strip()
        except OSError:
            reply = ""
        if not session_id:
            return {
                "ok": False,
                "error": "could not extract session id from codex output",
                "raw": stdout_full[:500],
            }
        _codex_sessions[session_id] = {
            "created_at": _time.time(),
            "turns": 1,
            "with_tools": with_tools,
            "cwd": cwd,
        }
        return {"ok": True, "session_id": session_id, "reply": reply}
    finally:
        try:
            Path(out_path).unlink()
        except OSError:
            pass


@mcp.tool()
def chat_codex_send(
    session_id: str,
    prompt: str,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict:
    """Continue an existing Codex chat session started with `chat_codex_start`.

    Codex's model context for this session is cached server-side, so the
    model doesn't re-process prior turns. This is the warm path — use it
    for any follow-up after `chat_codex_start`.

    Args:
        session_id: The id returned by `chat_codex_start`.
        prompt: The next user message in the conversation.
        timeout_sec: Hard timeout.

    Returns:
        {ok, reply, turns}
    """
    if session_id not in _codex_sessions:
        # Allow resuming sessions we don't know about, but warn.
        _codex_sessions[session_id] = {
            "created_at": _time.time(),
            "turns": 0,
            "with_tools": False,
            "cwd": None,
            "external": True,
        }
    meta = _codex_sessions[session_id]
    extra = list(CODEX_BASE_OVERRIDES)
    if meta.get("with_tools"):
        extra += CODEX_TOOLED_EXTRA
    with tempfile.NamedTemporaryFile(prefix="codex_msg_", suffix=".txt", delete=False) as tmp:
        out_path = tmp.name
    try:
        stdout_full, _ = _run_codex_capture(
            ["codex", "exec", "resume", session_id, *extra,
             "--output-last-message", out_path, prompt],
            meta.get("cwd"),
            timeout_sec,
        )
        if stdout_full.startswith("ERROR:"):
            return {"ok": False, "error": stdout_full, "session_id": session_id}
        try:
            reply = Path(out_path).read_text().strip()
        except OSError:
            reply = ""
        meta["turns"] = meta.get("turns", 0) + 1
        return {"ok": True, "reply": reply, "turns": meta["turns"], "session_id": session_id}
    finally:
        try:
            Path(out_path).unlink()
        except OSError:
            pass


@mcp.tool()
def chat_codex_end(session_id: str) -> dict:
    """Forget a Codex chat session (no actual close — Codex caches sessions
    server-side and we have no API to drop them, but we stop tracking it).

    Args:
        session_id: The id to forget.

    Returns:
        {ok, was_tracked}
    """
    was_tracked = session_id in _codex_sessions
    _codex_sessions.pop(session_id, None)
    return {"ok": True, "was_tracked": was_tracked}


@mcp.tool()
def chat_codex_list() -> dict:
    """List Codex chat sessions currently tracked by this server.

    Returns:
        {ok, sessions: [{session_id, turns, age_seconds, with_tools}...]}
    """
    now = _time.time()
    sessions = [
        {
            "session_id": sid,
            "turns": meta.get("turns", 0),
            "age_seconds": int(now - meta.get("created_at", now)),
            "with_tools": meta.get("with_tools", False),
            "external": meta.get("external", False),
        }
        for sid, meta in _codex_sessions.items()
    ]
    return {"ok": True, "sessions": sessions}


# ═══════════════════════════════════════════════════════════════════════════
# STATEFUL CLAUDE CHAT SESSIONS
# Symmetric to chat_codex_*. Uses `claude --session-id <uuid>` to claim a
# specific id on first turn, then `claude --resume <uuid>` for follow-ups.
# Claude caches the session on disk so subsequent turns don't re-process the
# transcript — much cheaper than repeated `ask_claude` calls when iterating.
# ═══════════════════════════════════════════════════════════════════════════

import uuid as _uuid

_claude_sessions: dict[str, dict] = {}


@mcp.tool()
def chat_claude_start(
    prompt: str,
    cwd: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    with_tools: bool = False,
) -> dict:
    """Start a new long-lived Claude chat session.

    Use this when you want multi-turn back-and-forth with Claude without
    re-sending the entire transcript every call. The session id returned
    can be passed to `chat_claude_send` repeatedly to continue the chat.

    Args:
        prompt: First user message. Claude replies and the session is primed.
        cwd: Optional working directory.
        timeout_sec: Hard timeout for this initial call.
        with_tools: If True, leave Claude's built-in tools enabled.

    Returns:
        {ok, session_id, reply}
    """
    session_id = str(_uuid.uuid4())
    flags = list(CLAUDE_SESSION_TOOLED_FLAGS if with_tools else CLAUDE_SESSION_FLAGS)
    cmd = ["claude", *flags, "--session-id", session_id, "-p", prompt]
    reply = _run(cmd, cwd, timeout_sec)
    if reply.startswith("ERROR:"):
        return {"ok": False, "error": reply}
    _claude_sessions[session_id] = {
        "created_at": _time.time(),
        "turns": 1,
        "with_tools": with_tools,
        "cwd": cwd,
    }
    return {"ok": True, "session_id": session_id, "reply": reply.strip()}


@mcp.tool()
def chat_claude_send(
    session_id: str,
    prompt: str,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict:
    """Continue an existing Claude chat session started with `chat_claude_start`.

    Claude's session cache holds the prior context so the model doesn't
    re-process it. This is the warm path for multi-turn iteration.

    Args:
        session_id: The id returned by `chat_claude_start`.
        prompt: The next user message.
        timeout_sec: Hard timeout.

    Returns:
        {ok, reply, turns}
    """
    if session_id not in _claude_sessions:
        # Allow resuming sessions started outside this MCP lifetime.
        _claude_sessions[session_id] = {
            "created_at": _time.time(),
            "turns": 0,
            "with_tools": False,
            "cwd": None,
            "external": True,
        }
    meta = _claude_sessions[session_id]
    flags = list(
        CLAUDE_SESSION_TOOLED_FLAGS if meta.get("with_tools") else CLAUDE_SESSION_FLAGS
    )
    cmd = ["claude", *flags, "--resume", session_id, "-p", prompt]
    reply = _run(cmd, meta.get("cwd"), timeout_sec)
    if reply.startswith("ERROR:"):
        return {"ok": False, "error": reply, "session_id": session_id}
    meta["turns"] = meta.get("turns", 0) + 1
    return {
        "ok": True,
        "reply": reply.strip(),
        "turns": meta["turns"],
        "session_id": session_id,
    }


@mcp.tool()
def chat_claude_end(session_id: str) -> dict:
    """Forget a Claude chat session (we just stop tracking it; the on-disk
    session cache remains until Claude's own retention rules expire it).

    Args:
        session_id: The id to forget.

    Returns:
        {ok, was_tracked}
    """
    was_tracked = session_id in _claude_sessions
    _claude_sessions.pop(session_id, None)
    return {"ok": True, "was_tracked": was_tracked}


@mcp.tool()
def chat_claude_list() -> dict:
    """List Claude chat sessions currently tracked by this server.

    Returns:
        {ok, sessions: [{session_id, turns, age_seconds, with_tools}...]}
    """
    now = _time.time()
    sessions = [
        {
            "session_id": sid,
            "turns": meta.get("turns", 0),
            "age_seconds": int(now - meta.get("created_at", now)),
            "with_tools": meta.get("with_tools", False),
            "external": meta.get("external", False),
        }
        for sid, meta in _claude_sessions.items()
    ]
    return {"ok": True, "sessions": sessions}


if __name__ == "__main__":
    mcp.run()