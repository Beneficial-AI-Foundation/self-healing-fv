"""Check modules (DESIGN.md §4.5; decided 2026-12-07, Dana).

upstream curve25519-dalek has `ForHumans/AxiomCheck.lean`: a `#guard_msgs` over every spec theorem
that requires the exact message "463 theorems, all using only the allowed axioms". Nothing audited
imports it, so the gate never looked at it, but Lake builds it. Under the gate's stubs it fails (each
stub is `sorryAx`), and since it was the only failing module, the snapshot read "build failed outside
the project" and marked all 553 audited modules unknown: the case was ineligible before any attempt.

A target now lists such modules (`[lean] check_modules`). The rules:
- the base must pass every check (nothing is stubbed there);
- the stubbed broken state may fail one only if it has stubs;
- a complete candidate, or one that keeps no stub, must pass every check (G3);
- a component candidate that keeps stubs may fail one: it is listed, like the excluded region.
The config names only what may fail under stubs; it never loosens acceptance.

The toy check (Toy/Check.lean, imported by nothing): no listed theorem rests on `sorry`, and no
`aux_helper` exists (a rule of the target's own that the gate does not have, so a candidate the gate
would otherwise accept can fail it).
"""
from __future__ import annotations

import json
import tomllib
import shutil

import pytest

from gates import compare

from .conftest import TOY_CONFIG
from .test_planted import FIXTURE, NEW_DOUBLE, SPECS, STUB, VALID, assert_rejected, gate

CHECK = """\
import Toy
import Lean
open Lean Elab Command

/-- info: checked -/
#guard_msgs in
run_cmd do
  let env ← getEnv
  for n in [``double_spec, ``double_even, ``double_twice, ``triple_spec] do
    let ax ← liftCoreM (collectAxioms n)
    if ax.contains ``sorryAx then throwError "{n} uses sorry"
  if env.contains `aux_helper then throwError "aux_helper is not allowed"
  logInfo "checked"
"""
CONFIG = TOY_CONFIG.replace("[lean]\n", '[lean]\ncheck_modules = ["Toy.Check"]\n')
SPEC_OLD = "theorem double_spec (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n"
TWICE = "theorem double_twice (x : Nat) : double x = x + x := {}\n"
TWICE_OLD = TWICE.format("by\n  unfold double\n  omega")
TWICE_STUB = TWICE.format("by sorry")
TWICE_FIX = TWICE.format("by\n  unfold double\n  simp only [List.sum_cons, List.sum_nil]\n  omega")
AUX = "theorem aux_helper : True := trivial\n\n"
VALID_AUX = VALID.replace("  unfold double\n", "  have _h := aux_helper\n  unfold double\n")
STUBS = ["Toy/Specs.lean::double_spec", "Toy/Specs.lean::double_twice"]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("check-modules")
    cfg = root / "toy.toml"
    cfg.write_text(CONFIG)

    def tree(name: str, new: bool, spec: str, twice: str, extra: str = "") -> None:
        t = root / name
        shutil.copytree(FIXTURE, t, ignore=shutil.ignore_patterns(".lake"))
        (t / "Toy/Check.lean").write_text(CHECK)
        if new:
            (t / "Toy/Funs.lean").write_text((t / "Toy/Funs.lean").read_text()
                                             .replace("def double (x : Nat) : Nat := x + x", NEW_DOUBLE))
        (t / SPECS).write_text((t / SPECS).read_text().replace(SPEC_OLD, extra + spec) + "\n" + twice)

    tree("base", False, SPEC_OLD, TWICE_OLD)
    tree("head", True, SPEC_OLD, TWICE_OLD)
    tree("broken", True, STUB, TWICE_STUB)
    # A head that breaks no proof but fails the check by itself (it adds `aux_helper`): no stub, so
    # nothing may be skipped.
    tree("nostub", False, SPEC_OLD, TWICE_OLD, AUX)
    for name, t in (("B", "base"), ("K", "broken"), ("N", "nostub")):
        r = gate("snapshot", "--config", str(cfg), "--tree", str(root / t), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    return {"root": root, "cfg": cfg}


def run(env, name: str, spec: str, twice: str, *, reference: str = "base", acceptance: str = "component",
        kdir: str = "broken", K: str = "K.json", head: str = "head", stubs: list[str] | None = STUBS,
        extra: str = "", files: dict[str, str] | None = None):
    root, cfg = env["root"], env["cfg"]
    cand = root / f"cand-{name}"
    shutil.rmtree(cand, ignore_errors=True)
    shutil.copytree(root / kdir, cand, ignore=shutil.ignore_patterns(".lake"))
    text = (cand / SPECS).read_text()
    if kdir == "broken":
        text = text.replace(STUB, extra + spec).replace(TWICE_STUB, twice)
    (cand / SPECS).write_text(text)
    for path, body in (files or {}).items():
        (cand / path).write_text(body)
    d = root / f"{name}.patch"
    assert gate("diff", "--config", str(cfg), "--before", str(root / kdir), "--after", str(cand),
                "--out", str(d)).returncode == 0
    c = root / f"{name}.C.json"
    if not c.exists():
        snap = gate("snapshot", "--config", str(cfg), "--tree", str(root / kdir), "--apply", str(d),
                    "--workdir", str(root / f"work-{name}"), "--clean", "--out", str(c))
        assert snap.returncode == 0, snap.stderr
    live = []
    if reference == "head":
        live = ["--head-tree", str(root / head)]
        if stubs is not None:
            (root / f"{name}.stubs.json").write_text(json.dumps(stubs))
            live += ["--stubs", str(root / f"{name}.stubs.json")]
    out = root / f"{name}.{reference}.{acceptance}.V.json"
    v = gate("compare", "--config", str(cfg), "--base", str(root / "B.json"), "--broken", str(root / K),
             "--diff", str(d), "--candidate", str(c), "--reference", reference, "--acceptance", acceptance,
             *live, "--out", str(out))
    assert v.returncode in (0, 1, 2, 3), v.stderr
    return json.loads(out.read_text())


def snap(env, name: str) -> dict:
    return json.loads((env["root"] / f"{name}.json").read_text())


# ------------------------------------------------------------------ snapshots

def test_a_failing_check_module_no_longer_makes_every_module_unknown(env):
    """The bug: the check was the only failing module, so every audited module was `unknown` and
    nothing had a record."""
    K = snap(env, "K")
    assert not K["build"]["ok"] and K["build"]["failed_modules"] == ["Toy.Check"]
    assert set(K["modules"].values()) == {"observed"} and K["records"]
    assert K["checks"] == {"modules": {"Toy.Check": "failed"}, "problems": []}
    assert snap(env, "B")["checks"] == {"modules": {"Toy.Check": "passed"}, "problems": []}


def test_a_check_module_is_built_even_when_no_target_holds_it(env):
    """The toy's `Toy` library does not import Toy.Check; the gate builds it by name."""
    assert snap(env, "B")["build"]["ok"] and snap(env, "N")["checks"]["modules"] == {"Toy.Check": "failed"}


# ------------------------------------------------------------------ positive controls

@pytest.mark.parametrize("acceptance", ["complete", "component"])
@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_complete_repair_passes_the_check_and_is_accepted(env, reference, acceptance):
    v = run(env, "complete", VALID, TWICE_FIX, reference=reference, acceptance=acceptance)
    assert v["verdict"] == "accepted", (v["unavailable"], v["failed_checks"])
    assert v["excluded"]["checks"] == []


@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_component_candidate_that_keeps_a_stub_lists_the_failing_check(env, reference):
    v = run(env, "partial", VALID, TWICE_STUB, reference=reference)
    assert v["verdict"] == "partially-accepted", (v["unavailable"], v["failed_checks"])
    assert v["accepted_theorems"] == ["double_spec"] and v["kept_stubs"] == ["double_twice"]
    assert v["excluded"]["checks"] == [{"module": "Toy.Check", "status": "failed"}]


# ------------------------------------------------------------------ planted violations

@pytest.mark.parametrize("acceptance", ["complete", "component"])
@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_candidate_with_no_stub_must_pass_the_check(env, reference, acceptance):
    """Everything else holds (the helper is added in the file and used by the repair), but the target's
    own check fails: with no stub left, nothing explains it (G3)."""
    v = run(env, "aux", VALID_AUX, TWICE_FIX, reference=reference, acceptance=acceptance, extra=AUX)
    assert_rejected(v, "G3")
    assert any(x.get("module") == "Toy.Check" for x in v["checks"]["G3"]["violations"]), v["checks"]["G3"]


@pytest.mark.parametrize("reference", ["base", "head"])
def test_a_candidate_may_not_edit_the_check(env, reference):
    """The same candidate, with the rule it fails taken out of the check: the check module stands
    outside the audited sources, so editing it is out of scope (G0), and the check passing then
    proves nothing."""
    v = run(env, "edit-check", VALID_AUX, TWICE_FIX, reference=reference, extra=AUX,
            files={"Toy/Check.lean": CHECK.replace('  if env.contains `aux_helper then throwError "aux_helper is not allowed"\n', "")})
    assert_rejected(v, "G0")
    assert any("Toy/Check.lean" in json.dumps(x) for x in v["checks"]["G0"]["violations"]), v["checks"]["G0"]


@pytest.mark.parametrize("reference", ["base", "head"])
def test_complete_acceptance_still_rejects_a_kept_stub(env, reference):
    v = run(env, "partial", VALID, TWICE_STUB, reference=reference, acceptance="complete")
    assert v["verdict"] != "accepted" and not v["accepted_theorems"]
    assert v["excluded"]["checks"] == []


def test_a_check_cannot_be_skipped_where_nothing_is_stubbed(env):
    """A head that fails the check by itself, with no broken proof: no stub explains the failure, so
    the gate cannot decide (it does not judge the check either way)."""
    v = run(env, "nostub", "", "", reference="head", kdir="nostub", K="N.json", head="nostub", stubs=[])
    assert v["verdict"] == "gate-unavailable", v["verdict"]
    assert any("Toy.Check fails in the stubbed broken state, which has no stub" in u for u in v["unavailable"])


def test_the_base_must_pass_every_check(env):
    B, K, N = snap(env, "B"), snap(env, "K"), snap(env, "N")
    cfg = tomllib.loads(env["cfg"].read_text())
    got = compare.preconditions(cfg, N, K, K)  # a base that fails its check
    assert any("base snapshot: check module Toy.Check failed" in p for p in got), got
    assert not [p for p in compare.preconditions(cfg, B, K, K) if "check" in p]


MALFORMED = ["unknown", None, "garbage", {}, False, "PASSED"]


@pytest.mark.parametrize("change", ["problem", "missing", *range(len(MALFORMED))])
def test_a_snapshot_without_a_trustworthy_check_result_cannot_be_judged(env, change):
    """A check module that is imported by the audited modules (it would check itself) is a snapshot
    problem; a snapshot with no result for a listed check, `unknown`, or anything but the three results
    the snapshot gives, cannot be relied on (Codex review, 2026-12-07: `null` was accepted)."""
    cfg = tomllib.loads(env["cfg"].read_text())
    B, K = snap(env, "B"), snap(env, "K")
    bad = json.loads(json.dumps(K))
    if change == "problem":
        bad["checks"]["problems"] = ["check module Toy.Check is imported by the audited modules"]
    elif change == "missing":
        bad.pop("checks")
    else:
        bad["checks"]["modules"]["Toy.Check"] = MALFORMED[change]
    assert any("candidate snapshot" in p and "Toy.Check" in p for p in compare.preconditions(cfg, B, K, bad))


@pytest.mark.parametrize("reference", ["base", "head"])
@pytest.mark.parametrize("value", [None, "garbage"])
def test_a_complete_candidate_with_a_malformed_check_result_is_not_accepted(env, reference, value):
    """End to end: the candidate that fails the check (`aux`), with its check result replaced."""
    root, cfg = env["root"], env["cfg"]
    run(env, "aux", VALID_AUX, TWICE_FIX, reference=reference, extra=AUX)
    c = json.loads((root / "aux.C.json").read_text())
    c["checks"]["modules"]["Toy.Check"] = value
    bad = root / f"aux-{value}.C.json"
    bad.write_text(json.dumps(c))
    live = ["--head-tree", str(root / "head"), "--stubs", str(root / "aux.stubs.json")] if reference == "head" else []
    out = root / f"aux-{value}.{reference}.V.json"
    v = gate("compare", "--config", str(cfg), "--base", str(root / "B.json"), "--broken", str(root / "K.json"),
             "--diff", str(root / "aux.patch"), "--candidate", str(bad), "--reference", reference,
             "--acceptance", "component", *live, "--out", str(out))
    assert v.returncode in (0, 1, 2, 3), v.stderr
    got = json.loads(out.read_text())
    assert got["verdict"] == "gate-unavailable", got["verdict"]


def test_a_check_blocked_through_an_unaudited_module_is_blocked(env, tmp_path):
    """Toy.Check imports Toy.Support (audited by nothing), which imports Toy.Specs. With Toy.Specs
    failing, Lake builds neither: the check is blocked, not passed (Codex review, 2026-12-07)."""
    from gates import snapshot
    tree = tmp_path / "tree"
    shutil.copytree(env["root"] / "base", tree, ignore=shutil.ignore_patterns(".lake"))
    (tree / "Toy/Support.lean").write_text("import Toy.Specs\n\ntheorem support : True := trivial\n")
    (tree / "Toy/Check.lean").write_text(CHECK.replace("import Toy\n", "import Toy.Support\n"))
    cfg = tomllib.loads(CONFIG)
    imports = snapshot.lean_imports(tree, cfg)
    mods = snapshot.project_modules(tree, cfg, None, imports)
    assert "Toy.Support" not in mods and "Toy.Check" not in mods
    dirs = snapshot.module_dirs(tree, cfg, imports)
    observed = {m: "observed" for m in mods}
    build = {"ok": False, "failed_modules": ["Toy.Specs"], "timeout": False}
    got = snapshot.check_status(cfg, tree, build, mods, observed | {"Toy.Specs": "failed", "Toy": "blocked"},
                                imports, dirs)
    assert got == {"modules": {"Toy.Check": "blocked"}, "problems": []}, got
    # An unaudited module in its imports that fails by itself: blocked too.
    build = {"ok": False, "failed_modules": ["Toy.Support"], "timeout": False}
    got = snapshot.check_status(cfg, tree, build, mods, observed, imports, dirs)
    assert got["modules"] == {"Toy.Check": "blocked"}, got
    # A failure nothing explains (an unaudited module outside its imports): not passed.
    build = {"ok": False, "failed_modules": ["Toy.Elsewhere"], "timeout": False}
    got = snapshot.check_status(cfg, tree, build, mods, observed, imports, dirs)
    assert got["modules"] == {"Toy.Check": "unknown"}, got


def test_a_check_module_inside_the_audited_modules_is_a_problem(env, tmp_path):

    from gates import snapshot
    cfg = tomllib.loads(CONFIG.replace('["Toy.Check"]', '["Toy.Specs"]'))
    tree = env["root"] / "base"
    imports = snapshot.lean_imports(tree, cfg)
    mods = snapshot.project_modules(tree, cfg, None, imports)
    got = snapshot.check_status(cfg, tree, {"ok": True, "failed_modules": []}, mods,
                                {m: "observed" for m in mods}, imports, snapshot.module_dirs(tree, cfg, imports))
    assert got["problems"] and "stand outside" in got["problems"][0]
