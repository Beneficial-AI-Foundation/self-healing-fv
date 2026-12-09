"""Scheduled Aeneas updates (shfv/bump.py): the pure parts. Reading and writing the pin in each
target's layout, libsignal-verify's release checks, picking the release, the rule-based guess, and
the PR body and tracking-issue comment. The steps that run the target's scripts are verified by a
real run (docs/CLI.md, "Bump Aeneas")."""
from __future__ import annotations

import json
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
        if "bump" in cfg:
            assert cfg["bump"]["aeneas_pin"] and cfg["bump"].get("extract"), f.name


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
