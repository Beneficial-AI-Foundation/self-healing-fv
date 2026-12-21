"""A target whose CI fails on warnings (`[lean] ci_fails_on_warnings`, DESIGN.md §3.6, 2026-12-21).

The weekly Aeneas update of 2026-12-21 reported curve25519-dalek "all repaired" while its CI (`lake
build --wfail`) would still fail on a deprecated lemma (`div_left_inj'`), and SPQR's manual bump (PR
855) needed linter fixes the bot never saw. With the flag:

- the live analysis treats a proof that builds but gives such a warning as broken (stubbed, then
  repaired like any other: the gate lets the bot edit only broken proofs), and lists warnings that no
  proof edit can fix (a definition, a statement) for a human; `declaration uses 'sorry'` never counts;
- the sweep replaces a deprecated name by the one Lean names, without a model;
- the bump's build counts such warnings as a failure, so the repair runs;
- the report, the bump's PR body and the tracking-issue row say what CI would still fail on.

Display and routing only: the gate reads no warnings.
"""
from __future__ import annotations

import shutil
import types
from pathlib import Path

import pytest

from mining.mine_history import CONFIG_DEFAULTS, Miner
from replay import replay_case
from replay.replay_case import analyze_broken, ci_warnings, parse_diags
from shfv import bump, pipeline, report
from shfv.agents.base import RepairTask
from shfv.agents.prompt import build_prompt

FIXTURE = Path(__file__).parent / "gate" / "fixture"

WARNED = '''import Toy.Funs

theorem new_lemma (x : Nat) : x ≤ x + 1 := by
  omega

@[deprecated new_lemma (since := "2026-11-07")]
theorem old_lemma (x : Nat) : x ≤ x + 1 := by
  omega

def oldConst : Nat := 3

@[deprecated oldConst (since := "2026-11-07")]
def olderConst : Nat := 3

theorem uses_old (x : Nat) : x ≤ x + 1 := by
  exact old_lemma x

theorem unused_fun (x : Nat) : x ≤ x + 1 :=
  (fun (y : Nat) => Nat.le_succ x) 0

theorem stubbed_already (x : Nat) : x * 1 = x := by
  sorry

def uses_old_def : Nat := olderConst

theorem clean (x : Nat) : x ≤ x + 2 := by
  omega
'''


def run_analysis(root: Path, warnings_fail: bool) -> tuple[dict, str]:
    tree = root / "tree"
    shutil.copytree(FIXTURE, tree, ignore=shutil.ignore_patterns(".lake"))
    (tree / "Toy" / "Specs.lean").write_text(WARNED)
    cfg = {**CONFIG_DEFAULTS, "lean_root": "", "extraction": ["Toy/Funs.lean"], "external": ["Toy/FunsExternal.lean"],
           "toolchain": ["lean-toolchain", "lakefile.toml"], "proof_roots": ["Toy/"]}
    logs = root / "logs"
    logs.mkdir()
    res = analyze_broken(tree, tree, cfg, Miner(None, cfg), logs, warnings_fail=warnings_fail)
    return res, (tree / "Toy" / "Specs.lean").read_text()


@pytest.fixture(scope="module")
def warned(tmp_path_factory):
    return run_analysis(tmp_path_factory.mktemp("warned"), True)


def test_a_proof_with_a_warning_ci_fails_on_is_a_break(warned):
    res, text = warned
    assert res["verdict"] == "break confirmed", res
    assert set(res["broken_proofs"]) == {"Toy/Specs.lean::uses_old", "Toy/Specs.lean::unused_fun"}, res["broken_proofs"]
    kinds = {d["decl"]: d for d in res["broken_proofs_detail"]}
    assert kinds["uses_old"]["warning"] and kinds["uses_old"]["kind"] == "deprecated", kinds
    assert kinds["unused_fun"]["warning"] and kinds["unused_fun"]["kind"] == "linter", kinds
    # Stubbed like any break; the clean proof and the sorry already there are left alone.
    assert "theorem uses_old (x : Nat) : x ≤ x + 1 := by sorry" in text
    assert "theorem clean (x : Nat) : x ≤ x + 2 := by\n  omega" in text
    assert "stubbed_already" not in " ".join(res["broken_proofs"])


def test_a_warning_outside_proofs_is_for_a_human(warned):
    res, _ = warned
    assert [(w["decl"], w["where"], w["kind"]) for w in res["ci_warnings"]] == [("uses_old_def", "definition", "deprecated")], \
        res["ci_warnings"]
    assert not res["statement_errors"] and not res["definition_broken"]  # a warning is not an error


def test_the_sweep_uses_the_name_lean_gives(warned):
    """On Lean's own message: the deprecated name on the warned line becomes the one Lean names."""
    res, _ = warned
    d = next(x for x in res["broken_proofs_detail"] if x["decl"] == "uses_old")
    assert replay_case.DEPRECATED_RE.search(d["msg"]), d["msg"]
    fixed = pipeline.rename_deprecated(WARNED, d)
    assert "  exact new_lemma x\n" in fixed and fixed.count("old_lemma") == WARNED.count("old_lemma") - 1


def test_without_the_flag_warnings_are_not_breaks(tmp_path):
    res, text = run_analysis(tmp_path, False)
    assert res["verdict"] == "no break: broken state builds green", res["verdict"]
    assert not res["broken_proofs"] and not res["ci_warnings"]
    assert text == WARNED


def test_a_warning_the_base_had_is_not_the_changes():
    st = [{"severity": "warning", "file": "A.lean", "line": 9, "col": 2, "msg": "unused variable `h`\nnote: …"}]
    base = [{**st[0], "line": 4}]  # the same warning, moved by the change
    assert replay_case.warning_key(ci_warnings(st)[0]) in {replay_case.warning_key(w) for w in ci_warnings(base)}


def test_which_warnings_count():
    out = "\n".join([
        "warning: ./Toy/A.lean:3:8: declaration uses 'sorry'",
        "warning: ./Toy/A.lean:5:8: declaration uses `sorry`",
        "warning: ./Toy/A.lean:7:6: `div_left_inj'` has been deprecated: Use `div_left_inj₀` instead",
        "warning: ./Toy/A.lean:9:2: unused variable `h`",
        "note: this linter can be disabled with `set_option linter.unusedVariables false`",
        "warning: ./Toy/A.lean:11:2: something else",
    ])
    got = [(w["line"], w["kind"]) for w in ci_warnings(parse_diags(out))]
    assert got == [(7, "deprecated"), (9, "linter"), (11, "warning")]


@pytest.mark.parametrize("line, msg, want", [
    # curve25519-dalek Proofs/Ristretto/CtEq.lean:29 on Mathlib v4.36.0 (`alias div_left_inj' := div_left_inj₀`).
    ("  rw [div_mul_div_comm, div_mul_div_comm, div_left_inj' hz]",
     "`div_left_inj'` has been deprecated: Use `div_left_inj₀` instead",
     "  rw [div_mul_div_comm, div_mul_div_comm, div_left_inj₀ hz]"),
    # The older wording, a namespaced name written in full.
    ("  exact Nat.foo_bar h", "`Nat.foo_bar` has been deprecated, use `Nat.foo_baz` instead", "  exact Nat.foo_baz h"),
    # Written short (under `open Nat`, or by dot notation): replaced short.
    ("  exact h.foo_bar", "`Nat.foo_bar` has been deprecated: use `Nat.foo_baz` instead", "  exact h.foo_baz"),
    # Another namespace: the full new name.
    ("  simp [foo_bar]", "`Nat.foo_bar` has been deprecated: use `Int.qux` instead", "  simp [Int.qux]"),
    # A longer name that only contains it is not touched.
    ("  exact foo_bar' h", "`foo_bar` has been deprecated: use `foo_baz` instead", "  exact foo_bar' h"),
])
def test_rename_deprecated(line, msg, want):
    src = f"theorem t : True := by\n{line}\n"
    assert pipeline.rename_deprecated(src, {"line": 2, "msg": msg}) == f"theorem t : True := by\n{want}\n"


def test_a_repair_that_leaves_its_warning_is_not_done(tmp_path):
    (tmp_path / "A.lean").write_text("theorem a : True := by\n  trivial\n\ntheorem b : True := by\n  have h := 1\n  trivial\n")
    out = ("warning: ./A.lean:5:7: unused variable `h`\n"
           "warning: ./A.lean:2:2: declaration uses 'sorry'\n")
    self = types.SimpleNamespace(warnings_fail=True)
    b = {"file": "A.lean", "key": "b"}
    assert [w["line"] for w in pipeline.Run.theorem_warnings(self, tmp_path, b, out)] == [5]
    assert pipeline.Run.theorem_warnings(self, tmp_path, {"file": "A.lean", "key": "a"}, out) == []
    assert pipeline.Run.theorem_warnings(types.SimpleNamespace(warnings_fail=False), tmp_path, b, out) == []


def test_the_prompt_says_it_is_a_warning():
    task = RepairTask(case_id="c", theorem="T.uses_old", decl="uses_old", file="Toy/Specs.lean", line=15,
                      errors=["`old_lemma` has been deprecated: Use `new_lemma` instead"], cause="aeneas",
                      trigger="the change", toolchain="v4.36.0", warning=True)
    p = build_prompt(task)
    assert "Its proof still builds, but since the change it gives a warning, and the repository's CI fails on warnings" in p
    assert "builds with no errors and no warnings in `uses_old`" in p
    assert "Its proof worked before the change" in build_prompt(RepairTask(**{**task.__dict__, "warning": False}))


REP = {"case_id": "dalek-live", "inputs": {"change_subject": "Bump Aeneas", "change_commit": "a" * 40, "live": True, "cause": "aeneas",
                                           "repo": "dalek-cryptography/curve25519-dalek", "repo_lean_root": "curve25519-dalek/lean"},
       "agent": {"adapter": "claude-code", "model": "m"}, "totals": {"wall_seconds": 60},
       "broken": {"proofs": ["a", "b"], "statements": [], "excluded_modules": []},
       "repairs": [{"theorem": "a", "outcome": "repaired"}, {"theorem": "b", "outcome": "repaired", "warning": True}],
       "escalations": [], "verdict": "accepted",
       "ci_warnings": [{"file": "curve25519-dalek/lean/Proofs/X.lean", "line": 12, "kind": "deprecated", "decl": "xdef",
                        "msg": "`foo` has been deprecated: Use `bar` instead"}]}


def test_the_report_names_the_warnings_ci_fails_on():
    from tests.test_report import minimal_report
    r = minimal_report(broken={"proofs": ["T", "U"], "statements": []},
                       repairs=[{**minimal_report()["repairs"][0], "warning": True}],
                       ci_warnings=REP["ci_warnings"])
    md = report.render(r)
    assert "| **Broken** | 2 proofs (1 only for a warning the repo's CI fails on) · 0 statements |" in md
    assert "**Warnings the repo's CI fails on** (1;" in md and "Proofs/X.lean:12 `foo` has been deprecated" in md


def test_the_bump_leaves_them_for_a_human_and_counts_what_was_not_checked():
    items = bump.left_items(REP)
    assert [(i["name"], i["label"], i["lean"]) for i in items] == [("xdef", "ci-warning", "`foo` has been deprecated: Use `bar` instead")]
    rec = {"github": "dalek-cryptography/curve25519-dalek", "outcome": "broken", "steps": []}
    spqr = {**REP, "ci_warnings": [], "broken": {"proofs": ["p"], "statements": [], "excluded_modules": ["M"] * 398}}
    assert bump.cell(rec, spqr)["broken_detail"] == "1 proof, 0 statements, 398 modules not checked"


def test_the_bumps_build_counts_warnings_as_a_failure(tmp_path):
    r = bump.sh("printf 'warning: ./A.lean:1:0: unused variable `h`\\nwarning: ./B.lean:2:0: declaration uses '\"'\"'sorry'\"'\"'\\n"
                "warning: ./A.lean:1:0: unused variable `h`\\n'", tmp_path, tmp_path / "log", errors=True)
    assert r["warnings"] == ["warning: ./A.lean:1:0: unused variable `h`"], r


def test_only_warnings_outside_proofs_is_not_a_clean_no_break():
    rec = {"github": "org/repo", "outcome": "broken", "steps": []}
    assert bump.classify(rec, {**REP, "verdict": "no-break"}) == "no break, but the repo's CI fails on its warnings"
    assert bump.classify(rec, {**REP, "verdict": "no-break", "ci_warnings": []}) == "no break"
