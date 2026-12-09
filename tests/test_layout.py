"""shfv/layout.py, the doctor's layout check: every tracked Lean file is audited, protected,
ignored (outside the audited libraries) or unclassified, and likely gaps are warned about.
A small file tree with the source directories given, so no Lake is needed."""
from __future__ import annotations

import pytest

from shfv import layout, modpaths

CFG = {"lean": {"root_modules": ["Lib", "Other"], "source_roots": ["Lib/"]},
       "protected": {"extracted": ["Lib/Code/Funs.lean"], "trusted_models": ["Lib/Code/FunsExternal.lean"],
                     "build_config": ["lakefile.lean"]}}
FILES = {
    "Lib.lean": "import Lib.Specs\nimport Lib.Code.Funs\n",
    "Lib/Specs.lean": "import Lib.Code.FunsExternal\nimport Helpers.Bits -- a library outside source_roots\n"
                      "import Mathlib.Tactic\ntheorem t : True := trivial\n",
    "Lib/Code/Funs.lean": "def f := 1\n",
    "Lib/Code/FunsExternal.lean": "axiom ext : Nat\n",
    "Lib/Model/HashExternal.lean": "def h := 1\n",                # trusted model the config forgot
    "Lib/Model/Prf.lean": "/-- spec -/\n@[step]\naxiom prf_spec : True\n",
    "Lib/Unused.lean": "-- axiom in a comment only\ntheorem u : True := trivial\n",
    "Helpers/Bits.lean": "theorem b : True := trivial\n",      # imported, not under source_roots
    "src/Other.lean": "import Other.A\n",                       # a library under srcDir src/
    "src/Other/A.lean": "theorem a : True := trivial\n",
    "src/Other/Stray.lean": "theorem s : True := trivial\n",    # in the srcDir, imported by nothing
    "Tests/Smoke.lean": "import Lib\n",                         # another lean_lib: ignored
    "scripts/Tool.lean": "def main : IO Unit := pure ()\n",
    "lakefile.lean": "import Lake\n",
}


def run(cfg=CFG, files=FILES, dirs=("src", "")):
    return layout.classify(cfg, list(files), list(dirs), files.__getitem__)


def warned(res):
    return dict(res["warnings"])


def test_each_file_has_one_class():
    c = run()["classes"]
    assert sorted(f for v in c.values() for f in v) == sorted(FILES)
    assert c["audited"] == ["Lib.lean", "Lib/Model/HashExternal.lean", "Lib/Model/Prf.lean", "Lib/Specs.lean",
                            "Lib/Unused.lean", "src/Other.lean"]  # a root module file is audited, as in the gate
    assert c["trusted_models"] == ["Lib/Code/FunsExternal.lean"] and c["extracted"] == ["Lib/Code/Funs.lean"]
    assert c["build_config"] == ["lakefile.lean"]
    assert c["ignored"] == ["Tests/Smoke.lean", "scripts/Tool.lean"]


def test_forgotten_trusted_model_is_warned():
    w = warned(run())
    assert "trusted model" in w["Lib/Model/HashExternal.lean"]
    assert "declares an axiom" in w["Lib/Model/Prf.lean"]
    assert "Lib/Unused.lean" not in w and "Lib/Code/FunsExternal.lean" not in w  # comment; protected


def test_files_of_audited_libraries_outside_the_config_are_warned():
    res = run()
    w = warned(res)
    assert "imported by a root module (Helpers.Bits)" in w["Helpers/Bits.lean"]
    assert "srcDir src/" in w["src/Other/Stray.lean"]
    assert sorted(res["classes"]["unclassified"]) == ["Helpers/Bits.lean", "src/Other/A.lean",
                                                      "src/Other/Stray.lean"]
    assert not res["problems"]


def test_src_dir_override_without_lake():
    cfg = {**CFG, "lean": {**CFG["lean"], "src_dirs": {"Other": "src"}}}
    res = run(cfg, dirs=("",))
    assert res["modules"] == run()["modules"] and not res["problems"]


def test_missing_root_module_is_a_problem():
    res = run(dirs=("",))  # Lake not asked and no override: Other is not found at the root
    assert any("root module Other" in p for p in res["problems"])
    assert any(line.startswith("✗ root module Other") for line in layout.summary({**res, "lake": False}))


def test_split_namespace_is_a_problem():
    files = {**FILES, "Other/B.lean": "", "src/Other.lean": "import Other.A\nimport Other.B\n"}
    res = run(files=files, dirs=("src", ""))
    assert any("two source directories" in p for p in res["problems"])


def test_check_asks_lake_only_when_dependencies_are_fetched(tmp_path, monkeypatch):
    for f, t in FILES.items():
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(t)
    (tmp_path / "lake-manifest.json").write_text("{}")
    asked = []
    monkeypatch.setattr(modpaths, "search_dirs", lambda p: asked.append(p) or ("src", ""))
    res = layout.check(tmp_path, CFG, list(FILES))
    assert not asked and not res["lake"] and res["problems"]  # never fetches: no .lake/packages
    (tmp_path / ".lake" / "packages").mkdir(parents=True)
    res = layout.check(tmp_path, CFG, list(FILES))
    assert asked and res["lake"] and not res["problems"] and res["dirs"] == ["src", ""]
    lines = layout.summary(res, limit=2)
    assert lines[0].startswith(f"{len(FILES)} tracked .lean files") and "unclassified 3" in lines[0]
    assert lines[-1] == f"    … and {len(res['warnings']) - 2} more"


def test_without_fetched_dependencies_the_src_dirs_come_from_lakefile_toml(tmp_path, monkeypatch):
    """A fresh CI runner (fork smoke test, libsignal-verify's `srcDir = "rust"`): Lake is not asked,
    and the libraries' srcDirs are read from lakefile.toml instead of assuming the project root."""
    files = {k: v for k, v in FILES.items() if k != "lakefile.lean"}
    for f, t in files.items():
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text(t)
    (tmp_path / "lake-manifest.json").write_text("{}")
    (tmp_path / "lakefile.toml").write_text('name = "x"\n[[lean_lib]]\nname = "Lib"\n\n'
                                            '[[lean_lib]]\nname = "Other"\nsrcDir = "./src/"\n')
    cfg = {**CFG, "protected": {**CFG["protected"], "build_config": ["lakefile.toml"]}}
    monkeypatch.setattr(modpaths, "search_dirs", lambda p: pytest.fail("Lake asked"))
    res = layout.check(tmp_path, cfg, list(files))
    assert not res["lake"] and res["dirs"] == ["", "src"] and not res["problems"]
    assert "source dirs ., src/ from lakefile.toml, Lake not asked" in layout.summary(res)[0]
    # The fallback is only a reading of the lakefile: a root module really missing is still a problem.
    res = layout.check(tmp_path, {**cfg, "lean": {**cfg["lean"], "root_modules": ["Lib", "Gone"]}}, list(files))
    assert any("root module Gone" in p for p in res["problems"])
    assert layout.lakefile_src_dirs(tmp_path / "nowhere") is None


GUARD = "/-- info: 'Lib.t' depends on axioms: [propext] -/\n#guard_msgs in\n#print axioms Lib.t\n"
CHECK = "import Lib\n" + GUARD


def test_unlisted_check_module_is_warned():
    """Upstream curve25519-dalek's ForHumans/AxiomCheck.lean: a file no root imports that checks the
    axioms the proofs use. Unlisted, every stubbed state fails it and the gate cannot decide
    (DESIGN.md §4.5). A check of statements alone (dalek's Coverage.lean) passes with stubs."""
    files = {**FILES, "Lib/AxiomCheck.lean": CHECK,
             "Lib/Coverage.lean": "import Lib\n/-- info: ok -/\n#guard_msgs in\n#eval \"ok\"\n",
             "Lib/Doc.lean": "-- #print axioms Lib.t, in a comment only\ntheorem d : True := trivial\n"}
    res = run(files=files)
    w = warned(res)
    assert "list it in [lean] check_modules" in w["Lib/AxiomCheck.lean"]
    assert "Lib/Doc.lean" not in w and "Lib/Coverage.lean" not in w
    assert "Lib/AxiomCheck.lean" in res["classes"]["audited"]
    # An imported file that inspects axioms is part of what the gate audits, not a check module.
    files = {**files, "Lib.lean": FILES["Lib.lean"] + "import Lib.Guarded\n", "Lib/Guarded.lean": GUARD}
    assert "Lib/Guarded.lean" not in warned(run(files=files))


def test_listed_check_module_has_its_own_class():
    files = {**FILES, "Lib/AxiomCheck.lean": CHECK}
    cfg = {**CFG, "lean": {**CFG["lean"], "check_modules": ["Lib.AxiomCheck"]}}
    res = run(cfg, files)
    assert res["classes"]["check_modules"] == ["Lib/AxiomCheck.lean"]
    assert "Lib/AxiomCheck.lean" not in warned(res) and not res["problems"]
    assert "check modules 1" in layout.summary({**res, "lake": True})[0]


def test_listed_check_module_missing_or_imported_is_a_problem():
    cfg = {**CFG, "lean": {**CFG["lean"], "check_modules": ["Lib.Gone", "Lib.Specs"]}}
    res = run(cfg)
    assert any("check module Lib.Gone has no tracked source file" in p for p in res["problems"])
    assert any("check module Lib.Specs is imported by a root module" in p for p in res["problems"])
    assert "Lib/Specs.lean" in res["classes"]["audited"] and not res["classes"]["check_modules"]
