"""Load ``custom_components/yidstore/apps.py`` without a full Home Assistant.

Only the few Home Assistant names ``apps.py`` imports at module level are
stubbed; everything Supervisor-related is set up per test.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "yidstore"


def _stub(name: str, **attrs) -> types.ModuleType:
    mod = sys.modules.get(name) or types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


class _HomeAssistantView:  # minimal stand-in for homeassistant.components.http
    pass


def _default_clientsession(hass):  # replaced per test where it matters
    raise AssertionError("async_get_clientsession was not expected here")


_stub("homeassistant")
_stub("homeassistant.components")
_stub("homeassistant.components.http", HomeAssistantView=_HomeAssistantView)
_stub("homeassistant.core", HomeAssistant=object)
_stub("homeassistant.helpers")
_stub("homeassistant.helpers.aiohttp_client", async_get_clientsession=_default_clientsession)
_stub("homeassistant.const", EVENT_HOMEASSISTANT_CLOSE="homeassistant_close")

# A package object for "custom_components.yidstore" that does not run its
# __init__.py (which needs the whole of Home Assistant), so ``from .const``
# in apps.py still resolves to the real const.py.
_stub("custom_components").__path__ = [str(ROOT / "custom_components")]
_pkg = _stub("custom_components.yidstore")
_pkg.__path__ = [str(PKG_DIR)]

_spec = importlib.util.spec_from_file_location(
    "custom_components.yidstore.apps", PKG_DIR / "apps.py"
)
apps = importlib.util.module_from_spec(_spec)
sys.modules["custom_components.yidstore.apps"] = apps
_spec.loader.exec_module(apps)


class FakeBus:
    def __init__(self) -> None:
        self.listeners: list[tuple[str, object]] = []

    def async_listen_once(self, event, cb):
        self.listeners.append((event, cb))


class FakeHass:
    def __init__(self) -> None:
        self.data: dict = {}
        self.config = types.SimpleNamespace(components=set())
        self.bus = FakeBus()


@pytest.fixture
def hass():
    return FakeHass()


@pytest.fixture
def apps_module():
    return apps


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """No Supervisor environment and no hassio helpers unless a test adds them."""
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.delitem(sys.modules, "homeassistant.helpers.hassio", raising=False)
    monkeypatch.delitem(sys.modules, "homeassistant.components.hassio", raising=False)
    monkeypatch.delitem(sys.modules, "homeassistant.components.hassio.handler", raising=False)
    yield
