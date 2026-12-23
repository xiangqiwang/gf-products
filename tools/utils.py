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
import ast
import ipaddress
import json
import logging
import os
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

# 动作词高亮：抓取/跳过/等待/打标等动词一眼可见（按长度倒序，优先匹配长词）
_ACTION_WORDS = (
    "抓取结束", "抓取", "采集", "爬取", "补抓", "跳过", "等待", "打标", "校验", "识别",
    "归纳", "过滤", "归档", "发送", "发信", "推送", "投递", "切换", "降级", "接管",
    "重试", "清理", "清除", "停止", "启动", "开启", "关闭", "保存", "更新", "提取",
    "解析", "加载", "卸载", "拦截", "放行", "补跑", "触发", "下载", "上传", "获取",
    "写入", "回滚", "压缩", "释放",
)
_ACTION_RE = re.compile("(" + "|".join(sorted(_ACTION_WORDS, key=len, reverse=True)) + ")")
# AI 结论：`=> 非营销 | 真实用户声音: 帖子 | 保险类型: 宠物险 | 耗时 ...`
_AI_CONCLUSION_RE = re.compile(r"(=>\s*[^|]+(?:\|\s*[^|]+)*?)(?=\s*\|\s*耗时|\s*$)")

# 关键字段高亮：最终模型、成交机会、AI结论、动作词、进度 n/m、note_id、风控/失败、成功
# 顺序即优先级；_highlight() 会避免同一片段被多条规则重复着色。
_HL_RULES = [
    # 每次 AI 调用成功后高亮实际生效的模型；仅作用于终端，文件日志保持纯文本
    (re.compile(r"(最终使用模型:\s*[^\s，,;；()（）]+)"), "\033[1;35m"),
    (re.compile(r"(成交机会\s*MAX(?:\s*\(\d+\))?)"), "\033[1;33m"),
    (_AI_CONCLUSION_RE, "\033[1;32m"),
    (_ACTION_RE, "\033[1;36m"),
    (re.compile(r"\b(\d+/\d+)\b"), "\033[1;33m"),
    (re.compile(r"\bnote[=: ]([0-9a-f]{6,})"), "\033[36m"),
    (re.compile(r"(风控|滑块|验证码|登录失效|ERROR|FAILED|失败|错误|超时)"), "\033[31m"),
    (re.compile(r"(成功|已完成|已发信|已推送|命中)"), "\033[32m"),
]
_USE_COLOR = bool(getattr(sys.stdout, "isatty", lambda: False)())

# ==================== 失败日志整行标红 ====================
# 失败/异常关键词：命中的日志行在终端整行标红，便于一眼发现。
_FAILURE_CN_RE = re.compile(
    r"(失败|错误|异常|超时|熔断|崩溃|中断|登录失效|未授权|限流|安全验证|滑块|验证码|"
    r"无法获取|无法连接|无法启动|无法加载|连接失败|解析失败)"
)
_FAILURE_EN_RE = re.compile(
    r"(?<![A-Za-z])(?:ERROR|FAILED|FAILURE|Failed|Failure|Error|Traceback|Exception|"
    r"[A-Z][A-Za-z]*(?:Error|Exception|Timeout))(?![A-Za-z])"
)
# 说明性文案里含“失败”但并非本次调用失败，判断前先剔除避免误标红
_FAILURE_BENIGN_PHRASES = ("失败自动切换", "失败自动切")
# 业务文本载体（笔记标题/正文预览）：避免帖名自带“续保失败”之类字眼把整行进度日志染红或标成 ERROR
_USER_CONTENT_CARRIER_RES = (
    re.compile(r"title=[^|\n]*"),
    re.compile(r"desc=[^|\n]*"),
    re.compile(r"collected:\s*[^|\n]*"),
    re.compile(r"《[^》\n]*》"),
)


def is_failure_log_line(text: str) -> bool:
    """判断日志行是否属于失败/异常（用于终端整行标红）。"""
    s = str(text or "")
    for phrase in _FAILURE_BENIGN_PHRASES:
        s = s.replace(phrase, "")
    for pat in _USER_CONTENT_CARRIER_RES:
        s = pat.sub("", s)
    return bool(_FAILURE_CN_RE.search(s) or _FAILURE_EN_RE.search(s))


def colorize_console_line(text: str, level: str = "") -> str:
    """终端输出着色：失败整行标红，动作词/结论高亮；非 TTY 原样返回。"""
    if not _USE_COLOR:
        return text
    lv = str(level or "").strip().lower()
    if lv in ("error", "critical") or is_failure_log_line(text):
        return f"\033[1;31m{text}{_RESET}"
    return _highlight(text)


# ==================== 发信关键日志横幅 ====================
# 真正触发邮件投递的 SYSTEM 日志用「上下空行 + 分割线 + 整行高亮」突出展示；
# 静默/无新帖等未发信日志不在此列，避免刷屏。
_DISPATCH_LOG_RE = re.compile(
    r"\[[^\]]*(?:发信时间点|立即发信|兜底发信|发信失败|发件箱容灾切换|部分分类发信失败)[^\]]*\]"
)


def is_dispatch_log_line(text: str) -> bool:
    """判断是否为「实际发信」关键日志（用于终端横幅强调）。"""
    return bool(_DISPATCH_LOG_RE.search(str(text or "")))


def format_dispatch_banner(text: str, level: str = "") -> str:
    """发信关键日志终端展示：上下空行 + 分割线 + 整行高亮；非 TTY 原样返回。

    文件日志不走此函数，保持纯文本；失败/错误整行标红，其余亮黄加粗。
    """
    if not _USE_COLOR:
        return text
    sep = "━" * 68
    lv = str(level or "").strip().lower()
    if lv in ("error", "critical") or is_failure_log_line(text):
        return f"\n\033[1;31m{sep}\n{text}\n{sep}{_RESET}\n"
    return f"\n\033[1;33m{sep}\n{text}\n{sep}{_RESET}\n"

# ==================== 日志分级策略 ====================
# 终端：只保留关键工作进度（默认 INFO），格式精简
# 文件：尽可能详细（默认 DEBUG），带模块/行号/函数/线程/异常堆栈，便于 AI 排查
_CONSOLE_LOG_LEVEL = os.getenv("CONSOLE_LOG_LEVEL", "INFO").upper()
_FILE_LOG_LEVEL = os.getenv("FILE_LOG_LEVEL", "DEBUG").upper()
# 终端默认不打印 IP（每行一个 IP 是最大噪音源），需要时设 CONSOLE_SHOW_IP=1
_CONSOLE_SHOW_IP = os.getenv("CONSOLE_SHOW_IP", "0").strip() in ("1", "true", "yes", "on")

_LEVEL_SHORT = {
    "DEBUG": "DBG",
    "INFO": "INF",
    "WARNING": "WRN",
    "ERROR": "ERR",
    "CRITICAL": "CRT",
}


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
    """按规则优先级给终端文本着色；同一片段只着色一次，避免嵌套 ANSI 串。"""
    if not _USE_COLOR:
        return text

    spans = []
    for pattern, color in _HL_RULES:
        for match in pattern.finditer(text):
            start, end = match.span()
            if start == end:
                continue
            if any(start < used_end and used_start < end for used_start, used_end, _ in spans):
                continue
            spans.append((start, end, f"{color}{match.group(0)}{_RESET}"))
    if not spans:
        return text

    out = []
    cursor = 0
    for start, end, colored in sorted(spans, key=lambda item: item[0]):
        if start < cursor:
            continue
        out.append(text[cursor:start])
        out.append(colored)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


# ---- 结构化 payload 日志 ----
# 爬虫侧有大量 logger.info(f"...: {dict}") 把整条笔记/评论原样刷成一行超长文本，
# 终端看不清、AI 排查也难读。这里统一识别「前缀: {dict/list 字面量}」：
#   - 终端：压成关键字段摘要（一行）
#   - 文件：展开为缩进 JSON（多行，工整）
_PAYLOAD_SPLIT_RE = re.compile(r"^(.*?[:：]\s*)([\{\[].*[\}\]])\s*$", re.DOTALL)
# 摘要优先展示的字段（命中几个就够，避免又变成长龙）
_PAYLOAD_BRIEF_KEYS = (
    "note_id", "title", "nickname", "source_keyword", "user_id",
    "quality_tag", "creator_is_insurance_sales", "has_real_user_voice", "ai_is_marketing",
)
_PAYLOAD_MAX_BRIEF = 6


def _parse_payload_message(msg: str):
    """把 '前缀: {dict}' 拆成 (前缀, 对象)；不是合法字面量则返回 None。"""
    m = _PAYLOAD_SPLIT_RE.match(msg or "")
    if not m:
        return None
    prefix, raw = m.group(1), m.group(2)
    if len(raw) > 20000:  # 超大 payload 不解析，避免拖慢格式化
        return None
    try:
        obj = ast.literal_eval(raw)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    if not isinstance(obj, (dict, list)):
        return None
    return prefix, obj


def _brief_value(v) -> str:
    s = str(v)
    return s if len(s) <= 60 else s[:57] + "..."


def _format_payload_compact(msg: str) -> str:
    """终端版：把 payload dict 压成关键字段摘要，保持单行。"""
    parsed = _parse_payload_message(msg)
    if not parsed:
        return msg
    prefix, obj = parsed
    if isinstance(obj, list):
        return f"{prefix}[{len(obj)} 项]"
    parts = []
    for k in _PAYLOAD_BRIEF_KEYS:
        if k in obj and len(parts) < _PAYLOAD_MAX_BRIEF:
            parts.append(f"{k}={_brief_value(obj[k])}")
    if not parts:
        parts = [f"{k}={_brief_value(v)}" for k, v in list(obj.items())[:4]]
    extra = f" (+{len(obj) - len(parts)} 字段见日志)" if len(obj) > len(parts) else ""
    return f"{prefix}{' | '.join(parts)}{extra}"


def _format_payload_detailed(msg: str) -> str:
    """文件版：把 payload dict 展开为工整缩进 JSON。"""
    parsed = _parse_payload_message(msg)
    if not parsed:
        return msg
    prefix, obj = parsed
    try:
        body = json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        return msg
    return f"{prefix}{body}"


class CompactFormatter(logging.Formatter):
    """终端专用精简格式：HH:MM:SS 级别 模块 消息。

    设计原则——终端只看「关键工作进度」，细节一律进日志文件：
    - 不打印线程/进程/文件名/行号（排查时看文件）
    - 默认不打印 IP（``CONSOLE_SHOW_IP=1`` 可打开）
    - 级别压成 3 字母，模块名压成短标签，尽量把宽度留给消息本体
    """

    def __init__(self, show_ip: bool = _CONSOLE_SHOW_IP):
        super().__init__()
        self.show_ip = show_ip

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, "%H:%M:%S")
        level = _LEVEL_SHORT.get(record.levelname, record.levelname[:3])
        tag = _short_tag(record)
        plain_msg = _format_payload_compact(record.getMessage())
        ip = getattr(record, "ip", "") or "-"
        ip_plain = f"[{ip}] " if self.show_ip else ""

        # 失败/异常日志整行标红（ERROR 级别或消息命中失败关键词）
        is_failure = record.levelno >= logging.ERROR or is_failure_log_line(plain_msg)
        if _USE_COLOR:
            if is_failure:
                return f"\033[1;31m{ts} {level} {tag:<8} {ip_plain}{plain_msg}{_RESET}"
            msg = _highlight(plain_msg)
            color = _LEVEL_COLORS.get(record.levelname, "")
            ip_part = f"{_DIM}[{ip}]{_RESET} " if self.show_ip else ""
            return f"{_DIM}{ts}{_RESET} {color}{level}{_RESET} {_BOLD}{tag:<8}{_RESET} {ip_part}{msg}"

        return f"{ts} {level} {tag:<8} {ip_plain}{plain_msg}"


class DetailedFormatter(logging.Formatter):
    """日志文件专用详细格式，目标是「只靠这一行就能定位问题」。

    含：毫秒时间戳、级别、pid、线程、记录器名、文件:行号:函数、IP、完整消息，
    以及异常堆栈（exc_info）和调用栈（stack_info）。
    """

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, "%Y-%m-%d %H:%M:%S")
        msecs = int(getattr(record, "msecs", 0) or 0)
        line = (
            f"{ts}.{msecs:03d} "
            f"{record.levelname:<8} "
            f"pid={record.process} "
            f"tid={record.threadName or record.thread} "
            f"{record.name} "
            f"[{record.filename}:{record.lineno}:{record.funcName or '-'}] "
            f"[ip={getattr(record, 'ip', '-') or '-'}] "
            f"{_format_payload_detailed(record.getMessage())}"
        )
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        if record.stack_info:
            line += "\n" + self.formatStack(record.stack_info)
        return line


class AutoExcInfoFilter(logging.Filter):
    """日志文件侧自动补全异常堆栈。

    项目里有 260+ 处 ``logger.error/warning(f"...{e}")`` 没有传 ``exc_info``，
    导致日志里只剩异常消息、丢失调用栈，事后无法定位断点。

    本过滤器在记录格式化前检查：若该记录没有 ``exc_info`` 且当前线程正处于
    ``except`` 块内（``sys.exc_info()`` 非空），则自动把堆栈挂上去。
    只挂在文件 handler 上，终端仍然只显示一行，不会被堆栈刷屏。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info is None and record.levelno >= logging.WARNING:
            exc = sys.exc_info()
            if exc and exc[0] is not None:
                record.exc_info = exc
        return True


def init_loging_config():
    console_level = getattr(logging, _CONSOLE_LOG_LEVEL, logging.INFO)

    formatter = CompactFormatter()
    handler = logging.StreamHandler()
    handler.addFilter(IPFilter())
    handler.setFormatter(formatter)
    # 终端只看 INFO 及以上，DEBUG 细节留给日志文件
    handler.setLevel(console_level)

    _logger = logging.getLogger("MediaCrawler")
    # 记录器本身放到 DEBUG：DEBUG 记录照样生成，由各 handler 级别决定去哪
    _logger.setLevel(logging.DEBUG)
    if _logger.hasHandlers():
        _logger.handlers.clear()
    _logger.addHandler(handler)
    _logger.propagate = False

    # 根记录器保持与控制台同级，避免第三方库 DEBUG 泛滥
    root_logger = logging.getLogger()
    root_logger.setLevel(console_level)
    if not root_logger.hasHandlers():
        root_handler = logging.StreamHandler()
        root_handler.addFilter(IPFilter())
        root_handler.setFormatter(formatter)
        root_handler.setLevel(console_level)
        root_logger.addHandler(root_handler)

    # 第三方库噪音统一压到 WARNING
    for _noisy in (
        "httpx",
        "httpcore",
        "urllib3",
        "asyncio",
        "PIL",
        "matplotlib",
        "charset_normalizer",
        "sqlalchemy.engine",
    ):
        logging.getLogger(_noisy).setLevel(logging.WARNING)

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
