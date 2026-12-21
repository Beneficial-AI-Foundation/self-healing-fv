"""Context for the report that the run record alone does not carry, read from the case's workspace:
which Lake dependency an error is in, what waits on an escalated statement, and whether an escalated
file is a protected one (DESIGN.md §5.4). Display only: nothing here changes an outcome or a verdict.

The pipeline calls `enrich` at the end of a run, and `shfv render` calls it again, so a run recorded
before these fields existed re-renders with them while its workspace is still there. Every step is
best effort: a missing workspace, snapshot or manifest leaves the record as it was.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from .modpaths import is_module_file

ROOT = Path(__file__).resolve().parents[1]
WAITING_SHOWN = 20  # direct users and blocked modules kept per escalation; the counts are complete


def target_config(rep: dict, current: bool = False) -> dict | None:
    """The target config a run used (its recorded path, else targets/<repo>.toml), or None. `current`:
    this repo's targets/<repo>.toml first, for hints added after the run (`[[copies]]`)."""
    recorded = Path((rep.get("config") or {}).get("path") or "")
    name = (rep.get("case_id") or "").split("/")[0]
    paths = [recorded if recorded.is_absolute() else ROOT / recorded, ROOT / "targets" / f"{name}.toml"]
    for p in (paths[::-1] if current else paths):
        if str(p) and p.is_file() and p.suffix == ".toml":
            try:
                with open(p, "rb") as f:
                    return tomllib.load(f)
            except (OSError, tomllib.TOMLDecodeError):
                continue
    return None


def project_path(rep: dict, path: str | None) -> str | None:
    """A path relative to the Lake project. Replay records name files relative to the repo, and some
    reached the run record that way (the live `other_errors`, the extraction-setup escalations)."""
    root = ((rep.get("inputs") or {}).get("repo_lean_root") or "").strip("/")
    if path and root and path.startswith(root + "/"):
        return path[len(root) + 1:]
    return path


def manifest_packages(project: Path) -> list[dict]:
    try:
        return json.loads((project / "lake-manifest.json").read_text()).get("packages") or []
    except (OSError, ValueError):
        return []


def github_blob(url: str | None, rev: str | None, path: str) -> str | None:
    m = re.match(r"^https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url or "")
    if not m or not rev or not re.fullmatch(r"[0-9a-f]{7,40}", rev):
        return None
    return f"https://github.com/{m.group(1)}/blob/{rev}/{path}"


def locate(rep: dict, project: Path) -> None:
    """Give each error outside proofs (and each escalation) a project-relative `file`; for a file that
    is not the project's own but a Lake dependency's (Lake prints those relative to the package),
    add `package`: its name, path in the package, pinned commit and, on GitHub, a link."""
    other = (rep.get("live_analysis") or {}).get("other_errors") or []
    for e in other + (rep.get("escalations") or []):
        e["file"] = project_path(rep, e.get("file"))
    if not project.is_dir():
        return
    packages = manifest_packages(project)
    for e in other:
        f = e.get("file")
        if not f or e.get("package") or (project / f).is_file():
            continue
        for p in packages:
            sub = (p.get("subDir") or "").strip("/")
            pkg_dir = project / ".lake" / "packages" / p.get("name", "") / sub
            if p.get("name") and (pkg_dir / f).is_file():
                path = f"{sub}/{f}" if sub else f
                e["package"] = {"name": p["name"], "path": f, "rev": p.get("rev"),
                                "url": github_blob(p.get("url"), p.get("rev"), path)}
                break


def _module_file(module: str, sources: dict) -> str | None:
    return next((f for f in sources if is_module_file(f, module)), None)


def waiting(rep: dict, base: dict, broken: dict) -> None:
    """For each escalated statement or definition, what waits on it (`waiting`): the modules that
    cannot be built until it is fixed (when it is the only failing module, every blocked one), how many
    declarations of the base use it, and those whose source names it (`direct`), e.g. `negate_spec`
    and `sub_spec` for dalek PR 933's `SIXTEEN_P_spec`. From the base snapshot (`uses`, ranges,
    sources) and the stubbed broken state's module statuses."""
    escal = [e for e in rep.get("escalations") or [] if e.get("outcome") == "statement-must-change"]
    recs, sources = base.get("records") or {}, base.get("sources") or {}
    status = broken.get("modules") or {}
    if not escal or not recs:
        return
    failed = sorted(m for m, s in status.items() if s == "failed")
    blocked = sorted(m for m, s in status.items() if s == "blocked")
    for e in escal:
        name = e["theorem"]
        users = sorted(n for n, r in recs.items() if name in (r.get("uses") or []) and n != name)
        short = name.rsplit(".", 1)[-1]
        mention = re.compile(r"(?<![\w.'])(?:[\w.'«»]+\.)?" + re.escape(short) + r"(?![\w'])")
        direct = []
        for n in users:
            r = recs[n]
            f, rg = _module_file(r.get("module") or "", sources), r.get("range")
            if f and rg and any(mention.search(line) for line in sources[f].splitlines()[rg[0] - 1:rg[2]]):
                direct.append(n)
        mine = [m for m in failed if (f := _module_file(m, sources)) and f == e.get("file")]
        mods = blocked if mine and len(failed) == 1 else []
        e["waiting"] = {"users_n": len(users), "direct": direct[:WAITING_SHOWN], "direct_n": len(direct),
                        "modules": mods[:WAITING_SHOWN], "modules_n": len(mods), "failed_modules_n": len(failed)}


def protected_kind(cfg: dict, path: str) -> str | None:
    """Which `[protected]` list a project-relative path is in (entries ending in "/" are directories);
    as gates/snapshot.protected, which the pipeline does not import."""
    for kind in ("extracted", "trusted_models", "build_config"):
        for p in (cfg.get("protected") or {}).get(kind, []):
            if path == p or (p.endswith("/") and path.startswith(p)):
                return kind
    return None


def _raw(url: str, timeout: float = 20) -> str | None:
    """A GitHub file's text from its blob URL, or None (best effort: display only)."""
    import urllib.request
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)$", url or "")
    if not m:
        return None
    try:
        with urllib.request.urlopen(f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}", timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return None


def upstream_change(line: str, old: str, new: str) -> dict | None:
    """How upstream changed the call on a copy's failing `line`, between the old and the new upstream
    file: the old and new upstream lines that use the same function, when they differ. SPQR's header
    linter copy failed at `directoryDependencyCheck mainModule`; upstream's new line is
    `directoryDependencyCheck srcDir mainModule`, and the fix (SPQR PR 855) was that one argument, not
    a re-copy. None when there is no single such pair."""
    names = [n for n in re.findall(r"[A-Za-z_][\w.']*", line) if "." in n or n[0].islower()]
    for n in sorted(set(names), key=len, reverse=True):
        short = n.split(".")[-1]
        if len(short) < 6:
            continue
        a = [ln.strip() for ln in old.splitlines() if re.search(rf"\b{re.escape(short)}\b", ln)]
        b = [ln.strip() for ln in new.splitlines() if re.search(rf"\b{re.escape(short)}\b", ln)]
        if len(a) == 1 and len(b) == 1 and a != b:
            return {"name": short, "old": a[0], "new": b[0]}
    return None


def protected_files(rep: dict, cfg: dict, copies: list[dict] | None = None,
                    project: Path | None = None) -> None:
    """Mark escalations in protected files (`protected`: the list), and give those the target config
    names as repo-local copies of upstream code (`[[copies]]`) a `copy_of`: what it copies and a
    link to the upstream file at the pin the change moved to (SPQR's `HeaderLinter/`, a copy of
    Mathlib's header linter; Dana's decision, 2026-12-07). The bot never edits a protected file."""
    pins = (rep.get("inputs") or {}).get("pin_changes") or {}
    for e in rep.get("escalations") or []:
        f = e.get("file")
        if not f or e.get("outcome") == "extraction-setup":
            continue
        kind = protected_kind(cfg, f)
        if not kind:
            continue
        e["protected"] = kind
        for c in (cfg.get("copies") if copies is None else copies) or []:
            p = c.get("path", "")
            if not p or not (f == p or (p.endswith("/") and f.startswith(p))):
                continue
            rev = (pins.get(c.get("package") or "") or [None, None])[1]
            e["copy_of"] = {"path": p, "upstream": c.get("upstream"), "package": c.get("package"), "rev": rev,
                            "url": c["url"].replace("{rev}", rev) if c.get("url") and rev else None,
                            "note": c.get("note")}
            old_rev = (pins.get(c.get("package") or "") or [None, None])[0]
            if project is not None and e.get("line") and c.get("url") and rev and old_rev:
                try:
                    line = (project / f).read_text(errors="replace").splitlines()[int(e["line"]) - 1]
                except (OSError, IndexError, ValueError):
                    line = ""
                old, new = _raw(c["url"].replace("{rev}", old_rev)), _raw(e["copy_of"]["url"])
                if line and old and new and (ch := upstream_change(line, old, new)):
                    e["copy_of"]["upstream_change"] = ch
            break


def enrich(rep: dict, case_dir: Path, cfg: dict | None = None) -> dict:
    """All of the above, from the case's workspace; returns `rep`, changed in place."""
    cfg = cfg if cfg is not None else target_config(rep)
    wp = ((cfg or {}).get("lean") or {}).get("workspace_project", "")
    project = case_dir / "broken" / wp if wp else case_dir / "broken"
    locate(rep, project)
    if not rep.get("toolchain") and (project / "lean-toolchain").is_file():
        # Extraction-setup runs before 2026-12-07 read it from the workspace, not the Lake project.
        rep["toolchain"] = (project / "lean-toolchain").read_text().strip()
    snaps = case_dir / "snapshots"
    try:
        if (snaps / "B.json").is_file() and (snaps / "K.json").is_file():
            waiting(rep, json.loads((snaps / "B.json").read_text()), json.loads((snaps / "K.json").read_text()))
    except (OSError, ValueError):
        pass
    if cfg:
        # Copies are display hints: the current config's, if it names any, else the run's.
        protected_files(rep, cfg, (target_config(rep, current=True) or {}).get("copies") or cfg.get("copies"), project)
    return rep
