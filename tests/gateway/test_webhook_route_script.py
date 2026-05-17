import asyncio
import os
from pathlib import Path

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.webhook import WebhookAdapter


def _make_adapter() -> WebhookAdapter:
    return WebhookAdapter(
        PlatformConfig(
            enabled=True,
            extra={"host": "127.0.0.1", "port": 0, "routes": {}},
        )
    )


class _TimeoutProc:
    def __init__(self):
        self.returncode = None
        self.kill_calls = 0
        self.wait_calls = 0
        self.communicate_calls = []

    async def communicate(self, stdin_bytes):
        self.communicate_calls.append(stdin_bytes)
        await asyncio.sleep(3600)

    def kill(self):
        self.kill_calls += 1
        self.returncode = -9

    async def wait(self):
        self.wait_calls += 1
        return self.returncode


class _SuccessProc:
    def __init__(self):
        self.returncode = 0
        self.communicate_calls = []

    async def communicate(self, stdin_bytes):
        self.communicate_calls.append(stdin_bytes)
        return (b"ok\n", b"")

    def kill(self):  # pragma: no cover - defensive shape parity
        raise AssertionError("kill() should not be called on success")

    async def wait(self):  # pragma: no cover - defensive shape parity
        return self.returncode


@pytest.mark.asyncio
async def test_run_route_script_timeout_kills_and_reaps_child(monkeypatch, tmp_path):
    adapter = _make_adapter()
    script_path = tmp_path / "handler.py"
    script_path.write_text("print('unused')\n", encoding="utf-8")

    proc = _TimeoutProc()

    async def _fake_create_subprocess_exec(*args, **kwargs):
        return proc

    async def _fast_timeout(awaitable, timeout):
        assert timeout == 30
        awaitable.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(
        "gateway.platforms.webhook.asyncio.create_subprocess_exec",
        _fake_create_subprocess_exec,
    )
    monkeypatch.setattr("gateway.platforms.webhook.asyncio.wait_for", _fast_timeout)

    with pytest.raises(asyncio.TimeoutError):
        await adapter._run_route_script(
            str(script_path),
            {"hello": "world"},
            route_name="route-a",
            event_type="push",
            delivery_id="delivery-1",
        )

    assert proc.kill_calls == 1
    assert proc.wait_calls == 1


@pytest.mark.asyncio
async def test_run_route_script_route_env_overrides_outer_env(monkeypatch, tmp_path):
    adapter = _make_adapter()
    script_path = tmp_path / "handler.py"
    script_path.write_text("print('unused')\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_WEBHOOK_ROUTE", "outer-route")
    monkeypatch.setenv("HERMES_WEBHOOK_EVENT", "outer-event")
    monkeypatch.setenv("HERMES_WEBHOOK_DELIVERY_ID", "outer-delivery")

    proc = _SuccessProc()
    captured = {}

    async def _fake_create_subprocess_exec(*args, **kwargs):
        captured["cmd"] = args
        captured["cwd"] = kwargs.get("cwd")
        captured["env"] = dict(kwargs.get("env") or {})
        return proc

    monkeypatch.setattr(
        "gateway.platforms.webhook.asyncio.create_subprocess_exec",
        _fake_create_subprocess_exec,
    )

    output = await adapter._run_route_script(
        str(script_path),
        {"hello": "world"},
        route_name="inner-route",
        event_type="inner-event",
        delivery_id="inner-delivery",
        workdir=str(tmp_path),
    )

    assert output == "ok"
    assert captured["cwd"] == str(Path(tmp_path).expanduser())
    assert captured["env"]["HERMES_WEBHOOK_ROUTE"] == "inner-route"
    assert captured["env"]["HERMES_WEBHOOK_EVENT"] == "inner-event"
    assert captured["env"]["HERMES_WEBHOOK_DELIVERY_ID"] == "inner-delivery"
    assert captured["env"]["HERMES_WEBHOOK_ROUTE"] != os.environ["HERMES_WEBHOOK_ROUTE"]
    assert captured["env"]["HERMES_WEBHOOK_EVENT"] != os.environ["HERMES_WEBHOOK_EVENT"]
    assert captured["env"]["HERMES_WEBHOOK_DELIVERY_ID"] != os.environ["HERMES_WEBHOOK_DELIVERY_ID"]
