# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tools.check_spec_drift`` against a fake panel shaped like AMP 3.0.5's API browser."""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tools import check_spec_drift as drift

TOKEN = "session-token-for-tests"
SPEC = {"openapi": "3.1.1", "info": {"version": "1.0.0"}, "paths": {}, "servers": [{"url": "http://panel"}]}


def fake_panel(*, spec_path: str = "/scalar/openapi/v1.json", diagnostics: int = 200) -> web.Application:
    async def login(request: web.Request) -> web.Response:
        return web.json_response({"token": TOKEN, "expiration": "2099-01-01T00:00:00Z"})

    async def spec(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        return web.json_response(SPEC)

    async def support(request: web.Request) -> web.Response:
        body = {"ampVersion": "3.0.5.0", "codename": "Neptune", "buildCommit": "abc1234", "hostname": "secret-host"}
        return web.json_response(body, status=diagnostics)

    async def no_content(request: web.Request) -> web.Response:
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/api/Auth/login", login)
    app.router.add_post("/api/Auth/logout", no_content)
    app.router.add_get(spec_path, spec)
    app.router.add_get("/api/support/diagnostics", support)
    return app


async def fetch(app: web.Application) -> tuple[dict, str | None]:
    async with TestServer(app) as server:
        return await drift.fetch_spec(str(server.make_url("")).rstrip("/"), "bot", "pw")


@pytest.mark.parametrize("path", ["/scalar/openapi/v1.json", "/scalar/openapi/session.json"])
async def test_reads_the_spec_with_the_session_token_and_drops_the_address(path):
    spec, build = await fetch(fake_panel(spec_path=path))
    assert spec["openapi"] == "3.1.1"
    assert "servers" not in spec
    assert build == '3.0.5.0 "Neptune" (abc1234)'  # versions only, never the hostname


async def test_an_account_that_cannot_see_diagnostics_still_gets_the_spec():
    spec, build = await fetch(fake_panel(diagnostics=403))
    assert spec["openapi"] == "3.1.1"
    assert build is None


async def test_says_what_it_tried_when_there_is_no_spec():
    with pytest.raises(drift.SpecUnavailable, match="scalar/openapi/v1.json"):
        await fetch(fake_panel(spec_path="/elsewhere.json"))


def test_the_password_comes_from_the_keyring_like_the_bot(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("AMP_URL=http://127.0.0.1:1\nAMP_USERNAME=bot\n", encoding="utf-8")
    for name in ("AMP_URL", "AMP_USERNAME", "AMP_PASSWORD", "AMP_PASSWORD_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(drift.secretstore, "keyring_get", lambda name: "stored-password")
    monkeypatch.setattr(drift.getpass, "getpass", lambda prompt: pytest.fail("asked for a password"))
    seen = {}

    async def fake_fetch(url, username, password):
        seen["password"] = password
        return dict(SPEC), "3.0.5.0"

    monkeypatch.setattr(drift, "fetch_spec", fake_fetch)
    out = tmp_path / "new" / "spec.json"
    drift.main(["--env-file", str(env_file), "--save", str(out)])

    assert seen["password"] == "stored-password"
    assert json.loads(out.read_text(encoding="utf-8"))["openapi"] == "3.1.1"
    assert out.with_suffix(".build.txt").read_text(encoding="utf-8") == "3.0.5.0\n"
    printed = capsys.readouterr().out
    assert "Panel build: AMP 3.0.5.0" in printed
    assert "stored-password" not in printed
