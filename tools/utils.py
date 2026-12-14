# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/tools/utils.py
# GitHub: https://github.com/NanmiCoder
# Licensed under NON-COMMERCIAL LEARNING LICENSE 1.1
#

# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：
# 1. 不得用于任何商业用途。
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。
# 3. 不得进行大规模爬取或对平台造成运营干扰。
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
# 5. 不得用于任何非法或不当的用途。
#
# 详细许可条款请参阅项目根目录下的LICENSE文件。
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。


import argparse
import ipaddress
import logging
import re
import threading
import time
import urllib.request
import socket
import sys
from pathlib import Path

from .crawler_util import *
from .slider_util import *
from .time_util import *

_cached_ip = None
_cached_ip_time = 0
_ip_refreshing = False
_ip_lock = threading.Lock()

def _extract_ip_from_response(text: str) -> str:
    """Extract a valid IPv4/IPv6 string from plain text or descriptive IP endpoint replies."""
    clean = (text or "").strip()
    if not clean or "<" in clean:
        return ""
    if " " not in clean and len(clean) <= 45:
        try:
            ipaddress.ip_address(clean)
            return clean
        except ValueError:
            pass
    match = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", clean)
    if match:
        candidate = match.group(1)
        try:
            ipaddress.ip_address(candidate)
            return candidate
        except ValueError:
            return ""
    return ""


def get_current_ip(force_refresh: bool = False) -> str:
    """
    Get current network outbound IP (with caching to avoid redundant HTTP requests).
    Prefers domestic IP check services and bypasses env proxy variables so logs reflect direct IP.
    """
    global _cached_ip, _cached_ip_time
    now = time.time()
    with _ip_lock:
        if not force_refresh and _cached_ip and (now - _cached_ip_time < 300):
            return _cached_ip

    ip = None
    urls = [
        'https://ddns.oray.com/checkip',
        'http://myip.ipip.net',
        'https://ip.tool.lu/ip',
        'https://api.ipify.org',
        'http://icanhazip.com',
        'https://checkip.amazonaws.com',
    ]
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'curl/7.68.0'})
            with direct_opener.open(req, timeout=2) as resp:
                text = resp.read().decode('utf-8', errors='ignore')
                parsed = _extract_ip_from_response(text)
                if parsed:
                    ip = parsed
                    break
        except Exception:
            continue

    if not ip:
        for probe_host in ('223.5.5.5', '8.8.8.8'):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.settimeout(1.5)
                    s.connect((probe_host, 80))
                    ip = s.getsockname()[0]
                if ip:
                    break
            except Exception:
                continue
        if not ip:
            ip = '127.0.0.1'

    with _ip_lock:
        _cached_ip = ip
        _cached_ip_time = time.time()
        return _cached_ip

def get_current_ip_nonblocking() -> str:
    """
    Non-blocking version of get_current_ip for async event loops.
    Returns cached IP immediately and refreshes in a background thread if expired.
    """
    global _cached_ip, _cached_ip_time, _ip_refreshing
    now = time.time()
    with _ip_lock:
        cached = _cached_ip
        needs_refresh = not cached or (now - _cached_ip_time >= 300)
        if needs_refresh and not _ip_refreshing:
            _ip_refreshing = True
            should_spawn = True
        else:
            should_spawn = False
    if should_spawn:
        def _refresh():
            global _ip_refreshing
            try:
                get_current_ip(force_refresh=True)
            finally:
                with _ip_lock:
                    _ip_refreshing = False
        threading.Thread(target=_refresh, daemon=True).start()
    return cached or "127.0.0.1"

def set_current_ip(ip: str):
    """
    Manually set current IP (e.g. when using proxy pool)
    """
    global _cached_ip, _cached_ip_time
    with _ip_lock:
        _cached_ip = ip
        _cached_ip_time = time.time()

class IPFilter(logging.Filter):
    """
    Inject current IP into each log record without blocking the asyncio event loop.
    """
    def filter(self, record):
        record.ip = get_current_ip_nonblocking()
        return True

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_LEVEL_COLORS = {
    "DEBUG": "\033[90m",
    "INFO": "\033[36m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[1;31m",
}
_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[90m"

# 关键字段高亮：进度 n/m、note_id、风控/失败、成功
_HL_RULES = [
    (re.compile(r"\b(\d+/\d+)\b"), "\033[1;33m"),
    (re.compile(r"\bnote[=: ]([0-9a-f]{6,})"), "\033[36m"),
    (re.compile(r"(风控|滑块|验证码|登录失效|ERROR|FAILED|失败|错误|超时)"), "\033[31m"),
    (re.compile(r"(成功|已完成|已发信|已推送|命中)"), "\033[32m"),
]
_USE_COLOR = bool(getattr(sys.stdout, "isatty", lambda: False)())


def _short_tag(record: logging.LogRecord) -> str:
    stem = Path(record.pathname).stem
    mapping = {
        "core": "crawler",
        "client": "http",
        "local_ai_tagger": "tagger",
        "monitor_service": "monitor",
        "crawler_manager": "manager",
        "topic_scheduler": "topic",
        "data_filter": "filter",
        "email_sender": "mail",
        "utils": "utils",
    }
    return mapping.get(stem, stem[:10])


def _highlight(text: str) -> str:
    if not _USE_COLOR:
        return text
    out = text
    for pattern, color in _HL_RULES:
        out = pattern.sub(lambda m: f"{color}{m.group(0)}{_RESET}", out)
    return out


class CompactFormatter(logging.Formatter):
    """紧凑可读日志：时间 级别 模块 [IP] 消息（终端带高亮，写文件时自动去色）。"""

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, "%H:%M:%S")
        level = record.levelname
        tag = _short_tag(record)
        ip = getattr(record, "ip", "") or "-"
        msg = _highlight(record.getMessage())
        if _USE_COLOR:
            color = _LEVEL_COLORS.get(level, "")
            return f"{_DIM}{ts}{_RESET} {color}{level:<7}{_RESET} {_BOLD}{tag:<9}{_RESET} {_DIM}[IP: {ip}]{_RESET} {msg}"
        return f"{ts} {level:<7} {tag:<9} [IP: {ip}] {msg}"


def init_loging_config():
    level = logging.INFO
    formatter = CompactFormatter()
    handler = logging.StreamHandler()
    handler.addFilter(IPFilter())
    handler.setFormatter(formatter)

    _logger = logging.getLogger("MediaCrawler")
    _logger.setLevel(level)
    if _logger.hasHandlers():
        _logger.handlers.clear()
    _logger.addHandler(handler)
    _logger.propagate = False

    # Also configure root logger format
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    if not root_logger.hasHandlers():
        root_handler = logging.StreamHandler()
        root_handler.addFilter(IPFilter())
        root_handler.setFormatter(formatter)
        root_logger.addHandler(root_handler)

    # Disable httpx INFO level logs
    logging.getLogger("httpx").setLevel(logging.WARNING)

    return _logger


logger = init_loging_config()

def str2bool(v):
    if isinstance(v, bool):
        return v
    if v.lower() in ('yes', 'true', 't', 'y', '1'):
        return True
    elif v.lower() in ('no', 'false', 'f', 'n', '0'):
        return False
    else:
        raise argparse.ArgumentTypeError('Boolean value expected.')
