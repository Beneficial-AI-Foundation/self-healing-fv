# AGENTS.md: gates/

The gate is the trusted core: it alone decides whether a repair is accepted, so a bug here can let a weakened theorem statement, a new axiom or a `sorry` through. The rules for changing it are in the root `AGENTS.md` ("The gate is the trusted core"); the acceptance rules are in `docs/DESIGN.md` §4 (§4.3 checks and component acceptance, §4.9 reference modes).

## Code Review Rules

Treat as P0/P1 and report with a concrete failing input:

- an input the change now accepts that `docs/DESIGN.md` §4 says must be rejected;
- a declaration, record or range attributed to the wrong declaration (names are not strings: try `«…»` quoted parts with spaces or dots, namespaces, `private` names);
- a fail-open path: missing, partial or unparsable input must give `gate-unavailable` or a rejection, never a pass;
- a weakened, skipped or special-cased check that `docs/DESIGN.md` §4 does not record as an owner decision;
- an import of `shfv/` or a model SDK from `gates/`;
- a change without a planted-violation test that fails without it, or that leaves either reference uncovered (`tests/gate/test_planted.py` base, `tests/gate/test_head_reference.py` head; `tests/gate/test_component.py` for component acceptance).

The full review prompt, used by `.github/workflows/gate-review.yml`, is `.github/codex/prompts/gate-review.md`.
