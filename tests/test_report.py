"""The PR comment renders model output as inert, quoted text (DESIGN.md §5.4)."""
from shfv.report import render, untrusted


def test_untrusted_text_is_neutralized():
    out = untrusted("Ping @maintainer and see [here](https://evil.example/x)\nsecond line")
    assert "@maintainer" not in out and "](" not in out and "https://" not in out
    assert all(line.startswith("> ") for line in out.splitlines())


def test_untrusted_text_is_truncated():
    assert len(untrusted("x" * 10000, limit=100)) < 120


def minimal_report(**kw):
    r = {"case_id": "demo/00000000", "verdict": "escalated", "gate_version": "abc",
         "inputs": {"repo": "org/repo", "change_commit": "c" * 40, "change_pr": 1, "change_pr_url": "https://github.com/org/repo/pull/1",
                    "change_subject": "update", "cause": "aeneas", "causes": ["aeneas"], "pin_changes": {}},
         "agent": {"adapter": "claude-code", "model": "m"}, "broken": {"proofs": [], "statements": ["T"]},
         "repairs": [{"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "proof-hard", "reason": "gave up",
                      "attempts": [{"adapter": "claude-code", "model": "m", "stop": "gave-up", "turns": 3, "cost_usd": 0.1,
                                    "seconds": 5, "final_message": "@someone GIVE UP: https://x.y"}]}],
         "escalations": [], "totals": {"attempts": 1, "turns": 3, "cost_usd": 0.1, "agent_seconds": 5, "wall_seconds": 9}}
    r.update(kw)
    return r


def test_report_has_marker_and_no_live_mentions():
    md = render(minimal_report())
    assert md.startswith("<!-- self-healing-fv:report case=demo/00000000 -->")
    assert "@someone" not in md and "Needs a human" in md


def test_inherited_sorry_is_flagged_on_an_accepted_repair():
    rep = {"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "repaired", "attempts": []}
    md = render(minimal_report(verdict="accepted", broken={"proofs": ["T"], "statements": []}, repairs=[rep],
                               gate={"verdict": "accepted", "checks": {}, "inherited_sorry": {"T": ["Ns.pow2k_spec"]}}))
    assert "Rests on unproved lemmas, as before the change" in md and "`pow2k_spec`" in md


def test_incomplete_kernel_replay_is_flagged_on_an_accepted_repair():
    rep = {"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "repaired", "attempts": []}
    inc = [{"module": "Pkg.ToBytes", "stopped_at": "Ns.recompose_decomposed_limb", "native": "x"}]
    g5 = {"ok": True, "status": "ran", "violations": [], "info": {"checker": "bundled leanchecker", "incomplete": inc}}
    md = render(minimal_report(verdict="accepted", broken={"proofs": ["T"], "statements": []}, repairs=[rep],
                               gate={"verdict": "accepted", "checks": {"G5": g5}, "kernel_replay_incomplete": inc}))
    assert "Kernel replay incomplete" in md and "`recompose_decomposed_limb`" in md
    assert "**incomplete** in `ToBytes`" in md


def test_native_code_is_flagged_on_an_accepted_repair():
    rep = {"theorem": "Ns.T", "file": "A.lean", "decl": "Ns.T", "outcome": "repaired", "attempts": []}
    md = render(minimal_report(verdict="accepted", broken={"proofs": ["Ns.T"], "statements": []}, repairs=[rep],
                               gate={"verdict": "accepted", "checks": {}, "native_code": ["Ns.T"]}))
    assert "Rests on native code, as before the change" in md and "`T`" in md
    assert "Rests on native code" not in render(minimal_report(
        verdict="accepted", broken={"proofs": ["Ns.T"], "statements": []}, repairs=[rep],
        gate={"verdict": "accepted", "checks": {}, "native_code": []}))


def test_native_code_is_flagged_on_a_live_repair_too():
    rep = {"theorem": "Ns.T", "file": "A.lean", "decl": "Ns.T", "outcome": "repaired", "attempts": []}
    r = minimal_report(verdict="accepted", broken={"proofs": ["Ns.T"], "statements": []}, repairs=[rep],
                       gate={"verdict": "accepted", "checks": {}, "native_code": ["Ns.T"]})
    r["inputs"].update(live=True, base_commit="b" * 40, head_ref=None)
    md = render(r)
    assert "Rests on native code, as before the change" in md and "human" not in md.lower()


def test_failed_run_without_error_record_gives_the_gate_reason():
    rep = {"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "gate-unavailable", "attempts": [],
           "reason": "kernel replay (G5) could not run: no checker"}
    md = render(minimal_report(verdict="failed", repairs=[rep]))
    assert "`None`" not in md and "kernel replay (G5) could not run" in md


def test_report_says_what_the_tripwire_found():
    clean = {"version": 1, "verdict": "clean", "attempts": 2, "tool_calls": 30, "transcripts_missing": [], "flags": [],
             "n_flags": 0, "counts": {"outside-read:toolchain": 3}}
    assert "Tripwire: no reads outside the workspace" in render(minimal_report(tripwire=clean))
    flag = {"attempt": "01-T", "tool": "Bash", "route": "outside-read", "area": "replay-trees", "paths": [],
            "detail": "cat ../../fixed/A.lean `@someone` https://x.example", "result": "ok", "flag": True}
    md = render(minimal_report(tripwire={**clean, "verdict": "flagged", "flags": [flag], "n_flags": 1}))
    line = next(l for l in md.splitlines() if "Tripwire" in l)
    assert line.startswith("⚠️ Tripwire: 1 look(s)") and "../../fixed/A.lean" in line
    assert "@someone" not in line and "https://" not in line
    assert "Tripwire: not run" in render(minimal_report())

def test_a_sweep_repair_says_no_model_ran():
    rep = {"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "repaired", "repaired_by": "sweep",
           "attempts": []}
    md = render(minimal_report(verdict="accepted", broken={"proofs": ["T"], "statements": []}, repairs=[rep],
                               gate={"verdict": "accepted", "checks": {}}))
    assert "| sweep, no model |" in md and "0 turns" not in md


def test_audit_explains_a_statement_change_that_prints_identically():
    from shfv.pipeline import hidden_difference
    before = "(p (a (c Std.Default []) (c Chunk [])) (a (c Std.Result [0]) (b0)))"
    after = "(p (a (c Std.Default [0]) (c Chunk [])) (a (c Std.Result [0]) (b0)))"
    why = hidden_difference(before, after)
    assert "universe levels" in why and "`Std.Default.{}` → `Std.Default.{0}`" in why
    assert "`Std.Old` removed" in hidden_difference("(c Std.Old [])", "(c Std.New [])")
    stmt = {"decl": "Ns.decode", "module": "M", "before": "Default Chunk → Result", "after": "Default Chunk → Result",
            "hidden_difference": why}
    audit = {"outcome": "changed", "summary": {"statements_changed": 1, "definitions_changed": 0, "removed": 0},
             "axioms_changed": [], "statements_changed": [stmt]}
    md = render(minimal_report(audit=audit))
    assert "Prints the same before and after; the fingerprint differs in universe levels" in md
    assert "before:" not in md.split("Ns.decode")[1].split("</details>")[0]
    del stmt["hidden_difference"]  # an old record, re-rendered without the snapshots
    assert "details the printer hides" in render(minimal_report(audit=audit))


def test_audit_lists_universe_only_changes_last_and_says_when_coverage_is_incomplete():
    from shfv.pipeline import hidden_difference
    # libsignal-verify on Lean 4.35 + Aeneas de16f3c: 83 of 84 changes were universe levels only, and 28 modules
    # of a head that does not build were never compared.
    uni = hidden_difference("(c Std.Clone [])", "(c Std.Clone [0])")
    mixed = hidden_difference("(a (c Std.Clone []) (c Std.Old []))", "(a (c Std.Clone [0]) (c Std.New []))")
    assert "constants:" not in uni and "constants: `Std.New`, `Std.Old`" in mixed
    stmts = [{"decl": "A.uni", "module": "M", "before": "s", "after": "s", "hidden_difference": uni},
             {"decl": "B.mixed", "module": "M", "before": "s", "after": "s", "hidden_difference": mixed},
             {"decl": "C.real", "module": "M", "before": "T Global", "after": "T alloc.Global"}]
    audit = {"outcome": "changed", "complete": False, "not_compared_n": 356,
             "coverage_problems": ["head: did not build", "head: 28 module(s) not observed, e.g. Protocols"],
             "summary": {"statements_changed": 3, "definitions_changed": 0, "removed": 0},
             "axioms_changed": [], "statements_changed": stmts}
    md = render(minimal_report(audit=audit))
    assert "Statements changed (3; 1 differ only in universe levels, listed last)" in md
    assert md.index("B.mixed") < md.index("C.real") < md.index("A.uni")
    assert "**Coverage incomplete:** 356 declaration(s) could not be compared" in md and "28 module(s)" in md
    audit["complete"] = True
    assert "Coverage incomplete" not in render(minimal_report(audit=audit))


def tiered_audit():
    """elliptic-curve's Mathlib bump in small: one statement to read, one to skim, five to spot-check
    (shfv/statement_tiers.py, DESIGN.md §4.7)."""
    swap = {"removed": ["Polynomial.commRing"], "added": ["AddMonoidAlgebra.commRing"]}
    stmts = [{"decl": "W.real", "module": "M", "before": "x ≤ y", "after": "x < y", "tier": "read"},
             {"decl": "W.moved", "module": "M", "before": "p", "after": "p", "tier": "skim",
              "tier_reasons": ["it moved to another line of its file"], "instance_change": swap}]
    stmts += [{"decl": f"W.same{i}", "module": "M", "before": f"q{i}", "after": f"q{i}", "tier": "spot-check",
               "instance_change": swap} for i in range(5)]
    return {"outcome": "changed", "summary": {"statements_changed": 7, "definitions_changed": 0, "removed": 0},
            "axioms_changed": [], "statements_changed": stmts,
            "statement_tiers": {"read": 1, "skim": 1, "spot-check": 5}}


def test_audit_groups_statements_by_how_closely_to_read_them():
    md = render(minimal_report(audit=tiered_audit()))
    assert "changed 7 theorem statement(s) (1 to read, 1 to skim, 5 to spot-check; see below)" in md
    # Each group says what it means and why that much attention is enough, before its list.
    read, skim, spot = (md.index(f"**{t} (") for t in ("Read each one", "Skim", "Spot-check a few"))
    assert read < md.index("W.real") < skim < md.index("W.moved") < spot < md.index("W.same0")
    assert "A weakened spec looks like this" in md and "checking a few is enough" in md
    assert "skim because it moved to another line of its file" in md
    assert "`Polynomial.commRing` → `AddMonoidAlgebra.commRing`" in md
    assert "Most common constants that left: `Polynomial.commRing` (5)" in md
    # A few spot-check statements are printed in full; the rest are named.
    assert md.count("**`W.same") == 3 and "And 2 more: `same3`, `same4`" in md
    assert "re-route" not in md.lower()


def test_audit_without_tiers_lists_statements_as_before():
    a = tiered_audit()
    for x in a["statements_changed"]:
        x.pop("tier"), x.pop("tier_reasons", None), x.pop("instance_change", None)
    del a["statement_tiers"]
    md = render(minimal_report(audit=a))
    assert "Statements changed (7)" in md and "to spot-check" not in md
    a["statement_tiers"] = {"read": 7, "skim": 0, "spot-check": 0, "error": "the snapshots are missing"}
    md = render(minimal_report(audit=a))
    assert "Statements changed (7)" in md and "Not sorted by how closely to read them: the snapshots are missing" in md


def test_brief_counts_the_tiers_with_the_statements():
    from shfv.brief import audit_line
    a = tiered_audit()
    assert "7 statements changed (1 to read, 1 to skim, 5 to spot-check)" in audit_line(minimal_report(audit=a))[0]
    a["definitions_changed"] = [{"decl": "d", "module": "M"}]
    a["summary"]["definitions_changed"] = 1
    assert ("7 statements and 1 definition changed (statements: 1 to read, 1 to skim, 5 to spot-check)"
            in audit_line(minimal_report(audit=a))[0])


def test_a_multi_line_agent_command_stays_on_the_live_line():
    import io
    from shfv.progress import Progress

    class Tty(io.StringIO):
        def isatty(self):
            return True
    s = Tty()
    Progress(s).live("turn 3: cat <<'EOF' > X.lean\ntheorem t : True := by\n  trivial\nEOF")
    assert "\n" not in s.getvalue() and "'EOF' > X.lean theorem t" in s.getvalue()


def test_a_bounded_cost_says_so_in_every_table():
    att = {"adapter": "codex", "model": "m", "stop": "done", "turns": 3, "cost_usd": 0.14, "cost_status": "upper-bound",
           "seconds": 58}
    rep = {"theorem": "T", "file": "A.lean", "decl": "T", "outcome": "repaired", "attempts": [att]}
    md = render(minimal_report(verdict="accepted", broken={"proofs": ["T"], "statements": []}, repairs=[rep],
                               gate={"verdict": "accepted", "checks": {}}))
    assert "agent: 3 turns · at most $0.14" in md
    from shfv.report import usd
    assert usd(0.5, "partial") == "at least $0.50" and usd(0.5, "computed") == "$0.50" and usd(None) == "cost unknown"


def trust_rewrite(**gate_kw):
    """libsignal-verify PR 17 in small: the change turned an axiom into extracted code, dropped a
    model, and moved a declaration onto a new axiom; the bot's candidate was rejected on G1 and G2."""
    audit = {"outcome": "changed", "summary": {"statements_changed": 0, "definitions_changed": 0, "removed": 2},
             "statements_changed": [], "definitions_changed": [],
             "removed": [{"decl": "proto.Msg.compute_mac", "module": "X.FunsExternal", "now_extracted": "X/Funs.lean"},
                         {"decl": "generic_array.GenericArray", "module": "X.TypesExternal"}],
             "axioms_changed": [{"decl": "core.PrivateKey.deserialize", "added": ["curve.PrivateKey.deserialize", "propext"],
                                 "removed": ["core.PrivateKey.deserialize"]}]}
    gate = {"verdict": "rejected", "failed_checks": ["G1", "G2"], "checks": {
        "G1": {"ok": False, "violations": [], "info": {"unobserved": [
            {"decl": "proto.Msg.compute_mac", "status": "missing"}, {"decl": "generic_array.GenericArray", "status": "missing"}]}},
        "G2": {"ok": False, "violations": [{"check": "G2", "decl": "core.PrivateKey.deserialize",
                                            "msg": "new axioms in its closure: curve.PrivateKey.deserialize"}]}}}
    gate.update(gate_kw)
    return minimal_report(broken={"proofs": ["T"], "statements": []}, audit=audit, gate=gate)


def test_a_rejection_caused_by_the_change_says_what_the_change_did():
    md = render(trust_rewrite())
    assert "rejected by the gate (G1, G2)" in md and "come from the change itself, not from the bot's edits" in md
    assert "**1 trusted declaration became extracted code**" in md and "`compute_mac`" in md
    assert "**1 trusted declaration removed**" in md and "`GenericArray`" in md
    assert "now rests on new axioms** the change added: `deserialize` (+`curve.PrivateKey.deserialize`)" in md


def test_a_rejection_the_change_does_not_explain_gets_no_such_note():
    """A new axiom the change did not add is the candidate's own: no "from the change" note."""
    r = trust_rewrite()
    r["gate"]["checks"]["G2"]["violations"][0]["msg"] = "new axioms in its closure: sneaky.axiom"
    assert "come from the change itself" not in render(r)
    r = trust_rewrite(failed_checks=["G0", "G1", "G2"])  # another check failed too
    assert "come from the change itself" not in render(r)
    r = trust_rewrite()
    r["gate"]["checks"]["G1"]["info"]["unobserved"].append({"decl": "Spec.T", "status": "missing"})
    assert "come from the change itself" not in render(r)


def test_a_head_reference_rejection_gets_no_change_trust_note():
    """Against the head (§4.9) the change's own trust changes are not the bot's to answer for, so they
    cannot explain a rejection (docs audit 2026-12-21)."""
    r = trust_rewrite()
    r["gate"]["reference"] = "head"
    assert "come from the change itself" not in render(r)
    r = trust_rewrite()
    r.pop("gate")
    r["reference"] = "head"
    r["broken"]["missing_frozen"] = ["proto.Msg.compute_mac", "generic_array.GenericArray"]
    assert "No repair was attempted: 2 declarations" not in render(r)


def test_an_ineligible_case_says_what_the_change_did():
    r = trust_rewrite()
    r.pop("gate")
    r["broken"]["missing_frozen"] = ["proto.Msg.compute_mac", "generic_array.GenericArray"]
    md = render(r)
    assert "No repair was attempted: 2 declarations the gate freezes are gone" in md
    assert "became extracted code" in md and "`deserialize` (+`curve.PrivateKey.deserialize`)" in md


def test_live_report_says_what_the_gate_judged():
    rep = {"theorem": "Ns.T", "file": "A.lean", "decl": "Ns.T", "outcome": "repaired", "attempts": []}
    beyond = {"Ns.T": ["curve.PrivateKey.deserialize", "Old.ax"]}
    g2 = {"ok": True, "violations": [], "info": {"axioms_beyond_base_version": beyond}}
    audit = {"outcome": "changed", "summary": {"statements_changed": 1, "definitions_changed": 0, "removed": 0},
             "statements_changed": [], "definitions_changed": [], "removed": [], "axioms_changed": [],
             "trusted_models_changed": ["M/External.lean"], "roots_added": ["Protocols"],
             "added": ["curve.PrivateKey.deserialize"]}
    live = dict(verdict="accepted", broken={"proofs": ["Ns.T"], "statements": []}, repairs=[rep], audit=audit,
                gate={"verdict": "accepted", "reference": "head", "axioms_beyond_base_version": beyond,
                      "checks": {"G1": {"ok": True}, "G2": g2}})
    md = render(minimal_report(**live))
    top = md.split("| | |")[0]
    assert "The gate checked only the bot's edits, against this PR as written.** The changes the PR itself made" in top
    assert "🏷️ **Rests on axioms this PR added or newly relies on.**" in top  # up front, like the other flags
    assert ("- `T`: `curve.PrivateKey.deserialize` (added by this PR), "
            "`Old.ax` (already in the project, not used here before)") in top
    assert "**Libraries added:** `Protocols`" in md and "the gate did not either" in md
    assert "(against the PR as written)" in md
    # Review finding 5: a G0 rejection's verdict and an ineligible run (no gate entry) keep the mode,
    # from report.json's top-level `reference`.
    g0 = minimal_report(**{**live, "verdict": "escalated", "reference": "head",
                           "gate": {"verdict": "rejected", "failed_checks": ["G0"], "checks": {"G0": {"ok": False}}}})
    assert "The gate checked only the bot's edits, against this PR as written." in render(g0)
    inel = minimal_report(**{**live, "verdict": "escalated", "reference": "head"})
    inel.pop("gate")
    assert "No repair was gated.** The changes the PR itself made are listed below" in render(inel)
    live["gate"]["reference"] = "base"  # replay: none of it
    md = render(minimal_report(**live))
    assert "against this PR as written" not in md and "the gate did not either" not in md


def test_removed_models_now_defined_by_the_extracted_code(tmp_path):
    from shfv.pipeline import mark_now_extracted
    (tmp_path / "X").mkdir()
    (tmp_path / "X" / "Funs.lean").write_text("namespace crate\n\ndef proto.Msg.compute_mac (x : U8) : Result U8 :=\n  ok x\n")
    a = {"removed": [{"decl": "crate.proto.Msg.compute_mac"}, {"decl": "generic_array.GenericArray"}]}
    mark_now_extracted(a, tmp_path, ["X/Funs.lean", "X/Types.lean"])
    assert a["removed"][0]["now_extracted"] == "X/Funs.lean" and "now_extracted" not in a["removed"][1]


def test_render_keeps_the_recorded_comparison_when_the_replay_trees_are_elsewhere(tmp_path):
    import json
    from shfv import cli
    human = {"theorem": "T", "file": "A.lean", "human_diff": "-a\n+b", "bot_diff": "-a\n+b", "similarity_to_human": 1.0}
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "report.json").write_text(json.dumps(minimal_report(human_fix=[human])))
    md = cli.render(tmp_path / "run" / "report.json", tmp_path / "no-such-work")  # used to raise FileNotFoundError
    assert md.exists() and json.loads((tmp_path / "run" / "report.json").read_text())["human_fix"][0] == human
