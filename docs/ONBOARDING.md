# Adding a repo to the bot

A step-by-step guide to turning the bot on for a verified-Rust repo (Rust → Charon/Aeneas → Lean): its PRs, and optionally the weekly Aeneas update. Written so that a coding agent can follow it end to end; a person can follow it too. Every key is in [CONFIG.md](CONFIG.md); the workflows are in [ACTIONS.md](ACTIONS.md); what the bot checks is in [OVERVIEW.md](OVERVIEW.md).

What you produce, and where it goes:

| # | What | Where | Who merges |
|---|---|---|---|
| 1 | Mining entry | `mining/repos.json` in this repo | this repo's maintainers |
| 2 | Target config | `targets/<name>.toml` in this repo | this repo's maintainers |
| 3 | Federation rule (keyless model access) | Claude Console, Settings → Workload identity | whoever owns the Console workspace |
| 4 | Caller workflow | `.github/workflows/self-heal.yml` in the target repo | the target's maintainers |

Order matters: the caller pins a commit of this repo, and the bot reads the target config from that commit. So 1 and 2 merge here first, then 4 pins a commit that has them.

Throughout, `<name>` is the target's name: lowercase `[a-z0-9-]`, not already taken in `targets/`, used as the file name `targets/<name>.toml` and as the key in `mining/repos.json` (the repo's name, or a short form of it). If `data/mined/` or `data/replay/` already has cases for the repo, reuse their name, so `shfv repair --case <name>/<sha8>` finds the config. `<owner>/<repo>` is the target repo and `<default branch>` its default branch (`gh api repos/<owner>/<repo> --jq .default_branch`; not always `main`).

## 0. Does the repo fit?

Check each; the right column is what happens if it does not hold.

| Needs | If not |
|---|---|
| A Lean CI workflow that runs on `pull_request` and reports a check on the PR's head | Nothing triggers the bot, and selection skips every PR ("no check on this head"). |
| An extraction check (the extracted Lean matches the Rust) on the PR's head, if the repo has extracted code | Leave `extraction_check` unset; the bot then repairs against extracted code nobody checked. |
| PRs from branches in the repo itself, by people with write access | Fork PRs and untrusted authors are never run (their code would build on a runner with model access). |
| A build that fits the runner: the standard GitHub runner has 4 cores, 16 GB, about 110 GB of free disk after cleanup | Runs time out or run out of disk. A Mathlib project with two Mathlib revisions needs 15 GB or more. |
| For the weekly update only: Aeneas pinned by **release tag** (`nightly-YYYY.MM.DD-<sha7>`) in `lakefile.toml` or a tag-only file, and scripts that install and re-extract | Leave out `[bump]`. The PR bot still works, but then it only acts when a person moves a pin or re-extracts in a PR. A pin by commit (e.g. `rev = "5d08da4"`) is not supported; moving to release tags is the repo's change. |
| The Lean CI check fails only when `lake build` fails | The bot rebuilds with plain `lake build` of `build_targets`. If the CI job also fails on warnings (`--wfail`) or a linter (`lake lint`), a PR that is red only for those gets "nothing to repair", and an accepted repair can leave CI red on a new warning. Onboard anyway, and tell the maintainers. |

**A Lean library with no Rust** (like elliptic-curve, a dependency of curve25519-dalek) needs no caller and no federation rule. It needs a mining entry, a target config with `extracted = []` and `[bump] library = true` (no other `[bump]` keys), and a `dependencies` entry `{package = "<Lake package>", target = "<name>"}` in the `[bump]` of each target that requires it. Its bump moves `lean-toolchain` and Mathlib to what the dependent's new Aeneas needs; Mathlib must be a `require` with a literal git rev in its lakefile (`.toml` or `.lean`), which the bump rewrites. A tag such as `v4.36.0` counts. Keep `[agent]`, `[budget]`, `[prices]` and `[repair]` (the library's own repair uses them; the per-run cap is the dependent's run's) and a `[live]` section with `enabled = false`. Test it through its dependent, e.g. `shfv bump --target curve25519-dalek --repo <dalek clone> --no-agent`, which bumps and sweeps the library first (`<out>/deps/<library>/`). Code a library writes under an upstream namespace (e.g. its own `Mathlib/` folder) is its own, not a copy: do not protect it, or its proofs can never be repaired.

## 1. The mining entry (`mining/repos.json`)

Live runs and the weekly update use it to compute a change's **cause** (`aeneas`, `lean-mathlib`, `rust`, ..., or `proof-only`). A PR whose cause is `proof-only` is skipped as proof work in progress. The key must equal `<name>`; without it a live run fails with a `KeyError`.

```json
"<name>": {
  "github": "<owner>/<repo>",
  "rev": "origin/<default branch>",
  "lean_root": "",
  "extraction": ["Path/To/Funs.lean", "Path/To/Types.lean"],
  "external": ["Path/To/FunsExternal.lean", "Path/To/TypesExternal.lean"],
  "extraction_config": ["aeneas-config.yml", ".github/workflows/aeneas.yml"],
  "rust": ["src/*.rs", "Cargo.toml"],
  "proof_roots": ["MyProofs/"]
}
```

- Paths are relative to the **repo root** (unlike the target config's), and globs use `fnmatch` (`*` also matches `/`).
- `lean_root`: the Lake project's directory, `""` for the repo root. It must equal `[lean] repo_lean_root` in the target config.
- `extraction` and `external` should name the same files as `[protected] extracted` and `trusted_models` (the two files are kept by hand and can drift).
- `proof_roots` entries are path prefixes: a directory (`MyProofs/`) or a file (`MyProofs.lean`). A `.lean` file in no list counts as unclassified, and `--check` lists it.
- Optional: `aeneas_package` (the Lake package name of Aeneas, default `"aeneas"`), `core_packages` (other pins whose change counts as a toolchain bump, default `["mathlib"]`), `extraction_config` (files whose change alone is an `extraction-config` cause) and `aeneas_pin` (`{"file": ..., "regex": ...}` with one capture group: where the Aeneas version is read when `lake-manifest.json` does not give it, e.g. a path dependency, or curve25519-dalek's `AENEAS_VERSION.txt`).
- Check it, after adding it to `mining/repos.json` (the check reads it from there): `python3 mining/mine_history.py --config <name> --repo <clone> --check`. It lists unclassified `.lean` files and pins it cannot find. For a library with no extraction it reports `ERROR extraction: 0 file(s)`; that is expected there.

## 2. The target config (`targets/<name>.toml`)

Copy the closest shipped config and change it; [CONFIG.md](CONFIG.md) has every key. Closest examples: SPQR (`spqr.toml`) and libsignal-verify (`libsignal-verify.toml`) for a repo with an npm-driven extraction; `curve25519-dalek.toml` for a Lake project in a subdirectory with its own check module; `elliptic-curve.toml` for a Lean library with no Rust.

How to fill each part from the target repo:

1. **`[lean]`.** Read the `lakefile`: `defaultTargets` (or what the Lean CI builds) → `build_targets`; the libraries holding specs and proofs → `root_modules`; their directories → `source_roots`. A library with `srcDir` is found through Lake; add `src_dirs` only if `doctor` cannot find a root module. If the Lake project is in a subdirectory, set both `repo_lean_root` and `workspace_project` to it. Search the proof libraries for a file that runs `#print axioms` under `#guard_msgs` and that no root imports: that is a check module (`check_modules`; read [CLI.md section 7](CLI.md#check-modules) before listing one).
2. **`[protected]`.** The gate already rejects any edit outside the audited `.lean` sources (G0), so Rust, npm and other non-Lean files need no listing for safety; list what sits inside the audited directories or the Lake project. Every file the extraction writes → `extracted`. Hand-written models and axioms about Rust dependencies (`*External.lean`, a `Specs/External/` folder) → `trusted_models`. `lakefile.*`, `lean-toolchain`, `lake-manifest.json`, the Aeneas config, extraction scripts and patches, `.github/`, and repo-local copies of upstream code → `build_config`. Paths are relative to the Lake project.
3. **`[agent]`, `[budget]`, `[budget.codex]`, `[repair]`, `[prices]`.** Copy them unchanged from `libsignal-verify.toml` (the shipped configs differ only in `per_run_usd`, which CI overrides anyway: the workflows pass their own cap).
4. **`[live]`.** `lean_check` and `extraction_check` are **check-run names**, the `name:` of the job in the Lean and extraction workflows (e.g. `Build Lean Project`, `Check Aeneas Extraction`), as GitHub shows them under a commit's checks: `gh api repos/<owner>/<repo>/commits/<sha>/check-runs --jq '.check_runs[].name'`. A job with no `name:` reports its job id (e.g. `build`). `comment_header`: leave the default (the bot's own comment), or, if the repo already keeps a sticky comment with `marocchino/sticky-pull-request-comment`, its `header:` value to share that comment. `enabled` only matters for this repo's silent `live.yml`; leave it `false` unless asked.
5. **`[bump]`** (optional, section 6).

## 3. Check it locally

Needs a clone of the target, `elan`, `uv` (CLI.md section 1). No model is called.

```
uv run shfv doctor --config targets/<name>.toml --repo <clone>
```

Fix every ✗; read every ⚠ (CONFIG.md section 11). `doctor` checks that the mining entry exists and matches, and the basics of `[live]` and `[bump]`; it does not check the check names, the `[bump]` commands or `[prices]`.

Then run the live path once, with no agent, on a recent commit that changed a pin or the extracted code (`python3 mining/mine_history.py --config <name> --repo <clone> --out /tmp/<name>.jsonl` lists them, as does `data/mined/<name>.jsonl` if it exists), or on any commit, to see a `no-break`:

```
uv run shfv repair --target <name> --repo <clone> --base <parent sha> --head <sha> --no-agent
```

It builds the head, finds what broke, runs the gate and writes `~/baif/shfv-runs/<name>-live-<head8>/<run id>/report.md` (or under `$SHFV_RUNS`). What to look for: the audit names statement changes you expect and no files you consider proofs as protected; `gate-unavailable` with reasons (a check module, a root module with no file) means the config is wrong, not the proofs. CLI.md section 8 has the troubleshooting table. Then open a PR here with the mining entry and the config.

## 4. The federation rule (keyless model access)

The bot's model calls run in the target repo's Actions job and authenticate with the job's GitHub OIDC token; no API key is stored. Set up in the Claude Console (Settings → Workload identity), once per repo. Full background: [ACTIONS.md, "Keyless model access"](ACTIONS.md#keyless-model-access-wif).

1. A workspace with its own monthly spend limit (`<repo>-self-heal`). This limit is the only hard cap across runs; size it from the per-run cap in the caller (`per_run_usd`, $15 by default) times the runs you expect. The organization id (a UUID) is shown in the Console's organization settings.
2. A service account in it, scope `workspace:developer`.
3. A federation rule for that service account:

| Field | Value |
|---|---|
| Issuer | `https://token.actions.githubusercontent.com` |
| Audience | `https://api.anthropic.com` |
| Token lifetime | 600 s |
| Subject (`sub`) | `<sub_claim_prefix>:ref:refs/heads/<default branch>`, where `sub_claim_prefix` comes from `gh api repos/<owner>/<repo>/actions/oidc/customization/sub` |
| Claims | `repository_id` = `gh api repos/<owner>/<repo> --jq .id`; `ref` = `refs/heads/<default branch>` |
| Condition | `claims.event_name in ["workflow_run", "workflow_dispatch"] && claims.job_workflow_ref.startsWith("Beneficial-AI-Foundation/self-healing-fv/.github/workflows/replay.yml@")` |

**The subject form differs between repos.** Newer repos use immutable IDs (`repo:<owner>@<owner id>/<repo>@<repo id>`, e.g. curve25519-dalek-u32 and elliptic-curve); older ones the plain form (`repo:<owner>/<repo>`, e.g. SPQR and libsignal-verify). Copy `sub_claim_prefix` from the API rather than guessing: the wrong form gives a 401 at the token exchange. `workflow_run` events carry the default branch as `ref`.

The condition names `replay.yml`, not `pr-repair.yml`, on purpose: the model call happens in `replay.yml`, which `pr-repair.yml` calls, and a token's `job_workflow_ref` is the workflow file that holds the job. The rule's IDs are not secrets; they go into the caller as plain inputs.

## 5. The caller (`.github/workflows/self-heal.yml` in the target repo)

```yaml
# Self-heal: when a PR's Lean build fails after a pin or extraction change, self-healing-fv tries to
# repair the broken proofs and writes the result into one comment on the PR. It never pushes and never
# edits statements; a PR that does not qualify gets nothing posted.
# Off for one PR: the `no-self-heal` label. Off for the repo: the repository variable SELF_HEAL=off.
# How it works: https://github.com/Beneficial-AI-Foundation/self-healing-fv/blob/main/docs/ACTIONS.md
name: Self-heal
on:
  workflow_run:
    workflows: ["<Lean workflow name>", "<extraction workflow name>"]
    types: [completed]
  workflow_dispatch:
    inputs:
      pr: {description: "PR number", required: true}
permissions:
  contents: read
  pull-requests: write
  checks: read
  actions: read
  id-token: write   # keyless model access; on its own it grants nothing
jobs:
  self-heal:
    if: >-
      vars.SELF_HEAL != 'off' && (github.event_name == 'workflow_dispatch' ||
      (github.event.workflow_run.pull_requests[0].number &&
      ((github.event.workflow_run.name == '<Lean workflow name>' &&
      (github.event.workflow_run.conclusion == 'failure' || github.event.workflow_run.conclusion == 'timed_out')) ||
      (github.event.workflow_run.name == '<extraction workflow name>' && github.event.workflow_run.conclusion == 'success'))))
    # Job-level, so a run whose job the `if` skips does not cancel a running repair.
    concurrency:
      group: self-heal-${{ github.event.workflow_run.pull_requests[0].number || inputs.pr }}
      cancel-in-progress: true
    uses: Beneficial-AI-Foundation/self-healing-fv/.github/workflows/pr-repair.yml@<full commit sha>
    with:
      target: <name>
      pr: ${{ github.event.workflow_run.pull_requests[0].number || inputs.pr }}
      per_run_usd: "15"
      anthropic_federation_rule_id: fdrl_...
      anthropic_organization_id: <organization uuid>
      anthropic_workspace_id: wrkspc_...
      anthropic_service_account_id: svac_...
```

- **Two kinds of names.** `workflows:` and the `if` use the **workflow names** (the top-level `name:` of the Lean and extraction workflow files, e.g. `Lean Verification`, `Aeneas extraction`). The target config's `[live]` uses the **check-run names** (the jobs' `name:`). Mixing them up is the most likely first-run failure.
- A repo with no extraction workflow lists only its Lean workflow and drops the extraction clause.
- **Pin a full commit SHA** of this repo that contains your target config. A new config or a fix here reaches your repo only when you move the pin.
- `pr-repair.yml` inputs: `target`, `pr` (required); `runner` (default `ubuntu-latest`), `agent` (default on; off = the no-model sweep only), `per_run_usd` (default `15`), `per_run_minutes` (default `120`), and the four `anthropic_*` IDs. Secrets: `ANTHROPIC_API_KEY` only if you use a key instead of the rule (no `anthropic_*` inputs), `SHFV_TOKEN` only for a private copy of a target.
- `workflow_run` fires only from the file on the default branch: the caller acts once merged.
- Permissions can sit at the workflow level (as here, and in the SPQR and libsignal-verify callers) or on the job (ACTIONS.md's example); both work. A `secrets:` block is needed only for a key instead of the rule.

## 6. The weekly Aeneas update (optional)

Add a `[bump]` section (CONFIG.md section 10) when the repo pins Aeneas by release tag and has scripts that install Aeneas and re-extract. Every target with `[bump]` (except a `library = true` one, which is bumped inside its dependent's run) is picked up by `toolchain-bump.yml` on Monday 02:41 UTC; its results go to the tracking issue. Try it locally first; it needs the target's extraction prerequisites (often Node, `rustup`, `protoc`):

```
GH_TOKEN=$(gh auth token) uv run shfv bump --target <name> --repo <clone> --check       # current pin, newest release
GH_TOKEN=$(gh auth token) uv run shfv bump --target <name> --repo <clone> --no-agent    # bump, extract, build, sweep
```

Outcomes in `bump.json`: `up-to-date`, `built` (nothing broke), `broken` (then repaired), `extraction-failed`, `setup-failed`, `dependency-behind`. If the build fails because another Lake dependency is still on the old Lean, add it to `dependencies` (`lean_tag = true` when upstream tags each Lean release). The weekly run's model access uses this repo's own federation rule; nothing is needed in the target repo.

## 7. The first live run: where to look

Open a PR that changes a pin (or dispatch the caller with a PR number: Actions → Self-heal → Run workflow, **from the default branch**: the federation rule matches `ref`, so a dispatch from another branch gets a 401). Then:

| Symptom | Where to look | Likely cause |
|---|---|---|
| No Self-heal run at all | the target's Actions tab | The caller is not on the default branch, or its `workflows:` names do not match the workflow names exactly. |
| Self-heal ran, job skipped | the run's job list | The `if`: the Lean run did not fail, the event had no PR (a push with no open PR), or `SELF_HEAL=off`. |
| `select` ran, nothing posted | the `select` job's summary, artifact `decisions-<pr>-…` | A selection rule: "no \"…\" check on this head" (wrong `lean_check` name), "waiting for …" (the extraction check is still running; the run after it decides), "changes proofs only", fork, untrusted author, label, already run on this head. |
| `select` fails with a `KeyError` | the `Decide` step's log | No `[live]` section, or no `mining/repos.json` entry for `<name>`, at the pinned commit. |
| The repair job refuses to start | the run's annotations | The caller grants less than the called job asks for: add `id-token: write`. |
| "Couldn't check this PR" with a 401 or "federation" in the reason | the repair job's log (`wif: GitHub OIDC token claims: …`, printed once) and the Console's history tab | The rule does not match the token: compare `sub`, `repository_id`, `event_name`, `job_workflow_ref` with the rule (section 4). |
| "Couldn't check this PR" for another reason | the repair job's log and the run summary's `report.md` | An infrastructure failure (build timeout, disk, a toolchain download), or `gate-unavailable` (the gate could not decide: often a check module that is not listed). Not a statement about the proofs. |
| A Repair section that names protected files you consider proofs, or misses an audited library | the report's audit | Fix `[protected]` or `root_modules`, merge here, move the pin. |

## 8. What to do when the bot comments

For the maintainers of a target repo. The comment's headline says which case it is.

- **✅ Repaired.** Every proof that broke was repaired, and the gate checked the repair mechanically: no statement or definition changed, no new axiom or `sorry`, a clean rebuild, a kernel re-check. Apply it with the one-line command in the comment (it downloads `repair.patch` from the run and runs `git apply`), review the diff like any other, and push. Flags (🏷️) say what the acceptance rests on: an inherited `sorry`, native code, an axiom the PR itself added.
- **🟡 Partly repaired.** Some proofs are repaired and accepted; the rest need a human or wait on those that do. Apply the patch for what was fixed (CI stays red), then fix the rest; the next push runs the bot again.
- **⚠️ Needs a human.** Each item says why:
  - *a statement or definition no longer type-checks* (`statement-must-change`): the change altered what the theorem is about. Someone who owns the spec decides what it should now say. The bot never edits statements.
  - *a theorem this PR added fails* (`added-by-pr`): it has no earlier version to hold the bot to.
  - *extracted code does not build* (`extraction-setup`): fix the extraction or its patches first.
  - *a protected copy of upstream code no longer builds* (`upstream-copy`): re-copy it from upstream (the report links the upstream file and, when it can, the one-line upstream change).
  - *proof not repaired* (`proof-hard`, `gate-rejected`): the agent ran out of attempts or budget, or the gate refused its proof. Repair it by hand.
  - *waiting* (`blocked-on`): it depends on something above; fix that first.
- **✅ Nothing to repair.** The head builds on the runner: a flaky or since-fixed failure, or a CI failure that is not a build error (warnings as errors, a linter).
- **🟡 Not accepted yet.** Every check passed except the kernel re-check, which did not run. Treat it as unchecked.
- **⚪ Couldn't check.** The run failed for a reason that says nothing about the proofs (an infrastructure failure, or the gate could not decide). The link goes to the run; re-run it, or push again. If it repeats, tell this repo's maintainers.
- **"This PR's own changes".** Separately from any repair, the comment lists the statements, definitions, axioms and trusted models the PR itself changed. The gate does not judge them; a reviewer should.
- **Nothing posted.** The PR did not qualify (see section 7). That is the normal case for most PRs.

For the weekly update, each row of the tracking-issue comment says the same per target, plus: *extraction failed* (the target's own extraction script failed: a likely Aeneas or Charon regression, the bot stops there), *blocked on dependencies* (`dependency-behind`: a Lake dependency must move to the new Lean first; the row names it), and *up to date*. The branch is in the run's artifacts (`branch.bundle`); opening the PR is by hand for now.

Turning it off: the `no-self-heal` label for one PR, the repository variable `SELF_HEAL=off` for the repo, or delete the caller.
