"""Every gate command that reads an input fails as exit 2 ("could not decide"), never as exit 1
("not accepted") or with a traceback and empty output the pipeline could read as a result (docs
audit 2026-12-21: config loading, `input-hashes` and `tree-hash` ran outside the error handling).
No Lean needed: each case fails before anything is built."""
from __future__ import annotations

import shutil

import pytest

from .conftest import TOY_CONFIG
from .test_planted import FIXTURE, gate


@pytest.fixture
def files(tmp_path):
    cfg = tmp_path / "toy.toml"
    cfg.write_text(TOY_CONFIG)
    bad = tmp_path / "bad.toml"
    bad.write_text("[lean\n")
    snap = tmp_path / "S.json"
    snap.write_text("{}")
    tree = tmp_path / "tree"
    shutil.copytree(FIXTURE, tree, ignore=shutil.ignore_patterns(".lake"))
    return {"cfg": cfg, "bad": bad, "snap": snap, "tree": tree, "missing": tmp_path / "missing"}


def assert_fails_closed(r):
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert r.stdout == "" and "Traceback" not in r.stderr and r.stderr.startswith("gate: "), r.stderr


@pytest.mark.parametrize("which", ["bad", "missing"])
def test_input_hashes_with_an_unreadable_config(files, which):
    assert_fails_closed(gate("input-hashes", "--config", str(files[which]), "--base", str(files["snap"]),
                             "--broken", str(files["snap"])))


def test_input_hashes_with_a_missing_snapshot(files):
    assert_fails_closed(gate("input-hashes", "--config", str(files["cfg"]), "--base", str(files["snap"]),
                             "--broken", str(files["missing"])))


def test_input_hashes_with_a_missing_head_tree(files):
    """A head tree that is not there would hash as an empty tree; it is an error instead."""
    assert_fails_closed(gate("input-hashes", "--config", str(files["cfg"]), "--base", str(files["snap"]),
                             "--broken", str(files["snap"]), "--head-tree", str(files["missing"])))


def test_input_hashes_with_good_inputs(files):
    r = gate("input-hashes", "--config", str(files["cfg"]), "--base", str(files["snap"]),
             "--broken", str(files["snap"]), "--head-tree", str(files["tree"]))
    assert r.returncode == 0 and '"head_tree"' in r.stdout, r.stderr


@pytest.mark.parametrize("which", ["bad", "missing"])
def test_tree_hash_with_an_unreadable_config(files, which):
    assert_fails_closed(gate("tree-hash", "--config", str(files[which]), "--tree", str(files["tree"])))


def test_tree_hash_of_a_tree_without_a_root_module(files):
    (files["tree"] / "Toy.lean").unlink()
    assert_fails_closed(gate("tree-hash", "--config", str(files["cfg"]), "--tree", str(files["tree"])))


@pytest.mark.parametrize("cmd", ["scope", "compare", "audit", "snapshot", "diff"])
def test_every_command_with_an_unreadable_config(files, cmd, tmp_path):
    s, t = str(files["snap"]), str(files["tree"])
    args = {"scope": ["--base", s, "--broken", s, "--diff", s],
            "compare": ["--base", s, "--broken", s, "--diff", s, "--candidate", s, "--out", str(tmp_path / "V.json")],
            "audit": ["--base", s, "--head", s],
            "snapshot": ["--tree", t, "--out", str(tmp_path / "S2.json")],
            "diff": ["--before", t, "--after", t, "--out", str(tmp_path / "D.patch")]}[cmd]
    assert_fails_closed(gate(cmd, "--config", str(files["bad"]), *args))
