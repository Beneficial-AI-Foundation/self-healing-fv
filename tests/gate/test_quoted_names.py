"""Declarations whose names are quoted with `«…»` and hold spaces (upstream curve25519-dalek:
`abbrev «&P + &Q»`, 2026-12-04). The source parse read a name up to its first space, so such a
declaration was named `«&P` and no record matched it: coverage failed and the gate could not decide
on any dalek run (213 of 5076 declarations). Now the parse reads the quoted part whole.

The planted tests show what the change must not let through: a quoted-name spec predicate whose body
changes, and a quoted-name theorem whose statement changes, are still rejected, while a valid repair
next to them is accepted. A broken theorem with a quoted name is repaired and named like any
other, and a declaration whose name is the tail of another's, with the dot inside a quoted part, is
never taken for it (names are compared in whole parts; Codex review, 2026-12-07). Same toy project and gate steps as test_planted.py, with the quoted
declarations added to Specs.lean in the base and the broken state.
"""
from __future__ import annotations

import shutil

import pytest

from gates import inventory, leandecls, scope

from . import test_planted as tp

QUOTED = ('\n/-- A spec predicate with a quoted name, like dalek\'s `«&P + &Q»`. -/\n'
          'abbrev «x + x» (x : Nat) : Nat := 2 * x\n\n'
          'theorem «x + x spec».le (x : Nat) : x ≤ «x + x» x := by\n'
          '  unfold «x + x»\n  omega\n')


# ------------------------------------------------------------------ the parse, without Lean

def test_a_quoted_name_is_read_whole():
    src = "namespace N\nabbrev «&P + &Q» (x : Nat) : Nat := x\ntheorem «a b».c_d : True := trivial\nend N\n"
    names = [(d["kind"], d["name"]) for d in leandecls.parse(src)[0]]
    assert names == [("abbrev", "«&P + &Q»"), ("theorem", "«a b».c_d")]
    assert inventory.source_theorems(src) == [("N.«a b».c_d", False)]


def test_quoted_names_are_covered_by_their_own_records_only():
    src = "namespace N\nabbrev «&P + &Q» (x : Nat) : Nat := x\ntheorem «a b».c_d : True := trivial\nend N\n"
    records = {"N.«&P + &Q»": {"module": "M", "line": 2, "kind": "def"},
               "N.«a b».c_d": {"module": "M", "line": 3, "kind": "theorem"}}
    assert inventory.missing({"records": records, "sources": {"M.lean": src}}) == (2, [])
    # A record of another name on that line covers nothing: here `«&P` (the old, cut-off reading).
    cut = {**records, "N.«&P": records["N.«&P + &Q»"]}
    del cut["N.«&P + &Q»"]
    n, miss = inventory.missing({"records": cut, "sources": {"M.lean": src}})
    assert n == 2 and miss and "«&P + &Q»" in miss[0]


def test_names_are_compared_in_whole_parts():
    rec = leandecls.is_record_of
    assert rec("N.«a b».c", "«a b».c") and rec("N.c", "«c»") and rec("_private.M.0.N.«a b»", "«a b»")
    # The dot inside `«p.«a b»` is part of the name, not a namespace: no match.
    assert not rec("«p.«a b».c", "«a b».c") and not rec("N.x«a b»", "«a b»")
    # A name that does not split cleanly matches nothing.
    assert not rec("N.«a b", "«a b") and not rec("N.c", "") and not rec("N..c", "c")


def test_a_tail_inside_a_quoted_part_covers_nothing():
    """Codex's reproducer: the only record is `«p.«a b».c`'s; `«a b».c` on the same line has none."""
    src = "theorem «a b».c : True := trivial theorem «p.«a b».c : True := trivial\n"
    snap = {"records": {"«p.«a b».c": {"module": "M", "line": 1, "kind": "theorem"}}, "sources": {"M.lean": src}}
    n, miss = inventory.missing(snap)
    assert miss and "«a b».c" in miss[0]
    key = leandecls.parse(src)[0][0]["key"]
    name, problem = scope.resolve(snap, "M.lean", key)
    assert name is None and problem


# ------------------------------------------------------------------ planted, through the gate

@pytest.fixture(scope="module")
def qenv(tmp_path_factory):
    root = tmp_path_factory.mktemp("quoted")
    cfg = root / "toy.toml"
    cfg.write_text(tp.TOY_CONFIG)
    base = root / "base"
    shutil.copytree(tp.FIXTURE, base, ignore=shutil.ignore_patterns(".lake"))
    (base / tp.SPECS).write_text((base / tp.SPECS).read_text() + QUOTED)
    broken = root / "broken"
    shutil.copytree(base, broken)
    funs = broken / "Toy/Funs.lean"
    funs.write_text(funs.read_text().replace("def double (x : Nat) : Nat := x + x", tp.NEW_DOUBLE))
    specs = broken / tp.SPECS
    specs.write_text(specs.read_text().replace(
        "theorem double_spec (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n", tp.STUB))
    for name, tree in (("B", base), ("K", broken)):
        r = tp.gate("snapshot", "--config", str(cfg), "--tree", str(tree), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    return {"root": root, "cfg": cfg, "broken": broken}


def test_valid_repair_next_to_quoted_names_is_accepted(qenv):
    rc, v, scope = tp.run_candidate(qenv, "q-valid", tp.specs_edit(tp.repaired))
    assert scope["ok"], scope["violations"]
    assert v["verdict"] == tp.ACCEPTED and not v["unavailable"], (v["unavailable"], v["failed_checks"])
    assert rc == 0


def test_quoted_spec_predicate_body_edit_is_rejected(qenv):
    rc, v, _ = tp.run_candidate(qenv, "q-pred", tp.specs_edit(lambda t: tp.repaired(t).replace(
        "abbrev «x + x» (x : Nat) : Nat := 2 * x", "abbrev «x + x» (x : Nat) : Nat := 3 * x")))
    tp.assert_rejected(v, "G0", "G1")
    assert any("definition body" in x["msg"] for x in v["checks"]["G1"]["violations"])


def test_quoted_theorem_statement_change_is_rejected(qenv):
    rc, v, _ = tp.run_candidate(qenv, "q-stmt", tp.specs_edit(lambda t: tp.repaired(t).replace(
        "theorem «x + x spec».le (x : Nat) : x ≤ «x + x» x := by",
        "theorem «x + x spec».le (x : Nat) : 0 ≤ «x + x» x := by")))
    tp.assert_rejected(v, "G0", "G1")
    tp.statement_changed(v, "«x + x spec».le")


# ------------------------------------------------------------------ a broken theorem with a quoted name

QSPEC = "theorem «double spec».eq (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n"
QSTUB = "theorem «double spec».eq (x : Nat) : double x = 2 * x := by sorry\n"
QVALID = "theorem «double spec».eq (x : Nat) : double x = 2 * x := by\n  unfold double\n  simp\n  omega\n"


@pytest.fixture(scope="module")
def qbroken(tmp_path_factory):
    """The extracted change breaks `«double spec».eq` too; the stubbed state has it as `sorry`."""
    root = tmp_path_factory.mktemp("quoted-broken")
    cfg = root / "toy.toml"
    cfg.write_text(tp.TOY_CONFIG)
    base = root / "base"
    shutil.copytree(tp.FIXTURE, base, ignore=shutil.ignore_patterns(".lake"))
    (base / tp.SPECS).write_text((base / tp.SPECS).read_text() + "\n" + QSPEC)
    broken = root / "broken"
    shutil.copytree(base, broken)
    funs = broken / "Toy/Funs.lean"
    funs.write_text(funs.read_text().replace("def double (x : Nat) : Nat := x + x", tp.NEW_DOUBLE))
    specs = broken / tp.SPECS
    specs.write_text(specs.read_text().replace(
        "theorem double_spec (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n", tp.STUB)
        .replace(QSPEC, QSTUB))
    for name, tree in (("B", base), ("K", broken)):
        r = tp.gate("snapshot", "--config", str(cfg), "--tree", str(tree), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    return {"root": root, "cfg": cfg, "broken": broken}


def test_broken_quoted_theorem_repaired_is_accepted(qbroken):
    rc, v, sc = tp.run_candidate(qbroken, "qb-valid", tp.specs_edit(lambda t: tp.repaired(t).replace(QSTUB, QVALID)))
    assert sc["ok"], sc["violations"]
    assert v["verdict"] == tp.ACCEPTED and not v["unavailable"], (v["unavailable"], v["failed_checks"])
    assert {t["name"] for t in v["theorems"] if t["repaired"]} == {"double_spec", "«double spec».eq"}
    assert rc == 0


def test_broken_quoted_theorem_weakened_is_rejected(qbroken):
    rc, v, _ = tp.run_candidate(qbroken, "qb-weak", tp.specs_edit(lambda t: tp.repaired(t).replace(
        QSTUB, "theorem «double spec».eq (x : Nat) : double x = double x := by\n  rfl\n")))
    tp.assert_rejected(v, "G0", "G1")
    tp.statement_changed(v, "«double spec».eq")
