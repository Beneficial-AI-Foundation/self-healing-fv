"""Textual Lean declaration parser for the scope check (G0).

A trimmed copy of the parser in mining/mine_history.py, kept here so the gate has no
dependency outside gates/ (DESIGN.md §4.8). It only splits a file into top-level declarations
(statement / body) and the text between them; meaning is checked by StmtCanon (G1).
"""
from __future__ import annotations

import re

# Declaration modifiers as Lean's grammar has them (`declModifiers`, Lean 4.35: visibility `private` or
# `public`, `protected`, `meta` or `noncomputable`, `unsafe`, `partial` or `nonrec`). Missing `public`
# let a `public theorem` fold into the previous declaration's body (gate re-check #3, 2026-11-03).
MODIFIERS = r"(?:private|public|protected|meta|noncomputable|partial|unsafe|nonrec)"
# A declaration name: dotted parts, each plain or a `«…»` quoted part that may hold spaces and any
# other character but `»` (upstream curve25519-dalek: `abbrev «&P + &Q»`). Read up to the first space,
# such a name was cut to `«&P`, so its record never matched and coverage failed (213 declarations).
NAME = r"(?:«[^»\n]*»|[^\s:({\[⦃«])"
DECL_RE = re.compile(
    r"^[ \t]*(?:@\[[^\]]*\][ \t]*)*"
    rf"(?:{MODIFIERS}[ \t]+)*"
    r"(theorem|lemma|def|abbrev|instance|axiom|opaque|structure|inductive|class|example)\b[ \t]*"
    rf"({NAME}*)"
)
# Lines that end the previous declaration even though they are not declarations.
BOUNDARY_RE = re.compile(
    # `public section`, `public import`, `meta import`, `public meta import` (the module system) too.
    r"^(@\[|set_option\b|namespace\b|end\b|section\b|noncomputable section|public\b|private\b|meta\b|open\b|variable\b|"
    r"attribute\b|#|universe\b|mutual\b|import\b|local\b|scoped\b|notation\b|infix|prefix|postfix|"
    r"macro|syntax\b|elab|run_cmd\b|deriving\b|export\b|omit\b|include\b)"
)
OPEN = "([{⦃⟨"
CLOSE = ")]}⦄⟩"


def strip_comments(src: str) -> str:
    """Blank out Lean comments (nested block comments, line comments), keeping newlines and
    length, so offsets into the result index the original source."""
    out = []
    i, n, depth, in_str = 0, len(src), 0, False
    while i < n:
        c, nxt = src[i], src[i + 1] if i + 1 < n else ""
        if depth:
            if c == "/" and nxt == "-":
                depth += 1; out.append("  "); i += 2; continue
            if c == "-" and nxt == "/":
                depth -= 1; out.append("  "); i += 2; continue
            out.append("\n" if c == "\n" else " "); i += 1; continue
        if in_str:
            out.append(c)
            if c == "\\" and nxt:
                out.append(nxt); i += 2; continue
            if c == '"':
                in_str = False
            i += 1; continue
        if c == '"':
            in_str = True; out.append(c); i += 1; continue
        if c == "/" and nxt == "-":
            depth = 1; out.append("  "); i += 2; continue
        if c == "-" and nxt == "-":
            j = src.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i)); i = j; continue
        out.append(c); i += 1
    return "".join(out)


def split_statement(text: str) -> tuple[str, str]:
    """Split a declaration into (statement, body) at the first top-level ':=' / '|' / 'where'."""
    depth = 0
    binders = 0  # `let`/`have` inside the statement: their `:=` is not the declaration's
    i = 0
    while i < len(text):
        c = text[i]
        if c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth = max(0, depth - 1)
        elif depth == 0:
            m = re.match(r"(let|have|letI|haveI)\b", text[i:i + 6])
            if m and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_'.")):
                binders += 1
                i += len(m.group(1)); continue
            if text.startswith(":=", i):
                if binders:
                    binders -= 1
                    i += 2; continue
                return text[:i], text[i:]
            if c == "|" and (i == 0 or text[i - 1] == "\n" or text[:i].rstrip(" \t").endswith("\n")):
                return text[:i], text[i:]
            if text.startswith("where", i) and (i == 0 or not text[i - 1].isalnum()) and \
                    (i + 5 == len(text) or not (text[i + 5].isalnum() or text[i + 5] in "_'.")):
                return text[:i], text[i:]
        i += 1
    return text, ""


def norm(s: str) -> str:
    return " ".join(s.split())


def components(name: str) -> list[str] | None:
    """The parts of a dotted Lean name, each without its `«»` quotes (`N.«a.b».c` → N, a.b, c), or
    None if it does not split cleanly (an unclosed `«`, a stray `»`, an empty part). Names are compared
    by parts, never as strings: a dot inside a quoted part is not a namespace boundary, so
    `«p.«a b».c` (parts `p.«a b`, `c`) is not a `«a b».c` (Codex review of the quoted-name change).
    A record key `<name>//<module>` (one name declared in several modules, `split_key`) gives its
    name's parts."""
    name = split_key(name)[0]
    out, i, n = [], 0, len(name)
    while True:
        if name.startswith("«", i):
            j = name.find("»", i + 1)
            if j < 0:
                return None
            out.append(name[i + 1:j])
            i = j + 1
        else:
            j = i
            while j < n and name[j] not in ".«»":
                j += 1
            if j == i:
                return None
            out.append(name[i:j])
            i = j
        if i == n:
            return out
        if name[i] != "." or i + 1 == n:
            return None
        i += 1


def split_key(key: str) -> tuple[str, str | None]:
    """(name, module) of a record key: `<name>//<module>` for a name that several modules declare
    (gates/snapshot.py, `qualified`), else (key, None). `//` is read only outside `«»`: Lean prints
    a name part with `/` in quotes, so the first `//` outside them is the qualifier."""
    i, n = 0, len(key)
    while i < n:
        if key[i] == "«":
            j = key.find("»", i + 1)
            if j < 0:
                return key, None
            i = j + 1
        elif key.startswith("//", i):
            return key[:i], key[i + 2:]
        else:
            i += 1
    return key, None


def is_record_of(record: str, written: str) -> bool:
    """Is `record` (a full name, as StmtCanon writes it) the record of a declaration written as
    `written`? Its name, without a `_private.<Mod>.0.` prefix, is the written name or ends with it
    in whole parts (namespaces; `components`). Scope naming (`scope.resolve`) and line coverage
    (`inventory.missing`) both ask this, so a record on a line never stands for another declaration
    on that line. A name that does not split cleanly matches nothing (fail closed)."""
    rec, w = components(record), components(written.removeprefix("_root_."))
    if not rec or not w:
        return False
    if rec[0] == "_private" and "0" in rec[1:]:
        rec = rec[rec.index("0", 1) + 1:]
    return len(rec) >= len(w) and rec[-len(w):] == w


def parse(src: str) -> tuple[list[dict], list[str]]:
    """Split comment-stripped `src` into top-level declarations and the gaps between them.

    Returns (decls, gaps): decls in source order, each {key, kind, name, statement, body,
    prefix} with whitespace-normalized text (prefix = attributes and `set_option ... in`
    lines); gaps[i] is the normalized non-declaration text before decls[i] (gaps[-1]: after
    the last one). Duplicate names get keys `name#2`, `name#3`, ... in order."""
    lines = strip_comments(src).split("\n")
    # Offsets into `src`: strip_comments keeps lengths and newlines, so line i starts at offs[i].
    offs = [0]
    for ln in lines[:-1]:
        offs.append(offs[-1] + len(ln) + 1)
    decls, gaps, cur, gap, pending = [], [], None, [], []
    seen: dict[str, int] = {}

    def close():
        if cur is None:
            return
        text = "\n".join(lines[i] for i in cur["idx"])
        stmt, body = split_statement(text)
        pre = "\n".join(lines[i] for i in cur["pre"])
        name = cur["name"] or f"<{cur['kind']}>"
        seen[name] = seen.get(name, 0) + 1
        key = name if seen[name] == 1 else f"{name}#{seen[name]}"
        start = offs[cur["idx"][0]]
        decls.append({"key": key, "kind": cur["kind"], "name": name, "prefix": norm(pre),
                      "statement": norm(stmt), "body": norm(body),
                      "line": cur["idx"][0] + 1,  # 1-based, where the keyword and name are (scope.resolve)
                      "end_line": cur["idx"][-1] + 1,
                      # First line of the prefix (attributes, `set_option … in`), which G0 freezes; the
                      # declaration's own line if it has none (inventory.missing).
                      "pre_line": (cur["pre"][0] if cur["pre"] else cur["idx"][0]) + 1,
                      # Raw offsets of the body in `src` (from its `:=`/`|`/`where` to the declaration's
                      # last line), for byte-exact comparisons (scope.raw_stub_problem).
                      "body_span": (start + len(stmt), offs[cur["idx"][-1]] + len(lines[cur["idx"][-1]]))})

    for i, line in enumerate(lines):
        m = DECL_RE.match(line)
        if m:
            close()
            gaps.append(norm("\n".join(gap)))
            gap = []
            cur = {"kind": m.group(1), "name": m.group(2), "idx": [i], "pre": pending}
            pending = []
        elif line[:1] not in (" ", "\t", "") and BOUNDARY_RE.match(line):
            close(); cur = None
            if line.startswith("@[") or re.match(r"set_option\b.*\bin\s*$", line):
                pending = pending + [i]
            else:
                gap += [lines[j] for j in pending] + [line]
                pending = []
        elif cur is not None:
            cur["idx"].append(i)
        elif pending:
            pending.append(i)  # continuation of a multi-line attribute
        else:
            gap.append(line)
    close()
    gaps.append(norm("\n".join(gap + [lines[j] for j in pending])))
    return decls, gaps
