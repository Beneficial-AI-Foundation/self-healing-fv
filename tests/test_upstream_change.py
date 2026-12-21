"""The copy advice quotes upstream's own change on a copy's failing line (shfv/context.py), from
SPQR PR 855: the header linter copy needed one argument, not a re-copy."""
from shfv import context, report

OLD = "  duplicateImportsCheck imports\n  let errors ← directoryDependencyCheck mainModule\n"
NEW = "  duplicateImportsCheck imports\n  let errors ← directoryDependencyCheck srcDir mainModule\n"
LINE = "  let errors ← Mathlib.Linter.directoryDependencyCheck mainModule"


def test_upstream_change_finds_the_same_call():
    assert context.upstream_change(LINE, OLD, NEW) == {
        "name": "directoryDependencyCheck", "old": "let errors ← directoryDependencyCheck mainModule",
        "new": "let errors ← directoryDependencyCheck srcDir mainModule"}


def test_no_change_or_several_uses_gives_nothing():
    assert context.upstream_change(LINE, OLD, OLD) is None
    assert context.upstream_change(LINE, OLD + OLD, NEW + NEW) is None


def test_copy_advice_quotes_it_and_still_offers_the_re_copy():
    c = {"path": "HeaderLinter/", "upstream": "Mathlib's header linter", "package": "mathlib", "rev": "f" * 40,
         "url": "https://github.com/leanprover-community/mathlib4/blob/x/Mathlib/Tactic/Linter/Header.lean",
         "note": "the configurable license line"}
    plain = report.copy_advice({"copy_of": c})
    assert "re-copy it from" in plain and "Upstream changed" not in plain
    advice = report.copy_advice({"copy_of": {**c, "upstream_change": context.upstream_change(LINE, OLD, NEW)}})
    assert "Upstream changed the same call: `let errors ← directoryDependencyCheck mainModule` became " \
           "`let errors ← directoryDependencyCheck srcDir mainModule`" in advice
    assert "otherwise re-copy it" in advice
