"""Scheduled Aeneas updates (DESIGN.md §9.7): bump a target's Aeneas pin on a branch, re-extract with
the target's own scripts, build, let the pipeline repair what broke, and write the PR body and the
tracking-issue comment as Markdown. It pushes nothing and posts nothing: publishing is a separate,
later step that holds the GitHub write token (§3.4).

  detect   the target's current pin, and the newest Aeneas release that changes it (releases are
           nightly tags `nightly-YYYY.MM.DD-<sha7>`; a new tag on the same commit is not a change).
           Charon comes with Aeneas: each release bundles the Charon commit in its `charon-pin`, so
           a Charon change reaches a target only through an Aeneas release.
  bump     a branch `shfv/aeneas-<tag>` in a worktree of the clone (the clone's own checkout and
           branches are not touched): the pin, the target's release checks (libsignal-verify's
           rust/aeneas-config.yml) and lean-toolchain, then `lake update aeneas`, the target's
           install and extract commands, one commit, `lake exe cache get` and `lake build`.
  repair   `shfv repair --base <old> --head <bump commit>` (the live path, §3.6): the gate holds the
           bot to the bump as committed; what the new extraction changed in statements goes to the
           audit and escalates, never to an edit. Accepted repairs become a second commit.
  render   pr-body.md for the target, and one tracking-issue comment for every target of a run.

The target config's [bump] section says where the pin is and which commands install and extract
(one config per target, §3.5). Every step's command, exit status, time and log tail go to bump.json.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from . import wif
from .brief import code, human_items, names_list, plural, where
from .report import copy_advice

ROOT = Path(__file__).resolve().parents[1]
AENEAS = "AeneasVerif/aeneas"
CHARON = "AeneasVerif/charon"
# Release assets per platform, as the targets' install scripts name them (SPQR's aeneas-install.ts).
ASSETS = {"darwin-arm64": "aeneas-macos-aarch64.tar.gz", "linux-x64": "aeneas-linux-x86_64.tar.gz",
          "linux-arm64": "aeneas-linux-aarch64.tar.gz"}
TAG_RE = re.compile(r"^nightly-(\d{4})\.(\d{2})\.(\d{2})-([0-9a-f]{7,40})$")
# Local commits on the bump branch, under the agent's identity (shfv/agents/claude_code.py). A
# published branch is pushed by the GitHub App, whose bot user then authors the PR.
IDENTITY = ["-c", "user.name=self-healing-fv bot", "-c", "user.email=bot@localhost"]
TOKEN_VARS = ("GITHUB_TOKEN", "GH_TOKEN")
# A missing system tool, not an Aeneas change (first seen: SPQR's build.rs needs protoc, 2026-12-04).
# Matched in the failed step's log tail; it makes the outcome setup-failed, so it is never reported
# to Aeneas as a regression. The real test is the extraction at the old pin passing on the same machine.
ENV_ERROR = re.compile(r"Could not find `[^`]+`|command not found: \S+|\S+: command not found|"
                       r"Missing dependencies: .*")
LOG_TAIL = 40
MAX_ERRORS = 50
MAX_FILE_BYTES = 10 * 2**20  # SPQR's largest generated files (Funs.lean, translation.json) are under 1 MB
LEFT_LABEL = {"statement-must-change": "statement-must-change", "extraction-setup": "extraction-setup",
              "blocked-on": "blocked-on", "added-by-pr": "added-by-pr", "example-fails": "example-fails"}


# ---------------------------------------------------------------- pins (pure)

def lagging(manifest: dict, toolchains: dict[str, str | None], lean: str) -> dict:
    """Which Lake packages still declare another Lean than the bump's, after `lake update aeneas`.
    Lake keeps the first resolution of a shared package, so a dependency the target pins itself
    (curve25519-dalek-fork, VCVio in libsignal-verify, 2026-12-08) can hold Mathlib on the old Lean,
    and then the Mathlib cache and the build both fail. `direct` are the target's own requires (what
    it would have to move first), `mathlib` is set when Mathlib itself is behind. `toolchains`: package
    name → its lean-toolchain contents (None if it has none)."""
    out: dict = {"lean": lean, "direct": [], "inherited": [], "mathlib": None}
    for p in manifest.get("packages", []):
        tc = toolchains.get(p["name"])
        if not tc or tc == lean or p["name"] == "aeneas":
            continue
        row = {"name": p["name"].strip("«»"), "rev": p.get("rev"), "input_rev": p.get("inputRev"), "url": p.get("url"),
               "lean": tc}
        if p["name"] == "mathlib":
            out["mathlib"] = row
        (out["inherited"] if p.get("inherited") else out["direct"]).append(row)
    return out


def tag_commit(tag: str) -> str | None:
    """The short Aeneas commit a nightly tag names, or None for another kind of tag."""
    m = TAG_RE.match(tag.strip())
    return m.group(4) if m else None


def read_pin(kind: str, text: str) -> str:
    """The Aeneas release tag. `kind` is the pin file's name: a lakefile.toml's aeneas [[require]]
    `rev`, else a file that holds only the tag (dalek's AENEAS_VERSION.txt)."""
    if kind.endswith("lakefile.toml"):
        reqs = [r for r in tomllib.loads(text).get("require", []) if r.get("name") == "aeneas"]
        if len(reqs) != 1 or not reqs[0].get("rev"):
            raise ValueError(f"{kind}: expected one aeneas [[require]] with a rev, found {len(reqs)}")
        return reqs[0]["rev"]
    tag = text.strip()
    if not tag or "\n" in tag:
        raise ValueError(f"{kind}: expected a file with only the release tag")
    return tag


def write_pin(kind: str, text: str, tag: str) -> str:
    """`text` with the Aeneas pin set to `tag`, every other byte unchanged."""
    if not kind.endswith("lakefile.toml"):
        return tag + "\n"
    blocks = re.split(r"(?m)^(?=\[)", text)
    hits = [i for i, b in enumerate(blocks) if b.startswith("[[require]]")
            and re.search(r'(?m)^\s*name\s*=\s*"aeneas"\s*$', b)]
    if len(hits) != 1:
        raise ValueError(f"{kind}: expected one aeneas [[require]] block, found {len(hits)}")
    b, n = re.subn(r'(?m)^(\s*rev\s*=\s*")[^"]*(")', rf"\g<1>{tag}\g<2>", blocks[hits[0]])
    if n != 1:
        raise ValueError(f"{kind}: the aeneas [[require]] block has {n} rev lines, expected 1")
    blocks[hits[0]] = b
    out = "".join(blocks)
    if read_pin(kind, out) != tag:
        raise ValueError(f"{kind}: the written pin does not read back as {tag}")
    return out


def _lean_require(name: str) -> re.Pattern:
    # `require EllipticCurve from git "<url>" @ "<rev>"` (dalek's lakefile.lean); a rev that is an
    # expression (`@ aeneasRev / "backends/lean"`) does not match and is not ours to move.
    return re.compile(rf'(require\s+«?{re.escape(name)}»?\s+from\s+git\s+")([^"]+)("\s*@\s*")([^"]+)(")')


def require_spec(text: str, name: str, lean: bool) -> dict:
    """The git URL and rev of the Lake require `name`, in a lakefile.toml or (`lean`) a lakefile.lean."""
    if lean:
        hits = _lean_require(name).findall(text)
        if len(hits) != 1:
            raise ValueError(f"lakefile.lean: expected one `require {name} from git \"…\" @ \"…\"`, found {len(hits)}")
        return {"git": hits[0][1], "rev": hits[0][3]}
    reqs = [r for r in tomllib.loads(text).get("require", []) if r.get("name") == name]
    if len(reqs) != 1:
        raise ValueError(f"lakefile.toml: expected one [[require]] named {name}, found {len(reqs)}")
    return {"git": reqs[0].get("git"), "rev": reqs[0].get("rev"), "scope": reqs[0].get("scope")}


def write_require(text: str, name: str, rev: str, lean: bool, git_url: str | None = None) -> str:
    """`text` with the require `name` moved to `rev` (and to `git_url` if given), every other byte
    unchanged. Used for the dependencies a bump moves first (`[[bump.dependencies]]`)."""
    if lean:
        pat = _lean_require(name)
        out, n = pat.subn(lambda m: m.group(1) + (git_url or m.group(2)) + m.group(3) + rev + m.group(5), text)
        if n != 1:
            raise ValueError(f"lakefile.lean: expected one `require {name}`, found {n}")
    else:
        blocks = re.split(r"(?m)^(?=\[)", text)
        hits = [i for i, b in enumerate(blocks) if b.startswith("[[require]]")
                and re.search(rf'(?m)^\s*name\s*=\s*"{re.escape(name)}"\s*$', b)]
        if len(hits) != 1:
            raise ValueError(f"lakefile.toml: expected one [[require]] named {name}, found {len(hits)}")
        b, n = re.subn(r'(?m)^(\s*rev\s*=\s*")[^"]*(")', rf"\g<1>{rev}\g<2>", blocks[hits[0]])
        if n != 1:
            raise ValueError(f"lakefile.toml: the {name} [[require]] has {n} rev lines, expected 1")
        if git_url:
            b, n = re.subn(r'(?m)^(\s*git\s*=\s*")[^"]*(")', lambda m: m.group(1) + git_url + m.group(2), b)
            if n != 1:  # a `scope = …` require (Reservoir) has no git line to point elsewhere
                raise ValueError(f"lakefile.toml: the {name} [[require]] has no git line")
        blocks[hits[0]] = b
        out = "".join(blocks)
    spec = require_spec(out, name, lean)
    if spec["rev"] != rev or (git_url and spec["git"] != git_url):
        raise ValueError(f"the written {name} require does not read back")
    return out


def mathlib_rev(lakefile_lean: str) -> str | None:
    """The Mathlib rev Aeneas' own Lean library requires (backends/lean/lakefile.lean): what a
    library bumped for this release moves to, so that Lake resolves one Mathlib for both."""
    m = re.search(r'require\s+mathlib\s+from\s+git\s+"[^"]+"\s*@\s*"([^"]+)"', lakefile_lean)
    return m.group(1) if m else None


def lean_tag(lean: str) -> str:
    """`leanprover/lean4:v4.36.0` → `v4.36.0`: the tag Lean libraries such as VCVio and Mathlib cut
    for each Lean release."""
    return lean.strip().split(":")[-1]


def set_yaml_scalars(text: str, values: dict[str, str]) -> str:
    """Set quoted scalars in a block-style YAML file by dotted key path (`aeneas.release.lean`),
    keeping comments and layout. Every path must exist exactly once; a list or flow value is out of
    scope (the release checks of libsignal-verify's rust/aeneas-config.yml are plain scalars)."""
    stack: list[tuple[int, str]] = []
    seen: dict[str, int] = {}
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*)([A-Za-z0-9_-]+):(\s*)(.*?)(\s*(#.*)?)(\r?\n)?$", line)
        if not m or line.lstrip().startswith("#"):
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        path = ".".join([k for _, k in stack] + [m.group(2)])
        if m.group(4) == "":
            stack.append((indent, m.group(2)))
            continue
        if path in values:
            seen[path] = seen.get(path, 0) + 1
            lines[i] = f'{m.group(1)}{m.group(2)}:{m.group(3) or " "}"{values[path]}"{m.group(5)}{m.group(7) or ""}'
    missing = [p for p in values if seen.get(p) != 1]
    if missing:
        raise ValueError(f"YAML keys not found exactly once: {', '.join(missing)}")
    return "".join(lines)


def release_checks(facts: dict) -> dict[str, str]:
    """libsignal-verify's rust/aeneas-config.yml fields for a release (its scripts/README.md "Pins":
    the installer checks them and never rewrites them)."""
    vals = {"aeneas.commit": facts["commit"], "aeneas.release.commit": facts["commit"],
            "aeneas.release.charon_commit": facts["charon_commit"], "aeneas.release.lean": facts["lean"],
            "aeneas.release.rust_channel": facts["rust_channel"]}
    for platform, asset in ASSETS.items():
        if facts["sha256"].get(asset):
            vals[f"aeneas.release.assets.{platform}.sha256"] = facts["sha256"][asset]
    return vals


def pick_release(releases: list[dict], current: str, asset: str | None = None) -> dict | None:
    """The newest nightly release whose commit differs from the current pin's, with the platform's
    asset if one is named; None when the pin is already at the newest commit."""
    cur = tag_commit(current) or ""
    for r in sorted(releases, key=lambda r: r.get("published_at") or "", reverse=True):
        c = tag_commit(r["tag_name"])
        if not c or r.get("draft"):
            continue
        if asset and asset not in {a["name"] for a in r.get("assets", [])}:
            continue
        same = c.startswith(cur) or cur.startswith(c) if cur else False
        return None if same else r
    return None


def platform_asset() -> str | None:
    """This machine's release asset, or None where Aeneas publishes none (then any release counts)."""
    import platform
    return ASSETS.get(f"{sys.platform}-{'arm64' if platform.machine() in ('arm64', 'aarch64') else 'x64'}")


def charon_pin(text: str) -> str:
    """The Charon commit in Aeneas' `charon-pin` file (comment lines start with #)."""
    return "".join(ln for ln in text.splitlines() if not ln.startswith("#")).strip()


# ---------------------------------------------------------------- GitHub (reads only)

def content(api, repo: str, path: str, ref: str) -> str:
    import base64
    return base64.b64decode(api(f"/repos/{repo}/contents/{path}?ref={ref}")["content"]).decode()


def release_facts(api, release: dict) -> dict:
    """What a release pins: full commit, Charon commit, Lean toolchain, the Rust nightly the bundled
    charon-driver needs, and each asset's SHA-256 (from GitHub's asset digest)."""
    short = tag_commit(release["tag_name"])
    commit = api(f"/repos/{AENEAS}/commits/{short}")["sha"]
    charon = charon_pin(content(api, AENEAS, "charon-pin", commit))
    rust = re.search(r'(?m)^channel\s*=\s*"([^"]+)"', content(api, CHARON, "rust-toolchain", charon))
    try:
        mathlib = mathlib_rev(content(api, AENEAS, "backends/lean/lakefile.lean", commit))
    except Exception:  # only libraries bumped first need it; they stop with a reason if it is missing
        mathlib = None
    return {"tag": release["tag_name"], "commit": commit, "charon_commit": charon, "mathlib": mathlib,
            "lean": content(api, AENEAS, "backends/lean/lean-toolchain", commit).strip(),
            "rust_channel": rust.group(1) if rust else None, "published_at": release.get("published_at"),
            "sha256": {a["name"]: (a.get("digest") or "").removeprefix("sha256:") or None
                       for a in release.get("assets", [])},
            "url": release.get("html_url")}


def compare(api, old: str, new: str) -> dict:
    """The Aeneas commits between two tags: count, link and the first lines of their messages."""
    c = api(f"/repos/{AENEAS}/compare/{old}...{new}")
    return {"total": c.get("total_commits"), "url": f"https://github.com/{AENEAS}/compare/{old}...{new}",
            "subjects": [x["commit"]["message"].splitlines()[0] for x in c.get("commits", [])][-30:],
            "rust_funs": rust_fun_changes([x.get("patch") or "" for x in c.get("files", [])
                                           if x.get("filename", "").startswith("backends/lean/")])}


# ---------------------------------------------------------------- running steps

def sh(args: list[str] | str, cwd: Path, log: Path, env: dict | None = None, timeout: int = 7200,
       errors: bool = False) -> dict:
    """Run one step, appending its output to `log`; its exit status, time and log tail as a dict.
    `errors`: also every `error: ` line of the step's output (up to MAX_ERRORS), for a build whose
    first errors scroll out of the tail (dalek's InvertBatchAlloc, 2026-12-16)."""
    t0 = time.time()
    with open(log, "a") as fh:
        fh.write(f"\n$ {args if isinstance(args, str) else ' '.join(args)}  (in {cwd})\n")
        fh.flush()
        start = fh.tell()
        try:
            p = subprocess.run(args, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, env=env,
                               shell=isinstance(args, str), timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            rc = 124
        fh.write(f"EXIT={rc}\n")
    with open(log) as fh:
        fh.seek(start)
        lines = fh.read().splitlines()
    out = {"cmd": args if isinstance(args, str) else " ".join(args), "rc": rc,
           "seconds": round(time.time() - t0), "tail": lines[-LOG_TAIL:]}
    if errors:
        out["errors"] = [ln for ln in lines if ln.startswith("error: ") and ln != "error: build failed"][:MAX_ERRORS]
        # Warnings a CI that fails on warnings counts (`[lean] ci_fails_on_warnings`); Lake repeats each in its summary.
        out["warnings"] = list(dict.fromkeys(ln for ln in lines if ln.startswith("warning: ")
                                             and not re.search(r": declaration uses .sorry.", ln)))[:MAX_ERRORS]
    return out


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


class Bump:
    """One target's bump, step by step; `record` is written to <out>/bump.json after every step."""

    def __init__(self, target: str, clone: Path, base: str, work: Path, out: Path, lean_threads: int | None = None):
        with open(ROOT / "targets" / f"{target}.toml", "rb") as f:
            self.cfg = tomllib.load(f)
        if "bump" not in self.cfg:
            raise SystemExit(f"targets/{target}.toml has no [bump] section")
        self.target, self.clone, self.work, self.out = target, clone.resolve(), work, out
        self.lean_root = self.cfg["lean"].get("repo_lean_root", "").strip("/")
        self.base = git(self.clone, "rev-parse", "--verify", f"{base}^{{commit}}")
        self.threads = lean_threads or self.cfg["lean"].get("lean_num_threads", 8)
        out.mkdir(parents=True, exist_ok=True)
        self.log = out / "bump.log"
        # The repo a bump branches from: [bump] repo if set (another copy of the target), else `github`.
        self.record: dict = {"target": self.target, "github": self.cfg["bump"].get("repo", self.cfg["github"]),
                             "base": self.base, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "steps": []}
        if self.cfg["bump"].get("library"):
            self.record["library"] = True
        self.api = None  # set by main(), for the dependencies' tags
        self.libraries: dict[str, "Bump"] = {}  # package → the library's own bump, run first (main())

    def save(self) -> None:
        (self.out / "bump.json").write_text(json.dumps(self.record, indent=1, ensure_ascii=False))

    def step(self, name: str, result: dict) -> bool:
        result = {"step": name, "ok": result.get("rc", 0) == 0, **result}
        self.record["steps"].append(result)
        self.save()
        print(f"[{'ok' if result['ok'] else 'FAIL'}] {name} ({result.get('seconds', 0)}s)", file=sys.stderr)
        return result["ok"]

    def pin_file(self) -> str:
        return self.cfg["bump"].get("aeneas_pin", "lakefile.toml")

    def current(self) -> str:
        path = "/".join(x for x in (self.lean_root, self.pin_file()) if x)
        return read_pin(self.pin_file(), git(self.clone, "show", f"{self.base}:{path}") + "\n")

    def detect(self, api, to: str | None = None) -> dict | None:
        t0 = time.time()
        cur = self.current()
        releases = api(f"/repos/{AENEAS}/releases?per_page=30")
        rel = next((r for r in releases if r["tag_name"] == to), None) if to else \
            pick_release(releases, cur, platform_asset())
        if to and not rel:
            raise SystemExit(f"{to}: not among the newest Aeneas releases")
        self.record["from"] = {"tag": cur}
        if rel is None:
            self.step("detect", {"seconds": round(time.time() - t0), "result": f"up to date at {cur}"})
            self.record["outcome"] = "up-to-date"
            self.save()
            return None
        facts = release_facts(api, rel)
        self.record["to"] = facts
        if tag_commit(cur):
            try:
                old = api(f"/repos/{AENEAS}/commits/{tag_commit(cur)}")["sha"]
                self.record["from"].update({
                    "commit": old, "charon_commit": charon_pin(content(api, AENEAS, "charon-pin", old)),
                    "lean": content(api, AENEAS, "backends/lean/lean-toolchain", old).strip()})
            except Exception as e:  # the range is for the report; a missing old tag is not fatal
                self.record["from"]["error"] = str(e)[:200]
        self.record["range"] = compare(api, cur, facts["tag"])
        self.step("detect", {"seconds": round(time.time() - t0), "result": f"{cur} → {facts['tag']}"})
        return facts

    def env(self) -> dict:
        return {**os.environ, "LEAN_NUM_THREADS": str(self.threads)}

    def bump(self, facts: dict) -> bool:
        """Branch, pins, lake update, install, extract, commit, build. False at the first failure."""
        tag = facts["tag"]
        branch = f"shfv/aeneas-{tag}"
        tree = self.work / f"bump-{self.target}-{tag}"
        self.record.update({"branch": branch, "tree": str(tree)})
        if tree.exists():  # an earlier bump of the same release: start over from the base
            sh(["git", "-C", str(self.clone), "worktree", "remove", "--force", str(tree)], self.clone, self.log)
        r = sh(["git", "-C", str(self.clone), "worktree", "add", "-B", branch, str(tree), self.base],
               self.clone, self.log)
        if not self.step("branch", r):
            return False
        proj = tree / self.lean_root if self.lean_root else tree
        t0 = time.time()
        pin = proj / self.pin_file()
        pin.write_text(write_pin(self.pin_file(), pin.read_text(), tag))
        written = [self.pin_file()]
        if rc := self.cfg["bump"].get("release_config"):
            p = proj / rc
            p.write_text(set_yaml_scalars(p.read_text(), release_checks(facts)))
            written.append(rc)
        if (proj / "lean-toolchain").read_text().strip() != facts["lean"]:
            (proj / "lean-toolchain").write_text(facts["lean"] + "\n")
            written.append("lean-toolchain")
        self.step("pins", {"seconds": round(time.time() - t0), "files": written})
        deps = self.cfg["bump"].get("dependencies", [])
        for d in deps:
            if not self.move_dependency(d, facts, proj):
                return False
        env = self.env()
        steps = [("lake update", ["lake", "update", "aeneas", *[d["package"] for d in deps]])]
        steps += [("install", c) for c in self.cfg["bump"].get("install", [])]
        steps += [("extract", c) for c in self.cfg["bump"].get("extract", [])]
        for name, cmd in steps:
            ok = self.step(name, sh(cmd, proj, self.log, env))
            if name == "lake update" and not self.dependencies(proj, facts, ok):
                return False
            if not ok:
                tail = "\n".join(self.record["steps"][-1]["tail"])
                env_error = ENV_ERROR.search(tail)
                self.record["outcome"] = "extraction-failed" if name == "extract" and not env_error else "setup-failed"
                if env_error:
                    self.record["setup_error"] = env_error.group(0)
                self.save()
                return False
        # -z: one path per entry, unquoted, and no strip() eating the first entry's status column.
        changed = [e[3:] for e in subprocess.run(["git", "-C", str(tree), "status", "--porcelain", "-z"],
                                                  capture_output=True, text=True, check=True).stdout.split("\0") if e]
        root = f"{self.lean_root}/" if self.lean_root else ""
        self.record["extraction"] = {"files_changed": changed, "extracted_changed": [
            p for p in changed if p.removeprefix(root) in self.cfg["protected"]["extracted"]]}
        if dup := now_in_aeneas(proj, self.cfg["protected"].get("trusted_models", []),
                                (self.record.get("range") or {}).get("rust_funs") or {}):
            self.record["now_in_aeneas"] = dup
        msg = (f"Bump Aeneas to {tag}\n\n{self.record['from']['tag']} → {tag} "
               f"(Aeneas {facts['commit'][:7]}, Charon {facts['charon_commit'][:7]}, {facts['lean']}).\n"
               "Pins, lake-manifest.json and the re-extracted Lean code, made by self-healing-fv (shfv bump).")
        r = sh(["git", "-C", str(tree), "add", "-A"], tree, self.log)
        # The target's .gitignore keeps its tool downloads and build output out (.aeneas/, target/, .lake/);
        # if it does not, refuse rather than commit a binary or a bundle into the PR.
        big = [p for p in git(tree, "diff", "--cached", "--name-only").splitlines()
               if (tree / p).is_file() and (tree / p).stat().st_size > MAX_FILE_BYTES]
        if big:
            self.step("commit", {"rc": 1, "seconds": 0, "tail": [f"refusing to commit large files: {', '.join(big[:5])}"]})
            self.record["outcome"] = "setup-failed"
            self.save()
            return False
        r2 = sh(["git", *IDENTITY, "-C", str(tree), "commit", "-q", "-m", msg], tree, self.log)
        if not self.step("commit", {**r2, "rc": r["rc"] or r2["rc"]}):
            return False
        self.record["bump_commit"] = git(tree, "rev-parse", "HEAD")
        self.step("cache", sh(["lake", "exe", "cache", "get"], proj, self.log, env))  # best effort
        targets = self.cfg["lean"].get("build_targets", [])
        r = sh(["lake", "build", *targets], proj, self.log, env, errors=True)
        # The target's CI fails on warnings (dalek's `lake build --wfail`, SPQR's lean.yml): a build that
        # passes with such warnings would still fail there, so it goes to the repair as well (DESIGN.md §3.6).
        warned = r["warnings"] if self.cfg["lean"].get("ci_fails_on_warnings") else []
        self.record["build"] = {"ok": r["rc"] == 0, "seconds": r["seconds"],
                                **({"ci_warnings": len(warned)} if self.cfg["lean"].get("ci_fails_on_warnings") else {})}
        self.step("build", {**r, "build_rc": r["rc"], "rc": 0})  # a failed build is what the repair step is for
        self.record["outcome"] = "built" if r["rc"] == 0 and not warned else "broken"
        self.save()
        return True

    def lakefile(self, proj: Path) -> tuple[Path, bool]:
        lean = proj / "lakefile.lean"
        return (lean, True) if lean.is_file() else (proj / "lakefile.toml", False)

    def stop(self, row: dict) -> bool:
        """A dependency could not be moved: the bump cannot build, and it is not about Aeneas."""
        self.record.setdefault("moved", []).append({**row, "ok": False})
        self.record["outcome"] = "dependency-behind"
        self.save()
        return False

    def move_dependency(self, d: dict, facts: dict, proj: Path) -> bool:
        """Move one `[[bump.dependencies]]` entry before `lake update`, so that Lake resolves one Lean
        and one Mathlib (`lagging`). Two kinds, both mechanical:
          target   a library of BAIF's with its own target config and `[bump] library = true`
                   (elliptic-curve): main() bumps and repairs it first, in its own clone; this repo
                   then requires that commit from the local clone. For a PR, the library's PR merges
                   first and the require then names the merged commit (not built: publishing).
          lean_tag an outside library (VCVio): its rev moves to the upstream tag named after the new
                   Lean (`v4.36.0`), if that tag exists. Its code is never touched.
        Anything else holds the bump back and is named by `dependencies()`."""
        pkg = d["package"]
        path, lean = self.lakefile(proj)
        spec = require_spec(path.read_text(), pkg, lean)
        row = {"package": pkg, "from": spec["rev"]}
        t0 = time.time()
        if d.get("target"):
            lib = self.libraries.get(pkg)
            rec = lib.record if lib else {}
            ok = rec.get("outcome") in ("built", "up-to-date") or bool(
                rec.get("repair_commit") and (rec.get("repair") or {}).get("verdict") == "accepted")
            row.update({"how": "library", "target": d["target"], "library_outcome": rec.get("outcome"),
                        "library_verdict": (rec.get("repair") or {}).get("verdict")})
            if not ok:
                return self.stop(row)
            rev = rec.get("repair_commit") or rec["bump_commit"]
            if rec.get("outcome") == "up-to-date":
                # A commit already on the library's default branch: required from where it was, as merged.
                path.write_text(write_require(path.read_text(), pkg, rev, lean))
                row.update({"to": rev})
            else:
                path.write_text(write_require(path.read_text(), pkg, rev, lean, git_url=str(lib.clone)))
                row.update({"to": rev, "local": True})
        elif d.get("lean_tag"):
            tag = lean_tag(facts["lean"])
            m = re.match(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", spec.get("git") or "")
            row.update({"how": "lean-tag", "to": tag})
            exists = False
            if m and self.api:
                try:
                    exists = bool(self.api(f"/repos/{m.group(1)}/git/ref/tags/{tag}"))
                except Exception:
                    exists = False
            if not exists:
                return self.stop({**row, "reason": f"no tag {tag} upstream"})
            path.write_text(write_require(path.read_text(), pkg, tag, lean))
        else:
            raise SystemExit(f"[[bump.dependencies]] {pkg}: needs `target` or `lean_tag`")
        self.record.setdefault("moved", []).append({**row, "ok": True})
        self.step(f"move {pkg}", {"seconds": round(time.time() - t0), "result": f"{row['from']} → {row['to']}"})
        return True

    def bump_library(self, facts: dict) -> bool:
        """A BAIF Lean library bumped for an Aeneas release (`[bump] library = true`): no Aeneas and no
        extraction, only its Lean and Mathlib moved to the release's (`mathlib_rev`), then build. The
        repair is the same as for a target (main()). False at the first failure."""
        tag = facts["tag"]
        branch = f"shfv/aeneas-{tag}"
        tree = self.work / f"bump-{self.target}-{tag}"
        self.record.update({"branch": branch, "tree": str(tree), "to": facts})
        if tree.exists():  # left by an earlier run, possibly of a clone since replaced (library())
            sh(["git", "-C", str(self.clone), "worktree", "remove", "--force", str(tree)], self.clone, self.log)
            if tree.exists():
                import shutil
                shutil.rmtree(tree)
        if not self.step("branch", sh(["git", "-C", str(self.clone), "worktree", "add", "-B", branch, str(tree),
                                       self.base], self.clone, self.log)):
            return False
        proj = tree / self.lean_root if self.lean_root else tree
        path, lean = self.lakefile(proj)
        old = require_spec(path.read_text(), "mathlib", lean)
        self.record["from"] = {"tag": None, "lean": (proj / "lean-toolchain").read_text().strip(),
                               "mathlib": old["rev"]}
        if not facts.get("mathlib"):
            self.step("pins", {"rc": 1, "seconds": 0, "tail": ["the release's Mathlib rev is unknown"]})
            self.record["outcome"] = "setup-failed"
            self.save()
            return False
        (proj / "lean-toolchain").write_text(facts["lean"] + "\n")
        path.write_text(write_require(path.read_text(), "mathlib", facts["mathlib"], lean))
        self.step("pins", {"seconds": 0, "files": [path.name, "lean-toolchain"]})
        env = self.env()
        if not self.step("lake update", sh(["lake", "update", "mathlib"], proj, self.log, env)):
            self.record["outcome"] = "setup-failed"
            self.save()
            return False
        sh(["git", "-C", str(tree), "add", "-A"], tree, self.log)
        if not git(tree, "status", "--porcelain"):
            # Already on the release's Lean and Mathlib (its own bump merged, elliptic-curve PR 2 on
            # 2026-12-18; scheduled run 50716333242 then stopped here on an empty commit): nothing to
            # commit, build or repair. Its current commit is what the target requires (move_dependency).
            self.record["bump_commit"] = git(tree, "rev-parse", "HEAD")
            self.record["outcome"] = "up-to-date"
            self.step("commit", {"seconds": 0, "result": "nothing to commit: already on the release's Lean and Mathlib"})
            self.save()
            return True
        msg = (f"Bump Lean and Mathlib for Aeneas {tag}\n\n{self.record['from']['lean']} → {facts['lean']}, "
               f"Mathlib {old['rev']} → {facts['mathlib']} (what Aeneas {tag} requires).\n"
               "Made by self-healing-fv (shfv bump).")
        if not self.step("commit", sh(["git", *IDENTITY, "-C", str(tree), "commit", "-q", "-m", msg], tree, self.log)):
            return False
        self.record["bump_commit"] = git(tree, "rev-parse", "HEAD")
        self.step("cache", sh(["lake", "exe", "cache", "get"], proj, self.log, env))
        r = sh(["lake", "build", *self.cfg["lean"].get("build_targets", [])], proj, self.log, env, errors=True)
        self.record["build"] = {"ok": r["rc"] == 0, "seconds": r["seconds"]}
        self.step("build", {**r, "build_rc": r["rc"], "rc": 0})
        self.record["outcome"] = "built" if r["rc"] == 0 else "broken"
        self.save()
        return True

    def dependencies(self, proj: Path, facts: dict, updated: bool) -> bool:
        """After `lake update aeneas`: record the packages still on another Lean (`lagging`). False, with
        the outcome `dependency-behind`, when Mathlib is behind, or when the update failed and some
        package is: the bump cannot build until those move first, and it is not about Aeneas. Only
        trusted once the manifest has the new Aeneas (a failed resolution may leave the old one)."""
        try:
            manifest = json.loads((proj / "lake-manifest.json").read_text())
        except (OSError, ValueError):
            return True
        aeneas = next((p for p in manifest.get("packages", []) if p["name"] == "aeneas"), {})
        if not (aeneas.get("rev") or "").startswith(facts["commit"][:7]) and aeneas.get("inputRev") != facts["tag"]:
            return True
        pkgs = proj / manifest.get("packagesDir", ".lake/packages")
        toolchains = {}
        for p in manifest.get("packages", []):
            # The manifest quotes names that are not identifiers (`«curve25519-dalek»`); the directory does not.
            f = pkgs / p["name"].strip("«»") / (p.get("subDir") or "") / "lean-toolchain"
            toolchains[p["name"]] = f.read_text().strip() if f.is_file() else None
        lag = lagging(manifest, toolchains, facts["lean"])
        if not (lag["direct"] or lag["inherited"]):
            return True
        self.record["dependencies"] = lag
        self.save()
        if lag["mathlib"] or not updated:
            self.record["outcome"] = "dependency-behind"
            self.save()
            return False
        return True

    def repair(self, work: Path, runs: Path, per_run_usd: float | None, extra: list[str],
               access: dict | None = None) -> dict | None:
        """`shfv repair` on base → bump commit, with a copy of the target config at this run's thread count.
        With `access` {"auth": "api-key" or "wif", "env": …}, the repair runs with that `--auth` and is
        the only step that gets `env`: the adapter's key, or its WIF variables (the token file this
        process keeps fresh), never the credential that mints GitHub tokens."""
        cfg_text = (ROOT / "targets" / f"{self.target}.toml").read_text()
        cfg_text = re.sub(r"(?m)^lean_num_threads\s*=.*$", f"lean_num_threads = {self.threads}", cfg_text)
        cfg_copy = self.out / f"{self.target}.toml"
        cfg_copy.write_text(cfg_text)
        tag = self.record["to"]["tag"]
        args = [sys.executable, "-m", "shfv.cli", "repair", "--target", self.target, "--config", str(cfg_copy),
                "--repo", str(self.clone), "--base", self.base, "--head", self.record["bump_commit"],
                "--title", (f"Bump Lean and Mathlib for Aeneas {tag}" if self.record.get("library") else
                            f"Bump Aeneas to {tag}"), "--work", str(work), "--runs", str(runs), *extra]
        if per_run_usd is not None:
            args += ["--per-run-usd", str(per_run_usd)]
        env = self.env()
        if access:
            args += ["--auth", access["auth"]]
            env.update(access["env"])
        r = sh(args, ROOT, self.log, env, timeout=6 * 3600)
        case = f"{self.target}-live-{self.record['bump_commit'][:8]}"
        report = runs / case / "latest" / "report.json"
        r["report"] = str(report) if report.exists() else None
        self.step("repair", r)
        if not report.exists():
            return None
        rep = json.loads(report.read_text())
        self.record["repair"] = {"report": str(report), "verdict": rep.get("verdict"),
                                 "cost_usd": (rep.get("totals") or {}).get("cost_usd"),
                                 "wall_seconds": (rep.get("totals") or {}).get("wall_seconds")}
        if rep.get("delivery_diff") and rep.get("verdict") in ("accepted", "partially-accepted"):
            patch = self.out / "repair.patch"
            patch.write_text(rep["delivery_diff"])
            tree = Path(self.record["tree"])
            where_ = ["--directory", self.lean_root] if self.lean_root else []
            a = sh(["git", "-C", str(tree), "apply", *where_, str(patch)], tree, self.log)
            if self.step("apply repairs", a):
                fixed = [e["theorem"] for e in rep.get("repairs", []) if e.get("outcome") == "repaired"]
                sh(["git", "-C", str(tree), "add", "-A"], tree, self.log)
                c = sh(["git", *IDENTITY, "-C", str(tree), "commit", "-q", "-m",
                        f"Repair {plural(len(fixed), 'proof')} broken by the Aeneas bump\n\n"
                        "Accepted by the self-healing-fv gate: no statement changed, no new axiom or sorry, "
                        "clean rebuild, kernel re-check."], tree, self.log)
                if self.step("commit repairs", c):
                    self.record["repair_commit"] = git(tree, "rev-parse", "HEAD")
        self.save()
        return rep


# ---------------------------------------------------------------- classification and rendering (pure)

def classify(rec: dict, rep: dict | None) -> str:
    """A rule-based first guess at what kind of Aeneas change broke the target (advisory: no gate,
    no model, and a human reads the range). Extraction that no longer runs, or extracted code that no
    longer type-checks, is first suspected as a regression; generated definitions that change under
    the statements are a change in what Aeneas emits; broken proofs alone are a library change."""
    if rec.get("outcome") == "up-to-date":
        return "up to date"
    if rec.get("outcome") == "extraction-failed":
        return "likely regression: extraction failed"
    if rec.get("outcome") == "setup-failed":
        why = f": {code(rec['setup_error'], 60)}" if rec.get("setup_error") else ""
        return f"setup failed, not about Aeneas{why}"
    if rec.get("outcome") == "dependency-behind":
        lag = rec.get("dependencies") or {}
        held = [m["package"] for m in rec.get("moved", []) if not m.get("ok")] or \
            [d["name"] for d in lag.get("direct", [])]
        names = ", ".join(f"`{n}`" for n in held) or "inherited packages"
        return f"blocked on dependencies still on the old Lean ({names}), not about Aeneas"
    if rec.get("outcome") == "built" or (rep or {}).get("verdict") == "no-break":
        # Only warnings the repo's CI fails on, none of them in a proof (`ci_fails_on_warnings`).
        return "no break, but the repo's CI fails on its warnings" if (rep or {}).get("ci_warnings") else "no break"
    esc = [e.get("outcome") for e in (rep or {}).get("escalations", [])]
    if "extraction-setup" in esc:
        return "likely regression: extracted code does not build"
    stmts = [e for e in (rep or {}).get("escalations", []) if e.get("outcome") == "statement-must-change"]
    if stmts and all(e.get("copy_of") for e in stmts):
        # Only repo-local copies of upstream code broke (SPQR's HeaderLinter/, 2026-12-10): a re-copy, not a judgment.
        return "toolchain change: a repo-local copy of upstream code needs re-copying"
    if stmts:
        # The pipeline records which changed extracted definitions each broken statement uses (S2).
        if any(e.get("extraction_change") for e in stmts):
            return "extraction output changed: statements need a human"
        return "toolchain change (Lean, Mathlib or the Aeneas library): statements need a human"
    if rep is None:
        return "not repaired yet"
    return "intended change: proofs only"


def left_items(rep: dict | None) -> list[dict]:
    """Everything the bump PR leaves for a human: escalations and unrepaired proofs, each with a label."""
    if not rep:
        return []
    # A repo-local copy of upstream code (`[[copies]]` in the target config) is re-copied, not judged.
    out = [{**i, "label": "upstream-copy" if i.get("copy_of") else LEFT_LABEL.get(i["outcome"], i["outcome"])}
           for i in human_items(rep)]
    for e in rep.get("repairs", []):
        if e.get("outcome") == "repaired":
            continue
        lab = e.get("outcome") or "proof-hard"
        lab = lab if lab in ("blocked-on", "gate-rejected", "gate-unavailable", "infrastructure-failure") else "proof-hard"
        out.append({"name": e["theorem"], "file": e.get("file"), "line": e.get("line"), "label": lab,
                    # Repair entries carry the pipeline's reason, not Lean's message (that is in the report).
                    "lean": e.get("reason") or "",
                    "blocked_by": e.get("blocked_by") or []})
    # Warnings the target's CI fails on and the bot's patch leaves (outside proofs, or not repaired).
    for w in rep.get("ci_warnings") or []:
        out.append({"name": w.get("decl") or os.path.basename(w.get("file") or ""), "file": w.get("file"),
                    "line": w.get("line"), "label": "ci-warning", "lean": (w.get("msg") or "").split("\n", 1)[0]})
    return out


def build_failures(rec: dict) -> dict | None:
    """What a failed build broke, from its log tail, when no repair ran to say so ([bump] repair =
    false, dalek 2026-12-16): Lake's list of failed modules and Lean's first errors. None if the build
    passed or a report exists."""
    if (rec.get("build") or {}).get("ok", True):
        return None
    step = next((s for s in rec.get("steps", []) if s["step"] == "build"), {})
    tail = step.get("tail") or []
    modules, errors, listing = [], [], False
    for line in tail:
        if line.startswith("Some required targets logged failures"):
            listing = True
        elif listing and line.startswith("- "):
            modules.append(line[2:].strip())
        else:
            listing = False
            if line.startswith("error: ") and line != "error: build failed":
                errors.append(line.removeprefix("error: "))
    if step.get("errors") is not None:  # every error line of the build, not only the tail's
        errors = [e.removeprefix("error: ") for e in step["errors"]]
    return {"modules": modules, "errors": errors}


def shortrev(rev: str | None) -> str:
    """A rev for a table: a commit to 7 characters, a tag as it is."""
    return (rev or "?")[:7] if re.fullmatch(r"[0-9a-f]{40}", rev or "") else (rev or "?")


def short_tag(tag: str | None) -> str:
    return (tag_commit(tag or "") or (tag or "?"))[:7]


def cell(rec: dict, rep: dict | None) -> dict:
    """One repo's row of the tracking table, as plain values (the table is built from these)."""
    to, frm = rec.get("to") or {}, rec.get("from") or {}
    steps = {s["step"]: s for s in rec.get("steps", [])}
    ext = steps.get("extract")
    if rec.get("outcome") == "up-to-date":
        extraction = "–"
    elif ext is None:
        extraction = "not run" if rec.get("outcome") in ("setup-failed", "dependency-behind") else "–"
    elif not ext["ok"]:
        extraction = "❌ failed"
    else:
        n = len((rec.get("extraction") or {}).get("extracted_changed", []))
        extraction = f"✅ ok ({plural(n, 'generated file')} changed)"
    broken = (rep or {}).get("broken") or {}
    n_proofs, n_stmts = len(broken.get("proofs", [])), len(broken.get("statements", []))
    stmt_names = {x if isinstance(x, str) else (x or {}).get("name") for x in broken.get("statements", [])}
    n_defs = sum(1 for e in (rep or {}).get("escalations", []) if e.get("definition") and e["theorem"] in stmt_names)
    detail = [plural(n_proofs, "proof"), plural(n_stmts - n_defs, "statement")] + \
        ([plural(n_defs, "definition")] if n_defs else [])
    # Modules that fail or wait on one that does: what broke in them is not counted yet. SPQR's
    # 2026-12-21 row read "2" with 398 modules unchecked behind its header linter copy.
    if n_unbuilt := len(broken.get("excluded_modules") or []):
        detail.append(f"{plural(n_unbuilt, 'module')} not checked")
    fixed = [e for e in (rep or {}).get("repairs", []) if e.get("outcome") == "repaired"]
    left = left_items(rep)
    labels: dict[str, int] = {}
    for i in left:
        labels[i["label"]] = labels.get(i["label"], 0) + 1
    return {"repo": rec.get("github"), "from": frm.get("tag"), "to": to.get("tag"),
            "commits": (rec.get("range") or {}).get("total"), "range_url": (rec.get("range") or {}).get("url"),
            "lean": (frm.get("lean"), to.get("lean")), "extraction": extraction,
            "broken": n_proofs + n_stmts if rep else (0 if rec.get("outcome") == "built" else None),
            "broken_detail": ", ".join(detail) if rep else "",
            "failed_modules": len((build_failures(rec) or {}).get("modules", [])) if not rep else 0,
            "repaired": len(fixed), "left": labels, "class": classify(rec, rep),
            "cost": ((rep or {}).get("totals") or {}).get("cost_usd")}


def dependency_lines(rec: dict) -> list[str]:
    """What holds the bump back, from `lagging`: the target's own requires on another Lean, which a
    human (or an earlier bump of that library) moves first, and Mathlib if it stayed behind."""
    lag = rec.get("dependencies") or {}
    if not (lag.get("direct") or lag.get("inherited")):
        return []
    new = (lag.get("lean") or "?").split(":")[-1]
    out = [f"Still on another Lean than `{new}` after `lake update aeneas`:", "",
           "| Package | Pinned at | Its Lean | Required by |", "|---|---|---|---|"]
    for d in lag.get("direct", []) + [x for x in lag.get("inherited", []) if x["name"] == "mathlib"]:
        rev = d.get("input_rev") if d.get("input_rev") and not re.fullmatch(r"[0-9a-f]{40}", d["input_rev"]) \
            else (d.get("rev") or "?")[:7]
        by = "this repo" if d in lag.get("direct", []) else "another dependency (Lake keeps the first it resolves)"
        out.append(f"| `{d['name']}` | `{rev}` | `{d['lean'].split(':')[-1]}` | {by} |")
    rest = [x["name"] for x in lag.get("inherited", []) if x["name"] != "mathlib"]
    if rest:
        out += ["", f"Also behind, through them: {names_list(rest, 8)}."]
    if lag.get("direct"):
        out += ["", "Move the packages this repo pins to a release for the new Lean first (a library of the same "
                    "organization gets its own bump), then run the bump again."]
    return out


RUST_FUN = re.compile(r'rust_fun\s*"([^"]+)"')


def rust_fun_changes(patches: list[str]) -> dict:
    """The Rust functions an Aeneas range starts modelling in its Lean library (`added`: a new
    `rust_fun` attribute) or whose model changes (`changed`: a `def`/`opaque` line edited right under
    an unchanged one), from the compare API's patches of `backends/lean/`. Best effort: GitHub leaves
    out the patch of a very large file."""
    added, changed = set(), set()
    for patch in patches:
        lines = (patch or "").splitlines()
        for k, ln in enumerate(lines):
            for name in RUST_FUN.findall(ln):
                if ln.startswith("+"):
                    added.add(name)
                elif any(x[:1] in "+-" and re.search(r"\b(def|opaque|theorem)\b", x) for x in lines[k + 1:k + 3]):
                    changed.add(name)
    return {"added": sorted(added), "changed": sorted(changed - added)}


def now_in_aeneas(proj: Path, trusted: list[str], upstream: dict) -> list[dict]:
    """The repo's trusted models (`[protected] trusted_models`, e.g. FunsExternal.lean) that declare a
    Rust function this Aeneas range starts modelling, or whose Aeneas model changes (`upstream`, from
    rust_fun_changes). Those local copies should go or be checked. SPQR PR 855 (2026-12-17) removed
    `Vec::is_empty` and `core::array::from_fn` (added) and `debug_struct_field2_finish` (changed) by
    hand, while the bot saw only a linter copy. Display only: the bot never edits a trusted model."""
    kind = {n: "added" for n in upstream.get("added", [])} | {n: "changed" for n in upstream.get("changed", [])}
    out = []
    for rel in trusted:
        p = proj / rel
        # An entry ending in `/` protects a directory (dalek's ForHumans/Specs/External/), as in the gate.
        files = sorted(p.rglob("*.lean")) if rel.endswith("/") and p.is_dir() else [p] if p.is_file() else []
        for f in files:
            out += [{"file": str(f.relative_to(proj)), "rust": n, "upstream": kind[n]}
                    for n in RUST_FUN.findall(f.read_text(errors="replace")) if n in kind]
    return out


def scrub(line: str, rec: dict) -> str:
    """A log line without the machine's paths: the bump tree becomes `.`, the home directory `~`."""
    if rec.get("tree"):
        line = line.replace(rec["tree"], ".")
    return line.replace(str(Path.home()), "~")


def links(rec: dict, urls: dict | None) -> str:
    urls = urls or {}
    bits = [f"[{k}]({urls[k]})" for k in ("PR", "branch", "run") if urls.get(k)]
    if not bits and rec.get("branch"):
        bits = [f"`{rec['branch']}` (local)"]
    return " · ".join(bits) or "–"


def issue_comment(runs: list[tuple[dict, dict | None, dict | None]], when: str, run_url: str | None = None) -> str:
    """One comment on the tracking issue for one scheduled run: a stable table, one row per target
    (the same columns every run, so the issue reads as a history), then what is left per target.
    `runs`: (bump record, report or None, {"PR"/"branch"/"run": url}) per target."""
    rows = [cell(rec, rep) for rec, rep, _ in runs]
    tos = sorted({r["to"] for r in rows if r["to"]})
    head = f"### Aeneas update run, {when}" + (f": to `{tos[0]}`" if len(tos) == 1 else "")
    out = [f"<!-- shfv-aeneas-update run={when} -->", head, "",
           "| Repo | Aeneas | Lean | Extraction | Broken | Repaired | Left for a human | Looks like | Links |",
           "|---|---|---|---|---|---|---|---|---|"]
    for (rec, rep, urls), r in zip(runs, rows):
        name = (r["repo"] or "?").split("/")[-1]
        if rec.get("library"):
            ml = ((rec.get("from") or {}).get("mathlib"), (rec.get("to") or {}).get("mathlib"))
            rng = "library: Mathlib " + " → ".join(f"`{shortrev(x)}`" for x in ml)
        elif r["to"]:
            rng = f"[`{short_tag(r['from'])}…{short_tag(r['to'])}`]({r['range_url']})" if r["range_url"] else \
                f"`{short_tag(r['from'])}…{short_tag(r['to'])}`"
            rng += f" ({plural(r['commits'], 'commit')})" if r["commits"] is not None else ""
        else:
            rng = f"`{short_tag(r['from'])}` (up to date)"
        a, b = r["lean"]
        lean = "–" if not b else (f"`{b.split(':')[-1]}`" if a in (None, b) else f"`{a.split(':')[-1]}` → `{b.split(':')[-1]}`")
        broken = "–" if r["broken"] is None else (f"{r['broken']} ({r['broken_detail']})" if r["broken"] else "0")
        if r["broken"] is None and r.get("failed_modules"):
            broken = f"{plural(r['failed_modules'], 'module')} failed, not repaired"
        left = ", ".join(f"{n} `{k}`" for k, n in sorted(r["left"].items())) or ("0" if r["broken"] is not None else "–")
        out.append(f"| {name} | {rng} | {lean} | {r['extraction']} | {broken} | {r['repaired']} | {left} | "
                   f"{r['class']} | {links(rec, urls)} |")
    for (rec, rep, _), r in zip(runs, rows):
        left = left_items(rep)
        ext = next((s for s in rec.get("steps", []) if s["step"] == "extract" and not s["ok"]), None)
        deps = dependency_lines(rec) if rec.get("outcome") == "dependency-behind" else []
        if not left and not ext and not deps:
            continue
        name = (r["repo"] or "?").split("/")[-1]
        body = list(deps)
        if ext:
            body += [f"Extraction failed (exit {ext['rc']}); the end of its log:", "", "```",
                     *[scrub(ln, rec).replace("```", "'''") for ln in ext["tail"][-15:]], "```"]
        if left:
            body += ["| Declaration | Where | Label | Lean says |", "|---|---|---|---|"]
            body += [f"| `{i['name']}` | `{where(i)}` | `{i['label']}` | {code(i.get('lean') or '')} |" for i in left[:40]]
            if len(left) > 40:
                body.append(f"| … and {len(left) - 40} more, in the PR | | | |")
        out += ["", f"<details><summary>{name}: what is left</summary>", "", *body, "", "</details>"]
    out += ["", "<sub>self-healing-fv, scheduled Aeneas update. One comment per run. Repairs are accepted only by the "
                "model-free gate (no statement changed, no new axiom or `sorry`, clean rebuild, kernel re-check); "
                "\"Looks like\" is a rule-based first guess, not a verdict."
            + (f" [The run]({run_url})." if run_url else "") + "</sub>"]
    return "\n".join(out)


def pr_body(rec: dict, rep: dict | None) -> str:
    """The bump PR's description: what moved, what each step did, what the gate accepted, and exactly
    what is left, with a label and the upstream cause for each."""
    to, frm = rec.get("to") or {}, rec.get("from") or {}
    rng = rec.get("range") or {}
    if rec.get("library"):
        out = [f"Automated Lean and Mathlib update by self-healing-fv, to what Aeneas [`{to.get('tag')}`]({to.get('url')}) "
               "requires, so that the repos that use this library can move to that Aeneas.", "",
               "| | Before | After |", "|---|---|---|",
               f"| Mathlib (the require) | `{shortrev(frm.get('mathlib'))}` | `{shortrev(to.get('mathlib'))}` |"]
    else:
        out = [f"Automated Aeneas update by self-healing-fv: `{frm.get('tag')}` → `{to.get('tag')}`.", "",
               "| | Before | After |", "|---|---|---|",
               f"| Aeneas | `{frm.get('tag')}` | [`{to.get('tag')}`]({to.get('url')}) |",
               f"| Charon (from Aeneas' `charon-pin`) | `{(frm.get('charon_commit') or '?')[:7]}` | `{(to.get('charon_commit') or '?')[:7]}` |"]
    pins = ((rep or {}).get("inputs") or {}).get("pin_changes") or {}
    for k, label in (("lean", "Lean"), ("mathlib", "Mathlib")):
        if k in pins:
            a, b = pins[k]
            fmt = (lambda x: (x or "none").split(":")[-1]) if k == "lean" else (lambda x: (x or "none")[:7])
            if rec.get("library") and k == "mathlib":
                label = "Mathlib (resolved commit)"
            out.append(f"| {label} | `{fmt(a)}` | `{fmt(b)}` |")
    if "lean" not in pins and to.get("lean") and frm.get("lean") != to.get("lean"):
        # No repair ran (the bump stopped early): the Lean change comes from the releases themselves.
        out.append(f"| Lean (from Aeneas) | `{(frm.get('lean') or '?').split(':')[-1]}` | `{to['lean'].split(':')[-1]}` |")
    if rng.get("url"):
        out += ["", f"Aeneas changes: [{plural(rng.get('total') or 0, 'commit')}]({rng['url']})."]
    if moved := rec.get("moved"):
        out += ["", "Dependencies moved first, so that Lake resolves one Lean and one Mathlib:", "",
                "| Package | From | To | How |", "|---|---|---|---|"]
        for m in moved:
            if m.get("how") == "library" and m.get("library_outcome") == "up-to-date":
                how = f"BAIF library (`{m['target']}`), already on the release's Lean and Mathlib: its current commit"
            elif m.get("how") == "library":
                how = (f"BAIF library, bumped first (`{m['target']}`: "
                       + (m.get("library_verdict") or m.get("library_outcome") or "not run") + ")")
                if m.get("local"):
                    how += "; required from the local copy for this run: its own PR merges first"
            else:
                how = "the upstream tag for the new Lean" + (f" ({m['reason']})" if m.get("reason") else "")
            out.append(f"| `{m['package']}` | `{shortrev(m.get('from'))}` | "
                       f"{'`' + shortrev(m.get('to')) + '`' if m.get('ok') else '❌ not moved'} | {how} |")
    out += ["", "| Step | Result | Time |", "|---|---|---|"]
    for s in rec.get("steps", []):
        res = "ok" if s["ok"] else f"failed (exit {s.get('rc')})"
        if s["step"] == "build":
            res = "ok" if (rec.get("build") or {}).get("ok") else "proofs broken"
        what = f" `{s['cmd']}`" if s["step"] in ("install", "extract") and s.get("cmd") else ""
        out.append(f"| {s['step']}{what} | {res} | {s.get('seconds', 0)} s |")
    c = cell(rec, rep)
    out += ["", f"**Looks like:** {c['class']} (rule-based first guess)."]
    if deps := dependency_lines(rec):
        out += ["", *deps]
    if dup := rec.get("now_in_aeneas"):
        files = " and ".join(f"`{x}`" for x in sorted({d["file"] for d in dup}))
        new = [d["rust"] for d in dup if d.get("upstream") == "added"]
        chg = [d["rust"] for d in dup if d.get("upstream") == "changed"]
        bits = []
        if new:
            bits.append(f"this Aeneas range starts modelling {names_list(new, 8)}, so the local "
                        f"cop{'ies' if len(new) != 1 else 'y'} in {files} should go")
        if chg:
            bits.append(f"it changes its model of {names_list(chg, 8)}, which {files} also declare"
                        f"{'s' if ' and ' not in files else ''}: check the local cop{'ies' if len(chg) != 1 else 'y'}")
        out += ["", "**Trusted models to update** (the bot never edits them): " + "; ".join(bits)
                + ". Proofs that used the local copies may need the Aeneas specs."]
    if rep:
        fixed = [e["theorem"] for e in rep.get("repairs", []) if e.get("outcome") == "repaired"]
        if fixed:
            out += ["", f"**Repaired by the bot ({len(fixed)}), accepted by the gate:** {names_list(fixed, 12)}. "
                        "They are the second commit; the gate checked that no statement changed, no axiom or "
                        "`sorry` was added, the project rebuilt clean and the kernel re-checked the proofs."]
        left = left_items(rep)
        if left:
            cause = f"Aeneas `{short_tag(frm.get('tag'))}…{short_tag(to.get('tag'))}`"
            moved = []
            if "lean" in pins:
                moved.append("Lean " + "→".join((x or "none").split(":")[-1] for x in pins["lean"]))
            if "mathlib" in pins:
                moved.append("Mathlib " + "→".join(f"`{(x or 'none')[:7]}`" for x in pins["mathlib"]))
            if moved:
                cause += " with " + " and ".join(moved)
            out += ["", f"**Left for a human ({len(left)}).** CI stays red until these are fixed. Upstream cause for "
                        f"each: {cause}.", "",
                    "| Declaration | Where | Label | Lean says |", "|---|---|---|---|"]
            out += [f"| `{i['name']}` | `{i.get('file') or '?'}{':' + str(i['line']) if i.get('line') else ''}` | "
                    f"`{i['label']}` | {code(i.get('lean') or '')} |" for i in left[:60]]
            # What is still hidden behind them: modules that cannot be built yet, so their breaks show
            # only after these are fixed (SPQR, 2026-12-10: 392 modules behind one linter copy).
            waits = max([(i.get("waiting") or {}).get("modules_n", 0) for i in left] or [0])
            audit = rep.get("audit") or {}
            if waits or audit.get("complete") is False:
                bits = [f"{plural(waits, 'module')} cannot be built until these are fixed"] if waits else []
                if audit.get("not_compared_n"):
                    bits.append(f"the gate could not compare {plural(audit['not_compared_n'], 'declaration')} there")
                out += ["", f"**Not checked yet:** {'; '.join(bits) or 'part of the project could not be built'}. "
                            "What else the update breaks there shows only after that, so this list may grow."]
            for i in left:
                if i["label"] == "upstream-copy" and (advice := copy_advice(i)):
                    out += ["", f"`upstream-copy` `{i['name']}`: {advice}"]
            labels = sorted({i["label"] for i in left})
            out += ["", "Labels for this PR: " + ", ".join(f"`{x}`" for x in ["aeneas-update", *labels])]
            if "statement-must-change" in labels:
                out += ["", "`statement-must-change`: a statement or definition no longer type-checks, because "
                            + ("Aeneas now emits the generated code it uses differently. " if c["class"].startswith(
                                "extraction output") else "a library it uses changed (no changed generated code "
                               "is involved). ")
                            + "The bot never edits a statement or a definition: a human decides whether the new "
                            "one says the same thing."]
        t = rep.get("totals") or {}
        if t.get("cost_usd") is not None:
            out += ["", f"Model cost: ${t['cost_usd']:.2f} (API-equivalent)."]
    elif rec.get("outcome") == "built":
        out += ["", "Nothing broke: the project builds with the new Aeneas as extracted."]
    elif fails := build_failures(rec):
        out += ["", "**Not repaired** (the bot's repair is off for this repo, `[bump] repair = false`). "
                    + (f"Lake reports {plural(len(fails['modules']), 'module')} failed: "
                       + ", ".join(f"`{m}`" for m in fails["modules"][:20]) + "." if fails["modules"]
                       else "The build failed; see the log.")]
        if fails["errors"]:
            out += ["", f"First errors ({min(len(fails['errors']), 8)} of {len(fails['errors'])}):", ""]
            out += [f"- {code(scrub(e, rec), 200)}" for e in fails["errors"][:8]]
    out += ["", "<sub>Made by self-healing-fv (shfv bump). The bot never changes a theorem statement, a "
                "trusted model or the build config by hand; the pins and the extracted code come from the "
                "repo's own install and extract scripts.</sub>"]
    return "\n".join(out)


# ---------------------------------------------------------------- CLI

def main(target: str, clone: Path, base: str, to: str | None, work: Path, out: Path, check: bool,
         no_repair: bool, per_run_usd: float | None, lean_threads: int | None, repair_args: list[str],
         auth: str = "login") -> int:
    from .live import github_api
    # The token is for reading releases only. It leaves the environment before anything runs the
    # target's code or the agent (§3.1: no job holds a write token next to untrusted code).
    token = None
    for k in TOKEN_VARS:
        token = os.environ.pop(k, None) or token
    api = github_api(token)
    # Likewise the model key, the WIF settings and GitHub's token-minting credential: the target's
    # install and extract scripts never see them (§9.3, shfv/wif.py). Which key and which WIF
    # variables are the target's adapter's; the libraries bumped first are repaired with the same access.
    from .agents import ADAPTERS
    with open(ROOT / "targets" / f"{target}.toml", "rb") as f:
        adapter = tomllib.load(f).get("agent", {}).get("adapter", "claude-code")
    cls = ADAPTERS[adapter]
    api_key = os.environ.pop(cls.api_key_env, None)
    taken = wif.take_from_env(getattr(cls, "keyless", None))
    if auth == "api-key" and not api_key and not check:
        raise SystemExit(f"--auth api-key needs {cls.api_key_env} in the environment (the {adapter} adapter's key)")
    b = Bump(target, clone.expanduser(), base, work.expanduser(), out.expanduser(), lean_threads)
    facts = b.detect(api, to)
    if facts is None or check:
        print(json.dumps({k: b.record.get(k) for k in ("from", "to", "range")}, indent=1))
        return 0
    b.api = api
    # The repairs' model access, decided once for the run: the key, or WIF with this process keeping
    # the token file fresh for every repair below (each `shfv repair` gets the file, not the credential).
    access = {"auth": "api-key", "env": {cls.api_key_env: api_key}} if auth == "api-key" else None
    if auth in ("wif", "auto") and "--no-agent" not in repair_args:
        try:
            mode, w, k = wif.resolve(auth, getattr(cls, "keyless", None), taken, api_key)
        except wif.WifError as e:
            raise SystemExit(f"--auth {auth} ({adapter}): {e}")
        if w:
            atexit.register(w.stop)
        access = {"auth": mode, "env": w.agent_env() if w else {cls.api_key_env: k}}
    rows = []
    # BAIF libraries this target requires go first, each bumped and repaired in its own clone
    # (`[[bump.dependencies]]` with `target`); the target then requires the library's local commit.
    # A library is repaired even with --no-repair (which stops the target after its build): the
    # target cannot build at all until its library does.
    for d in b.cfg["bump"].get("dependencies", []):
        if d.get("target"):
            lib = library(d["target"], b.work, b.out / "deps" / d["target"], lean_threads)
            lib_rep = None
            if lib.bump_library(facts) and lib.record.get("outcome") == "broken":
                lib_rep = lib.repair(work.expanduser(), lib.out / "runs", per_run_usd, repair_args, access)
            (lib.out / "pr-body.md").write_text(pr_body(lib.record, lib_rep) + "\n")
            lib.record["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            lib.save()
            b.libraries[d["package"]] = lib
            rows.append((lib.record, lib_rep, None))
    rep = None
    if b.bump(facts) and b.record.get("outcome") == "broken" and not no_repair:
        rep = b.repair(work.expanduser(), out.expanduser() / "runs", per_run_usd, repair_args, access)
    (b.out / "pr-body.md").write_text(pr_body(b.record, rep) + "\n")
    when = b.record["started_at"][:16].replace("T", " ") + " UTC"
    (b.out / "issue-comment.md").write_text(issue_comment([*rows, (b.record, rep, None)], when) + "\n")
    b.record["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    b.save()
    print(b.out / "pr-body.md")
    return 0 if b.record.get("outcome") in ("built", "broken", "up-to-date") else 1


def library(target: str, work: Path, out: Path, lean_threads: int | None) -> Bump:
    """A fresh clone of a BAIF library's default branch (a throwaway, under `work`), and its Bump."""
    with open(ROOT / "targets" / f"{target}.toml", "rb") as f:
        cfg = tomllib.load(f)
    if not cfg.get("bump", {}).get("library"):
        raise SystemExit(f"targets/{target}.toml: a dependency bumped first needs [bump] library = true")
    clone = work / f"lib-{target}"
    if clone.exists():
        import shutil
        shutil.rmtree(clone)
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--quiet", f"https://github.com/{cfg['bump'].get('repo', cfg['github'])}",
                    str(clone)], check=True)
    return Bump(target, clone, "HEAD", work, out, lean_threads)


def local_report(record: Path, recorded: str | None) -> Path | None:
    """The repair report of a bump.json: at its recorded path, else at the same `runs/...` path next to
    the record, which is where the workflow's artifact keeps it when another job renders the comment
    (the recorded path is the bump job's runner). None when neither exists."""
    if not recorded:
        return None
    if Path(recorded).exists():
        return Path(recorded)
    if "/runs/" in recorded:
        moved = record.parent / "runs" / recorded.rsplit("/runs/", 1)[1]
        if moved.exists():
            return moved
    return None


def comment_main(records: list[Path], when: str | None, run_url: str | None, pr: bool = False) -> int:
    """The tracking-issue comment for several targets' bump.json files (one scheduled run); with `pr`,
    the PR body of each instead. Re-rendering needs no rebuild: the record and the report hold it all."""
    runs = []
    for p in records:
        rec = json.loads(p.read_text())
        rep_file = local_report(p, (rec.get("repair") or {}).get("report"))
        rep = json.loads(rep_file.read_text()) if rep_file else None
        runs.append((rec, rep, rec.get("urls")))
    if pr:
        print("\n\n".join(pr_body(rec, rep) for rec, rep, _ in runs))
        return 0
    print(issue_comment(runs, when or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), run_url))
    return 0
