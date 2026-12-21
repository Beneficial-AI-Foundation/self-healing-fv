"""Scheduled Aeneas updates (shfv/bump.py): the pure parts. Reading and writing the pin in each
target's layout, libsignal-verify's release checks, picking the release, the rule-based guess, and
the PR body and tracking-issue comment. The steps that run the target's scripts are verified by a
real run (docs/CLI.md, "Bump Aeneas")."""
from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from shfv import bump

ROOT = Path(__file__).resolve().parents[1]

LAKEFILE = '''name = "Spqr"
defaultTargets = ["Spqr"]

[[require]]
name = "vcvio"
git = "https://example.org/vcvio"
rev = "keep-me"

[[require]]
name = "aeneas"
git = "https://example.org/aeneas"
subDir = "backends/lean"
rev = "nightly-2026.11.03-ab34bd2"

[[lean_lib]]
name = "Spqr"
'''

RELEASE_YML = '''aeneas:
  # The executable and Lake/Lean backend must use the same release revision.
  mode: release
  commit: "0855ce1b8ed3958512b6c19de6bf3035b7acb552"
  release:
    # The release tag is selected by the Aeneas requirement in lakefile.toml.
    commit: "0855ce1b8ed3958512b6c19de6bf3035b7acb552"
    charon_commit: "e435e5f341863a49a7e85d2fee9988bc0c687c82"
    lean: "leanprover/lean4:v4.31.0"
    rust_channel: "nightly-2026-09-17"
    assets:
      darwin-arm64:
        sha256: "aaaa"
      linux-x64:
        sha256: "bbbb"
      linux-arm64:
        sha256: "cccc"

upstream:
  repo: "https://github.com/signalapp/libsignal"
  commit: "e8cc2dddd578859b4a029c9c94670b24ce2b616a"
'''

FACTS = {"tag": "nightly-2026.12.04-bdd300b", "commit": "bdd300b" + "d" * 33, "charon_commit": "c15e066" + "e" * 33,
         "lean": "leanprover/lean4:v4.36.0", "rust_channel": "nightly-2026-11-25",
         "sha256": {"aeneas-macos-aarch64.tar.gz": "11", "aeneas-linux-x86_64.tar.gz": "22",
                    "aeneas-linux-aarch64.tar.gz": "33", "lean-build-aeneas-x.tar.gz": "44"}}


def test_the_lakefile_pin_reads_and_writes_only_the_aeneas_rev():
    assert bump.read_pin("lakefile.toml", LAKEFILE) == "nightly-2026.11.03-ab34bd2"
    out = bump.write_pin("lakefile.toml", LAKEFILE, "nightly-2026.12.04-bdd300b")
    assert bump.read_pin("lakefile.toml", out) == "nightly-2026.12.04-bdd300b"
    assert 'rev = "keep-me"' in out
    assert out.replace("nightly-2026.12.04-bdd300b", "nightly-2026.11.03-ab34bd2") == LAKEFILE


def test_a_version_file_holds_only_the_tag():
    assert bump.read_pin("AENEAS_VERSION.txt", "nightly-2026.11.10-0d21a9e\n") == "nightly-2026.11.10-0d21a9e"
    assert bump.write_pin("AENEAS_VERSION.txt", "x\n", "nightly-2026.12.04-bdd300b") == "nightly-2026.12.04-bdd300b\n"
    with pytest.raises(ValueError):
        bump.read_pin("AENEAS_VERSION.txt", "a\nb\n")


def test_no_or_two_aeneas_requires_is_an_error():
    with pytest.raises(ValueError):
        bump.read_pin("lakefile.toml", 'name = "x"\n')
    two = LAKEFILE + '\n[[require]]\nname = "aeneas"\nrev = "y"\n'
    with pytest.raises(ValueError):
        bump.write_pin("lakefile.toml", two, "t")


def test_release_checks_are_written_in_place_keeping_comments():
    out = bump.set_yaml_scalars(RELEASE_YML, bump.release_checks(FACTS))
    assert out.count(f'commit: "{FACTS["commit"]}"') == 2
    assert f'charon_commit: "{FACTS["charon_commit"]}"' in out
    assert 'lean: "leanprover/lean4:v4.36.0"' in out and 'rust_channel: "nightly-2026-11-25"' in out
    assert 'sha256: "11"' in out and 'sha256: "22"' in out and 'sha256: "33"' in out
    assert "# The release tag is selected" in out
    assert 'commit: "e8cc2dddd578859b4a029c9c94670b24ce2b616a"' in out  # upstream.commit is not Aeneas'
    assert len(out.splitlines()) == len(RELEASE_YML.splitlines())


def test_a_missing_release_check_key_is_an_error():
    with pytest.raises(ValueError, match="aeneas.release.lean"):
        bump.set_yaml_scalars(RELEASE_YML.replace("    lean:", "    leanx:"), bump.release_checks(FACTS))


def rel(tag, at, assets=("aeneas-macos-aarch64.tar.gz",)):
    return {"tag_name": tag, "published_at": at, "assets": [{"name": a} for a in assets]}


def test_a_new_tag_on_the_same_commit_is_not_an_update():
    rs = [rel("nightly-2026.12.04-bdd300b", "2026-12-04"), rel("nightly-2026.12.03-bdd300b", "2026-12-03")]
    assert bump.pick_release(rs, "nightly-2026.12.03-bdd300b") is None
    assert bump.pick_release(rs, "nightly-2026.11.03-ab34bd2")["tag_name"] == "nightly-2026.12.04-bdd300b"


def test_releases_without_this_platform_or_of_another_kind_are_skipped():
    rs = [rel("nightly-2026.12.04-bdd300b", "2026-12-04", assets=("aeneas-linux-x86_64.tar.gz",)),
          rel("build-ae027ab", "2026-12-03"), rel("nightly-2026.12.02-c5d8af8", "2026-12-02")]
    assert bump.pick_release(rs, "nightly-2026.11.03-ab34bd2", "aeneas-macos-aarch64.tar.gz")["tag_name"] == \
        "nightly-2026.12.02-c5d8af8"


def test_every_shipped_bump_section_names_a_readable_pin():
    for f in sorted((ROOT / "targets").glob("*.toml")):
        cfg = tomllib.loads(f.read_text())
        if "bump" not in cfg:
            continue
        if cfg["bump"].get("library"):  # bumped first for another target: no pin, no extraction
            assert not cfg["bump"].get("aeneas_pin") and not cfg["bump"].get("dependencies"), f.name
            continue
        assert cfg["bump"]["aeneas_pin"] and cfg["bump"].get("extract"), f.name
        # Read by toolchain-bump.yml's detect job: a runner label, and whether the target itself is repaired.
        assert isinstance(cfg["bump"].get("runner", ""), str) and isinstance(cfg["bump"].get("repair", True), bool), f.name
        for d in cfg["bump"].get("dependencies", []):
            assert bool(d.get("target")) != bool(d.get("lean_tag")), (f.name, d)
            if d.get("target"):
                lib = tomllib.loads((ROOT / "targets" / f"{d['target']}.toml").read_text())
                assert lib["bump"]["library"], (f.name, d)


def record(outcome="broken", extract_ok=True):
    steps = [{"step": "detect", "ok": True, "seconds": 7}, {"step": "extract", "ok": extract_ok, "rc": 0 if extract_ok else 1,
                                                          "seconds": 90, "tail": ["error: charon panicked"]}]
    return {"target": "spqr", "github": "Beneficial-AI-Foundation/SparsePostQuantumRatchet-verify",
            "from": {"tag": "nightly-2026.11.03-ab34bd2", "lean": "leanprover/lean4:v4.35.0", "charon_commit": "a" * 40},
            "to": {**FACTS, "url": "https://example.org/rel"}, "branch": "shfv/aeneas-nightly-2026.12.04-bdd300b",
            "range": {"total": 23, "url": "https://example.org/compare"}, "steps": steps, "outcome": outcome,
            "extraction": {"extracted_changed": ["SrcTranslated/Funs.lean"]}}


REPORT = {"verdict": "partially-accepted", "broken": {"proofs": [{}, {}, {}], "statements": [{}]},
          "inputs": {"pin_changes": {"lean": ["leanprover/lean4:v4.35.0", "leanprover/lean4:v4.36.0"]}},
          "repairs": [{"theorem": "Spqr.a_spec", "outcome": "repaired"},
                      {"theorem": "Spqr.b_spec", "outcome": "proof-hard", "file": "Spqr/B.lean", "line": 3},
                      {"theorem": "Spqr.c_spec", "outcome": "blocked-on", "file": "Spqr/C.lean", "line": 9}],
          "escalations": [{"theorem": "Spqr.d_spec", "outcome": "statement-must-change", "file": "Spqr/D.lean",
                           "line": 5, "errors": ["unknown constant `spqr.Foo.bar` @x"],
                           "extraction_change": ["spqr.Foo.bar"]}],
          "totals": {"cost_usd": 1.234}}


def test_classification_follows_the_rules():
    assert bump.classify(record(extract_ok=False) | {"outcome": "extraction-failed"}, None).startswith("likely regression")
    assert bump.classify(record("built"), None) == "no break"
    assert bump.classify(record(), REPORT) == "extraction output changed: statements need a human"
    # SPQR's bump to nightly-2026.12.04-bdd300b: a Mathlib API change broke its copy of a linter.
    lib = {**REPORT, "escalations": [{**REPORT["escalations"][0], "extraction_change": []}]}
    assert bump.classify(record(), lib).startswith("toolchain change")
    assert "a library it uses changed" in bump.pr_body(record(), lib)
    only_proofs = {**REPORT, "escalations": []}
    assert bump.classify(record(), only_proofs) == "intended change: proofs only"
    ext = {**REPORT, "escalations": [{"theorem": "F.lean", "outcome": "extraction-setup"}]}
    assert bump.classify(record(), ext) == "likely regression: extracted code does not build"


def test_a_missing_system_tool_is_a_setup_failure_not_a_regression():
    m = bump.ENV_ERROR.search("panicked at build.rs:12:10:\n  Could not find `protoc`. If `protoc` is installed")
    assert m and m.group(0) == "Could not find `protoc`"
    rec = record("setup-failed", extract_ok=False) | {"setup_error": m.group(0)}
    assert bump.classify(rec, None) == "setup failed, not about Aeneas: `Could not find 'protoc'`"


def test_left_items_label_every_unrepaired_declaration():
    labels = {i["name"]: i["label"] for i in bump.left_items(REPORT)}
    assert labels == {"Spqr.b_spec": "proof-hard", "Spqr.c_spec": "blocked-on", "Spqr.d_spec": "statement-must-change"}


def test_the_issue_comment_is_one_stable_row_per_repo():
    up = {"target": "libsignal-verify", "github": "Beneficial-AI-Foundation/libsignal-verify",
          "from": {"tag": "nightly-2026.12.04-bdd300b"}, "outcome": "up-to-date", "steps": []}
    c = bump.issue_comment([(record(), REPORT, {"PR": "https://example.org/pr/1"}), (up, None, None)],
                           "2026-12-04 05:00 UTC")
    lines = c.splitlines()
    assert lines[0] == "<!-- shfv-aeneas-update run=2026-12-04 05:00 UTC -->"
    header = next(ln for ln in lines if ln.startswith("| Repo |"))
    rows = [ln for ln in lines if ln.startswith("| SparsePostQuantumRatchet-verify |") or ln.startswith("| libsignal-verify |")]
    assert len(rows) == 2 and all(r.count("|") == header.count("|") for r in rows)
    spqr = rows[0]
    assert "(23 commits)" in spqr and "`v4.35.0` → `v4.36.0`" in spqr and "4 (3 proofs, 1 statement)" in spqr
    assert "1 `blocked-on`, 1 `proof-hard`, 1 `statement-must-change`" in spqr and "[PR](https://example.org/pr/1)" in spqr
    assert "(up to date)" in rows[1]
    assert "@x" not in c and "`unknown constant 'spqr.Foo.bar' @​x`" in c  # mentions defused


def test_a_failed_extraction_shows_its_log_tail():
    c = bump.issue_comment([(record("extraction-failed", extract_ok=False), None, None)], "t")
    assert "❌ failed" in c and "error: charon panicked" in c and "likely regression" in c
    rec = record("extraction-failed", extract_ok=False) | {"tree": "/w/bump-spqr"}
    rec["steps"][1]["tail"] = ["error: build of `spqr (/w/bump-spqr)` failed", f"see {Path.home()}/x.log"]
    c = bump.issue_comment([(rec, None, None)], "t")
    assert "/w/bump-spqr" not in c and str(Path.home()) not in c and "`spqr (.)`" in c and "see ~/x.log" in c


def test_the_pr_body_says_exactly_what_is_left():
    body = bump.pr_body(record(), REPORT)
    assert "`nightly-2026.11.03-ab34bd2` → `nightly-2026.12.04-bdd300b`" in body
    assert "| Lean | `v4.35.0` | `v4.36.0` |" in body
    assert "**Left for a human (3).**" in body and "Aeneas `ab34bd2…bdd300b` with Lean v4.35.0→v4.36.0" in body
    assert "Labels for this PR: `aeneas-update`, `blocked-on`, `proof-hard`, `statement-must-change`" in body
    assert "never edits a statement" in body and "$1.23" in body and "Aeneas now emits" in body
    assert "Not checked yet" not in body and "upstream-copy" not in body


def test_a_broken_upstream_copy_is_re_copied_and_what_waits_is_said():
    """SPQR's bump to 0a8562f (run 48520845632, 2026-12-10): only the repo-local copy of Mathlib's
    header linter broke, and 392 modules waited behind it, which the PR body did not say."""
    pins = {"lean": ["leanprover/lean4:v4.35.0", "leanprover/lean4:v4.36.0"], "mathlib": ["56a0058", "fc4f59e"]}
    linter = {"theorem": "Mathlib'.Linter.Style.header.headerLinter", "outcome": "statement-must-change",
              "file": "HeaderLinter/Basic.lean", "line": 444, "errors": ["Application type mismatch: The argument"],
              "definition": "def headerLinter : Linter := …", "protected": "build_config",
              "copy_of": {"path": "HeaderLinter/", "upstream": "Mathlib's header linter", "package": "mathlib",
                          "rev": "fc4f59e", "url": "https://example.org/Header.lean", "note": None},
              "waiting": {"modules_n": 392, "modules": ["HeaderLinter", "Spqr"], "users_n": 1, "direct": [], "direct_n": 0}}
    rep = {"verdict": "partially-accepted", "inputs": {"pin_changes": pins},
           "broken": {"proofs": ["Fips203.gammaPoly_natDegree"], "statements": [linter["theorem"]]},
           "repairs": [{"theorem": "Fips203.gammaPoly_natDegree", "outcome": "repaired"}],
           "escalations": [linter], "audit": {"complete": False, "not_compared_n": 2327},
           "totals": {"cost_usd": 0.17}}
    assert [i["label"] for i in bump.left_items(rep)] == ["upstream-copy"]
    assert bump.classify(record(), rep) == "toolchain change: a repo-local copy of upstream code needs re-copying"
    body = bump.pr_body(record(), rep)
    assert "**Not checked yet:** 392 modules cannot be built until these are fixed; the gate could not compare " \
           "2327 declarations there." in body and "this list may grow" in body
    assert "re-copy it from [the upstream file](https://example.org/Header.lean)" in body
    assert "Labels for this PR: `aeneas-update`, `upstream-copy`" in body
    assert "a human decides whether the new one says the same thing" not in body
    # The whole path, the definition counted as one, and the Mathlib move in the cause (rerun, 2026-12-10).
    assert "| `HeaderLinter/Basic.lean:444` | `upstream-copy` |" in body
    assert "with Lean v4.35.0→v4.36.0 and Mathlib `56a0058`→`fc4f59e`." in body
    assert bump.cell(record(), rep)["broken_detail"] == "1 proof, 0 statements, 1 definition"
    # A copy among other statements keeps the statement guess.
    both = rep | {"escalations": [linter, REPORT["escalations"][0]]}
    assert bump.classify(record(), both).startswith("extraction output changed")


# libsignal-verify's manifest after `lake update aeneas` to nightly-2026.12.08-0a8562f (2026-12-08):
# its own requires curve25519-dalek (BAIF's fork) and VCVio still on Lean v4.35.0, and Mathlib with them.
LEAN_NEW = "leanprover/lean4:v4.36.0"
MANIFEST = {"packagesDir": ".lake/packages", "packages": [
    {"name": "VCVio", "rev": "88efe9715a9fa9e7d89635c38cf70259836766c2",
     "inputRev": "88efe9715a9fa9e7d89635c38cf70259836766c2", "inherited": False},
    {"name": "aeneas", "rev": FACTS["commit"], "inputRev": FACTS["tag"], "subDir": "backends/lean", "inherited": False},
    {"name": "«curve25519-dalek»", "rev": "19c37220267548d72b57b0cac065e21f0d4c8f4e",  # quoted, as Lake writes it
     "inputRev": "19c37220267548d72b57b0cac065e21f0d4c8f4e", "inherited": False},
    {"name": "mathlib", "rev": "56a005855e" + "0" * 30, "inputRev": "v4.35.0", "inherited": True},
    {"name": "EllipticCurve", "rev": "4015c7cfab" + "0" * 30, "inputRev": "4015c7cfab" + "0" * 30, "inherited": True},
    {"name": "batteries", "rev": "66e469188f" + "0" * 30, "inputRev": "main", "inherited": True}]}
OLD_LEAN = {"VCVio": "leanprover/lean4:v4.35.0", "aeneas": LEAN_NEW, "«curve25519-dalek»": "leanprover/lean4:v4.35.0",
            "mathlib": "leanprover/lean4:v4.35.0", "EllipticCurve": "leanprover/lean4:v4.35.0", "batteries": None}


def test_lagging_names_the_targets_own_requires_that_hold_mathlib_back():
    lag = bump.lagging(MANIFEST, OLD_LEAN, LEAN_NEW)
    assert [d["name"] for d in lag["direct"]] == ["VCVio", "curve25519-dalek"]
    assert [d["name"] for d in lag["inherited"]] == ["mathlib", "EllipticCurve"]  # batteries has no toolchain file
    assert lag["mathlib"]["input_rev"] == "v4.35.0"
    caught_up = {k: (LEAN_NEW if v else v) for k, v in OLD_LEAN.items()}
    assert bump.lagging(MANIFEST, caught_up, LEAN_NEW) == {"lean": LEAN_NEW, "direct": [], "inherited": [], "mathlib": None}


def bare_bump(tmp_path):
    """A Bump with no clone: only what dependencies() reads."""
    b = bump.Bump.__new__(bump.Bump)
    b.out, b.record = tmp_path / "out", {"steps": []}
    b.out.mkdir(parents=True)
    return b


def write_project(proj, manifest, toolchains):
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "lake-manifest.json").write_text(json.dumps(manifest))
    for p in manifest["packages"]:
        if toolchains.get(p["name"]):
            d = proj / ".lake/packages" / p["name"].strip("«»") / (p.get("subDir") or "")
            d.mkdir(parents=True, exist_ok=True)
            (d / "lean-toolchain").write_text(toolchains[p["name"]] + "\n")


def test_mathlib_behind_stops_the_bump_as_a_dependency_not_an_aeneas_problem(tmp_path):
    proj = tmp_path / "tree"
    write_project(proj, MANIFEST, OLD_LEAN)
    facts = {**FACTS, "lean": LEAN_NEW}
    b = bare_bump(tmp_path / "a")
    assert b.dependencies(proj, facts, updated=False) is False
    assert b.record["outcome"] == "dependency-behind"
    # Even when `lake update` itself succeeded: Mathlib on the old Lean has no cache and does not build.
    b2 = bare_bump(tmp_path / "b")
    assert b2.dependencies(proj, facts, updated=True) is False and b2.record["outcome"] == "dependency-behind"
    rec = record("dependency-behind") | {"dependencies": b.record["dependencies"]}
    rec["steps"] = [rec["steps"][0]]  # stopped before extraction
    assert bump.classify(rec, None) == ("blocked on dependencies still on the old Lean (`VCVio`, `curve25519-dalek`), "
                                        "not about Aeneas")
    body = bump.pr_body(rec, None)
    assert "| Lean (from Aeneas) | `v4.35.0` | `v4.36.0` |" in body
    assert "| `curve25519-dalek` | `19c3722` | `v4.35.0` | this repo |" in body
    assert "| `mathlib` | `v4.35.0` | `v4.35.0` | another dependency" in body and "EllipticCurve" in body
    c = bump.issue_comment([(rec, None, None)], "t")
    assert "| not run |" in c and "what is left" in c and "| `VCVio` | `88efe97` |" in c


def test_a_lagging_package_that_still_resolves_is_recorded_not_fatal(tmp_path):
    # A small dependency on an older Lean may still build; only Mathlib behind (or a failed update) stops.
    manifest = {"packages": [p for p in MANIFEST["packages"] if p["name"] in ("aeneas", "VCVio")]}
    proj = tmp_path / "tree"
    write_project(proj, manifest, OLD_LEAN)
    b = bare_bump(tmp_path)
    assert b.dependencies(proj, {**FACTS, "lean": LEAN_NEW}, updated=True) is True
    assert [d["name"] for d in b.record["dependencies"]["direct"]] == ["VCVio"] and "outcome" not in b.record


def test_an_old_manifest_after_a_failed_resolution_is_not_trusted(tmp_path):
    old = {"packages": [{**p, "rev": "ab34bd2" + "0" * 33, "inputRev": "nightly-2026.11.03-ab34bd2"}
                        if p["name"] == "aeneas" else p for p in MANIFEST["packages"]]}
    proj = tmp_path / "tree"
    write_project(proj, old, OLD_LEAN)
    b = bare_bump(tmp_path)
    assert b.dependencies(proj, {**FACTS, "lean": LEAN_NEW}, updated=False) is True and "dependencies" not in b.record


# Dependencies moved first ([[bump.dependencies]]): the layouts of the shipped targets.
DALEK_LAKEFILE = '''import Lake
open Lake DSL

-- Elliptic curves and their models over a field, independent of any curve.
require EllipticCurve from git "https://github.com/Beneficial-AI-Foundation/elliptic-curve.git"
  @ "4015c7cfab714640e77500bdbde6e64face3fbaa"

def aeneasRev : String := (include_str "AENEAS_VERSION.txt").trimAscii.toString
require aeneas from git "https://github.com/AeneasVerif/aeneas.git"
  @ aeneasRev / "backends/lean"
'''
EC_LAKEFILE = '''name = "EllipticCurve"

[[require]]
name = "mathlib"
scope = "leanprover-community"
rev = "v4.35.0"

[[lean_lib]]
name = "EllipticCurve"
'''


def test_requires_move_in_both_lakefile_formats_and_nothing_else():
    out = bump.write_require(DALEK_LAKEFILE, "EllipticCurve", "a" * 40, lean=True, git_url="/w/lib-elliptic-curve")
    assert bump.require_spec(out, "EllipticCurve", lean=True) == {"git": "/w/lib-elliptic-curve", "rev": "a" * 40}
    assert out.replace("/w/lib-elliptic-curve", "https://github.com/Beneficial-AI-Foundation/elliptic-curve.git") \
        .replace("a" * 40, "4015c7cfab714640e77500bdbde6e64face3fbaa") == DALEK_LAKEFILE
    # Aeneas' rev is an expression over AENEAS_VERSION.txt: not a require this moves.
    with pytest.raises(ValueError):
        bump.require_spec(DALEK_LAKEFILE, "aeneas", lean=True)
    out = bump.write_require(EC_LAKEFILE, "mathlib", "v4.36.0", lean=False)
    assert out == EC_LAKEFILE.replace('rev = "v4.35.0"', 'rev = "v4.36.0"')
    with pytest.raises(ValueError):  # a Reservoir require has no git line to point at a local copy
        bump.write_require(EC_LAKEFILE, "mathlib", "v4.36.0", lean=False, git_url="/w/x")
    out = bump.write_require(LAKEFILE, "vcvio", "v4.36.0", lean=False)
    assert bump.read_pin("lakefile.toml", out) == "nightly-2026.11.03-ab34bd2" and 'rev = "v4.36.0"' in out


def test_the_release_names_the_mathlib_and_the_lean_tag():
    aeneas = 'require mathlib from git\n  "https://github.com/leanprover-community/mathlib4.git" @ "v4.36.0"\n'
    assert bump.mathlib_rev(aeneas) == "v4.36.0" and bump.mathlib_rev("package x") is None
    assert bump.lean_tag("leanprover/lean4:v4.36.0\n") == "v4.36.0"


def project_with(tmp_path, name, text):
    proj = tmp_path / "tree"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / name).write_text(text)
    return proj


def test_an_outside_library_moves_to_its_tag_only_if_the_tag_exists(tmp_path):
    lakefile = LAKEFILE.replace("https://example.org/vcvio", "https://github.com/Verified-zkEVM/VCV-io")
    facts = {**FACTS, "lean": LEAN_NEW}
    asked = []
    b = bare_bump(tmp_path / "a")
    b.api = lambda path: asked.append(path) or {"ref": "refs/tags/v4.36.0"}
    proj = project_with(tmp_path / "a", "lakefile.toml", lakefile)
    assert b.move_dependency({"package": "vcvio", "lean_tag": True}, facts, proj) is True
    assert asked == ["/repos/Verified-zkEVM/VCV-io/git/ref/tags/v4.36.0"]
    assert 'rev = "v4.36.0"' in (proj / "lakefile.toml").read_text()
    assert b.record["moved"] == [{"package": "vcvio", "from": "keep-me", "how": "lean-tag", "to": "v4.36.0", "ok": True}]

    def no_tag(path):
        raise RuntimeError("404")
    b2 = bare_bump(tmp_path / "b")
    b2.api = no_tag
    proj = project_with(tmp_path / "b", "lakefile.toml", lakefile)
    assert b2.move_dependency({"package": "vcvio", "lean_tag": True}, facts, proj) is False
    assert b2.record["outcome"] == "dependency-behind" and 'rev = "keep-me"' in (proj / "lakefile.toml").read_text()
    rec = record("dependency-behind") | {"moved": b2.record["moved"]}
    assert bump.classify(rec, None).startswith("blocked on dependencies still on the old Lean (`vcvio`)")
    assert "| `vcvio` | `keep-me` | ❌ not moved | the upstream tag for the new Lean (no tag v4.36.0 upstream) |" \
        in bump.pr_body(rec, None)


def library_bump(tmp_path, outcome, verdict=None):
    lib = bump.Bump.__new__(bump.Bump)
    lib.clone = tmp_path / "lib-elliptic-curve"
    lib.record = {"outcome": outcome, "bump_commit": "b" * 40}
    if verdict:
        lib.record.update({"repair": {"verdict": verdict}, "repair_commit": "c" * 40})
    return lib


def test_a_baif_library_is_required_from_its_repaired_local_commit(tmp_path):
    facts = {**FACTS, "lean": LEAN_NEW}
    dep = {"package": "EllipticCurve", "target": "elliptic-curve"}
    b = bare_bump(tmp_path / "a")
    b.libraries = {"EllipticCurve": library_bump(tmp_path, "broken", "accepted")}
    proj = project_with(tmp_path / "a", "lakefile.lean", DALEK_LAKEFILE)
    assert b.move_dependency(dep, facts, proj) is True
    spec = bump.require_spec((proj / "lakefile.lean").read_text(), "EllipticCurve", lean=True)
    assert spec == {"git": str(tmp_path / "lib-elliptic-curve"), "rev": "c" * 40}
    body = bump.pr_body(record() | {"moved": b.record["moved"]}, None)
    assert "| `EllipticCurve` | `4015c7c` | `ccccccc` | BAIF library, bumped first (`elliptic-curve`: accepted); " \
           "required from the local copy for this run: its own PR merges first |" in body
    # Nothing to repair: the bump commit itself.
    b2 = bare_bump(tmp_path / "b")
    b2.libraries = {"EllipticCurve": library_bump(tmp_path, "built")}
    proj = project_with(tmp_path / "b", "lakefile.lean", DALEK_LAKEFILE)
    assert b2.move_dependency(dep, facts, proj) is True and b2.record["moved"][0]["to"] == "b" * 40
    # Partly repaired, or not built at all: the target cannot build on it, and stops.
    for lib in (library_bump(tmp_path, "broken", "partially-accepted"), library_bump(tmp_path, "setup-failed")):
        b3 = bare_bump(tmp_path / f"c-{lib.record['outcome']}")
        b3.libraries = {"EllipticCurve": lib}
        proj = project_with(tmp_path / f"c-{lib.record['outcome']}", "lakefile.lean", DALEK_LAKEFILE)
        assert b3.move_dependency(dep, facts, proj) is False and b3.record["outcome"] == "dependency-behind"
        assert (proj / "lakefile.lean").read_text() == DALEK_LAKEFILE


def test_a_library_already_on_the_new_lean_is_required_at_its_current_commit(tmp_path):
    """Scheduled run 50716333242 (2026-12-21): elliptic-curve's own bump had merged, so its bump had
    nothing to commit, stopped, and held dalek back as `dependency-behind`. An up-to-date library is
    required at its current commit, from its own repo (not the run's local copy)."""
    facts = {**FACTS, "lean": LEAN_NEW}
    dep = {"package": "EllipticCurve", "target": "elliptic-curve"}
    b = bare_bump(tmp_path / "a")
    b.libraries = {"EllipticCurve": library_bump(tmp_path, "up-to-date")}
    proj = project_with(tmp_path / "a", "lakefile.lean", DALEK_LAKEFILE)
    assert b.move_dependency(dep, facts, proj) is True and b.record.get("outcome") != "dependency-behind"
    spec = bump.require_spec((proj / "lakefile.lean").read_text(), "EllipticCurve", lean=True)
    assert spec == {"git": "https://github.com/Beneficial-AI-Foundation/elliptic-curve.git", "rev": "b" * 40}
    body = bump.pr_body(record() | {"moved": b.record["moved"]}, None)
    assert "| `EllipticCurve` | `4015c7c` | `bbbbbbb` | BAIF library (`elliptic-curve`), already on the " \
           "release's Lean and Mathlib: its current commit |" in body
    assert "local copy" not in body


def test_a_library_with_nothing_to_commit_is_up_to_date_not_failed(tmp_path, monkeypatch):
    """bump_library on a library already on the release's Lean and Mathlib: no commit, no build."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "lean-toolchain").write_text(LEAN_NEW + "\n")
    (lib / "lakefile.lean").write_text('import Lake\nopen Lake DSL\n\nrequire mathlib from git '
                                       '"https://github.com/leanprover-community/mathlib4.git"\n  @ "v4.36.0"\n')
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(lib), *args], check=True)
    head = bump.git(lib, "rev-parse", "HEAD")
    b = bump.Bump.__new__(bump.Bump)
    b.target, b.clone, b.base, b.work, b.out, b.lean_root, b.log = "elliptic-curve", lib, "HEAD", tmp_path / "w", tmp_path / "o", "", tmp_path / "log"
    b.out.mkdir()
    b.record, b.cfg = {"steps": []}, {"lean": {}}
    b.env = lambda: None
    ran = []
    real_sh = bump.sh
    monkeypatch.setattr(bump, "sh", lambda args, cwd, log, env=None, **k:
                        {"rc": 0, "ok": True, "seconds": 0} if args[0] == "lake" and not ran.append(args) else real_sh(args, cwd, log, env, **k))
    assert b.bump_library({**FACTS, "lean": LEAN_NEW, "mathlib": "v4.36.0"}) is True
    assert b.record["outcome"] == "up-to-date" and b.record["bump_commit"] == head
    assert [a[:2] for a in ran] == [["lake", "update"]]  # no cache, no build


def test_a_library_bump_reads_as_its_own_row_and_pr():
    lib = {"target": "elliptic-curve", "github": "Beneficial-AI-Foundation/elliptic-curve", "library": True,
           "from": {"tag": None, "lean": "leanprover/lean4:v4.35.0", "mathlib": "v4.35.0"},
           "to": {**FACTS, "mathlib": "v4.36.0", "url": "https://example.org/rel"}, "outcome": "broken",
           "steps": [{"step": "build", "ok": True, "seconds": 60}], "build": {"ok": False}}
    rep = {"verdict": "accepted", "broken": {"proofs": [{}, {}, {}], "statements": []},
           "repairs": [{"theorem": f"EC.t{i}", "outcome": "repaired"} for i in range(3)], "totals": {"cost_usd": 0.65}}
    c = bump.issue_comment([(lib, rep, None), (record(), REPORT, None)], "t")
    row = next(ln for ln in c.splitlines() if ln.startswith("| elliptic-curve |"))
    assert "library: Mathlib `v4.35.0` → `v4.36.0`" in row and "| 3 (3 proofs, 0 statements) | 3 |" in row
    body = bump.pr_body(lib, rep)
    assert body.startswith("Automated Lean and Mathlib update by self-healing-fv, to what Aeneas")
    assert "| Mathlib (the require) | `v4.35.0` | `v4.36.0` |" in body and "Charon" not in body
    assert "**Repaired by the bot (3), accepted by the gate:**" in body


def test_each_repair_gets_the_key_or_the_wif_file_never_both(tmp_path, monkeypatch):
    """shfv bump decides model access once (shfv/wif.py); each `shfv repair` it runs gets either the
    key (`--auth api-key`) or the WIF IDs and the token file this process keeps fresh (`--auth wif`)."""
    calls = []
    monkeypatch.setattr(bump, "sh", lambda args, cwd, log, env=None, timeout=0:
                        calls.append((args, env)) or {"ok": True})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    b = bare_bump(tmp_path)
    b.target, b.threads, b.clone, b.base, b.log = "spqr", 4, tmp_path, "base", tmp_path / "log"
    b.step = lambda name, r: r.get("ok")
    b.record.update({"to": {"tag": "nightly-x"}, "bump_commit": "c" * 40})
    wif_env = {"ANTHROPIC_FEDERATION_RULE_ID": "fdrl_x", "ANTHROPIC_ORGANIZATION_ID": "o",
               "ANTHROPIC_IDENTITY_TOKEN_FILE": str(tmp_path / "jwt")}
    b.repair(tmp_path / "w", tmp_path / "runs", None, [], {"auth": "wif", "env": wif_env})
    b.repair(tmp_path / "w", tmp_path / "runs", None, [], {"auth": "api-key", "env": {"ANTHROPIC_API_KEY": "k"}})
    b.repair(tmp_path / "w", tmp_path / "runs", None, ["--no-agent"], None)
    (wa, we), (ka, ke), (na, ne) = calls
    assert wa[-2:] == ["--auth", "wif"] and we["ANTHROPIC_IDENTITY_TOKEN_FILE"] == str(tmp_path / "jwt")
    assert "ANTHROPIC_API_KEY" not in we
    assert ka[-2:] == ["--auth", "api-key"] and ke["ANTHROPIC_API_KEY"] == "k"
    assert "ANTHROPIC_FEDERATION_RULE_ID" not in ke
    assert "--auth" not in na and "ANTHROPIC_API_KEY" not in ne


def test_a_build_without_repair_still_names_what_broke():
    """dalek's bump to ab0f217 (run 49739351058, 2026-12-16): [bump] repair = false, so no report
    named the failed modules; they were only in the build step's log tail."""
    tail = ["✔ [7784/7849] Built Proofs.Ristretto.OptionalMultiscalarMul (9.0s)",
            "✖ [7786/7849] Building Proofs.Edwards.DecompressRfc8032 (8.2s)",
            "error: Proofs/Edwards/DecompressRfc8032.lean:97:11: Unknown identifier "
            "`«CoreOpsFunctionFnOnceTupleShared0EdwardsPoint64bit-tablesBool».call_once`",
            f"error: {Path.home()}/x/Proofs/Field/InvertBatchAlloc.lean:3:1: Could not unify",
            "Some required targets logged failures:", "- Proofs.Field.InvertBatchAlloc",
            "- Proofs.Scalar.InvertBatchAlloc", "- Proofs.Edwards.DecompressRfc8032", "error: build failed", "EXIT=1"]
    rec = record("broken") | {"build": {"ok": False, "seconds": 1094}}
    rec["steps"] = rec["steps"] + [{"step": "build", "ok": True, "rc": 0, "seconds": 1094, "tail": tail}]
    assert bump.build_failures(rec)["modules"] == ["Proofs.Field.InvertBatchAlloc", "Proofs.Scalar.InvertBatchAlloc",
                                                   "Proofs.Edwards.DecompressRfc8032"]
    body = bump.pr_body(rec, None)
    assert "Lake reports 3 modules failed: `Proofs.Field.InvertBatchAlloc`" in body
    assert "First errors (2 of 2):" in body and "Shared0EdwardsPoint64bit-tablesBool" in body
    assert str(Path.home()) not in body and "~/x/Proofs/Field/InvertBatchAlloc.lean" in body
    assert "| 3 modules failed, not repaired |" in bump.issue_comment([(rec, None, None)], "t")
    assert bump.build_failures(record("built") | {"build": {"ok": True}}) is None
    # The build step keeps every error line, so errors that scrolled out of the tail still show.
    rec["steps"][-1]["errors"] = ["error: A.lean:1:1: early", "error: B.lean:2:2: late"]
    assert bump.build_failures(rec)["errors"] == ["A.lean:1:1: early", "B.lean:2:2: late"]


def test_sh_keeps_every_error_line_when_asked(tmp_path):
    script = "echo 'error: A.lean:1:1: one'; for i in $(seq 60); do echo noise; done; echo 'error: build failed'; exit 1"
    r = bump.sh(script, tmp_path, tmp_path / "log.txt", errors=True)
    assert r["rc"] == 1 and r["errors"] == ["error: A.lean:1:1: one"] and "error: A.lean:1:1: one" not in r["tail"]
    assert "errors" not in bump.sh("true", tmp_path, tmp_path / "log.txt")


def test_the_weekly_schedule_runs_with_the_agent_and_the_cap():
    """A `schedule` event has no inputs, so anything read from `inputs.*` is empty: `inputs.agent`
    alone would make every Monday run a no-model sweep with no model access and a blank cap. The
    bump job gives the schedule the dispatch defaults, and model access follows AGENT, not inputs."""
    wf = (Path(__file__).resolve().parent.parent / ".github/workflows/toolchain-bump.yml").read_text()
    assert '- cron: "41 2 * * 1"' in wf
    assert "AGENT: ${{ github.event_name == 'schedule' || inputs.agent }}" in wf
    assert "PER_RUN_USD: ${{ inputs.per_run_usd || '30' }}" in wf
    assert "inputs.agent &&" not in wf  # model access gated on env.AGENT, which covers the schedule
    for v in ("FEDERATION_RULE_ID", "ORGANIZATION_ID", "WORKSPACE_ID", "SERVICE_ACCOUNT_ID"):
        assert f"${{{{ env.AGENT == 'true' && vars.TOOLCHAIN_BUMP_ANTHROPIC_{v} || '' }}}}" in wf


def test_the_report_is_found_next_to_the_record_when_another_job_renders(tmp_path):
    """The publish job renders the comment from downloaded artifacts: bump.json names the report at the
    bump job's runner path, and the artifact keeps it at the same runs/... path next to the record."""
    rec = tmp_path / "bump-x" / "bump.json"
    moved = tmp_path / "bump-x" / "runs" / "x-live-1" / "latest" / "report.json"
    moved.parent.mkdir(parents=True)
    moved.write_text("{}")
    rec.write_text("{}")
    assert bump.local_report(rec, "/home/runner/work/_temp/out/runs/x-live-1/latest/report.json") == moved
    assert bump.local_report(rec, str(moved)) == moved
    assert bump.local_report(rec, "/home/runner/work/_temp/out/runs/other/latest/report.json") is None
    assert bump.local_report(rec, None) is None


def test_trusted_models_that_aeneas_starts_modelling_are_named(tmp_path):
    """SPQR PR 855 removed FunsExternal's own `Vec::is_empty` (Aeneas started modelling it) and
    `debug_struct_field2_finish` (Aeneas changed its model) by hand; the bump names both from the
    Aeneas compare patches (display only), and not what Aeneas modelled already."""
    patches = [
        '@@ -1,2 +1,4 @@\n+@[rust_fun "alloc::vec::{alloc::vec::Vec<@T>}::is_empty"]\n+def alloc.vec.Vec.is_empty := 0\n',
        "@@ -16,3 +16,4 @@\n @[expose, rust_fun \"core::fmt::{core::fmt::Formatter<'a>}::debug_struct_field2_finish\", simp]\n"
        "-def core.fmt.Formatter.debug_struct_field2_finish (fmt) (_ : Str)\n+def core.fmt.Formatter.debug_struct_field2_finish (fmt) (_names : Str)\n"
        ' @[rust_fun "core::result::{core::result::Result<@T, @E>}::is_ok"]\n def unchanged := 0\n',
    ]
    up = bump.rust_fun_changes(patches)
    assert up == {"added": ["alloc::vec::{alloc::vec::Vec<@T>}::is_empty"],
                  "changed": ["core::fmt::{core::fmt::Formatter<'a>}::debug_struct_field2_finish"]}
    proj = tmp_path / "p"
    (proj / "SrcTranslated").mkdir(parents=True)
    (proj / "SrcTranslated/FunsExternal.lean").write_text(
        '@[rust_fun\n  "alloc::vec::{alloc::vec::Vec<@T>}::is_empty"]\ndef alloc.vec.Vec.is_empty := 0\n'
        '@[rust_fun "core::fmt::{core::fmt::Formatter<\'a>}::debug_struct_field2_finish"]\nopaque a : Nat\n'
        '@[rust_fun "core::result::{core::result::Result<@T, @E>}::is_ok"]\nopaque b : Nat\n')
    dup = bump.now_in_aeneas(proj, ["SrcTranslated/FunsExternal.lean", "SrcTranslated/TypesExternal.lean"], up)
    assert [(d["rust"], d["upstream"]) for d in dup] == [
        ("alloc::vec::{alloc::vec::Vec<@T>}::is_empty", "added"),
        ("core::fmt::{core::fmt::Formatter<'a>}::debug_struct_field2_finish", "changed")]
    body = bump.pr_body(record() | {"now_in_aeneas": dup}, None)
    assert "**Trusted models to update** (the bot never edits them): this Aeneas range starts modelling " \
           "`alloc::vec::{alloc::vec::Vec<@T>}::is_empty`, so the local copy in `SrcTranslated/FunsExternal.lean` " \
           "should go; it changes its model of" in body
    assert bump.now_in_aeneas(proj, ["SrcTranslated/FunsExternal.lean"], {}) == []
    # A protected directory (dalek's `ForHumans/Specs/External/`, libsignal's `rust/Libsignal/Translated/`)
    # is searched too (docs audit 2026-12-21: only files were).
    (proj / "External/Alloc").mkdir(parents=True)
    (proj / "External/Alloc/Vec.lean").write_text('@[rust_fun "alloc::vec::{alloc::vec::Vec<@T>}::is_empty"]\nopaque c : Nat\n')
    assert bump.now_in_aeneas(proj, ["External/"], up) == [
        {"file": "External/Alloc/Vec.lean", "rust": "alloc::vec::{alloc::vec::Vec<@T>}::is_empty", "upstream": "added"}]
