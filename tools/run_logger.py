# -*- coding: utf-8 -*-
"""Persistent session logging helpers for terminal/server/monitor/CLI runs."""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[mK]")
_LOG_WRITE_LOCK = threading.Lock()
_LEADING_TS_RE = re.compile(r"^(\[\d{2}:\d{2}:\d{2}\]|\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})")

_ACTIVE_SESSION: Optional["RunLogSession"] = None


def strip_ansi(text: str) -> str:
    """Remove terminal ANSI color escape sequences from log lines."""
    return _ANSI_ESCAPE_RE.sub("", text or "")


def update_latest_symlink(target_path: Path, latest_name: str) -> Optional[Path]:
    """Create or update a `latest_*.log` symlink inside the same directory."""
    try:
        latest_path = target_path.parent / latest_name
        if latest_path.is_symlink() or latest_path.exists():
            try:
                latest_path.unlink()
            except OSError:
                return None
        latest_path.symlink_to(target_path.name)
        return latest_path
    except Exception:
        return None


def append_log_line(file_path: Optional[Path], line: str, include_timestamp: bool = True) -> None:
    """Thread-safely append a single ANSI-clean UTF-8 line to `file_path` and flush."""
    if file_path is None:
        return
    clean_line = strip_ansi(str(line or "")).rstrip("\r\n")
    if not clean_line:
        return
    if include_timestamp and not _LEADING_TS_RE.match(clean_line):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        out_line = f"[{ts}] {clean_line}\n"
    else:
        out_line = f"{clean_line}\n"
    with _LOG_WRITE_LOCK:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(file_path, "a", encoding="utf-8") as fh:
            fh.write(out_line)
            fh.flush()


class _TeeTextIO:
    """Mirror stdout/stderr writes to both the original terminal stream and a local file."""

    def __init__(self, orig_stream: Any, on_line: Callable[[str], None]):
        self._orig = orig_stream
        self._on_line = on_line
        self._buf = ""
        self._buf_lock = threading.Lock()

    def write(self, data: Any) -> int:
        if not isinstance(data, str):
            data = str(data)
        try:
            written = self._orig.write(data)
        except Exception:
            written = len(data)
        with self._buf_lock:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if line.strip():
                    self._on_line(line)
        return written if isinstance(written, int) else len(data)

    def flush(self) -> None:
        try:
            self._orig.flush()
        except Exception:
            pass

    def flush_pending(self) -> None:
        with self._buf_lock:
            if self._buf.strip():
                self._on_line(self._buf)
            self._buf = ""

    def isatty(self) -> bool:
        try:
            return bool(self._orig.isatty())
        except Exception:
            return False

    def fileno(self) -> int:
        return self._orig.fileno()

    @property
    def encoding(self) -> str:
        return getattr(self._orig, "encoding", "utf-8") or "utf-8"

    def __getattr__(self, name: str) -> Any:
        return getattr(self._orig, name)


class _MirrorLogHandler(logging.Handler):
    """Write Python logging records cleanly into the active run log file(s)."""

    def __init__(self, session: "RunLogSession"):
        super().__init__(level=logging.INFO)
        self._session = session

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self._session.write_log_line(msg, already_timestamped=True, to_extra=True)
        except Exception:
            pass


class RunLogSession:
    """Active persistent log session capturing stdout, stderr, and Python loggers."""

    def __init__(self, log_file: Path, latest_symlink_name: Optional[str] = None):
        self.log_file = log_file
        self.latest_symlink_name = latest_symlink_name
        self._orig_stdout: Any = None
        self._orig_stderr: Any = None
        self._tee_stdout: Optional[_TeeTextIO] = None
        self._tee_stderr: Optional[_TeeTextIO] = None
        self._log_handler: Optional[_MirrorLogHandler] = None
        self._rebound_handlers: list[tuple[logging.StreamHandler, Any]] = []
        self._extra_sink_getter: Optional[Callable[[], Optional[Path]]] = None
        self._installed = False

    def set_extra_sink_getter(self, getter: Optional[Callable[[], Optional[Path]]]) -> None:
        """Register optional secondary log target (e.g., active monitor session log)."""
        self._extra_sink_getter = getter

    def write_log_line(self, text: str, already_timestamped: bool = False, to_extra: bool = False) -> None:
        append_log_line(self.log_file, text, include_timestamp=not already_timestamped)
        if to_extra and self._extra_sink_getter:
            extra_path = self._extra_sink_getter()
            if extra_path and extra_path != self.log_file:
                append_log_line(extra_path, text, include_timestamp=not already_timestamped)

    def install(self) -> None:
        if self._installed:
            return
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr

        # Ensure console logging StreamHandlers keep writing directly to orig_stderr/orig_stdout
        # so logger records are NOT duplicated through _TeeTextIO while still captured by _MirrorLogHandler.
        loggers_to_check = [logging.getLogger("MediaCrawler"), logging.getLogger()]
        formatter = logging.Formatter(
            fmt="%(asctime)s %(name)s %(levelname)s [%(filename)s:%(lineno)d] - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        for lg in loggers_to_check:
            for h in lg.handlers:
                if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                    if getattr(h, "stream", None) is self._orig_stderr or getattr(h, "stream", None) is None:
                        self._rebound_handlers.append((h, h.stream))
                        h.setStream(self._orig_stderr)
                    elif getattr(h, "stream", None) is self._orig_stdout:
                        self._rebound_handlers.append((h, h.stream))
                        h.setStream(self._orig_stdout)

        self._tee_stdout = _TeeTextIO(self._orig_stdout, lambda line: self.write_log_line(line))
        self._tee_stderr = _TeeTextIO(self._orig_stderr, lambda line: self.write_log_line(line))
        sys.stdout = self._tee_stdout  # type: ignore[assignment]
        sys.stderr = self._tee_stderr  # type: ignore[assignment]

        handler = _MirrorLogHandler(self)
        mc_logger = logging.getLogger("MediaCrawler")
        if mc_logger.handlers:
            for h in mc_logger.handlers:
                if h.formatter is not None:
                    handler.setFormatter(h.formatter)
                    break
        if handler.formatter is None:
            handler.setFormatter(formatter)

        self._log_handler = handler
        mc_logger.addHandler(handler)
        root_logger = logging.getLogger()
        # Avoid duplicating MediaCrawler records (propagate=False on mc_logger)
        root_logger.addHandler(handler)

        if self.latest_symlink_name:
            update_latest_symlink(self.log_file, self.latest_symlink_name)

        self._installed = True
        append_log_line(
            self.log_file,
            f"=== Log session started (pid={os.getpid()}) -> {self.log_file} ===",
            include_timestamp=True,
        )

    def uninstall(self) -> None:
        if not self._installed:
            return
        if self._tee_stdout:
            self._tee_stdout.flush_pending()
        if self._tee_stderr:
            self._tee_stderr.flush_pending()
        if self._orig_stdout is not None:
            sys.stdout = self._orig_stdout
        if self._orig_stderr is not None:
            sys.stderr = self._orig_stderr
        if self._log_handler is not None:
            logging.getLogger("MediaCrawler").removeHandler(self._log_handler)
            logging.getLogger().removeHandler(self._log_handler)
        for h, prev_stream in self._rebound_handlers:
            try:
                h.setStream(prev_stream)
            except Exception:
                pass
        self._rebound_handlers.clear()
        self._installed = False


def setup_run_logging(
    prefix: str = "server",
    log_dir: Optional[Path] = None,
    latest_symlink_name: Optional[str] = None,
    extra_sink_getter: Optional[Callable[[], Optional[Path]]] = None,
) -> RunLogSession:
    """Initialize global terminal+logger persistence to `logs/{prefix}_YYYYMMDD_HHMMSS.log`."""
    global _ACTIVE_SESSION
    if _ACTIVE_SESSION is not None and _ACTIVE_SESSION._installed:
        if extra_sink_getter is not None:
            _ACTIVE_SESSION.set_extra_sink_getter(extra_sink_getter)
        return _ACTIVE_SESSION

    target_dir = log_dir or (Path(__file__).resolve().parent.parent / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = target_dir / f"{prefix}_{ts_str}.log"
    symlink_name = latest_symlink_name if latest_symlink_name is not None else f"latest_{prefix}.log"

    session = RunLogSession(log_file=log_file, latest_symlink_name=symlink_name)
    if extra_sink_getter is not None:
        session.set_extra_sink_getter(extra_sink_getter)
    session.install()
    _ACTIVE_SESSION = session
    return session


def teardown_run_logging() -> None:
    """Restore sys.stdout/sys.stderr and detach run log handlers cleanly."""
    global _ACTIVE_SESSION
    if _ACTIVE_SESSION is not None:
        _ACTIVE_SESSION.uninstall()
        _ACTIVE_SESSION = None


def get_active_run_log_path() -> str:
    """Return active server/CLI run log file path if installed."""
    if _ACTIVE_SESSION is not None and _ACTIVE_SESSION._installed:
        return str(_ACTIVE_SESSION.log_file)
    return ""
