"""Claude Code adapter: headless `claude -p` with the Lean LSP MCP server (DESIGN.md §7.1).

Isolation in this prototype (TODO §3.4, §9.3: container without secrets, metering proxy, egress
filter): only the lean-lsp MCP server (remote search tools off), an explicit tool allowlist, no
CLAUDE.md or auto-memory, no plugins, and no view of the outer git repository or the user's git
identity. Authentication: by default Claude Code runs on whatever it is logged in with, and every
ANTHROPIC_* variable is stripped. With an `api_key` (CI, §9.3) it gets that key only, and is told to
scrub it from the commands it runs (CLAUDE_CODE_SUBPROCESS_ENV_SCRUB), so builds the agent starts do
not see it. With `wif` (keyless, shfv/wif.py; `keyless` below) it gets the federation IDs and the
token file instead, never a key, and is denied reads in the token file's directory. GitHub's token-minting credential
(ACTIONS_ID_TOKEN_REQUEST_*) never reaches it in any mode. The cost is computed from token counts
(shfv/costs.py).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from .. import costs
from ..wif import Keyless
from .base import Attempt, Budget, Progress, RepairTask
from .prompt import DIAGNOSIS_SCHEMA, GIVE_UP, build_prompt, validate_diagnosis

LEAN_LSP_MCP = "lean-lsp-mcp@0.31.0"  # pinned (review finding 16); `shfv doctor` checks it starts
LSP_TOOLS = [  # local tools only: remote search (leansearch, loogle, leanfinder, hammer) stays off (§7.3)
    "lean_goal", "lean_term_goal", "lean_diagnostic_messages", "lean_hover_info", "lean_multi_attempt",
    "lean_local_search", "lean_file_outline", "lean_declaration_file", "lean_completions",
    "lean_code_actions", "lean_references", "lean_run_code",
]
ALLOWED = ["Read", "Edit", "MultiEdit", "Grep", "Glob", "TodoWrite", "StructuredOutput",
           "Bash(lake build:*)", "Bash(lake env lean:*)"] + [f"mcp__lean-lsp__{t}" for t in LSP_TOOLS]
DISALLOWED = ["WebFetch", "WebSearch", "Task", "Agent", "Write", "NotebookEdit",
              "mcp__lean-lsp__lean_build", "mcp__lean-lsp__lean_leansearch", "mcp__lean-lsp__lean_loogle",
              "mcp__lean-lsp__lean_leanfinder", "mcp__lean-lsp__lean_hammer_premise"]
STOPS = {"success": "done", "error_max_turns": "max-turns", "error_max_budget_usd": "budget",
         "error_during_execution": "error"}


class ClaudeCode:
    name = "claude-code"
    harness, executable, login_hint = "Claude Code", "claude", "run `claude` once interactively"
    api_key_env = "ANTHROPIC_API_KEY"
    # Keyless access (shfv/wif.py): Anthropic's Claude Console workload identity federation, which
    # Claude Code reads from these variables. The workspace is optional for the exchange but scopes
    # spend; the service account, if given, must be the rule's.
    keyless = Keyless(audience="https://api.anthropic.com",
                      required=("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID"),
                      optional=("ANTHROPIC_WORKSPACE_ID", "ANTHROPIC_SERVICE_ACCOUNT_ID"),
                      file_var="ANTHROPIC_IDENTITY_TOKEN_FILE")
    capabilities = {"tool_calling": True, "mcp": True, "skills": True, "structured_output": True,
                    "lsp_tools": True, "turn_limit": True, "budget_usd": True}
    turns_unit = "API calls"  # a turn is one model API call (`num_turns`, `--max-turns`)

    def __init__(self, model: str, lean_threads: int = 8, api_key: str | None = None, wif: dict | None = None):
        if api_key and wif:
            raise ValueError("an API key silently wins over WIF in Claude Code: give one or the other")
        self.model = model
        self.lean_threads = lean_threads
        self.api_key = api_key
        self.wif = wif  # shfv/wif.py Wif.agent_env(): the federation IDs and the token file
        self.auth = "api-key" if api_key else "wif" if wif else "login"

    def _env(self, workspace: Path, log_dir: Path) -> dict:
        gitcfg = log_dir / "bot.gitconfig"
        gitcfg.write_text("[user]\n\tname = self-healing-fv bot\n\temail = bot@localhost\n")
        env = _clean_env()
        env.update({
            "LEAN_NUM_THREADS": str(self.lean_threads),
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "GIT_CEILING_DIRECTORIES": str(workspace.parent), "GIT_CONFIG_GLOBAL": str(gitcfg),
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        if self.api_key:
            env.update({self.api_key_env: self.api_key, "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"})
        elif self.wif:
            env.update({**self.wif, "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"})
        return env

    def _denied(self) -> list[str]:
        """The tool denylist, plus no reads or edits where the WIF token file lives (`//` marks an
        absolute path in Claude Code's permission rules)."""
        if not self.wif:
            return DISALLOWED
        d = str(Path(self.wif[self.keyless.file_var]).parent).lstrip("/")
        return DISALLOWED + [f"Read(//{d}/**)", f"Edit(//{d}/**)"]

    def version(self) -> str | None:
        try:
            p = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30)
            return p.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            return None

    def run(self, task: RepairTask, workspace: Path, budget: Budget, log_dir: Path,
            progress: Progress) -> Attempt:
        log_dir.mkdir(parents=True, exist_ok=True)
        mcp = log_dir / "mcp.json"
        mcp.write_text(json.dumps({"mcpServers": {"lean-lsp": {
            "command": "uvx", "args": [LEAN_LSP_MCP],
            "env": {"LEAN_PROJECT_PATH": str(workspace), "LEAN_NUM_THREADS": str(self.lean_threads)}}}}))
        prompt = build_prompt(task)
        (log_dir / "prompt.md").write_text(prompt)
        cmd = ["claude", "-p", prompt, "--model", self.model, "--output-format", "stream-json", "--verbose",
               "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", str(mcp),
               "--no-session-persistence", "--allowedTools", *ALLOWED, "--disallowedTools", *self._denied()]
        if budget.turns is not None:
            cmd += ["--max-turns", str(budget.turns)]
        if budget.usd is not None:  # Claude Code's own cap, as a second line behind the pipeline's
            cmd += ["--max-budget-usd", f"{budget.usd:.2f}"]
        if task.context_dir:
            cmd += ["--add-dir", str(task.context_dir)]
        if task.structured:
            cmd += ["--json-schema", json.dumps(DIAGNOSIS_SCHEMA)]
        transcript = log_dir / "transcript.jsonl"
        att = Attempt(adapter=self.name, model=self.model, theorem=task.theorem, transcript=str(transcript))
        t0 = time.time()
        proc = subprocess.Popen(cmd, cwd=workspace, env=self._env(workspace, log_dir), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
        stderr: list[str] = []
        drain = threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True)
        drain.start()  # stderr is read concurrently, so a chatty session cannot block on a full pipe
        timed_out = threading.Event()

        def kill():
            timed_out.set()
            _terminate(proc)
        timer = threading.Timer(budget.minutes * 60, kill)
        timer.start()
        result, turns, per_call = None, 0, {}
        try:
            with open(transcript, "w") as out:
                for line in proc.stdout:
                    out.write(line)
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = ev.get("type")
                    if kind == "system" and ev.get("subtype") == "init":
                        att.resolved_model = ev.get("model")
                    elif kind == "assistant":
                        turns += 1
                        msg = ev.get("message", {})
                        if msg.get("usage"):  # per API call; output counts here are partial
                            per_call[msg.get("id") or turns] = msg["usage"]
                        for part in msg.get("content", []):
                            if part.get("type") == "tool_use":
                                progress(f"turn {turns}: {_describe(part)}")
                    elif kind == "result":
                        result = ev
            proc.wait()
        finally:
            timer.cancel()
            drain.join(timeout=10)
        att.seconds = round(time.time() - t0, 1)
        att.turns = turns
        if result:
            usage = result.get("usage") or {}
            att.tokens = costs.normalize(usage)
            att.tokens_complete = True
            if result.get("total_cost_usd") is not None:
                att.reported_cost_usd = float(result["total_cost_usd"])
            att.resolved_model = att.resolved_model or next(iter(result.get("modelUsage") or {}), None)
            att.turns = int(result.get("num_turns") or turns)
            att.diagnosis = validate_diagnosis(result.get("structured_output"))
            att.final_message = (att.diagnosis or {}).get("summary") or (result.get("result") or "").strip()
            att.stop = STOPS.get(result.get("subtype"), "error")
            if result.get("is_error") and att.stop == "done":
                # An API error ends the session as "success" with the error as its text (e.g. a WIF
                # rule that refuses the job: "API Error: Token exchange failed …"). Report it as one;
                # with no model reply at all, as zero turns, which the pipeline treats as an
                # infrastructure failure, not a reason to retry.
                att.stop, att.error = "error", att.final_message[-2000:]
                if not turns:
                    att.turns = 0
            elif att.stop == "done":
                gave_up = att.diagnosis["outcome"] == "gave-up" if att.diagnosis else GIVE_UP in att.final_message
                att.stop = "gave-up" if gave_up else "done"
        elif per_call:
            # Killed before the final usage report: sum what each API call reported. Input and cache
            # counts are exact per call; output counts are not final, so this is a lower bound.
            total: dict = {}
            for u in per_call.values():
                for k, v in costs.normalize(u).items():
                    total[k] = total.get(k, 0) + v
            att.tokens = total
        if timed_out.is_set():
            att.stop = "timeout"
        elif result is None:
            # A crash prints minified source first; lead with its "error:" line so the report shows it.
            err = "".join(stderr)
            first = next((l.strip() for l in err.splitlines() if l.startswith("error:")), "")
            att.error = (first + "\n\n" + err[-2000:]).strip() if first else err[-2000:]
        return att


def _clean_env() -> dict:
    """This process's environment without model credentials, Claude Code settings, or GitHub's
    token-minting credential; each mode then adds exactly what it needs."""
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "ACTIONS_ID_TOKEN_REQUEST_"))}


def _terminate(proc: subprocess.Popen, grace: float = 10) -> None:
    """SIGTERM the process group, then SIGKILL if it is still alive after `grace` seconds."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue


def _describe(part: dict) -> str:
    name, inp = part.get("name", "?"), part.get("input") or {}
    if name == "Bash":
        return inp.get("command", "")[:70]
    if name in ("Read", "Edit", "MultiEdit"):
        return f"{name.lower()} {Path(inp.get('file_path', '')).name}"
    return name.replace("mcp__lean-lsp__", "")
