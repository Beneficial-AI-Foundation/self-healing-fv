"""Statement tiers (shfv/statement_tiers.py, DESIGN.md §4.7, decided 2026-12-08): the report sorts the
audit's statement changes into "read", "skim" and "spot-check". Display only: the audit and its
outcome do not change.

elliptic-curve's Mathlib bump changed the fingerprint of 221 statements that print the same, because
Mathlib now builds `Polynomial`'s ring structure another way. These tests pin that a statement is
put in "spot-check" only when every condition holds; that anything about the statement itself (its
printed text, its fingerprint beyond instances, a project constant, its own text) keeps it in
"read"; and that anything else in the change that could alter which instance Lean picks puts it in
"skim", with the reason. The rules come from a gate change reviewed in thirteen read-only passes on
2026-12-07 and not merged; the pass that found each is noted. The synthetic tests need no Lean;
`test_real_lean_*` run InstanceView on the toy project (~40 s).
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from shfv import statement_tiers as st
from tests.gate.test_fail_closed import BASE3, snap, with_lines
from tests.gate.test_planted import FIXTURE, SPECS, gate

PP = "∀ (p : Polynomial F), Polynomial.eval c p = Polynomial.eval c p"
NOINST = "(p (a (c Polynomial [0]) (b0)) (a (a (c Polynomial.eval [0]) (inst)) (b0)))"
OLD = [["Polynomial", "Mathlib.Algebra.Polynomial.Basic"], ["Polynomial.eval", "Mathlib.Algebra.Polynomial.Eval.Defs"],
       ["Polynomial.semiring", "Mathlib.Algebra.Polynomial.Basic"]]
NEW = [["Polynomial", "Mathlib.Algebra.Polynomial.Basic"], ["Polynomial.eval", "Mathlib.Algebra.Polynomial.Eval.Defs"],
       ["AddMonoidAlgebra.semiring", "Mathlib.Algebra.MonoidAlgebra.Defs"]]


def canon_of(tag: str, consts) -> str:
    """A fingerprint in StmtCanon's grammar naming the record's constants (`(c Name [levels])`), told
    apart by `tag`. With `Polynomial` and `Polynomial.eval` among them it is the statement `NOINST`
    erases: the tag and the other constants form the instance argument."""
    names = [x[0] for x in consts if isinstance(x, list) and x and isinstance(x[0], str)] if isinstance(consts, list) else []
    others = [n for n in names if n not in ("Polynomial", "Polynomial.eval")]
    out = f"(c {others[0]} [0])" if others else ""
    for n in others[1:]:
        out = f"(a {out} (c {n} [0]))"
    out = f"(a {out} (fv {tag}))" if out else f"(fv {tag})"  # an instance applied, as InstanceView erases
    if "Polynomial" in names and "Polynomial.eval" in names:
        return f"(p (a (c Polynomial [0]) (b0)) (a (a (c Polynomial.eval [0]) {out}) (b0)))"
    for n in ("Polynomial", "Polynomial.eval"):
        if n in names:
            out = f"(a {out} (c {n} [0]))"
    return out


def rec(tag: str, pp: str = PP, noinst: str | None = NOINST, consts=OLD, kind: str = "theorem") -> dict:
    r = {"kind": kind, "module": "M", "canon": canon_of(tag, consts), "pp": pp, "axioms": list(BASE3),
         "sorry_sources": [], "uses": []}
    if noinst is not None:
        r["canon_noinst"] = noinst
    if consts is not None:
        r["type_consts"] = copy.deepcopy(consts)
    return r


SRC = {"M.lean": "theorem T : True := trivial\n"}
H1, H2 = "1" * 64, "2" * 64  # extracted modules' SHA-256


def pair(head_rec: dict | None = None, head_src: dict | None = None, **head_kw):
    """Both sides of one theorem `T` as `collect` gives them, with Mathlib bumped between them."""
    base = snap(dict(SRC), {"T": rec("old")}, dependencies={"mathlib": "aaaa"},
                extracted_modules=["X"], extracted_sha256={"X": H1})
    head = snap(dict(head_src or SRC), {"T": head_rec or rec("new", consts=NEW)}, dependencies={"mathlib": "bbbb"},
                extracted_modules=["X"], extracted_sha256={"X": H1})
    head.update(head_kw)
    return base, head


def tier(base: dict, head: dict, decl: str = "T") -> tuple[str, list[str], dict | None]:
    x = {"decl": decl, "before": PP, "after": PP, "tier": "read"}
    st.assign([x], base, head)
    return x["tier"], x.get("tier_reasons", []), x.get("instance_change")


def tier_of(base: dict, head: dict, decl: str = "T") -> str:
    return tier(base, head, decl)[0]


def skim_because(base: dict, head: dict, words: str) -> bool:
    t, why, _ = tier(base, head)
    return t == "skim" and any(words in w for w in why)


def respan(*snaps: dict, names=("T",)) -> None:
    """Recompute ranges and lines from the edited sources (for records in `names`)."""
    for x in snaps:
        for n in names:
            x["records"][n].pop("range", None), x["records"][n].pop("line", None)
        with_lines(x)


# ------------------------------------------------------------------ spot-check

def test_an_upstream_instance_change_after_a_bump_is_spot_checked():
    assert tier(*pair()) == ("spot-check", [], {"removed": ["Polynomial.semiring"], "added": ["AddMonoidAlgebra.semiring"]})


def test_a_toolchain_bump_alone_counts_as_an_upgrade():
    assert tier_of(*pair(dependencies={"mathlib": "aaaa"}, toolchain="leanprover/lean4:v4.29.0")) == "spot-check"


# ------------------------------------------------------------------ read: the statement itself

@pytest.mark.parametrize("pp", [
    PP.replace("= Polynomial.eval c p", "≤ Polynomial.eval c p"),   # one token
    PP.replace("eval c p =", "eval c  p ="),                         # one space
    PP + " ",                                                         # trailing space
    "",                                                               # missing on both sides below
])
def test_printed_text_that_differs_at_all_is_read(pp):
    base, head = pair(rec("new", pp=pp, consts=NEW))
    if pp == "":
        base["records"]["T"]["pp"] = ""
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("noinst", [
    NOINST.replace("(b0)))", "(b1)))"),       # a real difference outside instance arguments
    NOINST.replace("Polynomial [0]", "Polynomial [1]"),
    None, "", 7,
])
def test_the_fingerprint_without_instances_must_be_present_and_equal(noinst):
    assert tier_of(*pair(rec("new", noinst=noinst, consts=NEW))) == "read"


@pytest.mark.parametrize("noinst", [
    "not a fingerprint", "(a) (b)", "((a)", "(a))(",          # not one well-formed term
    "(p (c Elsewhere [0]) (inst))",                           # names a constant `type_consts` lacks
    # Balanced but not the grammar (sixth pass): empty, unknown tag, wrong arity, a constant without
    # levels, levels printed otherwise, an instance marker holding a constant, and a string literal,
    # whose text is not escaped.
    "()", "(garbage)", "(a)", "(a (b0))", "(a (b0) (b1) (b2))", "(c Polynomial)", "(c Polynomial [0,0])",
    "(b)", "(b x)", "(inst (c Polynomial [0]))", "(s )", "(s max u)", "(ls x)", NOINST + " ",
])
def test_the_fingerprint_without_instances_must_be_well_formed_even_when_equal(noinst):
    """Fifth and sixth passes: the same malformed value on both sides is no evidence."""
    base, head = pair()
    for x in (base, head):
        x["records"]["T"]["canon_noinst"] = noinst
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("fp", [
    NOINST, "(b0)", "(s u + 1)", "(s max 1 u_1 (imax (u + 1) v))", "(c X [u, max (u + 1) v, 0])",
    "(j Prod 0 (b0))", "(z (b0) (ln 3) (b2))", "(l (s 0) (b0))", "(fv _uniq.3)", "(mv _uniq.4)",
    "(a (c F []) (inst (b0) (fv _uniq.3) (ln 2)))", "(a (c F []) (inst))",
])
def test_the_fingerprint_grammar_reads_what_lean_writes(fp):
    """Control for the test above: these shapes appear in real records (all 4748 fingerprints of
    elliptic-curve's run parse)."""
    assert st.well_formed(fp)


def test_a_fingerprint_too_deep_to_read_is_not_well_formed():
    assert not st.well_formed("(a " * 5000 + "(b0)" + " (b0))" * 5000)


@pytest.mark.parametrize("edit", [
    lambda c: "garbage " + c, lambda c: c + " )", lambda c: c.replace("(fv ", "(t "),
])
def test_the_fingerprints_themselves_must_be_well_formed(edit):
    """Seventh pass: `canon` is read for its constants, so it must parse too."""
    base, head = pair()
    for x in (base, head):
        x["records"]["T"]["canon"] = edit(x["records"]["T"]["canon"])
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("noinst", [
    "(inst)",                                                             # a marker standing alone
    NOINST.replace("(a (c Polynomial [0]) (b0))", "(a (inst) (b0))"),     # ... in a function's place
    NOINST.replace("Polynomial.eval", "Polynomial.coeff"),                # a constant swapped outside it
])
def test_the_erased_fingerprint_must_be_an_erasure_of_the_fingerprint(noinst):
    """Tenth pass: well-formed is not enough, `canon_noinst` must be `canon` with some application
    arguments replaced by markers, on each side."""
    base, head = pair()
    for x in (base, head):
        x["records"]["T"]["canon_noinst"] = noinst
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("canon,noinst,ok", [
    ("(a (c F []) (b0))", "(a (c F []) (inst (b0)))", True),
    ("(a (c F []) (b0))", "(a (c F []) (b0))", True),                    # nothing erased
    ("(j Prod 0 (a (c F []) (b0)))", "(j Prod 0 (a (c F []) (inst (b0))))", True),
    ("(j Prod 0 (b0))", "(j Prod 1 (b0))", False),
    ("(a (c F []) (b0))", "(inst)", False),
    ("(a (c F []) (b0))", "(a (inst) (b0))", False),
    ("(l (c F []) (b0))", "(l (c F []) (inst))", False),                 # not an application argument
    ("(a (c F []) (b0))", "(a (c G []) (inst))", False),
    ("(a (c F []) (b0))", "(a (c F []) (b1))", False),
])
def test_what_counts_as_an_erasure(canon, noinst, ok):
    assert st.erases(canon, noinst) is ok


@pytest.mark.parametrize("marker,ok", [
    ("(inst (b0))", True), ("(inst (b0) (b0))", False), ("(inst (b999))", False), ("(inst (ln 2))", False),
    ("(inst (fv _uniq.1))", False),
])
def test_a_marker_rests_only_on_what_its_argument_holds(marker, ok):
    """Eleventh pass: `(inst (b999))` for an argument with no such variable."""
    assert st.erases("(a (c F []) (a (c G []) (b0)))", f"(a (c F []) {marker})") is ok


@pytest.mark.parametrize("canon,marker,ok", [
    ("(a (c F []) (b0))", "(inst (b0))", True),          # an instance hypothesis, marked as itself
    ("(a (c F []) (b0))", "(inst)", False),              # thirteenth pass: dropped
    ("(a (c F []) (b0))", "(inst (b0) (b0))", False),
    ("(a (c F []) (a (b1) (b0)))", "(inst (b0))", False),  # applied to a variable: never erased
    ("(a (c F []) (l (c Nat []) (b0)))", "(inst)", False),  # a lambda: never erased
    ("(a (c F []) (ln 2))", "(inst (ln 2))", False),     # a literal: never erased
])
def test_only_what_instance_view_erases_can_be_a_marker(canon, marker, ok):
    assert canon.startswith("(a (c F []) ")
    assert st.erases(canon, "(a (c F []) " + marker + ")") is ok


@pytest.mark.parametrize("marker,ok", [
    ("(inst (b1) (b0))", True), ("(inst (b1))", True), ("(inst (b0))", True), ("(inst)", True),
    ("(inst (b0) (b1))", False),                                          # reversed (twelfth pass)
])
def test_a_marker_keeps_its_arguments_order(marker, ok):
    assert st.erases("(a (c F []) (a (a (c G []) (b1)) (b0)))", f"(a (c F []) {marker})") is ok


def test_the_fingerprint_itself_never_carries_the_instance_marker():
    """Eighth pass: `canonDump` never writes `(inst …)`."""
    base, head = pair()
    for x in (base, head):
        x["records"]["T"]["canon"] = "(a " + x["records"]["T"]["canon"] + " (inst))"
    assert tier_of(base, head) == "read"
    assert st.well_formed("(inst)") and not st.well_formed("(inst)", marker=False)


def test_missing_evidence_on_one_side_is_read_and_says_so():
    base, head = pair()
    del base["records"]["T"]["canon_noinst"]
    assert tier(base, head)[:2] == ("read", ["it could not be checked"])
    base, head = pair()
    del head["records"]["T"]
    assert tier(base, head)[:2] == ("read", ["it could not be checked"])


@pytest.mark.parametrize("consts", [
    None,                                                     # absent
    "AddMonoidAlgebra.semiring",                              # not a list
    [["AddMonoidAlgebra.semiring"]],                          # not a pair
    [["AddMonoidAlgebra.semiring", ""]],                      # empty module
    [["AddMonoidAlgebra.semiring", None]],
    [[1, "Mathlib.Algebra.MonoidAlgebra.Defs"]],
    [],                                                       # empty
    NEW + [["AddMonoidAlgebra.semiring", "M"]],               # listed twice, from two modules
    OLD,                                                      # no constant differs
])
def test_constants_must_be_present_well_formed_and_differ(consts):
    assert tier_of(*pair(rec("new", consts=consts))) == "read"


@pytest.mark.parametrize("module", [
    "M",                         # a project module
    "M.Instances",               # under a project root, though not a listed module
    "Aeneas.Std.Scalar",         # a dependency that is not one of the upstream libraries
    "Curve25519Dalek.Funs",
    "<local>", "_private",
])
def test_every_differing_constant_must_come_from_an_upstream_library(module):
    t, why, _ = tier(*pair(rec("new", consts=OLD[:2] + [["inst_new", module]])))
    assert (t, why) == ("read", ["it differs in more than which upstream instances it uses"])


def test_a_project_of_its_own_mathlib_folder_is_never_upstream():
    """A project that keeps its own `Mathlib/` modules (code meant for upstream): an instance there is
    the project's, so a Mathlib constant does not count as upstream at all."""
    base, head = pair()
    for s in (base, head):
        s["modules"]["Mathlib.Extra"] = "observed"
    assert tier_of(base, head) == "read"
    base, head = pair()
    head["sources"]["Mathlib/Extra.lean"] = "-- the project's own\n"
    assert tier_of(base, head) == "read"


def test_a_removed_constant_from_the_project_is_read_too():
    base, head = pair()
    base["records"]["T"] = rec("old", consts=OLD + [["toyInst", "M"]])
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("side", ["base", "head"])
@pytest.mark.parametrize("edit", [
    lambda c: c[:-1],                                          # leaves out a constant the fingerprint names
    lambda c: c + [["Extra.inst", "Mathlib.Extra"]],          # lists one it does not name
])
def test_constants_must_be_exactly_those_the_fingerprint_names(side, edit):
    base, head = pair()
    r = (base if side == "base" else head)["records"]["T"]
    r["type_consts"] = edit(r["type_consts"])
    assert tier_of(base, head) == "read"


@pytest.mark.parametrize("field,value", [("kind", None), ("kind", ""), ("pp", ["T"]), ("pp", 7)])
def test_kind_and_printed_statement_must_be_strings_on_both_sides(field, value):
    base, head = pair()
    for s in (base, head):
        if value is None:
            s["records"]["T"].pop(field)
        else:
            s["records"]["T"][field] = value
    assert tier_of(base, head) == "read"


def test_a_kind_change_is_read():
    assert tier_of(*pair(rec("new", consts=NEW, kind="def"))) == "read"


@pytest.mark.parametrize("text", [
    "theorem T : TRUE := trivial\n",                  # same length: same range
    "theorem T :  True := trivial\n",
    "@[simp] theorem T : True := trivial\n",          # an attribute
    "def T : True := trivial\n",                      # no longer plainly a theorem
])
def test_an_edited_statement_text_is_read(text):
    """An author who writes the new instance into the statement (an explicit `OrderDual.instLE`, or
    hypotheses swapped inside one instance) edits the statement's text."""
    base, head = pair(head_src={"M.lean": text})
    assert tier(base, head)[:2] == ("read", ["its statement's text was edited"])


@pytest.mark.parametrize("text", [
    "theorem T : True := TRIVIAL\n",                  # the same length
    "theorem T : True :=\n  -- now longer\n  trivial\n",
])
def test_a_statement_whose_proof_alone_was_edited_is_skimmed(text):
    """The text up to the proof's `:=` is the same, so the statement was not written differently;
    the report still says the proof changed. A longer proof moves the declaration's end, not where it
    starts."""
    base, head = pair(head_src={"M.lean": text})
    assert tier(base, head)[:2] == ("skim", ["its proof was edited too"])


@pytest.mark.parametrize("edit", [
    lambda r: r.pop("range"),
    lambda r: r.update(range=[1, 0, 9, 0]),        # past the end of the file
    lambda r: r.update(range=[1, 0, 1]),
    lambda r: r.update(range=[1, 0, 1, "x"]),
    lambda r: r.update(range=[1, 999, 1, 1000]),    # columns past the end of the line (third pass)
    lambda r: r.update(range=[1, 0, 1, 1000]),      # the end column alone past it, the cut not blank
    lambda r: r.update(range=[1, 5, 1, 3]),         # reversed
    lambda r: r.update(range=[1, 3, 1, 3]),         # empty
    lambda r: r.update(range=[1, 7, 1, 8]),         # a blank cut
    lambda r: r.update(module="Elsewhere"),         # no audited source
])
def test_the_declaration_text_must_be_readable_on_both_sides(edit):
    base, head = pair()
    for s in (base, head):
        edit(s["records"]["T"])
    assert tier_of(base, head) == "read"


# ------------------------------------------------------------------ skim: what else the change did

@pytest.mark.parametrize("edit,why", [
    (lambda b, h: h.update(dependencies={"mathlib": "aaaa"}), "no Lean or dependency upgrade"),
    (lambda b, h: h.pop("dependencies"), "could not be read"),
    (lambda b, h: b.update(dependencies=None), "could not be read"),
    (lambda b, h: h.update(dependencies=["mathlib"]), "could not be read"),
    (lambda b, h: (h.update(dependencies={"mathlib": "aaaa"}), h.update(toolchain=None)), "could not be read"),
    # A path dependency records no revision: unknown, so no upgrade is known.
    (lambda b, h: (b.update(dependencies={"mathlib": None}), h.update(dependencies={"mathlib": None})),
     "could not be read"),
    (lambda b, h: h.update(dependencies={"mathlib": ""}), "could not be read"),
    (lambda b, h: (h.update(dependencies={"mathlib": "aaaa"}), h.update(toolchain=42)), "could not be read"),
])
def test_skim_unless_lean_or_a_dependency_is_known_to_have_moved(edit, why):
    base, head = pair()
    edit(base, head)
    assert skim_because(base, head, why)


@pytest.mark.parametrize("b,h,moved", [
    ({"m": "a", "p": None}, {"m": "b", "p": None}, True),   # a known move beside a path dependency
    ({"m": "a"}, {"m": "a", "n": "x"}, True),               # a dependency added
    ({"m": "a", "p": None}, {"m": "a", "p": None}, None),
    ({"m": "a"}, {"m": "a"}, False),
])
def test_a_known_upgrade_counts_beside_an_unknown_one(b, h, moved):
    tc = "leanprover/lean4:v4.36.0"
    assert st.moved({"toolchain": tc, "dependencies": b}, {"toolchain": tc, "dependencies": h}) is moved


@pytest.mark.parametrize("head_src", [
    {"M.lean": SRC["M.lean"] + "open Nat\n"},                      # outside any declaration
    {"M.lean": "-- a note\n" + SRC["M.lean"]},
    {**SRC, "N.lean": "notation \"x\" => 1\n"},                   # a source only one side has
])
def test_skim_when_the_project_changed_outside_its_declarations(head_src):
    assert skim_because(*pair(head_src=head_src), "outside the declarations")


@pytest.mark.parametrize("head_src", [
    {"M.lean": "\n" + SRC["M.lean"]},                                          # a blank line
    {"M.lean": "theorem A : True :=\n  trivial\n" + SRC["M.lean"]},            # a proof above grows
])
def test_skim_a_declaration_that_moved_in_its_file(head_src):
    """Sixth pass: a macro can read its own source position, so a declaration that moved, even by a
    blank line or by another declaration's proof growing, may elaborate differently with the same
    text and the same text around it."""
    base, head = pair(head_src=head_src)
    if "theorem A" in head_src["M.lean"]:
        base["sources"]["M.lean"] = "theorem A : True := trivial\n" + SRC["M.lean"]
        for x in (base, head):
            x["records"]["A"] = rec("a")
        respan(base, head)
    assert st.decl_text(base, base["records"]["T"]) == st.decl_text(head, head["records"]["T"])
    t, why, _ = tier(base, head)
    assert t == "skim" and "it moved to another line of its file" in why
    if "theorem A" in head_src["M.lean"]:  # (a blank line is context too since the eleventh pass)
        assert why == ["it moved to another line of its file"]


@pytest.mark.parametrize("edit", [
    lambda s: s["modules"].update(N="observed"),                                   # an audited module
    lambda s: (s["modules"].update(N="observed"),                                  # ... with a record
               s["records"].update(U=dict(rec("u"), module="N", range=[1, 0, 1, 5]))),
    lambda s: s["records"].update(U=dict(rec("u"), module="Q", range=[1, 0, 1, 5])),  # not audited
    lambda s: s.pop("modules"),
])
def test_skim_when_a_source_is_missing_on_both_sides(edit):
    """Sixth pass: text that is not in the snapshot cannot be compared, and could hold a changed
    notation."""
    base, head = pair()
    for x in (base, head):
        edit(x)
    assert skim_because(base, head, "sources could not be compared")


ROUTE = ('syntax "route " ident num : command\nmacro_rules | `(route $id:ident $n:num) => `(def $id : Nat := $n)\n'
         'route dummy {n}\n')


@pytest.mark.parametrize("base_extra,head_extra,spot", [
    # Seventh pass: a command macro can emit a declaration and a notation together, and Lean gives
    # the declaration the invocation's range, so blanking it out would hide an edit to the notation.
    # Only a plain theorem with an edited proof is blanked out.
    ("def dummy : Nat :=\n  0\n", "def dummy : Nat :=\n  1\n", False),           # a definition
    ("theorem A : True :=\n  trivial\n", "theorem A : True :=\n  (trivial)\n", True),  # a proof
    ("/-- doc -/\n@[simp] private theorem A : True :=\n  trivial\n",
     "/-- doc -/\n@[simp] private theorem A : True :=\n  (trivial)\n", True),
    ("@[instance] theorem A : True :=\n  trivial\n", "@[instance] theorem A : True :=\n  (trivial)\n", False),
    ("@[simp, instance] theorem A : True :=\n  trivial\n", "@[simp, instance] theorem A : True :=\n  (trivial)\n", False),
    ("instance A : Inhabited Nat :=\n  ⟨0⟩\n", "instance A : Inhabited Nat :=\n  ⟨1⟩\n", False),
    # Ninth pass: a theorem added, removed, restated or given an attribute changes what later
    # statements elaborate in (a tactic looking it up, a `simp` lemma).
    ("", "theorem A : True :=\n  trivial\n", False),                                    # a theorem added
    ("theorem A : True :=\n  trivial\n", "", False),                                    # ... removed
    ("theorem A : True :=\n  trivial\n", "@[simp] theorem A : True :=\n  trivial\n", False),  # an attribute
    ("", "def A : Nat :=\n  1\n", False),                                              # a definition added
])
def test_only_a_proof_edit_to_a_plain_theorem_leaves_spot_check(base_extra, head_extra, spot):
    base, head = pair(head_src={"M.lean": head_extra + "\n" * (4 - head_extra.count("\n")) + SRC["M.lean"]})
    base["sources"]["M.lean"] = base_extra + "\n" * (4 - base_extra.count("\n")) + SRC["M.lean"]
    for x, extra in ((base, base_extra), (head, head_extra)):
        if extra:
            x["records"]["A"] = rec("a", kind="theorem" if "theorem" in extra else "definition")
    respan(base, head)
    assert base["records"]["T"]["range"] == head["records"]["T"]["range"]
    assert tier_of(base, head) == ("spot-check" if spot else "skim")


@pytest.mark.parametrize("text,kind,plain", [
    ("lemma A : True := trivial", "theorem", True),                      # Mathlib's `lemma`
    ("protected theorem A : True := trivial", "theorem", True),
    ("@[simp, nolint unusedArguments] theorem A : True := trivial", "theorem", True),
    ("theorem A : True := trivial", "definition", False),                # not a theorem record
    ("@[local simp] theorem A : True := trivial", "theorem", False),     # an attribute not listed
    ("@[simp] @[instance] theorem A : True := trivial", "theorem", False),
    ("theorems A : True := trivial", "theorem", False),
    ("route A 0", "theorem", False), (None, "theorem", False),
])
def test_what_counts_as_plainly_a_theorem(text, kind, plain):
    assert st.plain_theorem({"kind": kind}, text) is plain


def test_a_theorem_only_one_side_has_is_never_set_aside():
    """Ninth pass: `A` removed and `B` added in the same place, both plainly theorems, so the text
    around them is the same; the environment is not."""
    base, head = pair(head_src={"M.lean": "theorem B : True :=\n  trivial\n" + SRC["M.lean"]})
    base["sources"]["M.lean"] = "theorem A : True :=\n  trivial\n" + SRC["M.lean"]
    base["records"]["A"], head["records"]["B"] = rec("a"), rec("a")
    respan(base, head)
    assert st.outside_text(base, {"T"}) == st.outside_text(head, {"T"})
    assert skim_because(base, head, "edited beyond their proofs")


@pytest.mark.parametrize("old,new,ok", [
    ("theorem A.{u,v} : True :=\n  trivial", "theorem A.{u,v} : True :=\n  (trivial)", True),
    # Twelfth pass: universe parameters reordered, which later `A.{0,1}` reads differently, and a
    # binder renamed (named arguments `(x := …)` read it); neither is in the printed statement.
    ("theorem A.{u,v} : True :=\n  trivial", "theorem A.{v,u} : True :=\n  (trivial)", False),
    ("theorem A (x : Nat) : True :=\n  trivial", "theorem A (y : Nat) : True :=\n  (trivial)", False),
    ("theorem A : True :=\n  trivial", "theorem A : True\n  := (trivial)", False),
    ("theorem A : True\n  | _ => trivial", "theorem A : True\n  | _ => (trivial)", False),  # no `:=`
    # A `:=` in a doc comment ends the cut early; the attributes after it are still compared.
    ("/-- x := y -/\ntheorem A : True :=\n  trivial", "/-- x := y -/\n@[simp] theorem A : True :=\n  (trivial)", False),
    # ... and the universe parameters after it too (thirteenth pass), or after a line comment.
    ("/-- x := y -/\ntheorem A.{u,v} : True :=\n  trivial", "/-- x := y -/\ntheorem A.{v,u} : True :=\n  (trivial)", False),
    ("theorem A -- x := y\n  (u : Nat) : True :=\n  trivial", "theorem A -- x := y\n  (v : Nat) : True :=\n  (trivial)", False),
    ("theorem A (x : Nat := 0) (y : Nat) : True :=\n  trivial",
     "theorem A (x : Nat := 0) (z : Nat) : True :=\n  (trivial)", False),     # a binder after a default
    ("/-- x := y -/\ntheorem A.{u,v} : True :=\n  trivial", "/-- x := y -/\ntheorem A.{u,v} : True :=\n  (trivial)", True),
])
def test_a_proof_edit_keeps_the_text_before_its_proof(old, new, ok):
    a = rec("a")
    assert st.proof_edit(a, dict(a), old, new) is ok


def test_a_restated_theorem_is_not_set_aside():
    """A theorem whose statement changed (its printed form here) is not a proof edit, even when its
    text still reads plainly as a theorem."""
    extra = "theorem A : True :=\n  trivial\n"
    base, head = pair(head_src={"M.lean": extra.replace("trivial", "(trivial)") + SRC["M.lean"]})
    base["sources"]["M.lean"] = extra.replace("trivial", "trivial  ") + SRC["M.lean"]
    for x, pp in ((base, PP), (head, PP + " ∧ True")):
        x["records"]["A"] = rec("a", pp=pp)
    respan(base, head)
    assert skim_because(base, head, "edited beyond their proofs")
    head["records"]["A"]["pp"] = PP  # control: the same statement, only the proof edited
    assert tier_of(base, head) == "spot-check"


def test_an_edited_theorem_set_aside_must_have_sound_fingerprints():
    """Eleventh pass: a theorem whose proof edit is set aside is evidence too, so its own fingerprints
    must be present and its erased one an erasure."""
    extra = "theorem A : True :=\n  trivial\n"
    for edit in (lambda r: r.pop("canon"), lambda r: r.update(canon="(garbage)"),
                 lambda r: r.update(canon_noinst="(inst)"), None):
        base, head = pair(head_src={"M.lean": extra.replace("trivial", "(trivial)") + SRC["M.lean"]})
        base["sources"]["M.lean"] = extra.replace("trivial", "trivial  ") + SRC["M.lean"]
        for x in (base, head):
            x["records"]["A"] = rec("a")
            if edit:
                edit(x["records"]["A"])
        respan(base, head)
        assert tier_of(base, head) == ("skim" if edit else "spot-check")


def test_a_project_macro_turns_off_blanking_edited_declarations():
    """The macro in the seventh pass's example: `route dummy 0` becoming `route dummy 1` is the
    edit, and with the project declaring syntax nothing edited is blanked out, theorems included."""
    for n, extra in ((1, ""), (0, "theorem A : True :=\n  (trivial)\n")):
        base, head = pair(head_src={"M.lean": ROUTE.format(n=n) + extra + SRC["M.lean"]})
        base["sources"]["M.lean"] = ROUTE.format(n=0) + extra.replace("(trivial)", "trivial ") + SRC["M.lean"]
        for x in (base, head):
            if extra:
                x["records"]["A"] = rec("a")
            x["records"]["dummy"] = rec("d", kind="definition")
        respan(base, head)
        for x in (base, head):  # Lean's range for `dummy`: the macro invocation's line
            lines = x["sources"]["M.lean"].split("\n")
            line = lines.index(next(l for l in lines if l.startswith("route")))
            x["records"]["dummy"]["range"] = [line + 1, 0, line + 1, len("route dummy 0")]
        assert base["records"]["T"]["range"] == head["records"]["T"]["range"]
        assert skim_because(base, head, "macros or elaborators"), n


MOVING = ('syntax "route " ident : command\n'
          'macro_rules | `(route $id:ident) => `(def $id : Nat := 0)\n'
          '{a}route dummy\n{b}' + SRC["M.lean"])


def test_a_project_with_metaprograms_is_spot_checked_only_when_its_sources_are_unchanged():
    """Eighth pass: a command macro that reads its own position, moved across a blank line, changes
    what it emits while the text outside declarations (blank lines aside) and the declaration's
    range stay the same."""
    base, head = pair(head_src={"M.lean": MOVING.format(a="\n", b="")})
    base["sources"]["M.lean"] = MOVING.format(a="", b="\n")
    respan(base, head)
    assert base["records"]["T"]["range"] == head["records"]["T"]["range"]
    assert skim_because(base, head, "macros or elaborators")
    head["sources"]["M.lean"] = base["sources"]["M.lean"]  # control: a pure dependency bump
    assert tier_of(base, head) == "spot-check"


@pytest.mark.parametrize("word", ["syntax", "macro", "macro_rules", "elab", "elab_rules", "run_cmd", "run_meta",
                                  # tenth pass: builtin attributes, the `Elab` namespace inside `namespace Lean`
                                  "@[builtin_command_elab Parser.Command.check]", "def evil : Elab.Command.CommandElab",
                                  "namespace Lean", "x : CommandElab", "@[builtin_macro foo]", "Parser.Command.check",
                                  "initialize", "#eval", "simproc", "@[tactic", "@[term_elab", "@[command_elab",
                                  # ninth pass: a tactic block in a statement can run project code
                                  "by run_tac", "by_elab", "(← getEnv)", "x : MetaM Unit", "Lean.Elab.Term.foo",
                                  "Lean.Meta.foo", "open Lean in"])
def test_what_counts_as_a_metaprogram(word):
    assert st.METAPROGRAM_RE.search(f"open Nat\n{word} foo\n")


@pytest.mark.parametrize("text", ["elab_as_elim", "#guard_msgs", "notation \"x\" => 1", "infixl:65 \" +' \" => f",
                                  "theorem macros_ok : True := trivial"])
def test_what_does_not_count_as_a_metaprogram(text):
    assert not st.METAPROGRAM_RE.search(text)


@pytest.mark.parametrize("text,expected", [
    ('{"packages": [{"name": "mathlib", "rev": "aaaa"}, {"name": "batteries", "rev": "bbbb"}]}',
     {"mathlib": "aaaa", "batteries": "bbbb"}),
    ('{"packages": []}', {}),                                         # a project with no dependencies
    ('{"packages": [{"name": "mathlib"}]}', {"mathlib": None}),       # a path dependency: no revision
    ('{"packages": [{"name": "mathlib", "rev": ""}]}', {"mathlib": None}),
    # Seventh pass: none of these is "no dependencies".
    ("{}", None), ('{"packages": {}}', None), ('{"packages": ""}', None), ("[]", None), ("not json", None),
    ('{"packages": [{"rev": "aaaa"}]}', None), ('{"packages": [{"name": ""}]}', None), ('{"packages": ["mathlib"]}', None),
    ('{"packages": [{"name": "m", "rev": "a"}, {"name": "m", "rev": "b"}]}', None),
    (None, None),                                                     # no manifest
])
def test_dependencies_are_read_from_a_well_formed_manifest_only(tmp_path, text, expected):
    if text is not None:
        (tmp_path / "lake-manifest.json").write_text(text)
    assert st.dependencies(tmp_path) == expected


@pytest.mark.parametrize("edit,why", [
    (lambda b, h: h["extracted_sha256"].update(X=H2), "the extracted code changed"),
    (lambda b, h: (b["extracted_sha256"].update(X="not-a-sha256"), h["extracted_sha256"].update(X="not-a-sha256")),
     "could not be compared"),
    (lambda b, h: (b["extracted_sha256"].update(X="A" * 64), h["extracted_sha256"].update(X="A" * 64)),
     "could not be compared"),
    (lambda b, h: (b.pop("extracted_sha256"), h.pop("extracted_sha256")), "could not be compared"),
    (lambda b, h: h.update(extracted_sha256=None), "could not be compared"),
    (lambda b, h: h["extracted_sha256"].pop("X"), "could not be compared"),  # a listed module not hashed
    (lambda b, h: (b["extracted_modules"].append("Y"), h["extracted_modules"].append("Y")), "could not be compared"),
    (lambda b, h: (b["extracted_sha256"].update(X=""), h["extracted_sha256"].update(X="")), "could not be compared"),
    (lambda b, h: (b.pop("extracted_modules"), h.pop("extracted_modules")), "could not be compared"),
])
def test_skim_unless_extracted_code_is_known_unchanged(edit, why):
    """Eighth pass: extracted modules are not in `sources`, and a notation edited there could change
    which instance a statement uses."""
    base, head = pair()
    edit(base, head)
    assert skim_because(base, head, why)


def test_a_blank_line_outside_declarations_is_context():
    """Eleventh pass: a blank line inside a string literal is part of it, so moving it out of a
    notation's string to just before `T` changes the notation while `T`'s text and range stay the
    same."""
    base, head = pair(head_src={"M.lean": 'notation "s" => "a\nb"\n\n' + SRC["M.lean"]})
    base["sources"]["M.lean"] = 'notation "s" => "a\n\nb"\n' + SRC["M.lean"]
    respan(base, head)
    assert base["records"]["T"]["range"] == head["records"]["T"]["range"]
    assert skim_because(base, head, "outside the declarations")
    head["sources"]["M.lean"] = base["sources"]["M.lean"]  # control
    assert tier_of(base, head) == "spot-check"


SCOPES = ('section\nlocal notation "I" => 1\n{a}end\n\nsection\nlocal notation "I" => 2\n{b}end\n')


def test_a_declaration_moved_into_another_scope_is_skimmed():
    """Third pass: the same declaration text, moved from one `section`'s local notations to
    another's, elaborates differently while every text outside the declarations stays the same."""
    t = "theorem T : True := trivial\n"
    # A declaration `A`, unchanged but moved by the head to the end of the file, pads the base, so
    # `T` starts on line 7 on both sides: its range and text are the same, and only its place
    # relative to the notations moved.
    filler = "theorem A : True :=\n  id\n  id\n  trivial\n"  # four lines, none blank
    base, head = pair(head_src={"M.lean": SCOPES.format(a="", b=t) + filler})
    base["sources"]["M.lean"] = SCOPES.format(a=filler + t, b="")
    for x in (base, head):
        x["records"]["A"] = rec("a")
    respan(base, head)
    assert base["records"]["T"]["range"] == head["records"]["T"]["range"]
    assert skim_because(base, head, "outside the declarations")
    head["sources"]["M.lean"] = base["sources"]["M.lean"]  # not moved
    head["records"]["A"] = dict(base["records"]["A"])
    assert tier_of(base, head) == "spot-check"


@pytest.mark.parametrize("old,new", [
    ("import Mathlib.Old\n", "import Mathlib.New\n"),
    # A command can follow `import` on its line (fifth pass).
    ('import Mathlib local notation "r" => Nat.add\n', 'import Mathlib local notation "r" => Nat.mul\n'),
])
def test_import_lines_count_as_context(old, new):
    base, head = pair(head_src={"M.lean": new + SRC["M.lean"]})
    base["sources"]["M.lean"] = old + SRC["M.lean"]
    for s in (base, head):
        s["records"]["T"].pop("range")
        s["records"]["T"]["line"] = 2
        with_lines(s)
    assert skim_because(base, head, "outside the declarations")
    head["sources"]["M.lean"] = base["sources"]["M.lean"]  # control: the same imports
    assert tier_of(base, head) == "spot-check"


def test_every_reason_is_listed():
    base, head = pair(head_src={"M.lean": "\n" + SRC["M.lean"] + "open Nat\n"})
    head["extracted_sha256"]["X"] = H2
    head["dependencies"] = {"mathlib": "aaaa"}
    t, why, _ = tier(base, head)
    assert t == "skim" and len(why) == 4, why


# ------------------------------------------------------------------ classify: the whole audit

def audit_of(*stmts: tuple[str, str, str]) -> dict:
    return {"statements_changed": [{"decl": d, "before": b, "after": a} for d, b, a in stmts]}


def test_a_statement_that_prints_differently_is_read_without_running_lean(tmp_path):
    a = audit_of(("T", "x", "y"))
    st.classify(a, tmp_path / "missing-B.json", tmp_path / "missing-H.json")
    assert a["statements_changed"][0]["tier"] == "read"
    assert a["statement_tiers"] == {"read": 1, "skim": 0, "spot-check": 0}


def test_missing_snapshots_leave_everything_read_and_say_why(tmp_path):
    a = audit_of(("T", "x", "x"), ("U", "x", "y"))
    st.classify(a, tmp_path / "B.json", tmp_path / "H.json")
    assert [x["tier"] for x in a["statements_changed"]] == ["read", "read"]
    assert a["statement_tiers"]["error"] == "the snapshots are missing"


def test_any_failure_leaves_everything_read(tmp_path, monkeypatch):
    def boom(*_):
        raise RuntimeError("no Lean here")
    monkeypatch.setattr(st, "_classify", boom)
    a = audit_of(("T", "x", "x"))
    a["statements_changed"][0].update(tier="spot-check", instance_change={"removed": [], "added": []})
    st.classify(a, tmp_path / "B.json", tmp_path / "H.json")
    assert a["statements_changed"][0] == {"decl": "T", "before": "x", "after": "x", "tier": "read"}
    assert a["statement_tiers"]["error"] == "RuntimeError: no Lean here"


def write_side(tmp_path: Path, name: str, s: dict) -> Path:
    tree = tmp_path / name
    for p, text in s["sources"].items():
        (tree / p).parent.mkdir(parents=True, exist_ok=True)
        (tree / p).write_text(text)
    (tree / "lake-manifest.json").write_text(json.dumps(
        {"packages": [{"name": k, "rev": v} for k, v in (s.get("dependencies") or {}).items()]}))
    s = {**s, "tree": str(tree)}
    for r in s["records"].values():  # the snapshot's records carry no InstanceView fields
        r.pop("canon_noinst", None), r.pop("type_consts", None)
    out = tmp_path / f"{name}.json"
    out.write_text(json.dumps(s))
    return out


def fake_view(records: dict, mismatch: bool = False):
    def view(tree, modules, names, **_):
        side = "base" if Path(tree).name == "base" else "head"
        return {n: {"name": n, "canon": records[side][n]["canon"] + (" " if mismatch else ""),
                    "canon_noinst": records[side][n]["canon_noinst"], "type_consts": records[side][n]["type_consts"]}
                for n in names if n in records[side]}
    return view


def test_classify_reads_the_trees_the_snapshots_read(tmp_path, monkeypatch):
    base, head = pair()
    base["extracted_modules"] = head["extracted_modules"] = []
    records = {"base": copy.deepcopy(base["records"]), "head": copy.deepcopy(head["records"])}
    B, H = write_side(tmp_path, "base", base), write_side(tmp_path, "head", head)
    monkeypatch.setattr(st, "view", fake_view(records))
    a = audit_of(("T", PP, PP))
    st.classify(a, B, H)
    assert a["statements_changed"][0]["tier"] == "spot-check", a
    assert a["statement_tiers"] == {"read": 0, "skim": 0, "spot-check": 1}
    # The view must reproduce the snapshot's fingerprint, or it is not the same statement.
    monkeypatch.setattr(st, "view", fake_view(records, mismatch=True))
    st.classify(a, B, H)
    assert a["statements_changed"][0]["tier"] == "read"
    assert a["statements_changed"][0]["tier_reasons"] == ["it could not be checked"]


@pytest.mark.parametrize("edit", [
    lambda tree: (tree / "M.lean").write_text("theorem T : True := by trivial\n"),  # edited since
    lambda tree: (tree / "M.lean").unlink(),
    lambda tree: shutil.rmtree(tree),
])
def test_a_tree_changed_since_its_snapshot_is_not_read(tmp_path, monkeypatch, edit):
    base, head = pair()
    base["extracted_modules"] = head["extracted_modules"] = []
    records = {"base": copy.deepcopy(base["records"]), "head": copy.deepcopy(head["records"])}
    B, H = write_side(tmp_path, "base", base), write_side(tmp_path, "head", head)
    monkeypatch.setattr(st, "view", fake_view(records))
    edit(tmp_path / "head")
    a = audit_of(("T", PP, PP))
    st.classify(a, B, H)
    assert a["statements_changed"][0]["tier"] == "read"
    assert "gone or has changed" in a["statement_tiers"]["error"]


def fake_lean(monkeypatch, fail, seconds: float = 0.0) -> list[list[str]]:
    """Stand in for `lake env lean --run InstanceView`: record each run's modules, and fail a group
    with the stderr `fail(group)` gives (None: succeed with one record per module)."""
    from gates import proc
    runs = []

    def run(cmd, cwd, env=None, timeout=None, **_):
        group = cmd[cmd.index("--import") + 1].split(",")
        runs.append(group)
        if seconds:
            import time
            time.sleep(seconds)
        err = fail(group)
        if err is not None:
            return proc.Result(1, "", err)
        return proc.Result(0, "".join(json.dumps({"name": m, "canon": "(b0)"}) + "\n" for m in group), "")
    monkeypatch.setattr(st.proc, "run", run)
    return runs


CONFLICT = "error: import A failed, environment already contains 'x' from B"


def test_only_an_import_conflict_splits_the_modules(tmp_path, monkeypatch):
    mods = ["A", "B", "C", "D"]
    runs = fake_lean(monkeypatch, lambda g: "error: unknown package 'Mathlib'")
    assert st.view(tmp_path, mods, mods) == {} and len(runs) == 1  # any other failure: one run, nothing read
    runs = fake_lean(monkeypatch, lambda g: CONFLICT if len(g) > 1 else None)
    assert set(st.view(tmp_path, mods, mods)) == set(mods) and len(runs) == 7  # split down to single modules


def test_the_lean_runs_are_capped_in_number_and_time(tmp_path, monkeypatch):
    mods = [f"M{i}" for i in range(64)]
    runs = fake_lean(monkeypatch, lambda g: CONFLICT if len(g) > 1 else None)
    got = st.view(tmp_path, mods, mods)
    assert len(runs) == st.MAX_RUNS and len(got) < 8  # the rest stay unread (so in `read`)
    runs = fake_lean(monkeypatch, lambda g: CONFLICT, seconds=0.2)
    st.view(tmp_path, mods, mods, budget_s=0.5)
    assert 2 <= len(runs) <= 4  # stops once the time is spent


# ------------------------------------------------------------------ real Lean (InstanceView)
#
# A real bump changes how an unchanged declaration elaborates. Here the "upstream library" is a
# local Lake package, `upstream` (outside the project tree), whose notations expand differently in
# the base and the head. Every `Toy/` source is the same on both sides except `iso_text`, whose
# declaration the "author" edits. The notations' root `Upstream` is not one of the upstream
# libraries, but they add no constant of their own to a statement: what they expand to comes from
# Lean core.

GRIND = ("(@Lean.Grind.Semiring.toAdd Nat (@Lean.Grind.CommSemiring.toSemiring Nat "
         "Lean.Grind.instCommSemiringNat))")
UP_BASE = ('notation "routeN" => @HAdd.hAdd Nat Nat Nat (@instHAdd Nat instAddNat)\n'
           'notation "inlineN" => @HAdd.hAdd Nat Nat Nat (@instHAdd Nat instAddNat)\n'
           'notation "pairI" a:max b:max => @instInhabitedProd Nat Nat a b\n'
           'notation "tripI" a:max b:max => @instInhabitedProd Nat (Nat × Nat) a (@instInhabitedProd Nat Nat b a)\n'
           'notation "ordN" => @Ord.compare Nat instOrdNat\n'
           'notation "implI" => instAddNat\n')
UP_HEAD = (f'notation "routeN" => @HAdd.hAdd Nat Nat Nat (@instHAdd Nat {GRIND})\n'  # same meaning
           'notation "inlineN" => @HAdd.hAdd Nat Nat Nat (@instHAdd Nat (@Add.mk Nat Nat.mul))\n'  # means `*`
           'notation "pairI" a:max b:max => @instInhabitedProd Nat Nat b a\n'  # the hypotheses swapped inside
           # One occurrence of a hypothesis replaced by the other, which the term also uses.
           'notation "tripI" a:max b:max => @instInhabitedProd Nat (Nat × Nat) a (@instInhabitedProd Nat Nat b b)\n'
           # A registration made outside the upstream libraries does not count.
           'attribute [instance] Ord.opposite\n'
           'notation "ordN" => @Ord.compare Nat (@Ord.opposite Nat instOrdNat)\n'
           f'notation "implI" => {GRIND}\n')  # through a plain implicit class argument
SPECS_EXTRA = (
    "theorem iso_route (h : routeN 1 2 = 3) : True := trivial\n"
    "theorem iso_inline (h : inlineN 1 2 = 3) : True := trivial\n"
    "theorem iso_hyp [i1 : Inhabited Nat] [i2 : Inhabited Nat]\n"
    "    (h : (@default (Nat × Nat) (pairI i1 i2)).1 = 0 ∧ routeN 0 0 = 0) : True := trivial\n"
    "theorem iso_rep [i1 : Inhabited Nat] [i2 : Inhabited Nat]\n"
    "    (h : (@default (Nat × Nat × Nat) (tripI i1 i2)).2.2 = 0 ∧ routeN 0 0 = 0) : True := trivial\n"
    "theorem iso_ord (h : ordN 0 1 = Ordering.lt ∧ routeN 0 0 = 0) : True := trivial\n"
    # A project function that takes its class argument as a plain implicit, as a class's
    # projections do (`Algebra.algebraMap`): the position still counts as an instance position.
    "def twice {α : Type} {i : Add α} (a : α) : α := @Add.add α i a a\n"
    "theorem iso_impl (h : @twice Nat implI 2 = 4) : True := trivial\n"
    "theorem iso_text (h : routeN 1 2 = 3) : True := trivial\n"
    # A variable inside a type argument (`α` of `instInhabitedProd α α i i`) is left out of the marker,
    # the instance hypothesis `i` kept each time (thirteenth pass).
    "theorem iso_prod {α : Type} [i : Inhabited α] (h : (default : α × α) = default) : True := trivial\n")
# The author writes the new route into the declaration itself: prints the same, erases the same.
TEXT_HEAD = f"theorem iso_text (h : @HAdd.hAdd Nat Nat Nat (@instHAdd Nat {GRIND}) 1 2 = 3) : True := trivial\n"
LAKE_REQUIRE = '\n[[require]]\nname = "upstream"\npath = "../up"\n'
SPOT = {"iso_impl", "iso_route"}
READ = {"iso_inline", "iso_hyp", "iso_rep", "iso_ord"}


@pytest.fixture(scope="module")
def lean_env(tmp_path_factory):
    from tests.gate.conftest import TOY_CONFIG
    root = tmp_path_factory.mktemp("tiers")
    cfg = root / "toy.toml"
    cfg.write_text(TOY_CONFIG)
    for name, up in (("base", UP_BASE), ("head", UP_HEAD)):
        (root / name / "up" / "Upstream").mkdir(parents=True)
        (root / name / "up" / "lakefile.toml").write_text('name = "upstream"\n\n[[lean_lib]]\nname = "Upstream"\n')
        (root / name / "up" / "Upstream.lean").write_text("import Upstream.Route\n")
        (root / name / "up" / "Upstream" / "Route.lean").write_text(up)
        tree = root / name / "toy"
        shutil.copytree(FIXTURE, tree, ignore=shutil.ignore_patterns(".lake"))
        (tree / "lakefile.toml").write_text((tree / "lakefile.toml").read_text() + LAKE_REQUIRE)
        text = "import Upstream.Route\n" + (tree / SPECS).read_text() + "\n" + SPECS_EXTRA
        if name == "head":
            text = text.replace("theorem iso_text (h : routeN 1 2 = 3) : True := trivial\n", TEXT_HEAD)
        (tree / SPECS).write_text(text)
        r = gate("snapshot", "--config", str(cfg), "--tree", str(tree), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    out = root / "audit.json"
    r = gate("audit", "--config", str(cfg), "--base", str(root / "base.json"), "--head", str(root / "head.json"),
             "--out", str(out))
    assert r.returncode in (0, 1), r.stderr
    return root, json.loads(out.read_text())


def bumped(monkeypatch, bump: bool = True) -> None:
    """The toy's upstream is a path dependency with no revision: give it one per side."""
    monkeypatch.setattr(st, "dependencies", lambda tree: {"upstream": "bbbb" if bump and "head" in str(tree) else "aaaa"})


def collected(lean_env) -> tuple[dict, dict]:
    root, a = lean_env
    names = sorted(x["decl"] for x in a["statements_changed"]) + ["iso_prod"]
    sides = []
    for name in ("base", "head"):
        s, why = st.collect(json.loads((root / f"{name}.json").read_text()), names)
        assert why is None
        sides.append(s)
    return sides[0], sides[1]


def tiers(stmts: list[dict]) -> dict[str, str]:
    return {x["decl"]: x["tier"] for x in stmts}


def test_real_lean_instance_view_erases_only_upstream_instances(lean_env, monkeypatch):
    bumped(monkeypatch)
    b, s = (x["records"] for x in collected(lean_env))
    r = s["iso_route"]
    assert "(inst" in r["canon_noinst"] and "Lean.Grind.Semiring.toAdd" not in r["canon_noinst"]
    assert ["Lean.Grind.Semiring.toAdd", "Init.Grind.Ring.Basic"] in r["type_consts"]
    # A structure built in place keeps its parts.
    assert "Nat.mul" in s["iso_inline"]["canon_noinst"]
    # A function a dependency registers as an instance outside the upstream libraries is not erased.
    assert "Ord.opposite" in s["iso_ord"]["canon_noinst"]
    # A literal an erased instance rests on is kept (`instOfNatNat 2`), and so is the order of the
    # statement's own hypotheses inside one erased instance.
    assert "(inst (ln 2))" in s["iso_impl"]["canon_noinst"]
    assert b["iso_hyp"]["canon_noinst"] != s["iso_hyp"]["canon_noinst"]
    prod = s["iso_prod"]["canon_noinst"]
    assert prod.count("(inst (b0) (b0))") == 2 and "(inst (b1)" not in prod and "(b1) (b0)" not in prod
    for x in (b, s):  # the fingerprints it writes parse, and its `canon` is the snapshot's
        for r in x.values():
            if "canon_noinst" in r:
                assert st.well_formed(r["canon"], marker=False) and st.well_formed(r["canon_noinst"])
                assert st.erases(r["canon"], r["canon_noinst"])


def test_real_lean_tiers_of_the_head_as_written(lean_env, monkeypatch):
    """The head edits `iso_text`'s statement: it is read, and because that is an edit beyond a
    proof, the upstream instance changes are only skimmed."""
    bumped(monkeypatch)
    root, a = lean_env
    a = copy.deepcopy(a)
    st.classify(a, root / "base.json", root / "head.json")
    t = tiers(a["statements_changed"])
    assert set(t) == READ | SPOT | {"iso_text"}
    assert {d for d, x in t.items() if x == "read"} == READ | {"iso_text"}
    assert {d for d, x in t.items() if x == "skim"} == SPOT
    by = {x["decl"]: x for x in a["statements_changed"]}
    assert by["iso_text"]["tier_reasons"] == ["its statement's text was edited"]
    assert any("`iso_text`" in w for w in by["iso_route"]["tier_reasons"])


def test_real_lean_tiers_with_the_statement_text_unedited(lean_env, monkeypatch):
    """With `iso_text`'s text as in the base, the upstream instance changes are spot-checked, and so
    is `iso_text`, whose explicit instance only its text showed."""
    bumped(monkeypatch)
    base, head = collected(lean_env)
    head["sources"][SPECS] = base["sources"][SPECS]
    head["records"]["iso_text"]["range"] = base["records"]["iso_text"]["range"]
    stmts = [{"decl": d, "before": "", "after": "", "tier": "read"} for d in sorted(READ | SPOT | {"iso_text"})]
    st.assign(stmts, base, head)
    t = tiers(stmts)
    assert {d for d, x in t.items() if x == "spot-check"} == SPOT | {"iso_text"}
    assert {d for d, x in t.items() if x == "read"} == READ
    route = next(x for x in stmts if x["decl"] == "iso_route")
    assert "Lean.Grind.Semiring.toAdd" in route["instance_change"]["added"]


def test_real_lean_without_an_upgrade_nothing_is_spot_checked(lean_env, monkeypatch):
    bumped(monkeypatch, bump=False)
    base, head = collected(lean_env)
    head["sources"][SPECS] = base["sources"][SPECS]
    head["records"]["iso_text"]["range"] = base["records"]["iso_text"]["range"]
    stmts = [{"decl": d, "before": "", "after": "", "tier": "read"} for d in sorted(SPOT)]
    st.assign(stmts, base, head)
    assert tiers(stmts) == {d: "skim" for d in SPOT}
    assert all(any("no Lean or dependency upgrade" in w for w in x["tier_reasons"]) for x in stmts)


@pytest.mark.parametrize("line", ["open Nat\n", "attribute [local instance] Ord.opposite\n", "-- a comment\n"])
def test_real_lean_skim_when_the_project_changed_outside_its_declarations(lean_env, monkeypatch, line):
    """A notation, `open` or `attribute` anywhere in the project can change which instance an
    unchanged declaration uses; the tiers do not try to tell which, so any change there means skim."""
    bumped(monkeypatch)
    base, head = collected(lean_env)
    head["sources"][SPECS] = base["sources"][SPECS] + line  # at the end: no declaration's range moves
    head["records"]["iso_text"]["range"] = base["records"]["iso_text"]["range"]
    stmts = [{"decl": d, "before": "", "after": "", "tier": "read"} for d in sorted(SPOT)]
    st.assign(stmts, base, head)
    assert tiers(stmts) == {d: "skim" for d in SPOT}
