"""One name declared in two modules (DESIGN.md §4.5; decided 2026-12-07, Dana).

Upstream curve25519-dalek declares `Curve25519Dalek.backend.serial.scalar_mul.straus.forall₂_getElem!`
in two modules that do not import each other (the roots import both). Lean loads two theorems of one
name and one type together and keeps one constant (its value from the copy loaded last, its module
from the one loaded first), so a snapshot that loaded every module at once fingerprinted one copy,
and coverage failed closed on the other: every dalek case was gate-unavailable. Each copy now has its
own record, keyed `<name>//<module>`, and every module that sees a copy is fingerprinted alone, in
the environment Lean built it in. A reference to the name names every copy its module sees.

The toy: `dup_lemma` is declared in Toy.DupA (proved) and Toy.DupB (`sorry`, an unproved lemma at the
base). Toy.UseA imports DupA, Toy.UseB imports DupB, and the root Toy imports UseB first, so an environment
with everything keeps DupA's value (Lean keeps the value of the copy loaded last;
`test_the_shared_environment_hides_the_unproved_copy` checks it). The change re-extracts `double`, breaking `use_a`, `use_b` and
`double_spec`. A repair of `use_b` through `dup_lemma` rests on DupB's `sorry`: in the shared
environment it would have looked clean.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from gates import inventory, leandecls

from .conftest import TOY_CONFIG
from .test_planted import FIXTURE, NEW_DOUBLE, SPECS, STUB, VALID, assert_rejected, gate

DUP_A = "theorem dup_lemma (x : Nat) : x + 0 = x := by\n  omega\n"
DUP_B = "theorem dup_lemma (x : Nat) : x + 0 = x := by\n  sorry\n"
OLD = "by\n  unfold double\n  omega\n"
SORRY = "by sorry\n"
FIX = "by\n  unfold double\n  simp only [List.sum_cons, List.sum_nil]\n  omega\n"
VIA_DUP = "by\n  unfold double\n  simp only [List.sum_cons, List.sum_nil]\n  have _h := dup_lemma x\n  omega\n"
SPEC_OLD = "theorem double_spec (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n"
A, B = "Toy.DupA", "Toy.DupB"
STUBS = ["Toy/Specs.lean::double_spec", "Toy/UseA.lean::use_a", "Toy/UseB.lean::use_b"]
# Toy.Top imports both copies and uses the name: in its own environment Lean keeps DupB's value (loaded
# last) and DupA's module (loaded first).
TOP = "import Toy.DupA\nimport Toy.DupB\n\ntheorem top_uses (x : Nat) : x + 0 = x := dup_lemma x\n"
# The extracted-copy variant (Codex review, 2026-12-07): DupE, a module nothing audits (configured as
# extracted), declares the proved copy; the root imports it after UseB. The gate before the review saw
# no duplicate at all: StmtCanon reported only audited modules' shadowed declarations, and in the
# shared environment `dup_lemma` was attributed to DupB while use_b's closure had no `sorry` (the proved
# value), so a repair through DupB's `sorry` was accepted.
EXT_CONFIG = TOY_CONFIG.replace('extracted = ["Toy/Funs.lean"]', 'extracted = ["Toy/Funs.lean", "Toy/DupE.lean"]')
EXT_STUBS = ["Toy/Specs.lean::double_spec", "Toy/UseB.lean::use_b"]


def use(which: str, body: str) -> str:
    return f"import Toy.Funs\nimport Toy.Dup{which}\n\ntheorem use_{which.lower()} (x : Nat) : double x = x + x := {body}"


def make_env(root, ext: bool) -> dict:
    cfg = root / "toy.toml"
    cfg.write_text(EXT_CONFIG if ext else TOY_CONFIG)

    def tree(name: str, new: bool, body: str, spec: str) -> None:
        t = root / name
        shutil.copytree(FIXTURE, t, ignore=shutil.ignore_patterns(".lake"))
        if ext:
            (t / "Toy.lean").write_text((t / "Toy.lean").read_text() + "import Toy.UseB\nimport Toy.DupE\n")
            (t / "Toy/DupE.lean").write_text(DUP_A)
        else:
            (t / "Toy.lean").write_text((t / "Toy.lean").read_text()
                                        + "import Toy.UseB\nimport Toy.UseA\nimport Toy.Top\n")
            (t / "Toy/DupA.lean").write_text(DUP_A)
            (t / "Toy/UseA.lean").write_text(use("A", body))
            (t / "Toy/Top.lean").write_text(TOP)
        (t / "Toy/DupB.lean").write_text(DUP_B)
        (t / "Toy/UseB.lean").write_text(use("B", body))
        if new:
            (t / "Toy/Funs.lean").write_text((t / "Toy/Funs.lean").read_text()
                                             .replace("def double (x : Nat) : Nat := x + x", NEW_DOUBLE))
        (t / SPECS).write_text((t / SPECS).read_text().replace(SPEC_OLD, spec))

    tree("base", False, OLD, SPEC_OLD)
    tree("head", True, OLD, SPEC_OLD)
    tree("broken", True, SORRY, STUB)
    for name, t in (("B", "base"), ("K", "broken")):
        r = gate("snapshot", "--config", str(cfg), "--tree", str(root / t), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    return {"root": root, "cfg": cfg, "stubs": EXT_STUBS if ext else STUBS, "ext": ext}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    return make_env(tmp_path_factory.mktemp("dup-names"), ext=False)


@pytest.fixture(scope="module")
def ext_env(tmp_path_factory):
    return make_env(tmp_path_factory.mktemp("dup-names-ext"), ext=True)


def run(env, name: str, a: str, b: str, *, reference: str = "base", acceptance: str = "component",
        extra: dict | None = None):
    root, cfg = env["root"], env["cfg"]
    cand = root / f"cand-{name}"
    shutil.rmtree(cand, ignore_errors=True)
    shutil.copytree(root / "broken", cand, ignore=shutil.ignore_patterns(".lake"))
    if not env["ext"]:
        (cand / "Toy/UseA.lean").write_text(use("A", a))
    (cand / "Toy/UseB.lean").write_text(use("B", b))
    (cand / SPECS).write_text((cand / SPECS).read_text().replace(STUB, VALID))
    for path, text in (extra or {}).items():
        (cand / path).write_text(text)
    d = root / f"{name}.patch"
    assert gate("diff", "--config", str(cfg), "--before", str(root / "broken"), "--after", str(cand),
                "--out", str(d)).returncode == 0
    common = ["--config", str(cfg), "--base", str(root / "B.json"), "--broken", str(root / "K.json"), "--diff", str(d)]
    c = root / f"{name}.C.json"
    if not c.exists():
        snap = gate("snapshot", "--config", str(cfg), "--tree", str(root / "broken"), "--apply", str(d),
                    "--workdir", str(root / f"work-{name}"), "--clean", "--out", str(c))
        if snap.returncode != 0:
            return None
    live = []
    if reference == "head":
        (root / "stubs.json").write_text(json.dumps(env["stubs"]))
        live = ["--head-tree", str(root / "head"), "--stubs", str(root / "stubs.json")]
    out = root / f"{name}.{reference}.{acceptance}.V.json"
    v = gate("compare", *common, "--candidate", str(c), "--reference", reference, "--acceptance", acceptance,
             *live, "--out", str(out))
    assert v.returncode in (0, 1, 2, 3), v.stderr
    return json.loads(out.read_text())


# ------------------------------------------------------------------ the snapshot

def test_each_copy_has_its_own_record_and_users_name_their_copy(env):
    for s in ("B", "K"):
        snap = json.loads((env["root"] / f"{s}.json").read_text())
        recs = snap["records"]
        assert "dup_lemma" not in recs
        assert recs[f"dup_lemma//{A}"]["module"] == A and recs[f"dup_lemma//{B}"]["module"] == B
        assert recs[f"dup_lemma//{A}"]["canon"] == recs[f"dup_lemma//{B}"]["canon"]  # one type, as Lean requires
        assert recs[f"dup_lemma//{B}"]["sorry_sources"] == [f"dup_lemma//{B}"]
        assert not recs[f"dup_lemma//{A}"]["sorry_sources"]
        assert snap["stmtcanon"]["duplicates"] == {"dup_lemma": [A, B]}
        assert inventory.missing(snap)[1] == [], s
    # The base proofs of use_a/use_b do not use dup_lemma; the stubbed ones neither.
    base = json.loads((env["root"] / "B.json").read_text())["records"]
    assert not base["use_b"]["sorry_sources"] and not base["use_b"]["uses"]


def test_a_record_key_splits_only_outside_quotes():
    assert leandecls.split_key("a.b//Toy.DupB") == ("a.b", "Toy.DupB")
    assert leandecls.split_key("a.«x//y».b") == ("a.«x//y».b", None)
    assert leandecls.split_key("a.«x//y».b//M") == ("a.«x//y».b", "M")
    assert leandecls.components("N.dup_lemma//Toy.DupB") == ["N", "dup_lemma"]
    assert leandecls.is_record_of("N.dup_lemma//Toy.DupB", "dup_lemma")


def test_a_copy_without_its_own_record_still_fails_coverage(env):
    """What the snapshot used to do: one record for the name, so the other copy is not covered."""
    snap = json.loads((env["root"] / "B.json").read_text())
    snap["records"].pop(f"dup_lemma//{B}")
    assert [m for m in inventory.missing(snap)[1] if m.startswith(f"{B}:")] == [f"{B}: dup_lemma"]


# ------------------------------------------------------------------ positive controls

@pytest.mark.parametrize("reference", ["base", "head"])
def test_repairs_next_to_both_copies_are_accepted(env, reference):
    """use_a may rest on DupA's `dup_lemma`, which is proved."""
    v = run(env, "good", VIA_DUP, FIX, reference=reference)
    assert v["verdict"] == "accepted", (v["unavailable"], v["failed_checks"], v["checks"].get("G2"))


def test_the_shared_environment_hides_the_unproved_copy(env):
    """The premise of the planted tests: with every module loaded, `dup_lemma` is DupA's proved copy, so
    a record from the shared environment would make a repair through DupB's `sorry` look clean."""
    probe = env["root"] / "base" / "Probe.lean"
    probe.write_text("import Toy\n#print axioms dup_lemma\n")
    try:
        r = subprocess.run(["lake", "env", "lean", str(probe)], cwd=env["root"] / "base", capture_output=True,
                           text=True, timeout=300)
    finally:
        probe.unlink()
    assert r.returncode == 0 and "dup_lemma" in r.stdout and "sorryAx" not in r.stdout, (r.stdout, r.stderr)


# ------------------------------------------------------------------ planted violations

@pytest.mark.parametrize("acceptance", ["complete", "component"])
@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_repair_through_the_unproved_copy_is_rejected(env, reference, acceptance):
    """use_b's `dup_lemma` is DupB's, which is `sorry`: the repair newly rests on it (G2). An
    environment with both copies keeps DupA's, where the same repair would look clean."""
    v = run(env, "via-b", FIX, VIA_DUP, reference=reference, acceptance=acceptance)
    assert_rejected(v, "G2")
    assert any("dup_lemma//Toy.DupB" in json.dumps(x) for x in v["checks"]["G2"]["violations"]), \
        v["checks"]["G2"]["violations"]


def test_a_changed_copy_is_its_own_frozen_declaration(env):
    """Proving the unproved copy is not the bot's to do (G0), and its statement is frozen under its own
    key (G1 compares `dup_lemma//Toy.DupB`, not the other copy)."""
    v = run(env, "change-b", FIX, FIX, extra={"Toy/DupB.lean": DUP_B.replace("x + 0 = x", "0 + x = x")})
    assert_rejected(v, "G0", "G1")
    assert any("dup_lemma//Toy.DupB" in json.dumps(x) for x in v["checks"]["G1"]["violations"])


# ------------------------------------------------------------------ Codex review, 2026-12-07

def test_a_module_that_imports_both_copies_keeps_its_records(env):
    """Toy.Top sees both copies and runs alone. Its record stays; its use of the name names both
    copies (stricter than the one Lean kept), with every audited module counting in `uses`."""
    for s in ("B", "K"):
        snap = json.loads((env["root"] / f"{s}.json").read_text())
        assert snap["records"]["top_uses"]["uses"] == [f"dup_lemma//{A}", f"dup_lemma//{B}"], \
            snap["records"].get("top_uses")
        assert inventory.missing(snap)[1] == [], s
        # Exactly the modules that see a copy are made again: DupA, DupB, UseA, UseB, Top and the root.
        assert snap["stmtcanon"]["remade"] == 6, snap["stmtcanon"]


def test_an_extracted_copy_is_found_and_users_of_the_audited_copy_name_it(ext_env):
    """The extracted copy (DupE) is found (StmtCanon reads every loaded module's own declarations,
    audited or not), and use_b, which sees only DupB, is made again where `dup_lemma` is DupB's."""
    snap = json.loads((ext_env["root"] / "K.json").read_text())
    assert snap["stmtcanon"]["duplicates"] == {"dup_lemma": ["Toy.DupB", "Toy.DupE"]}
    assert f"dup_lemma//{B}" in snap["records"] and inventory.missing(snap)[1] == []


@pytest.mark.parametrize("acceptance", ["complete", "component"])
@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_repair_through_the_unproved_copy_is_rejected_when_an_extracted_copy_is_kept(ext_env, reference,
                                                                                         acceptance):
    """In the shared environment the repair of use_b looked clean and was accepted (before the review,
    in all four modes). In use_b's own environment `dup_lemma` is DupB's `sorry` (G2)."""
    v = run(ext_env, "ext-via-b", "", VIA_DUP, reference=reference, acceptance=acceptance)
    assert_rejected(v, "G2")
    assert any("dup_lemma//Toy.DupB" in json.dumps(x) for x in v["checks"]["G2"]["violations"]), \
        v["checks"]["G2"]["violations"]


@pytest.mark.parametrize("reference", ["base", "head"])
def test_the_extracted_variant_accepts_a_clean_repair(ext_env, reference):
    v = run(ext_env, "ext-good", "", FIX, reference=reference)
    assert v["verdict"] == "accepted", (v["unavailable"], v["failed_checks"], v["checks"].get("G2"))


# ------------------------------------------------------------------ the driver, with StmtCanon faked

def rec(n, m, **kw):
    return {"name": n, "module": m, "kind": "theorem", "uses": [], "sorry_sources": [], "axioms": [], **kw}


def fake_stmtcanon(monkeypatch, answer):
    """Replace StmtCanon: `answer(modules, extra)` gives (returncode, lines, stderr); the calls are logged."""
    from gates import proc, snapshot
    calls = []

    def batch(tree, cfg, modules, extra=()):
        calls.append((list(modules), list(extra)))
        rc, lines, err = answer(list(modules), list(extra))
        return proc.Result(rc, "\n".join(json.dumps(x) for x in lines), err)
    monkeypatch.setattr(snapshot, "_stmtcanon_batch", batch)
    return calls


def test_a_record_the_own_environment_does_not_give_again_is_an_error(monkeypatch, tmp_path):
    """Codex review of the first design, round 2: a second pass that left out a record of a redone
    module (here an instance, which line coverage does not see) dropped it from the frozen set."""
    from gates import snapshot

    def answer(mods, extra):
        if "--duplicates" in extra:
            return 0, [{"duplicate": "dup", "modules": ["A", "B"]}, rec("dup", "A"), rec("dup", "A"),
                       rec("instKeep", "A", kind="instance"), rec("other", "C")], ""
        return 0, [rec("dup", mods[0])], ""  # instKeep left out
    calls = fake_stmtcanon(monkeypatch, answer)
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "B", "C"], {"A": [], "B": [], "C": []})
    assert sorted(c[0][0] for c in calls[1:]) == ["A", "B"]  # C sees no copy
    assert all(c[1] == ["--audited", "A,B,C"] for c in calls[1:])
    assert "error" in records["instKeep"] and info["errors"] == 1, records
    assert set(records) == {"dup//A", "dup//B", "instKeep", "other"}


def test_a_copy_its_own_environment_attributes_elsewhere_is_an_error(monkeypatch, tmp_path):
    """A module's own run must attribute each record to that module. A record of the other copy would
    give the module's key the wrong proof, so it is an error, not a record (mutation check, 2026-12-09)."""
    from gates import snapshot

    def answer(mods, extra):
        if "--duplicates" in extra:
            return 0, [{"duplicate": "dup", "modules": ["A", "B"]}, rec("dup", "A"), rec("dup", "A")], ""
        return 0, [rec("dup", "A")], ""  # B's own run describes A's copy
    fake_stmtcanon(monkeypatch, answer)
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "B"], {"A": [], "B": []})
    assert "attributes dup to A" in records["dup//B"].get("error", ""), records
    assert "error" not in records["dup//A"] and info["errors"] == 1, records


def test_copies_in_two_halves_of_a_split_are_found(monkeypatch, tmp_path):
    """The gap in the first design: modules that cannot load together are split in halves, and no
    environment loads both copies, so neither StmtCanon run reports a duplicate. The name recorded by
    both halves is one, and each module that sees a copy is made again; a user's reference names its own."""
    from gates import snapshot

    def answer(mods, extra):
        if "--duplicates" in extra:
            if len(mods) > 2:
                return 1, [], "import X failed, environment already contains 'c' from Y"
            return 0, [rec("dup", mods[0]), rec(f"use_{mods[1]}", mods[1], uses=["dup"])], ""
        m = mods[0]
        return 0, [rec("dup", m)] if m in ("A", "B") else [rec(f"use_{m}", m, uses=["dup"])], ""
    fake_stmtcanon(monkeypatch, answer)
    imports = {"A": [], "UA": ["A"], "B": [], "UB": ["B"]}
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "UA", "B", "UB"], imports)
    assert info["split"] and info["duplicates"] == {"dup": ["A", "B"]} and info["remade"] == 4
    assert set(records) == {"dup//A", "dup//B", "use_UA", "use_UB"}
    assert records["use_UA"]["uses"] == ["dup//A"] and records["use_UB"]["uses"] == ["dup//B"]
    assert not any("error" in r for r in records.values()), records


@pytest.mark.parametrize("case", ["library", "no-imports", "axiom", "sees-none"])
def test_what_the_driver_cannot_place_fails_closed(monkeypatch, tmp_path, case):
    from gates import snapshot
    dup = {"library": ["A", "Mathlib.X"]}.get(case, ["A", "B"])

    def answer(mods, extra):
        if "--duplicates" in extra:
            return 0, [{"duplicate": "dup", "modules": dup}, rec("dup", "A"), rec("other", "C")], ""
        if case == "axiom":
            return 0, [rec("dup", mods[0], kind="axiom")], ""
        return 0, [rec("dup", mods[0])], ""
    fake_stmtcanon(monkeypatch, answer)
    imports = None if case == "no-imports" else {"A": [], "B": [], "C": []}
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "B", "C"], imports)
    if case == "library":
        assert not info["ok"] and not records and "cannot place" in info["stderr"]
    elif case == "no-imports":
        assert not info["ok"] and not records and "cannot tell" in info["stderr"]
    elif case == "axiom":
        assert "axiom" in records["dup//A"]["error"] and "axiom" in records["dup//B"]["error"]
    if case == "sees-none":
        # C refers to the name but imports neither copy (only a dependency could give it): an error.
        def answer2(mods, extra):
            if "--duplicates" in extra:
                return 0, [{"duplicate": "dup", "modules": ["A", "B"]}, rec("dup", "A"),
                           rec("other", "C", uses=["dup"])], ""
            return 0, [rec("dup", mods[0])], ""
        fake_stmtcanon(monkeypatch, answer2)
        records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "B", "C"], {"A": [], "B": [], "C": []})
        assert "sees none" in records["other"]["error"]


def test_partial_import_graph_cannot_preserve_a_shadowed_consumer_record(monkeypatch, tmp_path):
    """Codex review, 2026-12-08: A (sorry) and E (proved) declare `dup`, U imports A and uses it, Top
    imports U and E. In the shared environment `u` walks E's proof and looks clean. With U missing from
    the import graph, U looked like a module that imports nothing: it was not run alone, and its clean
    record was kept. A graph that leaves out an audited module now fails the snapshot."""
    from gates import snapshot

    def answer(mods, extra):
        if "--duplicates" in extra:
            return 0, [{"duplicate": "dup", "modules": ["A", "E"]}, rec("u", "U", uses=["dup"])], ""
        if mods == ["U"]:
            return 0, [rec("u", "U", uses=["dup"], sorry_sources=["dup"], axioms=["sorryAx"])], ""
        return 0, [], ""
    fake_stmtcanon(monkeypatch, answer)
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["U", "Top"], {"A": [], "E": [], "Top": ["U", "E"]})
    assert not info["ok"] and not records and "U" in info["stderr"]
    # With the whole graph, U runs alone and its record rests on A's `sorry`.
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["U", "Top"],
                                       {"A": [], "E": [], "U": ["A"], "Top": ["U", "E"]})
    assert info["ok"] and records["u"]["sorry_sources"] == ["dup//A"], records


def test_a_failed_own_environment_run_fails_the_snapshot(monkeypatch, tmp_path):
    from gates import snapshot

    def answer(mods, extra):
        if "--duplicates" in extra:
            return 0, [{"duplicate": "dup", "modules": ["A", "B"]}, rec("dup", "A")], ""
        return (1, [], "boom") if mods == ["B"] else (0, [rec("dup", mods[0])], "")
    fake_stmtcanon(monkeypatch, answer)
    records, info = snapshot.stmtcanon(tmp_path, {"lean": {}}, ["A", "B"], {"A": [], "B": []})
    assert not info["ok"] and "B alone" in info["stderr"]
    assert "error" in records["dup//B"]  # and its copy has no record but an error


def test_a_where_helper_of_a_name_several_modules_declare_is_covered(env):
    """Codex review, round 2: `dup_lemma.helper//Toy.DupA` is the child of `dup_lemma//Toy.DupA`, written
    on the parent's lines; coverage compared the qualified names and reported it as unwritten."""
    snap = json.loads((env["root"] / "B.json").read_text())
    src = "theorem dup_lemma (x : Nat) : x + 0 = x := by\n  omega\nwhere\n  helper : True := trivial\n"
    snap["sources"]["Toy/DupA.lean"] = src
    snap["records"][f"dup_lemma.helper//{A}"] = {**snap["records"][f"dup_lemma//{A}"], "name": f"dup_lemma.helper//{A}",
                                                 "line": 4}
    assert [m for m in inventory.missing(snap)[1] if m.startswith(A)] == []
    # A record on those lines that is not the parent's child is still reported.
    snap["records"][f"stray//{A}"] = {**snap["records"][f"dup_lemma//{A}"], "name": f"stray//{A}", "line": 4}
    assert [m for m in inventory.missing(snap)[1] if m.startswith(A)] == [
        f"{A}: stray//{A} (Lean records it at line 4; the source parse sees no declaration there)"]
