# -*- coding: utf-8 -*-
"""防休眠守卫（macOS caffeinate）引用计数与启停集成测试。"""

import pytest

from tools import sleep_guard as sg


class _FakeProc:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self._rc = None

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True
        self._rc = 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True
        self._rc = -9


@pytest.fixture(autouse=True)
def _clean_guard():
    sg.force_release_sleep_guard()
    yield
    sg.force_release_sleep_guard()


def test_acquire_release_refcount_single_caffeinate(monkeypatch):
    monkeypatch.delenv("DISABLE_SLEEP_GUARD", raising=False)
    monkeypatch.setattr(sg, "_is_supported", lambda: True)
    procs = []

    def _fake_spawn():
        p = _FakeProc()
        procs.append(p)
        return p

    monkeypatch.setattr(sg, "_spawn_caffeinate", _fake_spawn)

    # 第一次获取：启动 caffeinate
    assert sg.acquire_sleep_guard() is True
    assert len(procs) == 1
    assert sg.sleep_guard_refcount() == 1
    assert sg.is_sleep_guard_active() is True

    # 第二次获取（如监控 + 爬虫子进程）：只加引用计数，不重复启动
    assert sg.acquire_sleep_guard() is True
    assert len(procs) == 1
    assert sg.sleep_guard_refcount() == 2

    # 释放一次：仍持有
    assert sg.release_sleep_guard() is False
    assert sg.is_sleep_guard_active() is True
    assert procs[0].terminated is False

    # 释放归零：结束 caffeinate
    assert sg.release_sleep_guard() is True
    assert procs[0].terminated is True
    assert sg.is_sleep_guard_active() is False
    assert sg.sleep_guard_refcount() == 0

    # 再次释放是安全的 no-op
    assert sg.release_sleep_guard() is False


def test_guard_disabled_by_env_or_unsupported_platform(monkeypatch):
    monkeypatch.setenv("DISABLE_SLEEP_GUARD", "1")
    assert sg.acquire_sleep_guard() is False

    monkeypatch.delenv("DISABLE_SLEEP_GUARD", raising=False)
    monkeypatch.setattr(sg, "_is_supported", lambda: False)
    assert sg.acquire_sleep_guard() is False
    assert sg.sleep_guard_refcount() == 0


def test_spawn_failure_does_not_leak_refcount(monkeypatch):
    monkeypatch.delenv("DISABLE_SLEEP_GUARD", raising=False)
    monkeypatch.setattr(sg, "_is_supported", lambda: True)

    def _boom():
        raise RuntimeError("caffeinate not found")

    monkeypatch.setattr(sg, "_spawn_caffeinate", _boom)
    assert sg.acquire_sleep_guard() is False
    assert sg.sleep_guard_refcount() == 0
    assert sg.is_sleep_guard_active() is False


def test_monitor_service_sleep_guard_helpers_idempotent(monkeypatch):
    from api.services.monitor_service import MonitorService

    calls = []
    monkeypatch.setattr(sg, "acquire_sleep_guard", lambda: calls.append("acquire") or True)
    monkeypatch.setattr(sg, "release_sleep_guard", lambda: calls.append("release") or True)

    svc = MonitorService()
    assert svc._acquire_sleep_guard() is True
    assert svc._acquire_sleep_guard() is True  # 已持有不重复获取
    assert svc._release_sleep_guard() is True
    assert svc._release_sleep_guard() is False  # 已释放不重复释放
    assert calls == ["acquire", "release"]


def test_crawler_manager_sleep_guard_helpers_idempotent(monkeypatch):
    from api.services.crawler_manager import crawler_manager

    calls = []
    monkeypatch.setattr(sg, "acquire_sleep_guard", lambda: calls.append("acquire") or True)
    monkeypatch.setattr(sg, "release_sleep_guard", lambda: calls.append("release") or True)
    monkeypatch.setattr(crawler_manager, "_sleep_guard_held", False)

    assert crawler_manager._acquire_sleep_guard() is True
    assert crawler_manager._acquire_sleep_guard() is True
    assert crawler_manager._release_sleep_guard() is True
    assert crawler_manager._release_sleep_guard() is False
    assert calls == ["acquire", "release"]
