# -*- coding: utf-8 -*-
"""阻止 macOS 空闲休眠（caffeinate）的引用计数管理。

监控/爬虫任务运行期间保持系统唤醒，避免任务被系统休眠挂起造成长时间断档。
- 仅在 macOS 且系统存在 caffeinate 时生效，其他平台静默返回 False；
- 引用计数：监控与爬虫子进程可同时持有，只启动一个 caffeinate，全部释放后才退出；
- 使用 `caffeinate -i -s -m -w <当前服务pid>`：阻止空闲/系统/磁盘休眠，且服务进程异常退出时
  caffeinate 会自动结束，不会永久霸占防休眠锁；
- 设 DISABLE_SLEEP_GUARD=1 可禁用（测试隔离用）。
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import threading
from typing import Optional

_LOCK = threading.Lock()
_PROC: Optional[subprocess.Popen] = None
_REFCOUNT = 0


def _disabled() -> bool:
    return os.getenv("DISABLE_SLEEP_GUARD", "").strip().lower() in ("1", "true", "yes", "on")


def _is_supported() -> bool:
    return sys.platform == "darwin" and shutil.which("caffeinate") is not None


def _spawn_caffeinate() -> Optional[subprocess.Popen]:
    return subprocess.Popen(
        ["caffeinate", "-i", "-s", "-m", "-w", str(os.getpid())],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def acquire_sleep_guard() -> bool:
    """获取防休眠锁（引用计数 +1）。返回 True 表示当前确有 caffeinate 在生效。"""
    global _PROC, _REFCOUNT
    if _disabled() or not _is_supported():
        return False
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            _REFCOUNT += 1
            return True
        try:
            proc = _spawn_caffeinate()
        except Exception:
            proc = None
        if proc is None or proc.poll() is not None:
            return False
        _PROC = proc
        _REFCOUNT = 1
        return True


def release_sleep_guard() -> bool:
    """释放防休眠锁（引用计数 -1）；计数归零时结束 caffeinate。返回 True 表示本次真正释放。"""
    global _PROC, _REFCOUNT
    with _LOCK:
        if _REFCOUNT > 0:
            _REFCOUNT -= 1
        if _REFCOUNT > 0:
            return False
        proc = _PROC
        _PROC = None
        _REFCOUNT = 0
        if proc is None:
            return False
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        return True


def is_sleep_guard_active() -> bool:
    with _LOCK:
        return _PROC is not None and _PROC.poll() is None


def sleep_guard_refcount() -> int:
    with _LOCK:
        return _REFCOUNT


def force_release_sleep_guard() -> None:
    """进程退出/测试清理用：忽略引用计数，直接结束 caffeinate。"""
    global _PROC, _REFCOUNT
    with _LOCK:
        _REFCOUNT = 0
        proc = _PROC
        _PROC = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass


atexit.register(force_release_sleep_guard)
