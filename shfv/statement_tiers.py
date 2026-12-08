"""Statement tiers: how closely a reviewer needs to read each statement change the audit lists
(DESIGN.md §4.7, decided 2026-12-08). Display only. The audit and its outcome are unchanged: every
change is still listed and still counts. This only sorts the list so the few that need reading are
not buried. Nothing here is trusted, and the gate never sees it.

A Mathlib bump can change the fingerprint of hundreds of statements that print exactly as before:
elliptic-curve's Lean 4.35 → 4.36 bump changed 221, because Mathlib now builds `Polynomial`'s ring
structure through `AddMonoidAlgebra`, so the hidden instance arguments of each statement changed.
Each statement change gets one of three tiers:

  - `read`: it prints differently; or it differs in more than which upstream instance supplies an
    operation; or a constant that differs is the project's own or another dependency's; or the
    statement's text was edited (anything before its proof's `:=`). The default, and what any
    missing or unreadable input gives.
  - `skim`: it prints the same and differs only in instances Lean, Std, Batteries or Mathlib
    register (`instance_change`), but something else in the change could have altered which
    instance Lean picks, named in `tier_reasons`: no Lean or dependency upgrade to explain it, the
    extracted code changed, project text outside the declarations changed, a declaration was
    edited beyond its proof, the project has its own metaprograms and its sources changed, its own
    proof was edited, or the declaration moved in its file.
  - `spot-check`: it prints the same and differs only in those instances, Lean or a dependency
    was upgraded, and nothing in the project changed that could alter the choice.

The evidence comes from `shfv/lean/InstanceView.lean`, run on the same built trees the audit's
snapshots read, right after them (before any agent edits): the statement's fingerprint with
instance arguments erased (`canon_noinst`) and its constants with their modules (`type_consts`).
Its `canon` must equal the snapshot's, so both read the same elaborated statement. The rules are the
ones the gate reviews of 2026-12-07 asked for (thirteen read-only passes); they moved here from a
gate change that was not merged, so that the gate stays as it is.

This module imports nothing from `gates/` but the subprocess helper (AGENTS.md).
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

from gates import proc  # the bounded-subprocess helper, not gate logic

INSTANCE_VIEW = Path(__file__).resolve().parent / "lean" / "InstanceView.lean"
TIERS = ("read", "skim", "spot-check")
# Where an instance-only difference may come from: upstream libraries, never the project.
UPSTREAM_ROOTS = {"Init", "Std", "Lean", "Batteries", "Mathlib"}


def module_file(mod: str, dirs: dict[str, str] | None = None) -> str:
    """Project-relative source path of a module (as gates/snapshot.py writes it)."""
    d = (dirs or {}).get(mod.split(".")[0])
    return (d + "/" if d else "") + mod.replace(".", "/") + ".lean"


def module_of(path: str, dirs: dict[str, str] | None = None) -> str:
    """Module name of a project-relative source path (the inverse of module_file)."""
    for root, d in (dirs or {}).items():
        rest = path.removeprefix(d + "/")
        if rest != path and (rest == root + ".lean" or rest.startswith(root + "/")):
            path = rest
            break
    return path[:-len(".lean")].replace("/", ".")


# --- What moved upstream ---------------------------------------------------------------------------

def dependencies(tree: Path) -> dict[str, str | None] | None:
    """{package: revision} from the tree's `lake-manifest.json`, None as the revision of a package
    that records none (a local path dependency); None if the manifest is missing or malformed (no
    package list, a package without a name, a name twice)."""
    try:
        pkgs = json.loads((tree / "lake-manifest.json").read_text())["packages"]
        if not isinstance(pkgs, list) or not all(isinstance(p, dict) for p in pkgs):
            return None
        out = {}
        for p in pkgs:
            name, rev = p.get("name"), p.get("rev")
            if not (isinstance(name, str) and name) or name in out:
                return None
            out[name] = rev if isinstance(rev, str) and rev else None
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return None


def moved(base: dict, head: dict) -> bool | None:
    """Whether the toolchain or a Lake dependency moved between the two sides: True if the toolchain,
    the set of packages or a revision known on both sides differs; None if nothing known moved but
    something is unknown (a missing manifest, a package with no revision, a toolchain that is not a
    string); False if everything is known and the same."""
    tb, th = base.get("toolchain"), head.get("toolchain")
    if not (isinstance(tb, str) and tb and isinstance(th, str) and th):
        return None
    if tb != th:
        return True
    b, h = base.get("dependencies"), head.get("dependencies")
    if not (isinstance(b, dict) and isinstance(h, dict)):
        return None
    if set(b) != set(h):
        return True
    known = lambda v: isinstance(v, str) and bool(v)
    if any(known(b[k]) and known(h[k]) and b[k] != h[k] for k in b):
        return True
    return None if not all(map(known, (*b.values(), *h.values()))) else False


# --- Reading fingerprints --------------------------------------------------------------------------

CONST_RE = re.compile(r"\(c (\S+) \[")
NAME_RE = re.compile(r"[^\s()\[\],«»]+")
NAT_RE = re.compile(r"[0-9]+")
LEVEL_ATOM_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.']*|[0-9]+")
TAG_RE = re.compile(r"\((b|fv|mv|s|c|a|l|p|z|ln|j|inst)(?=[ )0-9])")


def _level(s: str, i: int) -> int:
    """End of a universe level as Lean prints it (`u`, `0`, `u + 1`, `max (u + 1) v w`, `imax u v`)
    starting at `i`, or -1."""
    def atom(i):
        if s.startswith("(", i):
            j = _level(s, i + 1)
            return j + 1 if j >= 0 and s.startswith(")", j) else -1
        m = LEVEL_ATOM_RE.match(s, i)
        return m.end() if m and m.group() not in ("max", "imax") else -1
    m = LEVEL_ATOM_RE.match(s, i)
    if m and m.group() in ("max", "imax"):
        j, n = m.end(), 0  # Lean prints a nested `max` flat: `max 1 u (imax (u + 1) v)`
        while s.startswith(" ", j) and not s.startswith(" +", j):
            j, n = atom(j + 1), n + 1
            if j < 0:
                return -1
        if n < 2:
            return -1
    else:
        j = atom(i)
        if j < 0:
            return -1
    while s.startswith(" + ", j):
        m = NAT_RE.match(s, j + 3)
        if not m:
            return -1
        j = m.end()
    return j


def _term(s: str, i: int, marker: bool = True) -> int:
    """End of one fingerprint term (`canonDump`, plus `canonNoInst`'s `(inst …)`) starting at `i`,
    or -1. Strings (`ls`) and «quoted» names are not read: their text is not escaped."""
    def name(i):
        m = NAME_RE.match(s, i)
        return m.end() if m else -1
    def nat(i):
        m = NAT_RE.match(s, i)
        return m.end() if m else -1
    def sub(i, n):  # n terms, each after a space
        for _ in range(n):
            if not s.startswith(" ", i):
                return -1
            i = _term(s, i + 1, marker)
            if i < 0:
                return -1
        return i
    def close(i):
        return i + 1 if i >= 0 and s.startswith(")", i) else -1
    m = TAG_RE.match(s, i)
    if not m:
        return -1
    tag, j = m.group(1), m.end()
    if tag == "inst" and not marker:
        return -1
    if tag == "b":
        return close(nat(j))
    if tag == "inst":
        while s.startswith(" ", j):
            k = j + 1
            if s.startswith("(b", k):
                j = close(nat(k + 2))
            elif s.startswith("(fv ", k):
                j = close(name(k + 4))
            elif s.startswith("(ln ", k):
                j = close(nat(k + 4))
            else:
                return -1
            if j < 0:
                return -1
        return close(j)
    if not s.startswith(" ", j):
        return -1
    j += 1
    if tag in ("fv", "mv"):
        return close(name(j))
    if tag == "ln":
        return close(nat(j))
    if tag == "s":
        return close(_level(s, j))
    if tag == "c":
        j = name(j)
        if j < 0 or not s.startswith(" [", j):
            return -1
        j += 2
        if not s.startswith("]", j):
            j = _level(s, j)
            while j >= 0 and s.startswith(", ", j):
                j = _level(s, j + 2)
            if j < 0 or not s.startswith("]", j):
                return -1
        return close(j + 1)
    if tag == "j":
        j = name(j)
        if j < 0 or not s.startswith(" ", j):
            return -1
        j = nat(j + 1)
        return close(-1 if j < 0 else sub(j, 1))
    if tag in ("a", "l", "p"):
        return close(sub(j - 1, 2))
    return close(sub(j - 1, 3))  # z


def well_formed(fp: str, marker: bool = True) -> bool:
    """Whether a fingerprint parses as exactly one term (`_term`): balanced parentheses alone would
    let `()` or `(a)` through. The `(inst …)` marker is allowed only with `marker` (in
    `canon_noinst`; `canonDump` never writes it)."""
    try:
        return _term(fp, 0, marker) == len(fp)
    except RecursionError:
        return False


LEAF_RE = re.compile(r"\(b[0-9]+\)|\(fv [^\s()\[\],«»]+\)|\(ln [0-9]+\)")
J_HEAD_RE = re.compile(r"\(j [^\s()\[\],«»]+ [0-9]+ ")


def _erasure(c: str, i: int, n: str, j: int, arg: bool) -> tuple[int, int] | None:
    """Ends of the terms at `c[i:]` (a `canon`) and `n[j:]` (a `canon_noinst`) if the second is the
    first with some application arguments (`arg`) replaced by `(inst …)` markers, as `canonNoInst`
    writes it; None otherwise."""
    mn, mc = TAG_RE.match(n, j), TAG_RE.match(c, i)
    if not mn or not mc:
        return None
    if mn.group(1) == "inst":
        ie, je = _term(c, i, False), _term(n, j, True)
        if not (arg and ie >= 0 and je >= 0):
            return None
        # What the marker rests on must occur in the argument it replaces, in order and as often:
        # `instLeaves` keeps the argument's order and leaves out only type arguments.
        have = iter(LEAF_RE.findall(c, i, ie))
        need = LEAF_RE.findall(n, j + len("(inst"), je)
        # InstanceView erases a variable (an instance hypothesis), marked as itself, or an
        # application of a constant; nothing else.
        if LEAF_RE.fullmatch(c, i, ie) and not c.startswith("(ln", i):
            return (ie, je) if need == [c[i:ie]] else None
        k = i
        while c.startswith("(a ", k):
            k += 3
        if not c.startswith("(c ", k):
            return None
        return (ie, je) if all(x in have for x in need) else None
    tag = mc.group(1)
    if tag != mn.group(1):
        return None
    if tag in ("a", "l", "p", "z", "j"):
        if tag == "j":
            hc, hn = J_HEAD_RE.match(c, i), J_HEAD_RE.match(n, j)
            if not hc or not hn or hc.group() != hn.group():
                return None
            i, j, kids = hc.end(), hn.end(), [False]
        else:
            i, j = mc.end(), mn.end()
            kids = [False, True] if tag == "a" else [False] * (3 if tag == "z" else 2)
        for k, a in enumerate(kids):
            if tag != "j" or k:
                if not (c.startswith(" ", i) and n.startswith(" ", j)):
                    return None
                i, j = i + 1, j + 1
            e = _erasure(c, i, n, j, a)
            if e is None:
                return None
            i, j = e
        return (i + 1, j + 1) if c.startswith(")", i) and n.startswith(")", j) else None
    ie, je = _term(c, i, False), _term(n, j, True)  # a leaf: the same text
    return (ie, je) if ie >= 0 and je >= 0 and c[i:ie] == n[j:je] else None


def erases(canon: str, noinst: str) -> bool:
    """Whether `noinst` is `canon` with some application arguments erased (`_erasure`): a
    well-formed marker where none can stand, such as `(inst)` alone, is no evidence."""
    try:
        return _erasure(canon, 0, noinst, 0, False) == (len(canon), len(noinst))
    except RecursionError:
        return False


def consts(r: dict) -> dict[str, str] | None:
    """{constant: module} of a record's type (`type_consts`), or None if absent, malformed, listing a
    constant twice, or not exactly the constants its `canon` names (as far as they can be read from
    it: a name with a space in it makes the two differ, which only keeps a change in `read`)."""
    tc, canon = r.get("type_consts"), r.get("canon")
    if not isinstance(tc, list) or not tc or not isinstance(canon, str):
        return None
    out = {}
    for x in tc:
        if not (isinstance(x, list) and len(x) == 2 and all(isinstance(y, str) and y for y in x)) or x[0] in out:
            return None
        out[x[0]] = x[1]
    if set(out) != set(CONST_RE.findall(canon)):
        return None
    return out


def instance_change(r: dict, c: dict, project: set[str]) -> dict | None:
    """The constants that differ, if a statement change (before `r`, after `c`, records with the
    InstanceView fields) differs only in upstream instances: the same kind, printed the same, the
    same fingerprint once instance arguments are erased (and each erasure checked against its own
    `canon`), and every constant that differs declared in Lean, Std, Batteries or Mathlib, outside
    the project. None otherwise, and whenever an input is missing."""
    kind, pp = r.get("kind"), r.get("pp")
    if not (isinstance(kind, str) and kind and kind == c.get("kind")):
        return None
    if not (isinstance(pp, str) and pp and pp == c.get("pp")):
        return None
    nb, nh = r.get("canon_noinst"), c.get("canon_noinst")
    if not isinstance(nb, str) or not nb or nb != nh or not well_formed(nb):
        return None
    if not all(isinstance(x.get("canon"), str) and well_formed(x["canon"], marker=False) for x in (r, c)):
        return None
    if not (erases(r["canon"], nb) and erases(c["canon"], nh)):
        return None
    b, h = consts(r), consts(c)
    if b is None or h is None or not set(CONST_RE.findall(nb)) <= set(b) & set(h):
        return None
    gone, new = sorted(set(b) - set(h)), sorted(set(h) - set(b))
    if not gone and not new:
        return None  # same constants, arranged differently: read it
    roots = {p.split(".")[0] for p in project}
    for n in gone + new:
        m = b.get(n) or h.get(n)
        root = m.split(".")[0]
        if m in project or root in roots or root not in UPSTREAM_ROOTS:
            return None
    return {"removed": gone, "added": new}


# --- Reading the project's text --------------------------------------------------------------------

def fits(lines: list[str], rng) -> bool:
    """Whether `rng` is a Lean range `[start line, start col, end line, end col]` (lines from 1,
    columns in characters) that lies inside `lines` and is not empty."""
    if not (isinstance(rng, list) and len(rng) == 4 and all(type(x) is int for x in rng)):
        return False
    sl, sc, el, ec = rng
    return (1 <= sl <= el <= len(lines) and 0 <= sc <= len(lines[sl - 1]) and 0 <= ec <= len(lines[el - 1])
            and (sl < el or sc < ec))


def decl_text(snap: dict, r: dict | None) -> str | None:
    """The source text of a record's declaration command, cut by its Lean range from the snapshot's
    audited sources; None if any of that is missing, does not fit, or is blank."""
    if not isinstance(r, dict):
        return None
    mod, srcs = r.get("module"), snap.get("sources")
    if not (isinstance(mod, str) and mod and isinstance(srcs, dict)):
        return None
    text = srcs.get(module_file(mod, snap.get("src_dirs")))
    if not isinstance(text, str):
        return None
    lines = text.split("\n")
    if not fits(lines, r.get("range")):
        return None
    sl, sc, el, ec = r["range"]
    seg = lines[sl - 1:el]
    seg[-1] = seg[-1][:ec]  # the end column first: on a one-line range both refer to the same line
    seg[0] = seg[0][sc:]
    out = "\n".join(seg)
    return out if out.strip() else None


def outside_text(snap: dict, keep: set[str]) -> dict[str, list[str]] | None:
    """Each audited source with every declaration command (by its record's range) blanked out, as
    its lines, imports included: the notations, macros, `open`s, `attribute`s, `variable`s, sections
    and options that can change how an unchanged declaration elaborates. Lines a declaration covers
    are left out once blank; every other line is kept as written, blank ones too (a blank line inside
    a string literal is part of it). Each declaration named in `keep` leaves a marker where it
    starts, so moving one into another scope changes the result. A record without a range leaves
    its text in (it can only make the two sides differ); a range that does not fit gives None."""
    srcs = snap.get("sources")
    if not isinstance(srcs, dict):
        return None
    masks, lines_of = {}, {}
    for path, text in srcs.items():
        if not isinstance(text, str):
            return None
        lines_of[path] = text.split("\n")
        masks[path] = [list(line) for line in lines_of[path]]
    starts, touched = [], {path: set() for path in masks}
    for name, r in snap.get("records", {}).items():
        rng, mod = r.get("range"), r.get("module")
        if rng is None or not isinstance(mod, str):
            continue
        path = module_file(mod, snap.get("src_dirs"))
        m = masks.get(path)
        if m is None:
            continue
        if not fits(lines_of[path], rng):
            return None
        sl, sc, el, ec = rng
        for i in range(sl - 1, el):
            lo, hi = (sc if i == sl - 1 else 0), (ec if i == el - 1 else len(m[i]))
            m[i][lo:hi] = [""] * len(m[i][lo:hi])
            touched[path].add(i)
        if name in keep:
            starts.append((path, sl - 1, sc, name))
    for path, i, j, name in starts:
        m = masks[path]
        if j < len(m[i]):
            m[i][j] = f"\x00{name}\x00" + m[i][j]
        else:
            m[i].append(f"\x00{name}\x00")
    out = {}
    for path, m in masks.items():
        lines = ("".join(x) for x in m)
        out[path] = [x for i, x in enumerate(lines) if x.strip() or i not in touched[path]]
    return out


# A declaration whose text differs between the sides is blanked out of the compared context only
# when it is plainly a theorem (a doc comment, attributes from this list, `private`/`protected`,
# then `theorem` or `lemma`): a command macro can emit a declaration and a notation together, and
# Lean gives the declaration the whole invocation's range.
PLAIN_ATTRS = {"simp", "ext", "expose", "no_expose", "nolint", "norm_cast", "push_cast", "elab_as_elim", "grind",
               "step", "progress"}
PLAIN_THEOREM_RE = re.compile(r"(?:/--(?:(?!-/).)*-/\s*)?(?:@\[([^\[\]]*)\]\s*)?(?:(?:private|protected)\s+)*"
                              r"(?:theorem|lemma)\s", re.S)
# Words that declare or run project metaprograms (syntax, macros, elaborators, commands run at
# elaboration). A project with any of them can read its own source positions or emit context from
# a declaration-like command, so its sources must be byte for byte the same.
METAPROGRAM_RE = re.compile(r"(?<![\w#.])(?:syntax|macro|macro_rules|elab|elab_rules|command_elab|term_elab|tactic|"
                            r"declare_syntax_cat|run_cmd|run_elab|run_meta|run_tac|by_elab|initialize|"
                            r"builtin_initialize|simproc|dsimproc|#eval|MetaM|TacticM|TermElabM|CommandElabM|CoreM|"
                            r"getEnv|Lean\.Elab|Lean\.Meta|open\s+Lean|namespace\s+Lean)\b"
                            r"|builtin_|(?<![\w])(?:Elab|Meta|Macro|Parser)\.|Elab\b|MacroM\b")
STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"', re.S)
CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")


def plain_theorem(r: dict, text: str | None) -> bool:
    """Whether a record is a theorem whose declaration text is plainly a theorem command."""
    m = PLAIN_THEOREM_RE.match(text) if isinstance(text, str) else None
    if r.get("kind") != "theorem" or not m:
        return False
    return m.group(1) is None or all(a.split()[:1] and a.split()[0] in PLAIN_ATTRS for a in m.group(1).split(","))


def proof_start(text: str, i: int) -> int:
    """Where the proof's `:=` is in a declaration's text, read from `i`: the first one outside
    brackets, comments, strings and character literals; -1 if there is none."""
    depth, n = 0, len(text)
    while i < n:
        if text.startswith("--", i):
            i = text.find("\n", i)
            if i < 0:
                return -1
        elif text.startswith("/-", i):
            i = text.find("-/", i + 2)
            if i < 0:
                return -1
            i += 2
            continue
        elif text[i] == '"':
            m = STRING_RE.match(text, i)
            if not m:
                return -1
            i = m.end()
            continue
        elif text[i] == "'" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_'!?.")):
            m = CHAR_RE.match(text, i)
            if m:
                i = m.end()
                continue
        elif text[i] in "([{⟨":
            depth += 1
        elif text[i] in ")]}⟩":
            depth -= 1
            if depth < 0:
                return -1
        elif depth == 0 and text.startswith(":=", i):
            return i
        i += 1
    return -1


def proof_edit(r: dict, c: dict, rt: str | None, ct: str | None) -> bool:
    """Whether two versions of a declaration differ only in a theorem's proof: both `plain_theorem`,
    with the same text up to the proof (`proof_start`; universe parameters and binder names are not
    in the statement's fingerprints), and the same statement (printed, and fingerprinted with
    instance arguments erased, each erasure sound). A theorem added, removed or restated changes the
    environment later statements elaborate in (a `simp` lemma, a name a tactic looks up)."""
    if not (plain_theorem(r, rt) and plain_theorem(c, ct)):
        return False
    cut = proof_start(rt, PLAIN_THEOREM_RE.match(rt).end())
    if cut < 0 or not ct.startswith(rt[:cut + 2]):
        return False
    pp, ni = r.get("pp"), r.get("canon_noinst")
    if not all(isinstance(x.get("canon"), str) and well_formed(x["canon"], marker=False) and isinstance(ni, str)
               and erases(x["canon"], ni) for x in (r, c)):
        return False
    return (isinstance(pp, str) and bool(pp) and pp == c.get("pp")
            and isinstance(ni, str) and well_formed(ni) and ni == c.get("canon_noinst"))


def edited(base: dict, head: dict) -> list[str]:
    """Declarations the context comparison blanks out with different text on the two sides, or on
    one side only."""
    out = []
    for name in sorted(set(base.get("records", {})) | set(head.get("records", {}))):
        r, c = base.get("records", {}).get(name), head.get("records", {}).get(name)
        has_r = isinstance(r, dict) and r.get("range") is not None
        has_c = isinstance(c, dict) and c.get("range") is not None
        if not (has_r or has_c):
            continue  # left in the compared text on both sides
        rt = decl_text(base, r) if has_r else None
        if rt is not None and rt == (decl_text(head, c) if has_c else None):
            continue
        out.append(name)
    return out


def not_plain_edits(base: dict, head: dict) -> list[str]:
    """The `edited` declarations that are not a `proof_edit` on both sides."""
    out = []
    for name in edited(base, head):
        r, c = base.get("records", {}).get(name), head.get("records", {}).get(name)
        if not (isinstance(r, dict) and isinstance(c, dict)
                and proof_edit(r, c, decl_text(base, r), decl_text(head, c))):
            out.append(name)
    return out


SHA256_RE = re.compile(r"[0-9a-f]{64}")


def extracted_same(base: dict, head: dict) -> bool | None:
    """Whether both sides hash every extracted module they list (`extracted_sha256`) alike; None if a
    hash is missing. Extracted code is not in the snapshot's `sources`, and a notation there could
    change how a statement elaborates."""
    for s in (base, head):
        ex, h = s.get("extracted_modules"), s.get("extracted_sha256")
        if not (isinstance(ex, list) and isinstance(h, dict) and set(h) == set(ex)
                and all(isinstance(v, str) and SHA256_RE.fullmatch(v) for v in h.values())):
            return None
    return base["extracted_sha256"] == head["extracted_sha256"]


def sources_complete(snap: dict) -> bool:
    """Whether the snapshot carries the source text of every module it audits (`modules`) and every
    record's module is one of those."""
    mods, srcs = snap.get("modules"), snap.get("sources")
    if not (isinstance(mods, dict) and mods and isinstance(srcs, dict)):
        return False
    for m in mods:
        if not (isinstance(m, str) and m and isinstance(srcs.get(module_file(m, snap.get("src_dirs"))), str)):
            return False
    records = snap.get("records")
    return isinstance(records, dict) and all(isinstance(r, dict) and r.get("module") in mods for r in records.values())


def changed_files(base: dict, head: dict, keep: set[str]) -> list[str] | None:
    """The audited sources whose text outside declarations differs (`outside_text`); None if either
    side cannot be read."""
    ob, oh = outside_text(base, keep), outside_text(head, keep)
    if ob is None or oh is None:
        return None
    return sorted(p for p in set(ob) | set(oh) if ob.get(p) != oh.get(p))


def context_reasons(base: dict, head: dict) -> list[str]:
    """Why something in the change other than an upgrade could have altered which instance Lean
    picks for an unchanged statement, one plain phrase each; empty when nothing could. Both sides
    must carry `toolchain`, `dependencies` and `extracted_sha256` (`collect`) besides the snapshot."""
    out = []
    mv = moved(base, head)
    if mv is None:
        out.append("whether Lean or a dependency was upgraded could not be read (a dependency with no recorded "
                   "version, such as a local path)")
    elif not mv:
        out.append("no Lean or dependency upgrade in this change, so a project change caused it")
    if not (sources_complete(base) and sources_complete(head)):
        return out + ["some project sources could not be compared"]
    ex = extracted_same(base, head)
    if ex is None:
        out.append("the extracted code could not be compared")
    elif not ex:
        out.append("the extracted code changed")
    if any(METAPROGRAM_RE.search(t) for s in (base, head) for t in s["sources"].values()):
        if base["sources"] != head["sources"]:
            out.append("the project defines its own macros or elaborators, and its sources changed")
        return out
    bad = not_plain_edits(base, head)
    if bad:
        out.append(f"{len(bad)} declaration(s) were edited beyond their proofs, e.g. `{bad[0]}`")
    files = changed_files(base, head, set(base.get("records", {})) & set(head.get("records", {})))
    if files is None:
        out.append("the project text outside declarations could not be compared")
    elif files:
        out.append("project text outside the declarations (imports, notations, `open`, options, or the order "
                   f"of declarations) changed in {len(files)} file(s), e.g. `{files[0]}`")
    return out


# --- Running InstanceView --------------------------------------------------------------------------

def lake_tree(snap: dict) -> Path | None:
    """The Lake project a snapshot read, if it is still there with the same audited sources."""
    t = snap.get("tree")
    if not isinstance(t, str):
        return None
    tree = Path(t) / (snap.get("workspace_project") or "")
    srcs = snap.get("sources")
    if not (tree.is_dir() and isinstance(srcs, dict)):
        return None
    for path, text in srcs.items():
        f = tree / path
        if not (f.is_file() and f.read_text(errors="replace") == text):
            return None
    return tree


# Modules that each build but cannot be loaded into one environment (gates/snapshot.py, the same
# message): the only failure worth splitting a group for.
IMPORT_CONFLICT_RE = re.compile(r"import .* failed, environment already contains|environment already contains")
# Display only, so bounded: at most this many Lean runs and this many seconds per side, after which
# the statements not yet read stay in `read`. One run (one Mathlib import) took 10–15 s on
# elliptic-curve.
MAX_RUNS = 8
BUDGET_S = 600


def view(tree: Path, modules: list[str], names: list[str], budget_s: float = BUDGET_S,
         max_runs: int = MAX_RUNS) -> dict[str, dict]:
    """InstanceView's records for `names`, importing `modules` from the built `tree`. Modules that
    cannot be loaded together are split in halves, as the snapshot does; any other failure, a group
    that still fails, or running out of runs or time gives no records for what is left (those
    statements stay in `read`)."""
    out: dict[str, dict] = {}
    deadline = time.monotonic() + budget_s
    with tempfile.TemporaryDirectory() as td:
        nf = Path(td) / "names.txt"
        nf.write_text("".join(n + "\n" for n in names))
        todo, runs = [sorted(set(modules))], 0
        while todo and runs < max_runs and (left := deadline - time.monotonic()) > 0:
            group = todo.pop()
            runs += 1
            p = proc.run(["lake", "env", "lean", "--run", str(INSTANCE_VIEW), "--import", ",".join(group),
                          "--names", str(nf)], tree, timeout=left)
            if p.returncode != 0 and not p.timed_out and len(group) > 1 \
                    and IMPORT_CONFLICT_RE.search(p.stderr + p.stdout):
                todo += [group[:len(group) // 2], group[len(group) // 2:]]
                continue
            for line in p.stdout.splitlines():
                if line.startswith("{"):
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and "canon" in r and r.get("name") not in out:
                        out[r["name"]] = r
    return out


def collect(snap: dict, names: list[str]) -> tuple[dict, str | None]:
    """The snapshot with `toolchain`, `dependencies`, `extracted_sha256` read from its tree, and the
    InstanceView fields merged into the records of `names` whose `canon` it reproduces; (snapshot,
    why not) when the tree is gone or changed."""
    tree = lake_tree(snap)
    if tree is None:
        return snap, "the built tree the snapshot read is gone or has changed since"
    s = {**snap, "records": dict(snap.get("records", {})), "dependencies": dependencies(tree)}
    hashes = {}
    for m in snap.get("extracted_modules") or []:
        f = tree / module_file(m, snap.get("src_dirs"))
        if f.is_file():
            hashes[m] = hashlib.sha256(f.read_bytes()).hexdigest()
    s["extracted_sha256"] = hashes
    want = [n for n in names if isinstance(s["records"].get(n), dict)]
    mods = sorted({s["records"][n]["module"] for n in want if isinstance(s["records"][n].get("module"), str)})
    if want and mods:
        for n, v in view(tree, mods, want).items():
            r = s["records"].get(n)
            if isinstance(r, dict) and v.get("canon") == r.get("canon"):
                s["records"][n] = {**r, "canon_noinst": v.get("canon_noinst"), "type_consts": v.get("type_consts")}
    return s, None


# --- The tiers -------------------------------------------------------------------------------------

def classify(audit: dict, B: Path, H: Path) -> None:
    """Give each of the audit's statement changes a `tier` (`TIERS`), with `tier_reasons` for `skim`
    (and for `read` when it prints the same) and, for `skim` and `spot-check`, the constants that
    left and came in (`instance_change`); add `statement_tiers` (the counts, and `error` if the
    evidence could not be read). Run it while the snapshots' trees are as they read them. Any
    failure leaves a statement in `read`."""
    stmts = audit.get("statements_changed") or []
    for x in stmts:
        x["tier"] = "read"
        x.pop("tier_reasons", None)
        x.pop("instance_change", None)
    error = None
    try:
        error = _classify(stmts, B, H)
    except Exception as e:  # display only: never fail a run over it
        error = f"{type(e).__name__}: {e}"[:300]
        for x in stmts:
            x["tier"] = "read"
            x.pop("tier_reasons", None)
            x.pop("instance_change", None)
    counts = {t: sum(x["tier"] == t for x in stmts) for t in TIERS}
    audit["statement_tiers"] = {**counts, **({"error": error} if error else {})}


def _classify(stmts: list[dict], B: Path, H: Path) -> str | None:
    candidates = [x for x in stmts if x.get("before") == x.get("after")]
    if not candidates:
        return None
    if not (B.is_file() and H.is_file()):
        return "the snapshots are missing"
    base, head = json.loads(B.read_text()), json.loads(H.read_text())
    names = sorted({x["decl"] for x in candidates} | set(edited(base, head)))
    base, why = collect(base, names)
    if why:
        return why
    head, why = collect(head, names)
    if why:
        return why
    assign(candidates, base, head)
    return None


def assign(stmts: list[dict], base: dict, head: dict) -> None:
    """The tiers of statement changes that print the same (`stmts`, each already `read`), from the
    two sides as `collect` gives them."""
    project = (set(base.get("modules", {})) | set(head.get("modules", {}))
               | set(base.get("extracted_modules", [])) | set(head.get("extracted_modules", []))
               | {module_of(p, s.get("src_dirs")) for s in (base, head) for p in s.get("sources", {})
                  if p.endswith(".lean")})
    reasons = None
    for x in stmts:
        r, c = base["records"].get(x["decl"]), head["records"].get(x["decl"])
        if not (isinstance(r, dict) and isinstance(c, dict)) or not all("canon_noinst" in y for y in (r, c)):
            x["tier_reasons"] = ["it could not be checked"]
            continue
        only = instance_change(r, c, project)
        rt = decl_text(base, r)
        if only is None:
            x["tier_reasons"] = ["it differs in more than which upstream instances it uses"]
            continue
        if rt is None or decl_text(head, c) is None:
            x["tier_reasons"] = ["its text could not be read from the sources"]
            continue
        ct = decl_text(head, c)
        # Only its proof edited (the same text up to the proof's `:=`): the statement was not written
        # differently, but say so. Anything else edited in it is read (an explicit instance written in).
        mine = []
        if rt != ct:
            if not proof_edit(r, c, rt, ct):
                x["tier_reasons"] = ["its statement's text was edited"]
                continue
            mine.append("its proof was edited too")
        if reasons is None:
            reasons = context_reasons(base, head)
        # Where it starts: a macro can read its own position (a proof edit moves only its end).
        if r["range"][:2] != c["range"][:2]:
            mine.append("it moved to another line of its file")
        mine = reasons + mine
        x["instance_change"] = only
        x["tier"] = "skim" if mine else "spot-check"
        if mine:
            x["tier_reasons"] = mine
