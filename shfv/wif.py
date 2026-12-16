"""Keyless model access: workload identity federation (WIF) from GitHub Actions (DESIGN.md §9.3).

Instead of a stored API key, the job proves which workflow it is with a GitHub OIDC token, and the
agent's harness exchanges that token for a short-lived model token under a federation rule the
model's owner set up with the provider. Nothing secret is stored: the rule's IDs are plain
configuration (workflow inputs or repository variables).

This module is provider-neutral. An adapter that supports keyless access declares a `Keyless` (the
token audience, the variables its harness reads, the variable naming the token file); an adapter
without one runs on its login or its API key only. Claude Code's (Anthropic's Claude Console WIF) is
in agents/claude_code.py.

Three facts shape it (Claude Console docs, "Workload identity federation", 2026-12; the same holds
for any harness that re-reads a token file):
- The harness reads the token file again before every exchange, and each GitHub token can be
  exchanged once. So the file must hold a fresh token before each exchange.
- A fresh GitHub token lives about 5 minutes, and the model token it buys at most twice that, so a
  run of hours exchanges many times. A `Refresher` thread rewrites the file every REFRESH_SECONDS.
- A key in the harness's environment may silently win over WIF (Claude Code's does). So the choice
  is made here, before the agent starts, and the agent gets either the WIF variables or the key,
  never both. There is no probe call: with WIF configured the run uses WIF, and a rule that refuses
  the job fails the run loudly instead of falling back to a key.

The credential that mints GitHub tokens (ACTIONS_ID_TOKEN_REQUEST_URL/TOKEN, present in every step of
a job with `id-token: write`) is taken out of this process's environment first, whatever the
adapter, so the target's builds, the gate and the agent never inherit it; only the refresher holds
it. The token file sits in a private directory outside the workspace; adapters deny their agent
reads there.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

REQUEST_VARS = ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")
REFRESH_SECONDS = 30
# Claims worth printing once per run: what a federation rule matches on. Never the token itself.
SHOWN_CLAIMS = ("sub", "repository", "repository_id", "ref", "event_name", "workflow_ref",
                "job_workflow_ref", "job_workflow_sha")


@dataclass(frozen=True)
class Keyless:
    """How an adapter's harness takes a GitHub OIDC token instead of a key."""
    audience: str                 # the `aud` the provider's rule expects
    required: tuple[str, ...]     # variables that must be set to use WIF (e.g. the rule's ID)
    optional: tuple[str, ...]     # passed on when set
    file_var: str                 # the variable naming the token file the harness reads

    @property
    def id_vars(self) -> tuple[str, ...]:
        return (*self.required, *self.optional)


class WifError(RuntimeError):
    pass


def take_from_env(spec: Keyless | None, env: dict | None = None) -> dict:
    """Remove GitHub's token-minting credential, and the adapter's WIF settings if it has any, from
    `env` (default: this process's environment) and return them. Called once, before anything runs
    the target's code."""
    env = os.environ if env is None else env
    names = (*REQUEST_VARS, *((*spec.id_vars, spec.file_var) if spec else ()))
    return {k: env.pop(k) for k in names if env.get(k)}


def configured(spec: Keyless | None, taken: dict) -> bool:
    return bool(spec) and all(taken.get(k) for k in spec.required)


def fetch_github_token(url: str, request_token: str, audience: str, timeout: float = 30) -> str:
    """A fresh GitHub OIDC token for `audience` (GitHub's documented request: the job's request URL,
    the request token as bearer)."""
    sep = "&" if urllib.parse.urlparse(url).query else "?"
    req = urllib.request.Request(f"{url}{sep}audience={urllib.parse.quote(audience, safe='')}",
                                 headers={"Authorization": f"bearer {request_token}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        value = json.loads(r.read()).get("value")
    if not value or value.count(".") != 2:
        raise WifError("GitHub returned no OIDC token (does the job have `permissions: id-token: write`?)")
    return value


def claims(jwt: str) -> dict:
    """The token's payload, decoded without verification (for the log line only)."""
    try:
        part = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


def describe(c: dict) -> str:
    return ", ".join(f"{k}={c[k]}" for k in SHOWN_CLAIMS if k in c)


class Refresher:
    """Keeps a fresh GitHub OIDC token in a private file for the whole run (module docstring)."""

    def __init__(self, url: str, request_token: str, audience: str, log: Callable[[str], None] = print,
                 interval: float = REFRESH_SECONDS,
                 fetch: Callable[[str, str, str], str] = fetch_github_token, root: Path | None = None):
        self._url, self._request_token, self._audience, self._fetch = url, request_token, audience, fetch
        self.interval, self.log = interval, log
        base = root or Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
        self.dir = Path(tempfile.mkdtemp(prefix="shfv-wif-", dir=base))
        os.chmod(self.dir, 0o700)
        self.file = self.dir / "github-oidc.jwt"
        self.failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def rotate(self) -> dict:
        """Write a new token, atomically; returns its claims."""
        jwt = self._fetch(self._url, self._request_token, self._audience)
        tmp = self.dir / "next.jwt"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(jwt)
        os.replace(tmp, self.file)
        return claims(jwt)

    def start(self) -> dict:
        """The first token (failure raises), then the refresh thread."""
        c = self.rotate()
        self.log(f"wif: GitHub OIDC token claims: {describe(c)}")
        self._thread = threading.Thread(target=self._loop, name="wif-refresher", daemon=True)
        self._thread.start()
        return c

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.rotate()
                self.failures = 0
            except Exception as e:  # keep going: the next rotation may work, and the file still holds one
                self.failures += 1
                self.log(f"wif: could not refresh the GitHub OIDC token ({type(e).__name__}); retrying")

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        for p in (self.file, self.dir / "next.jwt"):
            p.unlink(missing_ok=True)
        try:
            self.dir.rmdir()
        except OSError:
            pass


class Wif:
    """WIF for one run: the IDs and a token file, from a refresher of our own or one a parent runs
    (shfv bump starts the refresher and hands each `shfv repair` the file)."""

    def __init__(self, spec: Keyless, taken: dict, refresher: Refresher | None = None):
        self.spec = spec
        self.ids = {k: taken[k] for k in spec.id_vars if taken.get(k)}
        self.refresher = refresher
        self.file = Path(refresher.file) if refresher else Path(taken[spec.file_var])

    @classmethod
    def start(cls, spec: Keyless, taken: dict, log: Callable[[str], None] = print, **kw) -> "Wif":
        """Our own refresher if this job can mint GitHub tokens, else a token file a parent keeps
        fresh. Raises WifError when neither is there, or the first token cannot be fetched."""
        if not configured(spec, taken):
            raise WifError(f"WIF needs {', '.join(spec.required)}")
        if all(taken.get(k) for k in REQUEST_VARS):
            r = Refresher(taken[REQUEST_VARS[0]], taken[REQUEST_VARS[1]], spec.audience, log=log, **kw)
            try:
                r.start()
            except Exception as e:
                r.stop()
                raise WifError(f"could not fetch a GitHub OIDC token: {e}") from e
            return cls(spec, taken, r)
        if taken.get(spec.file_var) and Path(taken[spec.file_var]).is_file():
            return cls(spec, taken)
        raise WifError("no GitHub OIDC token source: the job needs `permissions: id-token: write` "
                       f"(or a parent that sets {spec.file_var})")

    def agent_env(self) -> dict:
        """What the harness needs: the IDs and the token file. Never a key."""
        return {**self.ids, self.spec.file_var: str(self.file)}

    def stop(self) -> None:
        if self.refresher:
            self.refresher.stop()


def resolve(auth: str, spec: Keyless | None, taken: dict, api_key: str | None,
            log: Callable[[str], None] = print, **kw) -> tuple[str, Wif | None, str | None]:
    """The run's model access, decided before anything runs: (mode, wif, key), mode one of
    login, api-key, wif.

    - `login`, `api-key`: as before; WIF settings are ignored.
    - `wif`: WIF, or an error (the adapter has none, it is not configured, or no token source).
    - `auto`: WIF when it is configured (then exactly as `wif`: a failure is an error, not a fall
      back to the key); else the key; else an error. Which one is the caller's choice, by what it
      configures, never the bot's.
    """
    if auth in ("login", "api-key"):
        return auth, None, api_key if auth == "api-key" else None
    if auth == "wif" or configured(spec, taken):
        if spec is None:
            raise WifError("this adapter has no keyless access; use --auth api-key")
        w = Wif.start(spec, taken, log, **kw)
        log("wif: using keyless access (workload identity federation)")
        return "wif", w, None
    if api_key:
        return "api-key", None, api_key
    raise WifError("no model access: neither WIF settings nor an API key")
