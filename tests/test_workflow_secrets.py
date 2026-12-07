"""The Codex review of gate PRs and the repair bot use separate model keys (docs/ACTIONS.md,
"Codex review of gate PRs"): .github/workflows/gate-review.yml reads only its own secret,
GATE_REVIEW_OPENAI_API_KEY, and no other workflow reads that one. Each key then has its own
budget and can be revoked alone. A plain text check of the workflows' `${{ }}` expressions."""
from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
REVIEW = "gate-review.yml"
REVIEW_KEY = "GATE_REVIEW_OPENAI_API_KEY"

EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)
NAMED = re.compile(r"\bsecrets\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_-]*)|\[\s*['\"]([^'\"]+)['\"]\s*\])")


def secrets_used(text: str) -> set[str]:
    """Every secret a workflow's expressions read. `secrets` used whole (`toJSON(secrets)`) or
    `secrets: inherit` counts as '*', i.e. all of them."""
    used = set()
    for expr in EXPR.findall(text):
        used |= {a or b for a, b in NAMED.findall(expr)}
        if re.search(r"\bsecrets\b(?!\s*[.\[])", expr):
            used.add("*")
    if re.search(r"^\s*secrets\s*:\s*inherit\b", text, re.M):
        used.add("*")
    return used


def test_review_reads_only_its_own_key():
    assert secrets_used((WORKFLOWS / REVIEW).read_text()) == {REVIEW_KEY}


def test_no_other_workflow_touches_the_review_key():
    others = [p for p in sorted(WORKFLOWS.glob("*.y*ml")) if p.name != REVIEW]
    assert others
    for p in others:
        text = p.read_text()
        assert REVIEW_KEY not in text, p.name
        assert "*" not in secrets_used(text), f"{p.name} passes all secrets"


def test_secrets_used_sees_every_form():
    assert secrets_used("x: ${{ secrets.A }} ${{ secrets['B'] }}") == {"A", "B"}
    assert secrets_used("x: ${{ toJSON(secrets) }}") == {"*"}
    assert secrets_used("jobs:\n  j:\n    secrets: inherit\n") == {"*"}
    assert secrets_used("# secrets.py is not an expression") == set()
