"""Keyless model access (shfv/wif.py): the token file stays fresh, the choice between WIF and the key
is made before anything runs from what the caller configured (no model call), and no credential
reaches the agent or the target's code beyond what its mode needs."""
from __future__ import annotations

import base64
import json
import os
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from shfv import wif
from shfv.agents import ADAPTERS
from shfv.agents.claude_code import ClaudeCode
from shfv.agents.codex_cli import CodexCLI

SPEC = wif.Keyless(audience="https://provider.example", required=("RULE", "ORG"), optional=("WORKSPACE",),
                   file_var="TOKEN_FILE")


def fake_jwt(n: int, **claims) -> str:
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'RS256'})}.{b64({'jti': str(n), **claims})}.sig{n}"


class Fetcher:
    def __init__(self, fail_from: int | None = None):
        self.n, self.fail_from, self.audiences = 0, fail_from, []

    def __call__(self, url, token, audience):
        self.n += 1
        self.audiences.append(audience)
        if self.fail_from is not None and self.n >= self.fail_from:
            raise OSError("down")
        return fake_jwt(self.n, sub="repo:o@1/r@2:ref:refs/heads/main", event_name="workflow_dispatch")


TAKEN = {"RULE": "fdrl_x", "ORG": "org-uuid", "WORKSPACE": "wrkspc_x",
         wif.REQUEST_VARS[0]: "https://example.invalid/token?api-version=2.0", wif.REQUEST_VARS[1]: "req"}


def test_take_from_env_removes_settings_and_the_minting_credential():
    env = {**TAKEN, "PATH": "/bin", "ANTHROPIC_API_KEY": "k"}
    taken = wif.take_from_env(SPEC, env)
    assert set(taken) == {"RULE", "ORG", "WORKSPACE", *wif.REQUEST_VARS}
    assert env == {"PATH": "/bin", "ANTHROPIC_API_KEY": "k"}  # the key is the caller's to pop


def test_an_adapter_without_keyless_access_still_loses_the_minting_credential():
    env = {**TAKEN, "PATH": "/bin"}
    assert set(wif.take_from_env(None, env)) == set(wif.REQUEST_VARS)
    assert "RULE" in env and not any(k in env for k in wif.REQUEST_VARS)


def test_refresher_keeps_a_fresh_private_token_file(tmp_path):
    f = Fetcher()
    r = wif.Refresher("u", "t", "aud", log=lambda s: None, interval=0.05, fetch=f, root=tmp_path)
    c = r.start()
    assert c["event_name"] == "workflow_dispatch" and f.audiences[0] == "aud"
    assert stat.S_IMODE(os.stat(r.dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(r.file).st_mode) == 0o600
    first = r.file.read_text()
    time.sleep(0.3)
    assert f.n >= 3 and r.file.read_text() != first  # each exchange finds a token not used before
    r.stop()
    assert not r.dir.exists()


def test_refresher_survives_failed_refreshes(tmp_path):
    logs = []
    r = wif.Refresher("u", "t", "aud", log=logs.append, interval=0.05, fetch=Fetcher(fail_from=2), root=tmp_path)
    r.start()
    time.sleep(0.2)
    assert r.failures >= 2 and r.file.is_file()  # the last good token stays; the run goes on
    assert any("could not refresh" in s for s in logs)
    r.stop()


def test_the_log_shows_claims_never_the_token(tmp_path):
    logs = []
    r = wif.Refresher("u", "t", "aud", log=logs.append, interval=60, fetch=Fetcher(), root=tmp_path)
    r.start()
    token = r.file.read_text()
    r.stop()
    assert logs and "sub=repo:o@1/r@2" in logs[0]
    assert all(token not in s and "sig1" not in s for s in logs)


def resolve(auth, taken, key, spec=SPEC, fetch=None, tmp=None):
    return wif.resolve(auth, spec, dict(taken), key, log=lambda s: None,
                       fetch=fetch or Fetcher(), root=tmp, interval=60)


def test_login_and_api_key_ignore_wif(tmp_path):
    assert resolve("login", TAKEN, "k", tmp=tmp_path) == ("login", None, None)
    assert resolve("api-key", TAKEN, "k", tmp=tmp_path) == ("api-key", None, "k")


def test_auto_without_wif_uses_the_key_or_stops(tmp_path):
    assert resolve("auto", {}, "k", tmp=tmp_path) == ("api-key", None, "k")
    assert resolve("auto", TAKEN, "k", spec=None, tmp=tmp_path) == ("api-key", None, "k")  # e.g. codex
    with pytest.raises(wif.WifError):
        resolve("auto", {}, None, tmp=tmp_path)


def test_auto_with_wif_configured_uses_wif_and_one_token_fetch(tmp_path):
    f = Fetcher()
    mode, w, key = resolve("auto", TAKEN, "k", fetch=f, tmp=tmp_path)
    try:
        assert (mode, key) == ("wif", None)
        env = w.agent_env()
        assert env == {"RULE": "fdrl_x", "ORG": "org-uuid", "WORKSPACE": "wrkspc_x", "TOKEN_FILE": str(w.file)}
        assert f.n == 1 and f.audiences == ["https://provider.example"]  # no probe exchange
    finally:
        w.stop()


def test_configured_wif_that_cannot_start_fails_loudly_never_falls_back(tmp_path):
    no_source = {"RULE": "r", "ORG": "o"}  # no id-token: write, no parent file
    for auth in ("auto", "wif"):
        with pytest.raises(wif.WifError, match="id-token"):
            resolve(auth, no_source, "k", tmp=tmp_path)
        with pytest.raises(wif.WifError, match="GitHub OIDC"):
            resolve(auth, TAKEN, "k", fetch=Fetcher(fail_from=1), tmp=tmp_path)
    assert not any(tmp_path.iterdir())  # the refresher cleaned up


def test_wif_requested_but_unavailable(tmp_path):
    with pytest.raises(wif.WifError, match="needs RULE, ORG"):
        resolve("wif", {"RULE": "r"}, None, tmp=tmp_path)
    with pytest.raises(wif.WifError, match="no keyless access"):
        resolve("wif", TAKEN, None, spec=None, tmp=tmp_path)


def test_a_parents_token_file_needs_no_refresher(tmp_path):
    token = tmp_path / "jwt"
    token.write_text(fake_jwt(1))
    f = Fetcher()
    mode, w, _ = resolve("wif", {"RULE": "r", "ORG": "o", "TOKEN_FILE": str(token)}, None, fetch=f, tmp=tmp_path)
    assert mode == "wif" and w.refresher is None and f.n == 0
    assert w.agent_env()["TOKEN_FILE"] == str(token)


def test_fetch_asks_github_for_the_given_audience():
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            got["path"], got["auth"] = self.path, self.headers.get("Authorization")
            body = json.dumps({"value": fake_jwt(7)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    jwt = wif.fetch_github_token(f"http://127.0.0.1:{srv.server_port}/t?api-version=2.0", "req",
                                 "https://api.anthropic.com")
    srv.server_close()
    assert jwt == fake_jwt(7)
    assert got["auth"] == "bearer req"
    assert got["path"].endswith("&audience=https%3A%2F%2Fapi.anthropic.com")


# ------------------------------------------------------------------ the adapters

def test_every_adapter_declares_its_keyless_access():
    for cls in ADAPTERS.values():
        assert hasattr(cls, "keyless")
    assert ClaudeCode.keyless.audience == "https://api.anthropic.com"
    assert ClaudeCode.keyless.file_var == "ANTHROPIC_IDENTITY_TOKEN_FILE"
    assert CodexCLI.keyless is None


@pytest.fixture
def ci_env(monkeypatch):
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://example.invalid")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "req")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stray")


def test_wif_agent_gets_ids_and_file_only(tmp_path, ci_env):
    k = ClaudeCode.keyless
    w = {k.required[0]: "fdrl_x", k.required[1]: "o", k.file_var: str(tmp_path / "d" / "github-oidc.jwt")}
    a = ClaudeCode(model="m", wif=w)
    env = a._env(tmp_path, tmp_path)
    assert a.auth == "wif"
    assert env[k.required[0]] == "fdrl_x" and env[k.file_var].endswith("github-oidc.jwt")
    assert "ANTHROPIC_API_KEY" not in env  # a key would silently win over WIF
    assert not any(v.startswith("ACTIONS_ID_TOKEN_REQUEST_") for v in env)
    d = str(tmp_path / "d").lstrip("/")
    assert f"Read(//{d}/**)" in a._denied() and f"Edit(//{d}/**)" in a._denied()


def test_no_mode_passes_the_minting_credential(tmp_path, ci_env):
    for a in (ClaudeCode(model="m"), ClaudeCode(model="m", api_key="k"), CodexCLI(model="m"),
              CodexCLI(model="m", api_key="k")):
        env = a._env(tmp_path, tmp_path)
        assert not any(v.startswith("ACTIONS_ID_TOKEN_REQUEST_") for v in env)
    assert ClaudeCode(model="m", api_key="k")._env(tmp_path, tmp_path)["ANTHROPIC_API_KEY"] == "k"
    assert ClaudeCode(model="m")._denied() == ClaudeCode(model="m", api_key="k")._denied()


def test_key_and_wif_together_are_refused():
    with pytest.raises(ValueError):
        ClaudeCode(model="m", api_key="k", wif={"ANTHROPIC_IDENTITY_TOKEN_FILE": "/x"})


def test_a_refused_token_exchange_is_an_error_not_a_finished_attempt(tmp_path, monkeypatch):
    """Without a probe call, a rule that refuses the job shows up in the agent's first call. Claude Code
    ends that session as "success" with the API error as its text; the attempt must say error."""
    from shfv.agents.base import Budget, RepairTask
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    events = [{"type": "system", "subtype": "init", "model": "m"},
              {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1,
               "result": "API Error: Token exchange failed with status 403", "usage": {}}]
    (bin_ / "claude").write_text("#!/bin/sh\ncat <<'X'\n" + "\n".join(json.dumps(e) for e in events) + "\nX\n")
    (bin_ / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    task = RepairTask(case_id="c", theorem="T.t", decl="t", file="T.lean", line=1, errors=[], cause="aeneas",
                      trigger="x", toolchain="leanprover/lean4:v4.0.0")
    ws = tmp_path / "ws"
    ws.mkdir()
    att = ClaudeCode(model="m").run(task, ws, Budget(usd=None, minutes=1, turns=None), tmp_path / "log",
                                    lambda s: None)
    assert att.stop == "error" and "Token exchange failed" in att.error
    assert att.turns == 0  # no model reply: the pipeline's infrastructure failure, not a retry
