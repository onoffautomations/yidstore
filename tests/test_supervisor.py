"""Supervisor communication in apps.py (HA 2026.12 socket migration)."""
from __future__ import annotations

import asyncio
import logging
import sys
import types
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from yarl import URL

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

class FakeSupervisor:
    """A real aiohttp server on a Unix socket that records every request."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.routes: dict[tuple[str, str], object] = {}

    def on(self, method: str, path: str, handler) -> None:
        self.routes[(method.upper(), path)] = handler

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = None
        if request.can_read_body:
            try:
                body = await request.json()
            except Exception:
                body = await request.text()
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "headers": dict(request.headers),
                "body": body,
            }
        )
        handler = self.routes.get((request.method, request.path))
        if handler is None:
            return web.json_response({"result": "error", "message": "not found"}, status=404)
        return await handler(request)


@pytest.fixture
async def supervisor(tmp_path):
    sup = FakeSupervisor()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", sup._handle)
    runner = web.AppRunner(app)
    await runner.setup()
    sock = str(tmp_path / "supervisor.sock")
    site = web.UnixSite(runner, sock)
    await site.start()
    sup.socket = sock
    yield sup
    await runner.cleanup()


def install_core_connection(monkeypatch, connection_factory):
    """Provide hassio.handler.get_supervisor_connection like HA 2026.12."""
    handler = types.ModuleType("homeassistant.components.hassio.handler")
    calls = []

    def get_supervisor_connection(hass):
        calls.append(hass)
        return connection_factory(hass)

    handler.get_supervisor_connection = get_supervisor_connection
    monkeypatch.setitem(sys.modules, "homeassistant.components.hassio.handler", handler)
    return calls


def install_is_hassio(monkeypatch, value: bool):
    hassio = types.ModuleType("homeassistant.components.hassio")
    hassio.is_hassio = lambda hass: value
    monkeypatch.setitem(sys.modules, "homeassistant.components.hassio", hassio)


class RecordingSession:
    """Stands in for HA's shared TCP client session (legacy path)."""

    closed = False

    def __init__(self, status=200, payload=None) -> None:
        self.calls: list[dict] = []
        self.status = status
        self.payload = payload if payload is not None else {"result": "ok", "data": {}}

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        outer = self

        class _Resp:
            status = outer.status

            async def json(self, content_type=None):
                return outer.payload

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return _Resp()


# --------------------------------------------------------------------------
# supervisor_available()
# --------------------------------------------------------------------------

async def test_available_with_socket_only(apps_module, hass, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_SOCKET", "/run/supervisor.sock")
    assert apps_module.supervisor_available(hass) is True


async def test_available_from_is_hassio_without_any_env(apps_module, hass, monkeypatch):
    install_is_hassio(monkeypatch, True)
    assert apps_module.supervisor_available(hass) is True


async def test_available_from_helpers_is_hassio(apps_module, hass, monkeypatch):
    # Home Assistant 2026.12 keeps is_hassio in homeassistant.helpers.hassio.
    helper = types.ModuleType("homeassistant.helpers.hassio")
    helper.is_hassio = lambda hass: True
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.hassio", helper)
    assert apps_module.supervisor_available(hass) is True


async def test_available_from_loaded_hassio_component(apps_module, hass):
    hass.config.components.add("hassio")
    assert apps_module.supervisor_available(hass) is True


async def test_available_legacy_token_only(apps_module, hass, monkeypatch):
    # Older Home Assistant: no socket, the token is how Core reaches it.
    install_is_hassio(monkeypatch, False)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "legacy")
    assert apps_module.supervisor_available(hass) is True


async def test_not_available_without_supervisor(apps_module, hass, monkeypatch):
    install_is_hassio(monkeypatch, False)
    assert apps_module.supervisor_available(hass) is False


async def test_is_hassio_errors_are_ignored(apps_module, hass, monkeypatch):
    hassio = types.ModuleType("homeassistant.components.hassio")

    def boom(hass):
        raise RuntimeError("not set up")

    hassio.is_hassio = boom
    monkeypatch.setitem(sys.modules, "homeassistant.components.hassio", hassio)
    assert apps_module.supervisor_available(hass) is False


# --------------------------------------------------------------------------
# _sup(): transport selection
# --------------------------------------------------------------------------

async def test_no_supervisor_returns_none(apps_module, hass):
    assert await apps_module._sup(hass, "get", "/addons") is None


async def test_core_connection_over_socket_sends_no_token(apps_module, hass, monkeypatch, supervisor):
    """HA 2026.12+: reuse Core's socket connection; no Authorization header."""
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "must-not-be-sent")

    async def addons(request):
        return web.json_response({"result": "ok", "data": {"addons": [{"slug": "a"}, "junk"]}})

    supervisor.on("GET", "/addons", addons)
    session = aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=supervisor.socket))
    try:
        calls = install_core_connection(
            monkeypatch,
            lambda h: types.SimpleNamespace(
                session=session,
                base_url=URL("http://localhost"),
                unix_socket=Path(supervisor.socket),
                auth_headers={},
            ),
        )
        assert await apps_module._installed_addons(hass) == [{"slug": "a"}]
    finally:
        await session.close()
    assert calls == [hass]
    req = supervisor.requests[-1]
    assert req["method"] == "GET" and req["path"] == "/addons"
    assert "Authorization" not in req["headers"]


async def test_core_connection_tcp_uses_its_own_headers(apps_module, hass, monkeypatch):
    """HA 2026.12 under a Supervisor without a socket: Core's headers, Core's URL."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "tok")
    session = RecordingSession(payload={"result": "ok", "data": {"version": "1"}})
    install_core_connection(
        monkeypatch,
        lambda h: types.SimpleNamespace(
            session=session,
            base_url=URL("http://172.30.32.2"),
            unix_socket=None,
            auth_headers={"Authorization": "Bearer tok"},
        ),
    )
    res = await apps_module._sup(hass, "get", "/core/info")
    assert res == (200, {"result": "ok", "data": {"version": "1"}})
    call = session.calls[0]
    assert call["url"] == "http://172.30.32.2/core/info"
    assert call["headers"] == {"Authorization": "Bearer tok"}


async def test_socket_without_core_helper_uses_own_socket_session(apps_module, hass, monkeypatch, supervisor):
    """Socket offered but no helper: our own socket session, token never sent."""
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "must-not-be-sent")

    async def options(request):
        return web.json_response({"result": "ok", "data": {}})

    supervisor.on("POST", "/addons/x/options", options)
    try:
        res = await apps_module._sup(hass, "post", "/addons/x/options", {"boot": "auto", "watchdog": True})
        assert res == (200, {"result": "ok", "data": {}})
        # Same session reused; closed with Home Assistant.
        first = hass.data[apps_module._SOCKET_SESSION_KEY]
        await apps_module._sup(hass, "post", "/addons/x/options", {"watchdog": False})
        assert hass.data[apps_module._SOCKET_SESSION_KEY] is first
        assert [e for e, _ in hass.bus.listeners] == ["homeassistant_close"]
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert hass.data[apps_module._SOCKET_SESSION_KEY].closed
    assert [r["body"] for r in supervisor.requests] == [
        {"boot": "auto", "watchdog": True},
        {"watchdog": False},
    ]
    assert all("Authorization" not in r["headers"] for r in supervisor.requests)


async def test_failing_core_helper_falls_back_to_socket(apps_module, hass, monkeypatch, supervisor):
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "must-not-be-sent")

    def broken(h):
        raise KeyError("SUPERVISOR")

    install_core_connection(monkeypatch, broken)

    async def info(request):
        return web.json_response({"result": "ok", "data": {"state": "started"}})

    supervisor.on("GET", "/addons/x/info", info)
    try:
        res = await apps_module._sup(hass, "get", "/addons/x/info")
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res == (200, {"result": "ok", "data": {"state": "started"}})
    assert "Authorization" not in supervisor.requests[-1]["headers"]


async def test_legacy_token_over_tcp_on_older_home_assistant(apps_module, hass, monkeypatch):
    """No socket and no helper (HA before 2026.12): unchanged token request."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "legacy")
    session = RecordingSession(payload={"result": "ok", "data": {"addons": []}})
    monkeypatch.setattr(apps_module, "async_get_clientsession", lambda h: session)
    res = await apps_module._sup(hass, "post", "/store/reload", timeout=300)
    assert res == (200, {"result": "ok", "data": {"addons": []}})
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://supervisor/store/reload"
    assert call["headers"] == {"Authorization": "Bearer legacy"}
    assert call["timeout"].total == 300


# --------------------------------------------------------------------------
# _sup(): response and error handling (unchanged behaviour)
# --------------------------------------------------------------------------

async def test_error_status_and_message_preserved(apps_module, hass, monkeypatch, supervisor):
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)

    async def bad(request):
        return web.json_response({"result": "error", "message": "App is not available"}, status=400)

    supervisor.on("POST", "/store/addons/x/install", bad)
    try:
        res = await apps_module._sup(hass, "post", "/store/addons/x/install", timeout=3600)
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res[0] == 400
    assert not apps_module._ok(res)
    assert apps_module._message(res) == "App is not available"


async def test_non_json_body_gives_none_data(apps_module, hass, monkeypatch, supervisor):
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)

    async def plain(request):
        return web.Response(text="502: Bad Gateway", status=502)

    supervisor.on("POST", "/addons/x/restart", plain)
    try:
        res = await apps_module._sup(hass, "post", "/addons/x/restart", timeout=300)
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res == (502, None)
    assert apps_module._message(res) == "HTTP 502"


async def test_timeout_returns_none_and_warns(apps_module, hass, monkeypatch, supervisor, caplog):
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)

    async def slow(request):
        await asyncio.sleep(2)
        return web.json_response({})

    supervisor.on("POST", "/addons/x/rebuild", slow)
    caplog.set_level(logging.WARNING)
    try:
        res = await apps_module._sup(hass, "post", "/addons/x/rebuild", timeout=0.2)
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res is None
    assert apps_module._message(res) == "Supervisor not reachable"
    assert "Supervisor POST /addons/x/rebuild failed" in caplog.text


async def test_unreachable_socket_returns_none(apps_module, hass, monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("SUPERVISOR_SOCKET", str(tmp_path / "missing.sock"))
    caplog.set_level(logging.WARNING)
    try:
        res = await apps_module._sup(hass, "get", "/addons")
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res is None
    assert "Supervisor GET /addons failed" in caplog.text


async def test_closed_socket_session_is_replaced(apps_module, hass, monkeypatch, supervisor):
    monkeypatch.setenv("SUPERVISOR_SOCKET", supervisor.socket)

    async def ok(request):
        return web.json_response({"result": "ok", "data": {}})

    supervisor.on("POST", "/addons/x/stop", ok)
    try:
        await apps_module._sup(hass, "post", "/addons/x/stop")
        await hass.data[apps_module._SOCKET_SESSION_KEY].close()
        res = await apps_module._sup(hass, "post", "/addons/x/stop")
    finally:
        for _event, cb in hass.bus.listeners:
            await cb(None)
    assert res == (200, {"result": "ok", "data": {}})
