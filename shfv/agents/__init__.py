"""The agent adapters, by the name a target config's `[agent] adapter` uses (DESIGN.md §7.1)."""
from .claude_code import ClaudeCode
from .codex_cli import CodexCLI

ADAPTERS = {"claude-code": ClaudeCode, "codex": CodexCLI}
