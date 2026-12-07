"""The report's context from the case workspace (shfv/context.py) and how the report reads with it:
the December 2026 replays (dalek's Aeneas bump stopped at `EllipticCurve`, PR 933's `SIXTEEN_P_spec`,
SPQR's broken `HeaderLinter/` copy)."""
import json

from shfv import context
from shfv.brief import brief
from shfv.report import link, render, short_pin
from tests.test_report import minimal_report


def live_report(**kw):
    r = minimal_report(broken={"proofs": [], "statements": []}, repairs=[], totals={"wall_seconds": 60})
    r["inputs"].update(live=True, change_pr=None, change_pr_url=None, repo_lean_root="crate/lean",
                       pin_changes={"lean": ["leanprover/lean4:v4.36.0-rc2", "leanprover/lean4:v4.36.0"],
                                    "aeneas": ["nightly-2026.11.10-0d21a9e", "nightly-2026.12.04-bdd300b"],
                                    "mathlib": ["9d581df" + "0" * 33, "fc4f59e" + "0" * 33]})
    r.update(kw)
    return r


def test_pins_print_the_commit_of_a_release_tag():
    assert short_pin("aeneas", "nightly-2026.11.10-0d21a9e") == "0d21a9e"
    assert short_pin("mathlib", "fc4f59e577feb1a4956671bc04ac18aaaf8cd842") == "fc4f59e"
    assert short_pin("lean", "leanprover/lean4:v4.36.0") == "v4.36.0"
    assert short_pin("Cli", "v4.36.0") == "v4.36.0" and short_pin("aeneas", None) == "none"
    md = render(live_report(live_analysis={"other_errors": []}))
    assert "Aeneas `0d21a9e` → `bdd300b`" in md and "`nightly`" not in md


def test_a_link_never_doubles_the_lean_root():
    r = live_report()
    for f in ("crate/lean/Crate/Funs.lean", "Crate/Funs.lean"):
        assert link(r, f, 3, "Funs.lean").endswith("/blob/" + "c" * 40 + "/crate/lean/Crate/Funs.lean#L3)")


def dependency_workspace(tmp_path):
    project = tmp_path / "broken" / "crate" / "lean"
    (project / ".lake" / "packages" / "EllipticCurve" / "EllipticCurve" / "Weierstrass").mkdir(parents=True)
    (project / ".lake" / "packages" / "EllipticCurve" / "EllipticCurve" / "Weierstrass" / "Iso.lean").write_text("")
    (project / "Proofs").mkdir()
    (project / "Proofs" / "A.lean").write_text("")
    (project / "lake-manifest.json").write_text(json.dumps({"packages": [
        {"name": "aeneas", "url": "https://github.com/AeneasVerif/aeneas.git", "rev": "b" * 40, "subDir": "backends/lean"},
        {"name": "EllipticCurve", "url": "https://github.com/Org/elliptic-curve.git", "rev": "4015c7c" + "a" * 33}]}))
    return project


def test_an_error_in_a_dependency_names_the_dependency(tmp_path):
    dependency_workspace(tmp_path)
    other = [{"file": "crate/lean/EllipticCurve/Weierstrass/Iso.lean", "line": 166, "msg": "unsolved goals"},
             {"file": "crate/lean/EllipticCurve/Weierstrass/Iso.lean", "line": 180, "msg": "Unknown identifier `coeff`"}]
    r = live_report(live_analysis={"verdict": "break confirmed", "other_errors": other})
    context.enrich(r, tmp_path, {"lean": {"workspace_project": "crate/lean"}})
    p = r["live_analysis"]["other_errors"][0]["package"]
    assert p["name"] == "EllipticCurve" and p["path"] == "EllipticCurve/Weierstrass/Iso.lean"
    assert p["url"] == "https://github.com/Org/elliptic-curve/blob/4015c7c" + "a" * 33 + "/EllipticCurve/Weierstrass/Iso.lean"
    md = render(r)
    head = md.split("| | |")[0]
    assert "### ⚠️ Stopped at a dependency: `EllipticCurve` does not build" in head and "0 of 0" not in md
    assert "pinned at `4015c7c`, which the change did not move" in head and "Mathlib `9d581df` → `fc4f59e`" in head
    assert "EllipticCurve › EllipticCurve/Weierstrass/Iso.lean:166 unsolved goals" in md
    assert "crate/lean/EllipticCurve" not in md and "/blob/" + "c" * 40 + "/crate/lean/EllipticCurve" not in md
    assert "**Stopped at a dependency:** `EllipticCurve` (at `4015c7c`) does not build" in brief(r, "https://run")


def test_an_error_in_the_project_itself_is_not_a_dependency(tmp_path):
    dependency_workspace(tmp_path)
    r = live_report(live_analysis={"other_errors": [{"file": "crate/lean/Proofs/A.lean", "line": 1, "msg": "bad import"}]})
    context.enrich(r, tmp_path, {"lean": {"workspace_project": "crate/lean"}})
    e = r["live_analysis"]["other_errors"][0]
    assert "package" not in e and e["file"] == "Proofs/A.lean"
    md = render(r)
    assert "### ⚠️ Needs a human: 1 error outside theorem proofs stop the build" in md and "Stopped at" not in md


def test_an_ineligible_case_says_so_in_its_headline_and_lists_the_theorems_once():
    why = "case is ineligible: 553 module(s) of the broken state could not be checked (e.g. ForHumans)"
    rs = [{"theorem": f"Ns.{c}.T", "file": f"P/{c}.lean", "decl": "T", "outcome": "blocked-on", "attempts": [], "reason": why}
          for c in ("A", "B", "C")]
    r = live_report(repairs=rs, broken={"proofs": [x["theorem"] for x in rs], "statements": []},
                    live_analysis={"other_errors": [{"file": "ForHumans/AxiomCheck.lean", "line": 18, "msg": "uses [sorryAx]"}]})
    md = render(r)
    assert "### ⚠️ Not attempted: 3 broken proofs, but the broken state cannot be checked" in md
    assert "in `ForHumans/AxiomCheck.lean`, keep those modules from building" in md
    assert md.count("#### Not repaired") == 1 and "#### Not repaired (3) · `blocked-on`" in md
    assert all(f"[`{c}.T`]" in md for c in ("A", "B", "C"))
    assert "**Not attempted:** 553 module(s)" in brief(r, "https://run")


def statement_escalation():
    return {"theorem": "Crate.field.SIXTEEN_P_spec", "file": "Proofs/Field/SixteenP.lean", "line": 13,
            "outcome": "statement-must-change", "statement": "theorem SIXTEEN_P_spec : True", "definition": None,
            "errors": ["Application type mismatch"], "extraction_change": []}


def test_a_statement_escalation_lists_what_waits_on_it():
    recs = {
        "Crate.field.SIXTEEN_P_spec": {"module": "Proofs.Field.SixteenP", "uses": [], "range": [13, 0, 16, 0]},
        "Crate.field.negate_spec": {"module": "Proofs.Field.Negate", "uses": ["Crate.field.SIXTEEN_P_spec"],
                                    "range": [3, 0, 5, 0]},
        "Crate.field.sub_spec": {"module": "Proofs.Field.Sub", "uses": ["Crate.field.SIXTEEN_P_spec"], "range": [1, 0, 2, 0]},
        # Uses it only through negate_spec: counted, not named.
        "Theorems.neg": {"module": "ForHumans.Theorems", "uses": ["Crate.field.SIXTEEN_P_spec", "Crate.field.negate_spec"],
                         "range": [1, 0, 1, 40]},
        # Names something that merely ends the same way: not a mention.
        "Crate.other": {"module": "Proofs.Field.Sub", "uses": ["Crate.field.SIXTEEN_P_spec"], "range": [4, 0, 4, 40]}}
    sources = {"Proofs/Field/SixteenP.lean": "", "ForHumans/Theorems.lean": "theorem neg := by simp [negate_spec]",
               "Proofs/Field/Negate.lean": "\n\ntheorem negate_spec := by\n  have := SIXTEEN_P_spec\n  rfl",
               "Proofs/Field/Sub.lean": "theorem sub_spec := by\n  simp [FieldElement51.SIXTEEN_P_spec]\n\n"
                                        "theorem other := MY_SIXTEEN_P_spec"}
    B = {"records": recs, "sources": sources}
    K = {"modules": {"Proofs.Field.SixteenP": "failed", "Proofs.Field.Negate": "blocked", "Proofs.Field.Sub": "blocked",
                     "ForHumans.Theorems": "blocked", "Proofs.Other": "observed"}}
    r = live_report(escalations=[statement_escalation()], broken={"proofs": [], "statements": ["Crate.field.SIXTEEN_P_spec"]})
    context.waiting(r, B, K)
    w = r["escalations"][0]["waiting"]
    assert w["direct"] == ["Crate.field.negate_spec", "Crate.field.sub_spec"] and w["users_n"] == 4
    assert w["modules_n"] == 3
    md = render(r)
    lead = md.split("| | |")[0]
    assert ("**What waits on it:** 3 modules cannot be built until it is fixed; `negate_spec` and `sub_spec` use it "
            "directly; 4 declarations of the base depend on it.") in lead
    assert "(e.g. `ForHumans.Theorems`, `Proofs.Field.Negate`, `Proofs.Field.Sub`)" in md
    assert "Waiting on `SIXTEEN_P_spec`: 3 modules" in brief(r, "https://run")


def test_with_two_failing_modules_blocked_ones_are_not_pinned_on_either():
    B = {"records": {"Crate.field.SIXTEEN_P_spec": {"module": "Proofs.Field.SixteenP", "uses": []}},
         "sources": {"Proofs/Field/SixteenP.lean": ""}}
    K = {"modules": {"Proofs.Field.SixteenP": "failed", "Proofs.Other": "failed", "Proofs.Field.Negate": "blocked"}}
    r = live_report(escalations=[statement_escalation()])
    context.waiting(r, B, K)
    assert r["escalations"][0]["waiting"]["modules_n"] == 0


HEADER_CFG = {"protected": {"build_config": ["lakefile.toml", "HeaderLinter/"], "extracted": [], "trusted_models": []},
              "copies": [{"path": "HeaderLinter/", "upstream": "Mathlib's header linter", "package": "mathlib",
                          "url": "https://github.com/leanprover-community/mathlib4/blob/{rev}/Mathlib/Tactic/Linter/Header.lean"}]}


def header_linter_report():
    e = {"theorem": "Mathlib'.Linter.Style.header.headerLinter", "file": "HeaderLinter/Basic.lean", "line": "444",
         "outcome": "statement-must-change", "statement": "def headerLinter : Linter",
         "definition": "def headerLinter : Linter where run := …", "errors": ["Application type mismatch"],
         "extraction_change": [], "waiting": {"modules_n": 384, "modules": ["Spqr"], "users_n": 1, "direct": [],
                                              "direct_n": 0}}
    gp = {"theorem": "Fips203.gammaPoly_natDegree", "file": "Spqr/Spec.lean", "decl": "gammaPoly_natDegree",
          "outcome": "proof-hard", "reason": "the agent gave up", "attempts": []}
    return live_report(escalations=[e], repairs=[gp], broken={"proofs": [gp["theorem"]], "statements": [e["theorem"]]})


def test_a_broken_protected_copy_of_mathlib_is_named_and_left_to_a_human():
    """SPQR's Aeneas bump (2026-12-04): its `HeaderLinter/` copy of Mathlib's linter broke on the new Mathlib."""
    r = header_linter_report()
    context.protected_files(r, HEADER_CFG)
    e = r["escalations"][0]
    assert e["protected"] == "build_config"
    assert e["copy_of"]["url"] == ("https://github.com/leanprover-community/mathlib4/blob/fc4f59e" + "0" * 33
                                   + "/Mathlib/Tactic/Linter/Header.lean")
    md = render(r)
    lead = md.split("| | |")[0]
    assert "### ⚠️ Needs a human: protected file `HeaderLinter/Basic.lean` no longer builds" in lead
    assert "the bot never edits it" in lead and "repo-local copy of Mathlib's header linter" in lead
    assert "re-copy it from [the upstream file](https://github.com/leanprover-community/mathlib4/blob/fc4f59e" in lead
    assert "384 modules cannot be built until it is fixed" in lead and "1 broken proof elsewhere" in lead
    assert "**Protected file** (`build_config` in the target config)" in md
    assert "spec decision" not in md
    assert "is protected (build config): the bot never edits it. It is a repo-local copy" in brief(r, "https://run")


def test_a_protected_file_without_a_copy_hint_is_still_named():
    r = header_linter_report()
    context.protected_files(r, {**HEADER_CFG, "copies": []})
    assert r["escalations"][0]["protected"] == "build_config" and "copy_of" not in r["escalations"][0]
    md = render(r)
    assert "protected file `HeaderLinter/Basic.lean` no longer builds" in md and "repo-local copy" not in md


def test_an_unprotected_statement_keeps_the_spec_headline():
    r = live_report(escalations=[statement_escalation()], broken={"proofs": [], "statements": ["Crate.field.SIXTEEN_P_spec"]})
    context.protected_files(r, HEADER_CFG)
    assert "protected" not in r["escalations"][0]
    assert "### ⚠️ Needs a human: 1 theorem statement no longer type-checks" in render(r)


def test_enrich_without_a_workspace_changes_nothing_but_paths(tmp_path):
    r = live_report(live_analysis={"other_errors": [{"file": "crate/lean/X/Y.lean", "line": 1, "msg": "m"}]})
    context.enrich(r, tmp_path / "missing", {"lean": {}})
    assert r["live_analysis"]["other_errors"] == [{"file": "X/Y.lean", "line": 1, "msg": "m"}]
