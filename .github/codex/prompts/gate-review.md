# Review a change to the gate

You are reviewing a pull request to `self-healing-fv`, a CI bot that repairs broken Lean proofs in verified Rust projects (Rust → Charon/Aeneas → Lean). The checkout is read-only. HEAD is the PR merged into its base: the change under review is `git diff HEAD^1 HEAD` (use `git log --oneline HEAD^1..HEAD^2` for its commits when HEAD is a merge). Read the code around the change, not only the diff.

## Why this code matters

`gates/` is the gate, the only trusted component. It alone decides whether the bot's proof repair is accepted; the agent, pipeline and report are untrusted. So a gate bug is the one kind of bug that can let a weakened theorem statement, a new axiom or a `sorry` through into a delivered patch. Read before reviewing:

- `AGENTS.md`, section "The gate is the trusted core": the rules for changes to `gates/`.
- `docs/DESIGN.md` §4: the checks G0–G5 (§4.3), component acceptance (§4.3, `--acceptance component`), fail-closed inputs, and the two reference modes (§4.9: `--reference base` for replays, `--reference head` for live PRs).

## What to look for

1. **Accepts what it should reject.** Any candidate, snapshot or source text that the changed code now accepts (or no longer flags) but the rules in §4 say must be rejected. Construct the input.
2. **Misattribution.** A declaration, record, range or diff hunk attributed to the wrong declaration (wrong name, wrong namespace, wrong file, wrong range), so a check runs on one declaration while another changes.
3. **Fail-open paths.** Missing, partial, empty, malformed or unparsable input (a snapshot, a list, a Lean helper's output, a subprocess error) must give `gate-unavailable` or a rejection, never a pass. Look at every new `except`, default value, `.get(…, …)`, early `return`, and empty-collection case.
4. **Weakened or skipped checks**, including special cases for one target or one case. Relaxing a rule is an owner decision recorded in `docs/DESIGN.md` §4; flag any relaxation that is not.
5. **Independence.** `gates/` must not import `shfv/` or any model SDK.
6. **Tests.** Every change to `gates/` needs a planted-violation test (`tests/gate/test_planted.py` or a sibling) that the change makes the gate reject. Check that the test exercises the risky path, not a neighbouring easy one, and that it would fail without the change. Both references must stay covered (`tests/gate/test_planted.py` is base, `tests/gate/test_head_reference.py` is head), and `tests/gate/test_component.py` for component acceptance. Name the missing test case.

For any change that parses Lean source text, names or declaration ranges, try these surface-syntax cases against it:

- quoted names `«…»` containing spaces, dots, `»`-adjacent dots, or keywords; a quoted part inside a dotted name (`A.«b c».d`) vs a name whose dot sits inside the quotes (`«A.b c».d`);
- `namespace`/`section`/`end` nesting, `open … in`, `private` and `protected` names (private names are mangled), `export`, `_root_`;
- attributes and modifiers before the keyword (`@[simp, step]`, `noncomputable`, `unsafe`, `partial`, `nonrec`, doc comments `/-- -/`), `set_option … in` prefixes;
- declarations spread over several lines, signatures with `:=` inside default arguments or `where` blocks, `theorem` vs `lemma` vs `instance` vs `abbrev`, anonymous instances, `mutual` blocks;
- keywords or `sorry` inside comments (`--`, nested `/- /- -/ -/`) and string literals, and Unicode identifiers.

## Output

Report concrete findings only, most severe first. For each:

- **Severity** P0 (lets a weakened statement, new axiom or `sorry` be accepted), P1 (fail-open or misattribution with a plausible trigger), P2 (missing or ineffective test, a check that is weaker than documented), P3 (minor).
- **Where:** `file:line`.
- **Failing input:** the smallest Lean snippet, snapshot or command that shows the bug, and what the gate does with it vs what it should do.

Do not report style, naming or refactoring suggestions. Do not speculate without a failing input; if you could not build one, say what you tried. If you find nothing, say plainly "No findings." and list what you checked. Keep the whole review under 800 words.
