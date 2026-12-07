"""Telemetry for pr-repair.yml: one row per run in a target repo, kept in this repo.

The runs belong to the calling repo (e.g. SPQR), so their records are artifacts there and expire
after 90 days. `shfv collect` reads them through the API and appends one row per run to
data/live/<target>.jsonl: what was decided (from decisions.json, skips too) and, for a run that
repaired, what came of it (from report.json). It never downloads prompts or transcripts: the
target's artifacts hold none (pr-repair.yml uploads the reports and the patch only).

It also keeps the bot's patch (the artifact's repair.patch) in data/live/<target>/patches/, since
the artifact expires and the shadow-mode question is whether the bot's fix matches what the human
merged: each row has what that comparison needs (target, PR, its head and base, the patch, and the
theorems with their outcomes). A run whose report has a repair but whose patch is missing or
differs from the report's stops the collection, rather than leaving a row without its patch.

Rows are keyed by the run id, so collecting again adds only new runs, and an existing patch file
is never rewritten. A run that is still going is left for next time.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .live import github_api

FORMAT = 2  # 2: the patch, and what a bot-vs-merged comparison needs
MAX_PAGES = 10  # 1000 runs a collection; more waits for the next one
# The artifacts are the target repo's, so their contents are untrusted: bounded sizes (a zip bomb
# stops the collection), and patch files named only from a well-formed PR number and head.
MAX_ARTIFACT = 50 << 20  # bytes downloaded per artifact
MAX_MEMBER = 20 << 20    # bytes decompressed per file in it
MAX_PATCH = 1 << 20      # larger patches keep their hash and are not written (no large files in git)
HEX40 = re.compile(r"[0-9a-f]{40}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download(token: str | None, url: str) -> zipfile.ZipFile:
    """An artifact's zip. The API answers with a redirect to a signed storage URL, fetched without
    the token (urllib would forward it to the other host)."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        urllib.request.build_opener(_NoRedirect).open(req, timeout=60)
        raise SystemExit(f"{url}: expected a redirect to the artifact's storage")
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        location = e.headers["Location"]
    with urllib.request.urlopen(location, timeout=120) as r:
        data = r.read(MAX_ARTIFACT + 1)
    if len(data) > MAX_ARTIFACT:
        raise SystemExit(f"{url}: artifact over {MAX_ARTIFACT} bytes; not collecting it")
    return zipfile.ZipFile(io.BytesIO(data))


def read_text(z: zipfile.ZipFile, name: str) -> str | None:
    """A file of the artifact, read with a bound whatever its header claims."""
    hits = [i for i in z.infolist() if i.filename.rsplit("/", 1)[-1] == name]
    if not hits:
        return None
    if hits[0].file_size > MAX_MEMBER:
        raise SystemExit(f"{hits[0].filename}: over {MAX_MEMBER} bytes uncompressed; not collecting it")
    with z.open(hits[0]) as f:
        data = f.read(MAX_MEMBER + 1)
    if len(data) > MAX_MEMBER:
        raise SystemExit(f"{hits[0].filename}: over {MAX_MEMBER} bytes uncompressed; not collecting it")
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise SystemExit(f"{hits[0].filename}: not UTF-8 text; not collecting it") from None


def read_json(z: zipfile.ZipFile, name: str) -> dict | None:
    text = read_text(z, name)
    return json.loads(text) if text is not None else None


def patch_name(r: dict) -> str | None:
    """A stable, unique file name for a run's patch: PR, head, run. None unless the PR number is
    an integer and the head a full commit SHA (they come from the target's artifacts)."""
    pr, head, run_id = r.get("pr"), r.get("pr_head") or r.get("change_commit"), r.get("run_id")
    if not (isinstance(pr, int) and not isinstance(pr, bool) and pr > 0 and isinstance(head, str)
            and HEX40.fullmatch(head) and isinstance(run_id, int)):
        return None
    return f"{pr}-{head[:8]}-{run_id}.patch"


def row(run: dict, decisions: dict | None, report: dict | None, patch: str | None = None) -> dict:
    """The ledger row of one workflow run. The patch text rides along as `_patch` until main()
    has written it and set `patch_path`."""
    out = {"format": FORMAT, "run_id": run["id"], "run_url": run["html_url"], "created_at": run["created_at"],
           "event": run.get("event"), "conclusion": run.get("conclusion"), "head": run.get("head_sha")}
    d = (decisions or {}).get("decisions") or [{}]
    d = d[0]
    out.update({"pr": d.get("pr"), "pr_head": d.get("head_sha"), "cause": d.get("cause"),
                "decision": "run" if d.get("run") else d.get("skip")})
    if report:
        t, g = report.get("totals", {}), report.get("gate") or {}
        counts: dict[str, int] = {}
        for e in report.get("repairs", []) + report.get("escalations", []):
            counts[e.get("outcome")] = counts.get(e.get("outcome"), 0) + 1
        prov, inp = report.get("provenance", {}), report.get("inputs") or {}
        out.update({"verdict": report.get("verdict"), "causes": inp.get("cause"),
                    "proofs_broken": len(report.get("broken", {}).get("proofs", [])),
                    "statements_broken": len(report.get("broken", {}).get("statements", [])),
                    "outcomes": counts, "cost_usd": t.get("cost_usd"), "cost_status": t.get("cost_status"),
                    "wall_seconds": t.get("wall_seconds"), "gate_version": report.get("gate_version"),
                    "prompt_sha256": prov.get("prompt_sha256"), "tool_commit": (prov.get("tool") or {}).get("commit"),
                    "model": (report.get("agent") or {}).get("model") if (report.get("agent") or {}).get("enabled") else None,
                    # For comparing the bot's fix with what the human merged.
                    "base_commit": inp.get("base_commit"), "base_tip": inp.get("base_tip"),
                    "change_commit": inp.get("change_commit"),
                    "theorems": [{"theorem": e.get("theorem"), "file": e.get("file"), "outcome": e.get("outcome")}
                                 for e in report.get("repairs", []) + report.get("escalations", [])],
                    "delivery_diff_bytes": len(report.get("delivery_diff") or ""),
                    "patch_sha256": hashlib.sha256(patch.encode()).hexdigest() if patch else None,
                    "patch_path": None})
        if patch:
            out["_patch"] = patch
    flags = []
    if decisions is None and run.get("conclusion") == "skipped":
        # The caller's own `if` skipped its job: a completion with no PR (a push to the default branch or to
        # a branch without a PR), or SELF_HEAL=off. Nothing was decided, and nothing failed.
        out["decision"] = "caller skipped (no PR, or SELF_HEAL=off)"
    elif decisions is None and run.get("conclusion") == "cancelled":
        out["decision"] = CANCELLED_EARLY
    elif decisions is None:
        flags.append(NO_DECISIONS)
    elif d.get("run") and report is None:
        flags.append("picked but no report (the repair job crashed, timed out or was cancelled)")
    if report and (report.get("verdict") == "failed" or g.get("unavailable")):
        # The run's own outcome when it has one (e.g. gate-unavailable: a root module missing at the head).
        why = (report.get("error") or {}).get("outcome") or "infrastructure"
        flags.append("gate-unavailable" if g.get("unavailable") else f"failed ({why})")
    out["flags"] = flags
    return out


# The caller's job-level concurrency cancels a waiting run when a newer completion for the same PR (or,
# with no PR, for the same empty group) arrives, before `select` writes its decisions. The newer run
# decides, so nothing was lost. Rows collected before 2026-12-04 carry the crash flag for these runs;
# `needs_look` drops it.
CANCELLED_EARLY = "cancelled before select ran (a newer run took over)"
NO_DECISIONS = "no decisions record (select crashed or was cancelled)"


def needs_look(r: dict) -> list[str]:
    """The row's flags, less the crash flag on a run that was only cancelled before select ran."""
    if r.get("conclusion") == "cancelled" and r.get("decision") in (None, CANCELLED_EARLY):
        return [f for f in r.get("flags", []) if f != NO_DECISIONS]
    return list(r.get("flags", []))


def collect(api, token: str | None, repo: str, workflow: str, seen: set[int],
            fetch=download) -> list[dict]:
    """Rows for the completed runs of `workflow` in `repo` not in `seen`, oldest first."""
    rows = []
    for page in range(1, MAX_PAGES + 1):
        runs = api(f"/repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&page={page}").get("workflow_runs", [])
        for run in runs:
            if run["id"] in seen or run.get("status") != "completed":
                continue
            arts = api(f"/repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100").get("artifacts", [])
            decisions = report = patch = None
            for a in arts:
                if a.get("expired"):
                    continue
                if (a.get("size_in_bytes") or 0) > MAX_ARTIFACT:
                    raise SystemExit(f"run {run['id']}: artifact {a['name']} is over {MAX_ARTIFACT} bytes; "
                                     "not collecting it")
                if a["name"].startswith("decisions-"):
                    decisions = read_json(fetch(token, a["archive_download_url"]), "decisions.json")
                elif a["name"].startswith("live-"):
                    z = fetch(token, a["archive_download_url"])
                    report, patch = read_json(z, "report.json"), read_text(z, "repair.patch")
            diff = (report or {}).get("delivery_diff")
            if diff and patch != diff:
                raise SystemExit(f"run {run['id']} ({run['html_url']}): the report has a repair but its artifact's "
                                 f"repair.patch is {'missing' if patch is None else 'different'}; not collecting a "
                                 "row without its patch")
            rows.append(row(run, decisions, report, patch))
        if len(runs) < 100:
            break
    return sorted(rows, key=lambda r: r["run_id"])


def outcome(r: dict) -> str | None:
    """A bot run's outcome for the summary; None for a run where the bot was not needed."""
    if r.get("decision") != "run":
        return None
    if not r.get("verdict") or r["verdict"] == "failed":
        return "crash"
    if "gate-unavailable" in r.get("flags", []):
        return "gate-unavailable"
    return {"partially-accepted": "partial"}.get(r["verdict"], r["verdict"])


OUTCOMES = ["accepted", "partial", "escalated", "gate-unavailable", "crash", "no-break"]


def summary(live: Path) -> str:
    """data/live/SUMMARY.md: the aggregate over every <target>.jsonl, one row per target and a total,
    then the bot runs. Rewritten from the rows on every collect, so it never drifts from them."""
    rows = [json.loads(line) for f in sorted(live.glob("*.jsonl"))
            for line in f.read_text().splitlines() if line.strip()]

    def stats(rs: list[dict]) -> dict:
        bot = [r for r in rs if outcome(r)]
        th = [t for r in bot for t in r.get("theorems") or []]
        walls = sorted(r["wall_seconds"] for r in bot if r.get("wall_seconds") is not None)
        return {"runs": len(rs), "bot": len(bot), "prs": len({(r["target"], r["pr"]) for r in bot}),
                **{o: sum(outcome(r) == o for r in bot) for o in OUTCOMES},
                "broken": len(th), "repaired": sum(t.get("outcome") == "repaired" for t in th),
                "cost": sum(r.get("cost_usd") or 0 for r in bot),
                "median_min": round(walls[len(walls) // 2] / 60) if walls else None,
                "flagged": sum(bool(needs_look(r)) for r in rs),
                "from": min((r["created_at"][:10] for r in rs), default="–"),
                "to": max((r["created_at"][:10] for r in rs), default="–")}

    cols = (["Target", "Period", "Runs", "Bot runs (PRs)"] + [o.capitalize() for o in OUTCOMES]
            + ["Theorems broken → repaired", "Cost", "Median time", "Flagged runs"])

    def line(name: str, s: dict) -> str:
        cells = [name, f"{s['from']} – {s['to']}", s["runs"], f"{s['bot']} ({s['prs']})",
                 *[s[o] for o in OUTCOMES], f"{s['broken']} → {s['repaired']}", f"${s['cost']:.2f}",
                 f"{s['median_min']} min" if s["median_min"] is not None else "–", s["flagged"]]
        return "| " + " | ".join(str(c) for c in cells) + " |"

    targets = sorted({r["target"] for r in rows})
    out = ["# Live runs: summary", "",
           "Generated by `shfv collect` from `data/live/*.jsonl`; do not edit. A bot run is a run that picked a PR "
           "and tried to repair it; the other runs found nothing to do (no PR, Lean passed or not finished, "
           "author not trusted). Theorem counts are per run, so a PR the bot ran on twice counts twice. "
           "Flagged runs need a look (crashes, cancellations, gate-unavailable); see `shfv collect`'s output.", "",
           "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += [line(t, stats([r for r in rows if r["target"] == t])) for t in targets]
    if len(targets) > 1:
        out.append(line("**All**", stats(rows)))
    bot = [r for r in rows if outcome(r)]
    if bot:
        out += ["", "## Bot runs", "", "| Date | Target | PR | Outcome | Broken → repaired | Cost | Time | Run |",
                "|---|---|---|---|---|---|---|---|"]
        for r in sorted(bot, key=lambda r: r["created_at"]):
            th = r.get("theorems") or []
            fixed = f"{len(th)} → {sum(t.get('outcome') == 'repaired' for t in th)}" if r.get("verdict") else "–"
            wall = f"{round(r['wall_seconds'] / 60)} min" if r.get("wall_seconds") is not None else "–"
            cost = f"${r['cost_usd']:.2f}" if r.get("cost_usd") is not None else "–"
            out.append(f"| {r['created_at'][:10]} | {r['target']} | {r['pr']} | {outcome(r)} | "
                       f"{fixed} | {cost} | {wall} | "
                       f"[{r['run_id']}]({r['run_url']}) |")
    return "\n".join(out) + "\n"


def main(repo: str, target: str, workflow: str, out: Path) -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    seen = set()
    if out.exists():
        seen = {json.loads(line)["run_id"] for line in out.read_text().splitlines() if line.strip()}
    rows = collect(github_api(token), token, repo, workflow, seen)
    out.parent.mkdir(parents=True, exist_ok=True)
    patches = out.parent / target / "patches"
    for r in rows:  # patches first: a row never points at a file that is not there
        if (text := r.pop("_patch", None)) is None:
            continue
        if len(text.encode()) > MAX_PATCH:
            r["flags"].append(f"patch over {MAX_PATCH} bytes: only its hash is kept")
            continue
        name = patch_name(r)
        f = patches / name if name else None
        if f is None or not f.resolve().is_relative_to(patches.resolve()):
            r["flags"].append("malformed PR number or head in the decisions record: only the patch's hash is kept")
            continue
        if f.exists():
            if f.read_text() != text:
                raise SystemExit(f"{f} exists with different content; not overwriting it")
        else:
            patches.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        r["patch_path"] = str(f.relative_to(out.parent))
    with open(out, "a") as f:
        for r in rows:
            f.write(json.dumps({"repo": repo, "target": target, **r}, sort_keys=True) + "\n")
    (out.parent / "SUMMARY.md").write_text(summary(out.parent))
    ran = [r for r in rows if r["decision"] == "run"]
    flagged = [r for r in rows if r["flags"]]
    kept = [r for r in rows if r.get("patch_path")]
    print(f"{repo}: {len(rows)} new run(s), {len(ran)} repaired or tried, {len(kept)} patch(es) kept, "
          f"{len(flagged)} flagged → {out}")
    for r in flagged:
        print(f"  ⚠ {r['run_url']}: {'; '.join(r['flags'])}")
    return 0
