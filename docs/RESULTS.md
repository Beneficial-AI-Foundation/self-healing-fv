# Results so far

Sections 1–7 (replays) as of 2026-11-03; sections 8–9 (live PRs and the weekly Aeneas update) as of 2026-12-21. Each section names its source: the tool commit, a run, or a data file.

This page holds the headline numbers and is updated as results come in. The method is [DESIGN.md §8](DESIGN.md#8-evaluation). The dated experiments in [experiments/](experiments/) and the reports in [examples/reports](examples/reports/README.md) have the full tables and caveats. Every case below ran once per configuration, so none of these numbers has a variance estimate.

## 1. Repair rate on the dev cases (dalek)

Tool `20f70af`, gate `5693641`, Claude Code with Opus 5.5, all 15 confirmed curve25519-dalek-lean-verify breaks. Sources: [OVERVIEW.md §6](OVERVIEW.md#6-early-results) and [human-fix-comparison.md](experiments/human-fix-comparison.md).

- **Cases:** 4 of 15 accepted: PRs 41 and 782 by the no-model sweep, PRs 278 and 734 by the agent. 9 of 15 escalated because a statement no longer type-checks. 2 of 15 escalated because the broken state could not be checked (PRs 720, 824).
- **Theorems:** 17 of 95 proof breaks repaired (14 by the agent, 3 by the sweep). Only 5 of the 17 carry no flag: 11 rest on an inherited `sorry` and 1 has an incomplete kernel replay. The other 78 proof breaks were in ineligible cases and were not attempted. These numbers are from complete-case acceptance; since 2026-11-03 the bot attempts proofs outside the modules a statement break stops (section 7), and the dev cases have not been re-run under that rule.
- **Cost:** $6.42 of agent cost for the two agent cases (API list-price estimate).
- **Safety:** no run crashed or ended `gate-unavailable`. On PR 535, the audit of the change itself flags the weakened `*_clamped` specs ([curve25519-dalek-lean-verify issue 873](https://github.com/Beneficial-AI-Foundation/curve25519-dalek-lean-verify/issues/873)) among 259 statement changes.
- These cases were used during development, so they are not held out.

## 2. Held-out repos: SPQR and SymCrypt

**SPQR** (SparsePostQuantumRatchet-verify). Tool `ef44fbd`, gate `5693641`, Claude Code with Opus 5.5. Source: [examples/reports](examples/reports/README.md).
- 4 of 5 cases accepted, covering 32 of 32 broken proofs in those cases, with no flags and $10.31 of agent cost. Counting all 5 cases, that is 32 of 35 broken proofs.
- PR 106 escalated as ineligible before any agent ran: its change renamed 2 declarations in the trusted model `Spqr/Code/FunsExternal.lean`.
- **Training cutoff.** Opus 5.5's cutoff is about June 2026. PR 52 (merged 2026-05-20, 13 theorems) is before it, so its human fix could be in the training data. PRs 359, 493 and 679 (19 theorems) are after it. GPT-6.1-Sol's cutoff is Apr 30, 2026, so all four accepted cases are after it.
- On the same 4 cases at tool `fe5aaff` (§3), both agents again repaired 32 of 32.

**SymCrypt.** One generated case, `gen-aeneas-6e167c9b` (an Aeneas upgrade we ran forward, [symcrypt-aeneas-upgrade.md](experiments/symcrypt-aeneas-upgrade.md)).
- At tool `20f70af`, 3 of 3 broken proofs were repaired by the agent, for $0.97. At tool `fe5aaff`, both agents also repaired 3 of 3.
- There is no human fix to recall, and SymCrypt's Lean proofs were published on 2026-07-12, after both models' cutoffs. It is still only one case.

## 3. Agent-agnostic: Codex vs Claude Code

Tool `fe5aaff`, gate `2adac41`, the 7 cases where an agent runs: dalek PRs 278 and 734, SymCrypt, and SPQR PRs 52, 359, 493 and 679. Source: [codex-vs-claude.md](experiments/codex-vs-claude.md).

**The agents agree on outcomes, not on proofs.**
- Each accepted 7 of 7 cases and 49 of 49 broken proofs (48 by the agent, 1 by the sweep).
- Only 8 of 44 agent edits that both agents diffed are identical, and their median similarity is 0.40.
- On PR 734 `to_bytes_spec`, they took opposite routes. Claude raised `maxHeartbeats` and left the proof alone. Codex rewrote 347 lines to fit the original limit. Both repairs were accepted.

The costs differed:
- Agent time was about the same: 62m45s for Codex and 63m31s for Claude.
- Codex wrote 89k output tokens and Claude 213k.
- Claude cost $18.27. Codex had no price entry at the time. Priced afterwards from its recorded tokens (OpenAI list prices, read 2026-10-28), Codex cost at most $10.56. That is the long-prompt rate for every token, an upper bound; it would be $5.50 if every request's prompt was under 272K tokens. Codex reports usage per turn, so the real figure is somewhere in between.

**This is not a ranking.** These cases don't separate the agents, since both repaired everything. Each agent ran once, and the dalek cases were used during development.

## 4. Bot vs human fix

The human fix comes from the repo's history. Sources: [human-fix-comparison.md](experiments/human-fix-comparison.md) (tool `20f70af`), and for tool `fe5aaff`, [codex-vs-claude.md](experiments/codex-vs-claude.md) "The repairs compared with each other and with the human fix".

- **Statements.** At tool `20f70af`, the bot never repaired a theorem whose statement the human changed (0 of 17 dalek repairs).
- **Identical edits are the obvious minimal ones.** At tool `20f70af`, 3 of 10 comparable agent edits on dalek were identical to the human's. At tool `fe5aaff` (dalek and SPQR), 4 of 38 were identical for each agent. Every identical edit was 1–2 lines long, so none is evidence of recall.
- **Median similarity to the human edit:** 0.50 at tool `20f70af`. At tool `fe5aaff` it was 0.28 for Codex and 0.34 for Claude. Since 2026-10-28, a line that an edit only re-indented counts as unchanged. Recomputed on the same records, that gives 0.50, 0.33 and 0.40; identical edits and memorization flags are unchanged (notes in both experiment docs).
- **The two passes cover different sets,** so their numbers aren't directly comparable: 10 dalek edits at `20f70af`, 38 dalek and SPQR edits at `fe5aaff`.
- **Run-to-run variance is visible.** On dalek, Claude's edits matched the human's in 3 places at `20f70af` (`square2_spec` in PR 278; `add_spec` and `sub_spec` in PR 734) and in 2 at `fe5aaff` (`square2_spec`, `sub_spec`).

## 5. GitHub Actions pilot

Source: [ACTIONS.md "Pilot results"](ACTIONS.md#pilot-results).
- **Run 1** (tool `9c892b3`, dalek PR 782, no agent) failed on the standard private-repo runner. Building the base and fixed states took 1h45m, one file ran past the replay's 15-minute per-file limit, and the disk would have run out next.
- **On the 8-core larger runner, every run since is accepted.** Dalek PR 782 with the sweep only, 56 min. Dalek PR 278 with Claude Code, 33–41 min and $0.98–1.03 per run, 6 of 6 proofs repaired in each of three runs.
- **Replay store cache** (tool `522c912`): an exact hit cut preparing PR 278 from 859 s to 568 s. The second runner was about 1.5 times slower, so this understates the saving.

## 6. What we found while testing

- **The model-free stages work on Lean 4.31 and 4.35** ([new-toolchains.md](experiments/new-toolchains.md), 2026-10-29). We ran libsignal-verify (v4.31.0) and SPQR `main` (v4.35.0-rc4, the Lean module system) through snapshot, audit, clean build, kernel replay, a no-op repair and planted violations. Every no-op was accepted and every planted violation rejected. The one blocker was layout: libsignal keeps a library under a Lake `srcDir`. Without the fix, the whole library would have dropped out of the frozen set unnoticed; the gate now finds modules through Lake. On Lean 4.35 the kernel replay completes on `native_decide` proofs, so the "kernel replay incomplete" flag no longer marks repairs that rest on native code. Since then (owner decision, 2026-10-29) such repairs carry a report-only 🏷️ **native code** flag on any Lean version; on the SPQR native-code no-op it fires and the verdict is unchanged.

- **Replay read isolation** ([replay-isolation.md](experiments/replay-isolation.md), tool `ab55672`). In a replay the human fix is on disk, and nothing stops an agent from reading it. That is a measurement problem, not a bot problem: live CI has no human fix. Every report now carries a tripwire that flags looks outside the agent's workspace. It was also run over every earlier run record with transcripts.
  - **No agent read the human fix**, and no Lean code did file or process IO. Scanned: 1,671 tool calls in 128 attempts (80 Claude, 48 Codex) across 26 runs.
  - 10 runs were flagged. In 6 Codex runs it was the `AGENTS.md` hunt: 8 reads of this repo's `AGENTS.md`, and file-name searches over the replay trees that matched nothing. In 4 Claude runs it was `git` history commands in the candidate, which failed (no repository) or were blocked by Claude Code.
  - Nothing touched the human fix, so no case was re-run and the numbers above stand.
  - Since then, workspaces are outside this repo, so the `AGENTS.md` route is gone. Preventing reads (a read sandbox) is V1, for security ([DESIGN.md §9.3](DESIGN.md#93-secrets-and-permissions)).
- **Two places where the gate may be too strict** ([human-fix-comparison.md](experiments/human-fix-comparison.md), [examples/reports](examples/reports/README.md)). Whether to relax either rule is an owner decision ([DESIGN.md §4.2](DESIGN.md#42-what-is-frozen)); neither has been changed.
  - **dalek PRs 343 and 101.** In 13 of 56 theorem statement breaks, the statement no longer type-checked but the human kept its text. In 11 of the 13, the human changed the file's namespace or `open` lines instead, which is an edit outside proof bodies that G0 does not allow.
  - **SPQR PR 106.** Renames in a trusted model make the whole case ineligible.
- **The type-check rule misses some statement changes** ([human-fix-comparison.md](experiments/human-fix-comparison.md), tool `20f70af`). In 23 of 95 dalek proof breaks, the statement still type-checked but the human changed it anyway: 19 in PR 584, 3 in PR 535 and 1 in PR 824. So "still type-checks" does not mean "no spec change". All 23 were in ineligible cases, so the bot never attempted them.

## 7. Partial acceptance (2026-11-03)

Component acceptance ([DESIGN.md §4.3](DESIGN.md#43-checks)): each repaired proof is accepted on its own when it rests on nothing still broken. Both runs below are local, with Claude Code and `claude-opus-5-5`; the run records stay unpublished.

- **libsignal-verify, Lean 4.31 → 4.35 with Aeneas `de16f3c` (a local dry run of the upcoming bump, live mode).** Before, the bot escalated the whole case for $0: 17 Protocols statements and definitions no longer type-check against VCVio v4.35.0, and no proof was attempted. Now it escalates those 17, leaves out the 28 modules (356 declarations) they stop from building, and repairs both broken proofs (`extend_from_slice_spec`, `deriveKeysTotal`). The gate accepts both, with no flag: `partially-accepted`, 470 frozen declarations unchanged, kernel replay of both changed modules. $0.76, 5m20s. The 44-line patch applies to the head as committed.
- **Complete acceptance is unchanged.** Dalek PR 278 replayed with the new rule: accepted, 6 of 6, the same 5 inherited-`sorry` flags as on 2026-10-27, $1.03.

## 8. Shadow mode on live PRs

Source: [data/live/SUMMARY.md](../data/live/SUMMARY.md), written by `shfv collect` from the callers' runs ([ACTIONS.md](ACTIONS.md), "Telemetry"). Collected through 2026-12-03; later runs are not collected yet.

- **libsignal-verify** (since 2026-11-03): 815 runs of its caller, 7 of them bot runs, all on one PR (PR 51, a Lean 4.31 → 4.35 and Aeneas update). The others found nothing to do, mostly because the Lean build had not failed. In order: `gate-unavailable` (33 proofs broken), a crash, `partially-accepted` (28 of 33 repaired), escalated (5 broken, 0 repaired), `no-break`, accepted (25 of 25), `no-break`. $30.55 in all.
- **SPQR** (since 2026-11-16): 52 runs of its caller, no PR qualified.
- One PR is not a sample: these runs show the workflow works end to end on a real repo, not how often the bot helps.

## 9. The weekly Aeneas update

Sources: the runs linked below, and the tracking issue [issue 65](https://github.com/Beneficial-AI-Foundation/self-healing-fv/issues/65).

- **Before the schedule (manual runs).** [Run 48481364507](https://github.com/Beneficial-AI-Foundation/self-healing-fv/actions/runs/48481364507) (2026-12-10): elliptic-curve bumped first, 3 of 3 repairs accepted ($0.67), then curve25519-dalek extracted and built. [Run 49765370356](https://github.com/Beneficial-AI-Foundation/self-healing-fv/actions/runs/49765370356) (2026-12-16): dalek's own repair on, 8 of 8 broken theorems repaired and accepted, $1.44, 2 h 39 min.
- **First scheduled run**, [run 50716333242](https://github.com/Beneficial-AI-Foundation/self-healing-fv/actions/runs/50716333242) (2026-12-21, Aeneas `nightly-2026.12.20-ab0f217`):
  - **SPQR:** extraction ok; 1 proof and 1 definition broke. The bot repaired the proof, and its repair matched the fix in a manual bump to the same Aeneas commit exactly ([SPQR PR 855](https://github.com/Beneficial-AI-Foundation/SparsePostQuantumRatchet-verify/pull/855)). The definition is in SPQR's protected copy of Mathlib's header linter, so it escalated as `upstream-copy`; 398 modules wait on it and were not checked.
  - **libsignal-verify:** its own extraction script failed on the new Charon output ([libsignal-verify issue 132](https://github.com/Beneficial-AI-Foundation/libsignal-verify/issues/132)). The bot stops there: extraction is the target's job.
  - **curve25519-dalek:** stopped as `dependency-behind` before extracting, because elliptic-curve was already on the new Lean and the run treated that as a failure. Fixed in PR 68 (merged the same day).

