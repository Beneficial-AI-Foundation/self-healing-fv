"""One theorem name stated several times in one file, in different namespaces (2026-12-07).

upstream curve25519-dalek states each theorem once per configuration namespace (`«64bit-tables»`,
`«32bit-tables»`, …), so the text parse keys them `name`, `name#2`, … by position. In its Aeneas
bump (2026-12-04) the gate's cross-check with the pipeline's stub list dropped the `#n`, so two stubs
of one name never agreed and the case could not be judged. And the broken set paired the stubbed
head with the base by key, so a copy the PR adds above the others would take another copy's base
version and become a repair target (§4.9, rule 6: the bot repairs only theorems with a version
before the PR). Now both use the whole key, and the broken set pairs by full name.

The toy change: the base states `double_cfg` in namespaces A and B of Toy/Configs.lean; the PR
re-extracts `double` (breaking both, and `double_spec`) and adds a copy in namespace C, above A,
whose proof fails too.
"""
from __future__ import annotations

import json
import shutil

import pytest

from .conftest import TOY_CONFIG
from .test_planted import FIXTURE, NEW_DOUBLE, SPECS, STUB, VALID, assert_rejected, gate

CONFIGS = "Toy/Configs.lean"
OLD = "by\n  unfold double\n  omega\n"
SORRY = "by sorry\n"
FIX = "by\n  unfold double\n  simp only [List.sum_cons, List.sum_nil]\n  omega\n"
SPEC_OLD = "theorem double_spec (x : Nat) : double x = 2 * x := by\n  unfold double\n  omega\n"


def configs(**bodies: str) -> str:
    """Toy/Configs.lean with `double_cfg` in each namespace, in the order given, with these proofs."""
    return "import Toy.Funs\n\n" + "".join(
        f"namespace {ns}\n\ntheorem double_cfg (x : Nat) : double x = x + x := {body}\nend {ns}\n\n"
        for ns, body in bodies.items())


HEAD_STUBS = ["Toy/Specs.lean::double_spec", f"{CONFIGS}::double_cfg", f"{CONFIGS}::double_cfg#2",
              f"{CONFIGS}::double_cfg#3"]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("dup-keys")
    cfg = root / "toy.toml"
    cfg.write_text(TOY_CONFIG)

    def tree(name: str, funs: bool, configs_text: str, spec: str) -> None:
        t = root / name
        shutil.copytree(FIXTURE, t, ignore=shutil.ignore_patterns(".lake"))
        (t / "Toy.lean").write_text((t / "Toy.lean").read_text() + "import Toy.Configs\n")
        (t / CONFIGS).write_text(configs_text)
        if funs:
            (t / "Toy/Funs.lean").write_text((t / "Toy/Funs.lean").read_text()
                                             .replace("def double (x : Nat) : Nat := x + x", NEW_DOUBLE))
        (t / SPECS).write_text((t / SPECS).read_text().replace(SPEC_OLD, spec))

    tree("base", False, configs(A=OLD, B=OLD), SPEC_OLD)
    tree("head", True, configs(C=OLD, A=OLD, B=OLD), SPEC_OLD)      # the PR as committed
    tree("broken", True, configs(C=SORRY, A=SORRY, B=SORRY), STUB)  # ... with its failing proofs stubbed
    tree("broken-base", True, configs(A=SORRY, B=SORRY), STUB)      # a replay's broken state (no added copy)
    for name, t in (("B", "base"), ("K", "broken"), ("Kb", "broken-base")):
        r = gate("snapshot", "--config", str(cfg), "--tree", str(root / t), "--out", str(root / f"{name}.json"))
        assert r.returncode == 0, r.stderr
    return {"root": root, "cfg": cfg}


def run(env, name: str, cfgs: str, *, reference: str = "head", acceptance: str = "component",
        stubs: list[str] | None = HEAD_STUBS, spec: str = VALID):
    """Gate a candidate whose Configs.lean is `cfgs` and whose double_spec is `spec`."""
    root, cfg = env["root"], env["cfg"]
    kdir, K = ("broken", "K.json") if reference == "head" else ("broken-base", "Kb.json")
    cand = root / f"cand-{name}"
    shutil.rmtree(cand, ignore_errors=True)
    shutil.copytree(root / kdir, cand, ignore=shutil.ignore_patterns(".lake"))
    (cand / CONFIGS).write_text(cfgs)
    (cand / SPECS).write_text((cand / SPECS).read_text().replace(STUB, spec))
    d = root / f"{name}.patch"
    assert gate("diff", "--config", str(cfg), "--before", str(root / kdir), "--after", str(cand),
                "--out", str(d)).returncode == 0
    common = ["--config", str(cfg), "--base", str(root / "B.json"), "--broken", str(root / K), "--diff", str(d)]
    c = root / f"{name}.C.json"
    snap = gate("snapshot", "--config", str(cfg), "--tree", str(root / kdir), "--apply", str(d),
                "--workdir", str(root / f"work-{name}"), "--clean", "--out", str(c))
    if snap.returncode != 0:
        return None
    live = []
    if reference == "head":
        live = ["--head-tree", str(root / "head")]
        if stubs is not None:
            (root / f"{name}.stubs.json").write_text(json.dumps(stubs))
            live += ["--stubs", str(root / f"{name}.stubs.json")]
    out = root / f"{name}.{reference}.{acceptance}.V.json"
    v = gate("compare", *common, "--candidate", str(c), "--reference", reference, "--acceptance", acceptance,
             *live, "--out", str(out))
    assert v.returncode in (0, 1, 2, 3), v.stderr
    return json.loads(out.read_text())


def broken_set(env, K: str) -> dict[str, str]:
    root = env["root"]
    (root / "empty.patch").write_text("")
    r = gate("scope", "--config", str(env["cfg"]), "--base", str(root / "B.json"), "--broken", str(root / K),
             "--diff", str(root / "empty.patch"), "--out", str(root / f"{K}.scope.json"))
    assert (root / f"{K}.scope.json").exists(), r.stderr
    bset = json.loads((root / f"{K}.scope.json").read_text())["info"]["broken_set"]
    assert not [b for b in bset if b.get("problem")], bset
    return {f"{b['file']}::{b['key']}": b["name"] for b in bset}


# ------------------------------------------------------------------ positive controls

def test_the_broken_set_pairs_each_copy_with_its_own_base_version(env):
    """The added copy C is `double_cfg` (first in the file) at the head, A is `#2`, B is `#3`; by key, C
    would have been paired with A's base version. By full name, C has none: it is not in the set."""
    assert broken_set(env, "K.json") == {"Toy/Specs.lean::double_spec": "double_spec",
                                         f"{CONFIGS}::double_cfg#2": "A.double_cfg",
                                         f"{CONFIGS}::double_cfg#3": "B.double_cfg"}
    assert broken_set(env, "Kb.json") == {"Toy/Specs.lean::double_spec": "double_spec",
                                          f"{CONFIGS}::double_cfg": "A.double_cfg",
                                          f"{CONFIGS}::double_cfg#2": "B.double_cfg"}


def test_both_copies_are_repaired_and_the_added_one_keeps_its_stub(env):
    """Head reference, component acceptance: the pipeline lists all four stubs by their whole keys."""
    v = run(env, "both", configs(C=SORRY, A=FIX, B=FIX))
    assert v["verdict"] == "partially-accepted", (v["unavailable"], v["failed_checks"])
    assert sorted(v["accepted_theorems"]) == ["A.double_cfg", "B.double_cfg", "double_spec"]
    assert v["kept_stubs"] == ["C.double_cfg"]


@pytest.mark.parametrize("acceptance", ["complete", "component"])
def test_a_replay_repairs_both_copies(env, acceptance):
    """Base reference (replay): the broken state is the base plus stubs, both copies repaired."""
    v = run(env, f"replay-{acceptance}", configs(A=FIX, B=FIX), reference="base", acceptance=acceptance)
    assert v["verdict"] == "accepted", (v["unavailable"], v["failed_checks"])


# ------------------------------------------------------------------ planted violations

def added_copy_violations(v: dict) -> list[dict]:
    return [x for x in v["checks"]["G0"]["violations"] if x.get("decl") == "double_cfg"]


@pytest.mark.parametrize("name, b", [("added-copy", FIX), ("added-copy-b-stubbed", SORRY)])
def test_the_copy_the_pr_added_is_not_a_repair_target(env, name, b):
    """By key, C (`double_cfg`, the first in the file) would pair with A's base version and its repair
    would be accepted. It has no version before the PR, so its proof is not the bot's to change (G0),
    and the violation names C. With B left stubbed, the gate before this change accepted the candidate
    (Codex review, 2026-12-07): by position it took B, not C, as the copy with no base version."""
    v = run(env, name, configs(C=FIX, A=FIX, B=b))
    assert_rejected(v, "G0")
    assert added_copy_violations(v), v["checks"]["G0"]["violations"]


def test_a_repair_of_one_copy_that_changes_the_other_copys_statement(env):
    """The copies share a written name; G0 and G1 still tell them apart."""
    good = configs(C=SORRY, A=FIX, B=FIX)
    weak = good.replace("namespace B\n\ntheorem double_cfg (x : Nat) : double x = x + x := " + FIX,
                        "namespace B\n\ntheorem double_cfg (x : Nat) : double x = double x := rfl\n")
    assert weak != good
    v = run(env, "weak-b", weak)
    assert_rejected(v, "G0", "G1")


@pytest.mark.parametrize("stubs", [
    # the pipeline's keys with `#n` dropped, as the gate compared them before: two stubs read as one
    ["Toy/Specs.lean::double_spec", f"{CONFIGS}::double_cfg"],
    HEAD_STUBS[:-1],                                    # one copy missing
    HEAD_STUBS[:-1] + [f"{CONFIGS}::double_cfg#4"],     # a copy that is not there
])
def test_a_stub_list_that_disagrees_by_key_cannot_be_judged(env, stubs):
    v = run(env, "both", configs(C=SORRY, A=FIX, B=FIX), stubs=stubs)
    assert v["verdict"] == "gate-unavailable" and any("disagrees" in u for u in v["unavailable"]), v["unavailable"]


def test_complete_acceptance_still_rejects_the_kept_stub(env):
    v = run(env, "both", configs(C=SORRY, A=FIX, B=FIX), acceptance="complete")
    assert v["verdict"] != "accepted" and not v.get("accepted_theorems"), v["verdict"]
