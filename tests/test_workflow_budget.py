"""The repair workflows leave the per-run cost cap to the target config (docs audit 2026-12-21, item 9):
their `per_run_usd` input defaults to empty, and replay.yml passes `--per-run-usd` only when it is set,
so `[budget] per_run_usd` in targets/<name>.toml applies in CI too. A plain text check."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


@pytest.mark.parametrize("name", ["replay.yml", "live.yml", "pr-repair.yml"])
def test_the_cost_cap_input_defaults_to_the_target_config(name):
    text = (WORKFLOWS / name).read_text()
    defaults = re.findall(r'per_run_usd:\s*(?:\{[^}]*default:\s*"([^"]*)"[^}]*\}|\n(?:\s+\w+:.*\n)*?\s+default:\s*"([^"]*)")', text)
    assert defaults, f"{name}: no per_run_usd input"
    assert all((a or b) == "" for a, b in defaults), f"{name}: per_run_usd defaults {defaults}"


def test_replay_passes_the_cap_only_when_it_is_set():
    text = (WORKFLOWS / "replay.yml").read_text()
    uses = [line.strip() for line in text.splitlines() if '--per-run-usd' in line]
    assert uses and all(u.startswith('[ -z "$PER_RUN_USD" ] ||') for u in uses), uses
