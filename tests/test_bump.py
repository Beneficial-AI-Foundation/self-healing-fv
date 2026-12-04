"""Scheduled Aeneas updates (shfv/bump.py): the pure parts. Reading and writing the pin in each
target's layout, libsignal-verify's release checks, picking the release, the rule-based guess, and
the PR body and tracking-issue comment. The steps that run the target's scripts are verified by a
real run (docs/CLI.md, "Bump Aeneas")."""
from __future__ import annotations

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
