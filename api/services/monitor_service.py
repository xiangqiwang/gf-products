# -*- coding: utf-8 -*-
"""
MediaCrawler 实时监控与邮件推送调度服务 (MonitorService)
特性：
1. 24小时周期性增量监控小红书关键词 (默认按最新发布排序，限定合理深度)
2. 混合事件+周期双驱动发信 (Hybrid Event + Time-driven 架构)：
   - 若爬虫在周期窗口到达前提前抓取完毕，立即触发 AI 校验与邮件速报，无需干等下一个整点周期
   - 若爬虫仍在抓取中且到达周期窗口 (如 5 分钟)，准时先发【⏳进行中·第X批速报】，剩余内容抓完后立刻补发汇总
   - 提前抓完后不再空等剩余时间片：有新增时短冷却后自动开启下一轮，连续空轮自动退避防风控
3. 小红书 Cookie / 登录态失效实时检测与自动告警：
   - 抓取过程中若检测到登录态过期/需扫码，自动挂起任务并向 126 邮箱发送【🚨紧急提醒】
   - 支持扫码后一键/自动恢复巡检
"""

import asyncio
import json
import math
import os
import random
import re
import sqlite3
import tempfile
import time
import weakref
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlalchemy import select, update

PROJECT_ROOT = Path(__file__).resolve().parents[2]

from database.db_session import get_session
from database.models import MonitorTask, MonitorRecord, XhsNote, XhsCreator, XhsNoteComment
from api.schemas.crawler import (
    CrawlerStartRequest,
    PlatformEnum,
    CrawlerTypeEnum,
    LoginTypeEnum,
    SaveDataOptionEnum
)
from api.services.crawler_manager import crawler_manager
from tools.keyword_derivation import (
    expand_keywords as expand_monitor_keywords,
    expand_from_map as expand_monitor_keywords_from_map,
    build_derivation_map as build_monitor_derivation_map,
    attribute_keyword as attribute_monitor_keyword,
    generate_derivation_map_async as generate_monitor_derivation_async,
)
from tools.email_sender import (
    DEFAULT_BRAND_NAME,
    EmailSender,
    EmailSenderPool,
    build_monitor_email_subject_and_preview,
    render_monitor_new_notes_html,
    render_auth_expired_html,
    render_monitor_status_html,
)
from tools.local_ai_tagger import (
    DEFAULT_AI_API_KEY,
    DEFAULT_AI_API_KEYS_TEXT,
    DEFAULT_AI_MODEL,
    DEFAULT_KEEP_ALIVE,
    NVIDIA_NIM_BASE_URL,
    infer_batch_theme,
    is_real_user_voice_note,
    probe_available_remote_models,
    resolve_ai_provider,
    score_deal_opportunity,
    sort_notes_by_real_user_voice,
    tag_notes_batch_serially,
)
from tools.run_logger import get_active_run_log_path
from tools import utils
from tools import sleep_guard


def _resolve_ai_model_candidates(config: dict) -> list:
    """从监控配置/启动 payload 解析模型候选列表（优先级：ai_models 列表 > ai_model 单值）。

    兼容三种格式：ai_models 为 list（可含 dict）、ai_models/ai_model 为逗号串、ai_model 为单值。
    """
    raw = config.get("ai_models")
    names: list = []
    if isinstance(raw, list):
        for x in raw:
            name = str((x or {}).get("name") if isinstance(x, dict) else x or "").strip()
            if name and name not in names:
                names.append(name)
    elif isinstance(raw, str) and raw.strip():
        names = [s.strip() for s in raw.split(",") if s.strip()]
    if not names:
        single = str(config.get("ai_model") or "").strip()
        names = [s.strip() for s in single.split(",") if s.strip()] if single else []
    return names[:8]  # 限制候选数量，避免误配置导致过多重试


_resolve_ai_models_from_payload = _resolve_ai_model_candidates


DEFAULT_MONITOR_KEYWORDS = "宠物险,旅游险,意外险,家财险,百万医疗"
DEFAULT_AI_EVAL_BATCH_SIZE = 10
DEFAULT_EMAIL_REAL_VOICE_THRESHOLD = 5
DEFAULT_EMAIL_MAX_WAIT_MINUTES = 15
DEFAULT_EMAIL_SCHEDULE_TIMES = ["10:00", "14:00", "16:00"]
DEFAULT_SUPER_RECEIVER_EMAILS = "pagetmore2@126.com"

# 提前抓完后的续跑策略：
# - 本轮有新增：短冷却后自动开下一轮，不空等整个巡检周期；
# - 本轮 0 新增：按 5/10/15 分钟退避，避免反复搜索触发小红书风控。
EARLY_FINISH_COOLDOWN_SECONDS = max(
    30, int(os.getenv("MONITOR_EARLY_FINISH_COOLDOWN_SECONDS", "180") or 180)
)
EMPTY_ROUND_BACKOFF_BASE_SECONDS = max(
    60, int(os.getenv("MONITOR_EMPTY_ROUND_BACKOFF_BASE_SECONDS", "300") or 300)
)
EMPTY_ROUND_BACKOFF_MAX_SECONDS = max(
    EMPTY_ROUND_BACKOFF_BASE_SECONDS,
    int(os.getenv("MONITOR_EMPTY_ROUND_BACKOFF_MAX_SECONDS", "900") or 900),
)
DEFAULT_RECEIVER_RULES: List[Dict[str, str]] = [
    {
        "name": "收件箱1",
        "email": "837718453@qq.com",
        "keywords": "意外险,健康险,医疗险,宠物险,想买保险,求推荐保险,无锡车险",
        "exclude_keywords": "",
    },
    {
        "name": "收件箱2",
        "email": "121515731@qq.com",
        "keywords": "意外险,健康险,医疗险,宠物险,想买保险,求推荐保险",
        "exclude_keywords": "车险",
    },
]


def _parse_dt_str_ts(dt_str: str) -> float:
    """Parse `'YYYY-MM-DD HH:MM:SS'` into local epoch seconds, or return `0.0`."""
    raw = str(dt_str or "").strip()
    if not raw:
        return 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw[:19], fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def _format_interval_label(minutes: int) -> str:
    """Format interval minutes cleanly for logs (keeping <=60m compatible, showing hours for 2h/4h/8h)."""
    if minutes >= 120 and minutes % 60 == 0:
        return f"{minutes // 60}小时({minutes}分钟)"
    return f"{minutes}分钟"


def normalize_dispatch_mode(raw: Any) -> str:
    """Normalize email dispatch mode: count / interval / scheduled."""
    val = str(raw or "interval").strip().lower()
    if val in ("count", "scheduled"):
        return val
    return "interval"


def normalize_schedule_times(raw: Any) -> List[str]:
    """Normalize daily fixed send times to sorted unique 'HH:MM' strings.

    Accepts list/tuple or comma/semicolon/whitespace separated string; defaults to
    10:00, 14:00, 16:00 when nothing valid is provided.
    """
    if raw is None:
        return list(DEFAULT_EMAIL_SCHEDULE_TIMES)
    parts: List[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；\s]+", raw.strip())
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if item is None:
                continue
            if isinstance(item, str):
                parts.extend(re.split(r"[,，;；\s]+", item.strip()))
            else:
                parts.append(str(item).strip())
    found = set()
    for part in parts:
        if not part:
            continue
        m = re.match(r"^(\d{1,2})[:：](\d{1,2})$", str(part).strip())
        if not m:
            continue
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            found.add(f"{hh:02d}:{mm:02d}")
    if not found:
        return list(DEFAULT_EMAIL_SCHEDULE_TIMES)
    return sorted(found)


def next_scheduled_datetime(schedule_times: Any, now: Optional[datetime] = None) -> datetime:
    """Return the next datetime strictly after `now` that matches a configured HH:MM slot."""
    now_dt = now or datetime.now()
    candidates: List[datetime] = []
    for slot in normalize_schedule_times(schedule_times):
        hh, mm = [int(x) for x in slot.split(":")]
        cand = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now_dt:
            cand = cand + timedelta(days=1)
        candidates.append(cand)
    return min(candidates)


def seconds_until_next_schedule(schedule_times: Any, now: Optional[datetime] = None) -> float:
    """Seconds from `now` until the next configured daily send time (at least 1s)."""
    now_dt = now or datetime.now()
    return max(1.0, (next_scheduled_datetime(schedule_times, now_dt) - now_dt).total_seconds())


def normalize_note_title_key(title: Any) -> str:
    """归一化标题用于同作者短期去重：去空白与常见标点、统一小写。"""
    import re as _re
    s = str(title or "").strip().lower()
    s = _re.sub(r"[\s\W_]+", "", s)  # 去空白与标点，中文字符保留
    return s


def author_title_dedup_key(user_id: Any, title: Any) -> str:
    """(作者, 归一化标题) 去重键；作者为空时不参与去重，避免误合并不同用户。"""
    uid = str(user_id or "").strip()
    norm = normalize_note_title_key(title)
    if not uid or not norm:
        return ""
    return f"{uid}|{norm}"


def parse_email_list(raw_emails: Any) -> List[str]:
    """Parse comma/semicolon/whitespace-separated email addresses, deduplicating case-insensitively."""
    if isinstance(raw_emails, list):
        items = [str(item or "").strip() for item in raw_emails]
    else:
        items = re.split(r"[,，;；\s]+", str(raw_emails or ""))
    result: List[str] = []
    seen: Set[str] = set()
    for item in items:
        addr = item.strip()
        if not addr or "@" not in addr:
            continue
        low = addr.lower()
        if low in seen:
            continue
        seen.add(low)
        result.append(addr)
    return result


def split_monitor_keywords(raw_keywords: Any) -> List[str]:
    """Split comma/Chinese-comma separated keywords while preserving spaces inside phrases."""
    if isinstance(raw_keywords, list):
        parts = [str(k or "").strip() for k in raw_keywords]
    else:
        parts = re.split(r"[,，]+", str(raw_keywords or ""))
    result: List[str] = []
    seen: Set[str] = set()
    for part in parts:
        kw = part.strip()
        if not kw:
            continue
        low = kw.lower()
        if low in seen:
            continue
        seen.add(low)
        result.append(kw)
    return result


def resolve_monitor_end_date(
    config_data: Dict[str, Any],
    today_str: Optional[str] = None,
) -> Tuple[str, bool]:
    """Resolve effective crawl end_date, advancing across midnight for ongoing monitoring."""
    configured_end = str(config_data.get("end_date") or "").strip()
    if not configured_end:
        return "", False

    started_local_date = str(config_data.get("started_local_date") or "").strip()
    raw_auto_roll = config_data.get("auto_roll_end_date")
    if raw_auto_roll is None:
        auto_roll = bool(started_local_date and configured_end >= started_local_date)
    else:
        auto_roll = bool(raw_auto_roll)

    if not auto_roll:
        return configured_end, False

    cur_today = today_str or datetime.now().strftime("%Y-%m-%d")
    if cur_today > configured_end:
        return cur_today, True
    return configured_end, False


def split_exclude_keywords(raw_keywords: Any) -> List[str]:
    """Split English-comma separated exclude keywords, preserving spaces inside each phrase."""
    if isinstance(raw_keywords, list):
        parts = [str(k or "").strip() for k in raw_keywords]
    else:
        parts = str(raw_keywords or "").split(",")
    result: List[str] = []
    seen: Set[str] = set()
    for part in parts:
        kw = part.strip()
        if not kw:
            continue
        low = kw.lower()
        if low in seen:
            continue
        seen.add(low)
        result.append(kw)
    return result


def normalize_receiver_rules(raw_rules: Any) -> List[Dict[str, str]]:
    """Normalize classified inbox rules into [{'name', 'email', 'keywords', 'exclude_keywords'}]."""
    items: List[Any] = []
    if isinstance(raw_rules, str) and raw_rules.strip():
        try:
            loaded = json.loads(raw_rules)
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            items = []
    elif isinstance(raw_rules, list):
        items = raw_rules

    normalized: List[Dict[str, str]] = []
    for idx, entry in enumerate(items, 1):
        if hasattr(entry, "model_dump"):
            entry = entry.model_dump()
        elif hasattr(entry, "dict"):
            entry = entry.dict()
        if not isinstance(entry, dict):
            continue
        emails = parse_email_list(entry.get("email", ""))
        if not emails:
            continue
        kws = split_monitor_keywords(entry.get("keywords", ""))
        excl_kws = split_exclude_keywords(entry.get("exclude_keywords", ""))
        name = str(entry.get("name") or "").strip() or f"收件箱{idx}"
        normalized.append({
            "name": name,
            "email": ", ".join(emails),
            "keywords": ",".join(kws),
            "exclude_keywords": ",".join(excl_kws),
        })
    return normalized


def note_matches_keywords(
    note: Dict[str, Any],
    target_keywords: List[str],
    derivation_map: Optional[Dict[str, List[str]]] = None,
) -> bool:
    """Return True if target_keywords is empty or matches note's source_keyword.

    关键词派生开启时，派生搜索词与它的主关键词等价匹配，避免派生词抓到的
    真实线索在邮件过滤环节被当作「其他关键词」漏发。

    derivation_map 为本轮 AI 实时生成的「主词 -> 派生词」映射：A 派生出 B 后，
    配置了发 A 关键词的邮箱也必须收到 source_keyword=B 的笔记，故展开时取
    「静态派生 ∪ 本轮动态派生」的并集，保证搜索、过滤、分发口径一致。
    """
    if not target_keywords:
        return True
    effective = expand_monitor_keywords(target_keywords)
    if derivation_map:
        lower_map = {str(k or "").strip().lower(): v for k, v in derivation_map.items()}
        seen = {kw.strip().lower() for kw in effective if kw and kw.strip()}
        for kw in target_keywords:
            for term in lower_map.get(str(kw or "").strip().lower(), []) or []:
                t = str(term or "").strip()
                if t and t.lower() not in seen:
                    seen.add(t.lower())
                    effective.append(t)
    target_set = {kw.strip().lower() for kw in effective if kw and kw.strip()}
    if not target_set:
        return True
    source_kws = split_monitor_keywords((note or {}).get("source_keyword") or "")
    return any(sk.strip().lower() in target_set for sk in source_kws)


def _extract_voice_comments_text(raw_voice_comments: Any) -> str:
    """Extract readable text from real_user_voice_comments JSON or string payload."""
    if not raw_voice_comments:
        return ""
    if isinstance(raw_voice_comments, list):
        items = raw_voice_comments
    elif isinstance(raw_voice_comments, str):
        txt = raw_voice_comments.strip()
        if not txt or txt == "[]":
            return ""
        try:
            loaded = json.loads(txt)
            items = loaded if isinstance(loaded, list) else [txt]
        except Exception:
            return txt
    else:
        return str(raw_voice_comments)

    parts: List[str] = []
    for item in items:
        if isinstance(item, dict):
            for key in ("username", "nickname", "content"):
                val = str(item.get(key) or "").strip()
                if val:
                    parts.append(val)
        elif item:
            parts.append(str(item).strip())
    return "\n".join(parts)


def build_note_searchable_text(note: Dict[str, Any], extra_comments: str = "") -> str:
    """Assemble full user-facing note text (title, desc, tags, nickname, comments) for exclusion scan."""
    n = note or {}
    raw_tags = str(n.get("tag_list") or "").strip()
    decoded_tags = raw_tags
    if raw_tags:
        try:
            parsed_tags = json.loads(raw_tags)
            if isinstance(parsed_tags, list):
                decoded_tags = ",".join(str(t) for t in parsed_tags if t)
            elif isinstance(parsed_tags, str):
                decoded_tags = parsed_tags
        except Exception:
            decoded_tags = raw_tags
    segments = [
        str(n.get("title") or "").strip(),
        str(n.get("desc") or "").strip(),
        str(n.get("content") or "").strip(),
        decoded_tags.strip(),
        str(n.get("nickname") or "").strip(),
        str(n.get("comments") or "").strip(),
        _extract_voice_comments_text(n.get("real_user_voice_comments")),
        str(extra_comments or "").strip(),
    ]
    return "\n".join(seg for seg in segments if seg)


def note_contains_excluded_keyword(
    note: Dict[str, Any],
    exclude_keywords: List[str],
    extra_comments: str = "",
) -> bool:
    """Return True if any exclude keyword appears (case-insensitive) anywhere in note content/comments."""
    clean_excludes = [kw.strip().lower() for kw in (exclude_keywords or []) if kw and kw.strip()]
    if not clean_excludes:
        return False
    searchable_lower = build_note_searchable_text(note, extra_comments=extra_comments).lower()
    if not searchable_lower:
        return False
    return any(kw in searchable_lower for kw in clean_excludes)


def build_content_dispatch_targets(
    notes: List[Dict[str, Any]],
    super_receiver_emails: Any,
    receiver_rules: Any,
    all_keywords: str = "",
    classified_exclude_keywords: Any = "",
    db_comments_by_note_id: Optional[Dict[str, str]] = None,
    derivation_map: Optional[Dict[str, List[str]]] = None,
) -> List[Dict[str, Any]]:
    """Build per-inbox content dispatch batches (Super Inbox never excluded; classified rules apply source_keyword + content exclusion)."""
    targets: List[Dict[str, Any]] = []
    super_emails = parse_email_list(super_receiver_emails)
    if super_emails:
        targets.append({
            "key": "super",
            "label": "超级收件箱",
            "is_super": True,
            "emails": super_emails,
            "notes": list(notes),
            "keyword_display": (all_keywords or "").strip() or "监控任务",
        })

    global_excludes = split_exclude_keywords(classified_exclude_keywords)
    comments_map = db_comments_by_note_id or {}

    for idx, rule in enumerate(normalize_receiver_rules(receiver_rules), 1):
        rule_emails = parse_email_list(rule.get("email", ""))
        if not rule_emails:
            continue
        rule_kws = split_monitor_keywords(rule.get("keywords", ""))
        effective_excludes = split_exclude_keywords(
            global_excludes + split_exclude_keywords(rule.get("exclude_keywords", ""))
        )
        matched_notes = (
            [n for n in notes if note_matches_keywords(n, rule_kws, derivation_map=derivation_map)]
            if rule_kws
            else list(notes)
        )
        if effective_excludes and matched_notes:
            matched_notes = [
                n for n in matched_notes
                if not note_contains_excluded_keyword(
                    n,
                    effective_excludes,
                    extra_comments=comments_map.get(str(n.get("note_id") or ""), ""),
                )
            ]
        if not matched_notes:
            continue
        kw_label = ",".join(rule_kws) if rule_kws else "全部关键词"
        excl_suffix = f" | 排除:{','.join(effective_excludes)}" if effective_excludes else ""
        kw_display = ",".join(rule_kws) if rule_kws else ((all_keywords or "").strip() or "监控任务")
        targets.append({
            "key": f"box_{idx}",
            "label": f"{rule.get('name') or f'收件箱{idx}'}[{kw_label}{excl_suffix}]",
            "is_super": False,
            "emails": rule_emails,
            "notes": matched_notes,
            "keyword_display": kw_display,
        })
    return targets


_REVIEW_TABLE_ENSURED = False


def _ensure_review_note_table() -> None:
    """复核池表可能尚未随服务启动创建（老库升级），首次访问前兜底建表。"""
    global _REVIEW_TABLE_ENSURED
    if _REVIEW_TABLE_ENSURED:
        return
    try:
        from config.db_config import sqlite_db_config

        raw_db = sqlite_db_config.get("db_path")
        if not raw_db:
            return
        conn = sqlite3.connect(str(raw_db))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS monitor_review_note (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id VARCHAR(255) UNIQUE,
                user_id VARCHAR(255) DEFAULT '',
                nickname TEXT DEFAULT '',
                title TEXT DEFAULT '',
                desc TEXT DEFAULT '',
                source_keyword TEXT DEFAULT '',
                buyer_signal VARCHAR(64) DEFAULT '',
                author_reason TEXT DEFAULT '',
                status VARCHAR(16) DEFAULT 'pending',
                review_note TEXT DEFAULT '',
                detected_ts BIGINT DEFAULT 0,
                reviewed_ts BIGINT DEFAULT 0
            )
            """
        )
        conn.commit()
        conn.close()
        _REVIEW_TABLE_ENSURED = True
    except Exception:
        pass

class MonitorService:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._dispatch_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
            weakref.WeakKeyDictionary()
        )
        self._dispatch_lock_fallback: Optional[asyncio.Lock] = None
        self.is_running: bool = False
        self.status: str = "stopped"  # stopped, running, waiting, auth_expired, error
        self.is_crawling: bool = False  # 标记底层爬虫进程是否处于活跃抓取中
        self.batch_count: int = 0  # 当前爬虫轮次中的分段推送批次序号 (1, 2, 3...)
        self.current_round: int = 0  # 累计发起的爬虫巡检总轮数
        self.round_dispatched_early: bool = False  # 当前轮次是否已在抓取完成时提前发信
        self.active_task_id: Optional[int] = None
        
        self._timer_task: Optional[asyncio.Task] = None
        self._last_unfinished_keyword: str = ""
        # 每个关键词上次被爬到的轮次号（轮间均衡：优先爬最久没爬的词）
        self._keyword_last_round: Dict[str, int] = {}
        self._last_kw_order: List[str] = []
        self._crawler_task: Optional[asyncio.Task] = None
        
        self.current_config: Dict = {}
        # NVIDIA NIM API Key 单独保存，不放入 current_config，避免 /api/monitor/status 暴露。
        # 可能是逗号分隔的多 key 池（由 tagger 解析轮询）；未配置池时回落到单 key。
        self.current_ai_api_key: str = DEFAULT_AI_API_KEYS_TEXT or DEFAULT_AI_API_KEY
        self.last_run_time: str = ""
        self.next_run_time: str = ""
        self.next_crawl_time: str = ""
        self.last_crawl_started_ts: float = 0.0
        self.last_email_dispatch_ts: float = 0.0
        self.monitor_log_file: str = ""
        self.sender_pool: Optional[EmailSenderPool] = None
        self._sender_pool_signature: Optional[str] = None
        self.total_runs: int = 0
        self.total_notes_found: int = 0
        self.total_emails_sent: int = 0
        self.seen_note_ids: Set[str] = set()
        # P2：同作者同标题短期去重键集合（跨轮累计，随任务重置）
        self._seen_author_title_keys: Set[str] = set()
        self.error_message: str = ""
        self.recent_notes: List[Dict] = []
        self.monitor_start_ts: int = 0
        self.consecutive_risk_count: int = 0
        self._consecutive_empty_rounds: int = 0
        # 每批线索的“主题”只让本地模型归纳一次，按批次签名缓存，避免重复调用
        self._batch_theme_cache: Dict[str, str] = {}
        # 本轮派生词映射（主词->派生词）与来源，由每轮 worker 生成，搜索/过滤/展示/归因共用同一份
        self._active_derivation_map: Dict[str, List[str]] = {}
        # 空串表示「尚未生成过任何一轮」；只有 worker 真正跑过一轮后才写入 ai/config
        self._active_derivation_source: str = ""
        # 本轮 AI 派生时捕获的原始推理链（reasoning_content），供 UI 展示「思考过程」
        self._active_derivation_reasoning: str = ""
        self._active_derivation_reasoning_model: str = ""
        self._completion_dispatch_is_timeout: bool = False
        self._count_poll_seconds: float = 5.0
        self._count_wakeup_event: Optional[asyncio.Event] = None
        self._count_window_start_ts: float = 0.0
        self._count_send_retry_after: float = 0.0
        self._pending_real_voice_count: int = 0
        self._pending_unevaluated_count: int = 0
        self._pending_total_unpushed: int = 0
        self._ai_eval_attempted_ids: Set[str] = set()
        # 已尝试过作者核查补位的作者 user_id，避免同一监控会话内反复重试
        self._creator_backfill_attempted_uids: Set[str] = set()
        # 是否持有系统防休眠锁（macOS caffeinate）
        self._sleep_guard_held: bool = False

    @property
    def _dispatch_lock(self) -> asyncio.Lock:
        """按当前运行事件循环绑定并发互斥锁，避免多事件循环测试或重启时报跨 loop 异常。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._dispatch_lock_fallback is None:
                self._dispatch_lock_fallback = asyncio.Lock()
            return self._dispatch_lock_fallback
        lock = self._dispatch_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._dispatch_locks[loop] = lock
        return lock

    def _acquire_sleep_guard(self) -> bool:
        """任务运行期间阻止电脑空闲休眠（macOS caffeinate）。"""
        if self._sleep_guard_held:
            return True
        try:
            ok = sleep_guard.acquire_sleep_guard()
        except Exception:
            ok = False
        if ok:
            self._sleep_guard_held = True
        return ok

    def _release_sleep_guard(self) -> bool:
        """任务停止时释放防休眠锁。"""
        if not self._sleep_guard_held:
            return False
        self._sleep_guard_held = False
        try:
            return sleep_guard.release_sleep_guard()
        except Exception:
            return False

    def wake_count_dispatcher(self) -> None:
        """Wake up the count-mode dispatch loop immediately when a crawl ends or task stops."""
        ev = self._count_wakeup_event
        if ev is not None and not ev.is_set():
            ev.set()

    def _sender_pool_config_signature(self) -> str:
        raw_pool = self.current_config.get("sender_pool", "")
        pool_str = json.dumps(raw_pool, ensure_ascii=False, sort_keys=True) if isinstance(raw_pool, (list, dict)) else str(raw_pool or "")
        return json.dumps(
            [
                str(self.current_config.get("sender_email", "") or ""),
                str(self.current_config.get("auth_code", "") or ""),
                pool_str,
            ],
            ensure_ascii=False,
        )

    def _get_or_build_sender_pool(self) -> EmailSenderPool:
        """Return active sender pool or rebuild if sender configuration changed."""
        sig = self._sender_pool_config_signature()
        if self.sender_pool is not None and self._sender_pool_signature == sig:
            return self.sender_pool
        pool = EmailSenderPool.from_config(
            sender_email=self.current_config.get("sender_email", ""),
            auth_code=self.current_config.get("auth_code", ""),
            sender_pool=self.current_config.get("sender_pool", ""),
            sender_name=DEFAULT_BRAND_NAME,
            sender_cls=EmailSender,
        )
        self.sender_pool = pool
        self._sender_pool_signature = sig
        return pool

    @staticmethod
    def _get_receiver_config_path() -> Path:
        """Return persistent receiver config file path (isolated during pytest)."""
        env_path = (os.getenv("MONITOR_RECEIVER_CONFIG_PATH") or "").strip()
        if env_path:
            return Path(env_path)
        if os.getenv("PYTEST_CURRENT_TEST"):
            return Path(tempfile.gettempdir()) / f"mc_pytest_receiver_config_{os.getpid()}.json"
        return Path(__file__).resolve().parents[2] / "config" / "monitor_receiver_config.json"

    def _get_super_receiver_emails(self) -> List[str]:
        """Return configured Super Inbox addresses for alerts, operational notices, and full reports."""
        cfg = self.current_config or {}
        raw = cfg.get("receiver_emails")
        if raw is None:
            raw = cfg.get("super_receiver_emails", "")
        return parse_email_list(raw)

    async def load_receiver_config(self) -> Dict[str, Any]:
        """Load saved super inbox and classified inbox keyword mappings (file -> memory -> DB -> default)."""
        cfg_path = self._get_receiver_config_path()
        if cfg_path.exists():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    super_str = ", ".join(parse_email_list(data.get("super_receiver_emails", "")))
                    global_excl = ",".join(split_exclude_keywords(data.get("classified_exclude_keywords", "")))
                    rules = normalize_receiver_rules(data.get("receiver_rules"))
                    return {
                        "super_receiver_emails": super_str,
                        "receiver_emails": super_str,
                        "classified_exclude_keywords": global_excl,
                        "receiver_rules": rules,
                        "updated_at": str(data.get("updated_at") or ""),
                        "source": "file",
                    }
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Failed to read receiver config file: {e}")

        if self.current_config:
            super_str = ", ".join(self._get_super_receiver_emails())
            global_excl = ",".join(split_exclude_keywords(self.current_config.get("classified_exclude_keywords", "")))
            rules = normalize_receiver_rules(self.current_config.get("receiver_rules"))
            return {
                "super_receiver_emails": super_str,
                "receiver_emails": super_str,
                "classified_exclude_keywords": global_excl,
                "receiver_rules": rules,
                "updated_at": "",
                "source": "memory",
            }

        try:
            async with get_session() as session:
                if session:
                    res = await session.execute(
                        select(MonitorTask).order_by(MonitorTask.id.desc()).limit(1)
                    )
                    latest_task = res.scalar_one_or_none()
                    if latest_task:
                        extra = {}
                        try:
                            if latest_task.extra_config:
                                extra = json.loads(latest_task.extra_config) or {}
                        except Exception:
                            extra = {}
                        super_str = ", ".join(parse_email_list(latest_task.receiver_emails or ""))
                        global_excl = ",".join(split_exclude_keywords(extra.get("classified_exclude_keywords", "")))
                        rules = normalize_receiver_rules(extra.get("receiver_rules"))
                        return {
                            "super_receiver_emails": super_str,
                            "receiver_emails": super_str,
                            "classified_exclude_keywords": global_excl,
                            "receiver_rules": rules,
                            "updated_at": "",
                            "source": "db",
                        }
        except Exception as e:
            utils.logger.debug(f"[MonitorService] Load receiver config from DB skipped: {e}")

        return {
            "super_receiver_emails": DEFAULT_SUPER_RECEIVER_EMAILS,
            "receiver_emails": DEFAULT_SUPER_RECEIVER_EMAILS,
            "classified_exclude_keywords": "",
            "receiver_rules": normalize_receiver_rules(DEFAULT_RECEIVER_RULES),
            "updated_at": "",
            "source": "default",
        }

    async def load_sales_keywords_config(self) -> Dict[str, Any]:
        """读取可编辑的保险销售识别词表（hard 直判 / weak 交模型裁决）。"""
        from tools.local_ai_tagger import (
            SALES_KEYWORDS_CONFIG_FILENAME,
            _sales_keywords_config_path,
            load_sales_keyword_config,
        )

        cfg = load_sales_keyword_config()
        path = _sales_keywords_config_path()
        updated_at = ""
        if path.exists():
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
                updated_at = str(meta.get("updated_at") or "")
            except Exception:
                updated_at = ""
        return {
            "hard_keywords": list(cfg["hard"]),
            "weak_keywords": list(cfg["weak"]),
            "config_file": str(path),
            "config_filename": SALES_KEYWORDS_CONFIG_FILENAME,
            "updated_at": updated_at,
        }

    async def save_sales_keywords_config(
        self,
        hard_keywords: Any = None,
        weak_keywords: Any = None,
    ) -> Dict[str, Any]:
        """保存销售识别词表到配置文件；tagger 按 mtime 自动热加载，无需重启。"""
        from tools.local_ai_tagger import _sales_keywords_config_path

        def _norm(items: Any) -> List[str]:
            if items is None:
                return []
            if isinstance(items, str):
                items = re.split(r"[,，\n\r]+", items)
            out: List[str] = []
            for it in items:
                text = str(it).strip()
                if text and text not in out:
                    out.append(text)
            return out[:500]

        hard_list = _norm(hard_keywords)
        weak_list = [w for w in _norm(weak_keywords) if w not in set(hard_list)]
        if not hard_list and not weak_list:
            return {"success": False, "msg": "词表不能为空"}

        cfg_path = _sales_keywords_config_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "hard_keywords": hard_list,
            "weak_keywords": weak_list,
        }
        cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        return {
            "success": True,
            "hard_keywords": hard_list,
            "weak_keywords": weak_list,
            "config_file": str(cfg_path),
            "updated_at": payload["updated_at"],
            "msg": f"已保存词表（硬特征 {len(hard_list)} 个，弱特征 {len(weak_list)} 个），运行中的监控会自动热加载",
        }



    async def list_review_queue(self, status: str = "pending", limit: int = 200) -> Dict[str, Any]:
        """门控误伤复核池：作者判销售但内容含强求购信号的笔记。"""
        from database.models import MonitorReviewNote

        _ensure_review_note_table()
        stmt = select(MonitorReviewNote)
        if status and status != "all":
            stmt = stmt.where(MonitorReviewNote.status == status)
        stmt = stmt.order_by(MonitorReviewNote.detected_ts.desc()).limit(int(limit or 200))
        async with get_session() as session:
            if not session:
                return {"items": [], "total": 0}
            rows = (await session.execute(stmt)).scalars().all()
            items = [
                {
                    "note_id": r.note_id,
                    "user_id": r.user_id or "",
                    "nickname": r.nickname or "",
                    "title": r.title or "",
                    "desc": r.desc or "",
                    "source_keyword": r.source_keyword or "",
                    "buyer_signal": r.buyer_signal or "",
                    "author_reason": r.author_reason or "",
                    "status": r.status or "pending",
                    "review_note": r.review_note or "",
                    "detected_ts": int(r.detected_ts or 0),
                    "reviewed_ts": int(r.reviewed_ts or 0),
                }
                for r in rows
            ]
        return {"items": items, "total": len(items)}

    async def review_note_action(
        self,
        note_id: str,
        action: str,
        review_note: str = "",
    ) -> Dict[str, Any]:
        """复核操作：approve=恢复为非销售并重打标；rejected=维持销售判定。"""
        from database.models import MonitorReviewNote, XhsNote

        _ensure_review_note_table()
        if action not in ("approved", "rejected"):
            return {"success": False, "msg": f"未知操作: {action}"}
        now_ms = int(time.time() * 1000)
        async with get_session() as session:
            if not session:
                return {"success": False, "msg": "数据库不可用"}
            row = (
                await session.execute(
                    select(MonitorReviewNote).where(MonitorReviewNote.note_id == str(note_id))
                )
            ).scalar_one_or_none()
            if row is None:
                return {"success": False, "msg": "复核记录不存在"}

            if action == "approved":
                # 1) 覆盖作者判定为"非销售"（人工复核优先级最高）
                if str(row.user_id or "").strip():
                    await session.execute(
                        update(XhsCreator)
                        .where(XhsCreator.user_id == str(row.user_id))
                        .values(
                            is_insurance_sales=0,
                            insurance_sales_reason="人工复核：疑似误伤，恢复为非销售",
                            insurance_sales_source="manual_review",
                            insurance_checked_ts=now_ms,
                        )
                    )
                row.status = "approved"
                row.review_note = str(review_note or "")[:300]
                row.reviewed_ts = now_ms
                await session.commit()
                await crawler_manager.add_system_log(
                    f"✅ [复核通过] {row.nickname or row.note_id}《{row.title or ''}》"
                    f"已恢复为非销售，正在重新打标...",
                    "info",
                )
                # 2) 对该笔记重跑一次主帖打标（强制清除旧时间戳），让 intent 口径重新判定
                note_row = (
                    await session.execute(select(XhsNote).where(XhsNote.note_id == str(note_id)))
                ).scalar_one_or_none()
                if note_row is not None:
                    note_dict = {
                        "note_id": note_row.note_id,
                        "user_id": note_row.user_id or "",
                        "nickname": note_row.nickname or "",
                        "title": note_row.title or "",
                        "desc": note_row.desc or "",
                        "comments": note_row.comments or "",
                        "quality_tag": note_row.quality_tag or "normal",
                        "creator_is_insurance_sales": 0,
                        "ai_tagged_ts": 0,  # 强制重打
                        "is_pushed": int(note_row.is_pushed or 0),
                    }
                    try:
                        await self._apply_ai_tagging_and_sort(
                            [note_dict],
                            crawler_is_busy=False,
                            enable_post_tag=True,
                            enable_insurance_sales_check=False,
                        )
                    except Exception as e:
                        await crawler_manager.add_system_log(
                            f"⚠️ [复核重打] {note_id} 重打标失败: {e}", "warning"
                        )
                return {"success": True, "msg": "已恢复为非销售并完成重新打标", "note_id": note_id}

            row.status = "rejected"
            row.review_note = str(review_note or "")[:300]
            row.reviewed_ts = now_ms
            await session.commit()
            await crawler_manager.add_system_log(
                f"❌ [复核驳回] {row.nickname or row.note_id}《{row.title or ''}》维持销售判定",
                "info",
            )
            return {"success": True, "msg": "已维持销售判定", "note_id": note_id}

    async def save_receiver_config(
        self,
        super_receiver_emails: Any,
        receiver_rules: Any,
        classified_exclude_keywords: Any = "",
        apply_to_running: bool = True,
    ) -> Dict[str, Any]:
        """Persist super inbox and classified inbox mappings to disk and optionally update running monitor."""
        super_list = parse_email_list(super_receiver_emails)
        super_str = ", ".join(super_list)
        global_excl_str = ",".join(split_exclude_keywords(classified_exclude_keywords))
        norm_rules = normalize_receiver_rules(receiver_rules)
        saved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cfg_path = self._get_receiver_config_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "super_receiver_emails": super_str,
            "classified_exclude_keywords": global_excl_str,
            "receiver_rules": norm_rules,
            "updated_at": saved_at,
        }
        cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        applied_running = False
        if apply_to_running and self.is_running:
            self.current_config["receiver_emails"] = super_str
            self.current_config["classified_exclude_keywords"] = global_excl_str
            self.current_config["receiver_rules"] = norm_rules
            await self._update_task_db(persist_checkpoint=True)
            applied_running = True

        return {
            "success": True,
            "super_receiver_emails": super_str,
            "receiver_emails": super_str,
            "classified_exclude_keywords": global_excl_str,
            "receiver_rules": norm_rules,
            "updated_at": saved_at,
            "applied_running": applied_running,
            "msg": (
                f"已保存收件箱配置（超级收件箱 {len(super_list)} 个，分类收件箱 {len(norm_rules)} 个）"
                + ("，已同步生效至当前运行任务" if applied_running else "")
            ),
        }

    async def get_status(self) -> Dict:
        """获取当前监控大盘状态"""
        pool_snapshot = self._get_or_build_sender_pool().get_status_snapshot()
        return {
            "is_running": self.is_running,
            "status": self.status,
            "is_crawling": self.is_crawling,
            "batch_count": self.batch_count,
            "task_id": self.active_task_id,
            "config": self.current_config,
            "last_run_time": self.last_run_time,
            "next_run_time": self.next_run_time,
            "next_crawl_time": self.next_crawl_time,
            "monitor_log_file": self.monitor_log_file,
            "server_log_file": get_active_run_log_path(),
            "sender_pool_status": pool_snapshot,
            "total_runs": self.total_runs,
            "total_notes_found": self.total_notes_found,
            "total_emails_sent": self.total_emails_sent,
            "pending_real_voice_count": self._pending_real_voice_count,
            "pending_unevaluated_count": self._pending_unevaluated_count,
            "pending_total_unpushed": self._pending_total_unpushed,
            "count_window_start_ts": self._count_window_start_ts,
            "error_message": self.error_message,
            "recent_notes": self.recent_notes[:20],
            # 派生词展示：主词 -> 派生词清单，供前端展示"本轮搜索了哪些派生词"
            "keyword_derivation_map": self._derivation_map_for_display(),
            "keyword_derivation_source": self._active_derivation_source,
            # AI 派生时的原始推理链（reasoning_content），供 UI 展示「思考过程」
            "keyword_derivation_reasoning": self._active_derivation_reasoning,
            "keyword_derivation_reasoning_model": self._active_derivation_reasoning_model,
        }

    def _effective_keywords(self, keywords: Optional[str] = None) -> List[str]:
        """当前生效的扩展关键词列表：优先用本轮 AI 生成/缓存的派生映射，保证搜索与过滤一致。"""
        primary = split_monitor_keywords(
            keywords if keywords is not None else self.current_config.get("keywords", "")
        )
        if self._active_derivation_map:
            return expand_monitor_keywords_from_map(primary, self._active_derivation_map)
        return expand_monitor_keywords(primary)

    def _derivation_map_for_display(self) -> Dict[str, List[str]]:
        """供 UI/日志展示的派生映射：本轮 AI 生成优先，否则静态兜底。"""
        primary = split_monitor_keywords(self.current_config.get("keywords", ""))
        if self._active_derivation_map:
            return {kw: list(self._active_derivation_map.get(kw, [])) for kw in primary}
        return build_monitor_derivation_map(primary)

    @staticmethod
    def _note_model_to_dict(
        n: XhsNote, primary_keywords: str = "", derivation_map: Optional[Dict[str, List[str]]] = None
    ) -> Dict:
        """将 XhsNote ORM 对象标准化为邮件渲染与 Excel 导出所需的字典结构

        primary_keywords 非空时，附加命中词归因字段（是否派生词命中 / 归因主词）。
        """
        raw_ai_mkt = getattr(n, "ai_is_marketing", -1)
        raw_real_voice = getattr(n, "has_real_user_voice", -1)
        raw_ins_sales = getattr(n, "creator_is_insurance_sales", -1)
        normalized: Dict[str, Any] = {
            "id": getattr(n, "id", 0),
            "platform_type": "xhs",
            "note_id": n.note_id,
            "source_keyword": getattr(n, "source_keyword", "") or "",
            "user_id": n.user_id,
            "title": n.title or "（无标题笔记）",
            "desc": getattr(n, "desc", "") or "",
            "content": "",
            "tag_list": getattr(n, "tag_list", "") or "",
            "nickname": getattr(n, "nickname", "") or "匿名用户",
            "fans": getattr(n, "user_fans_count", "") or "-",
            "ip_location": getattr(n, "ip_location", "") or "未知",
            "liked_count": getattr(n, "liked_count", "") or "0",
            "collected_count": getattr(n, "collected_count", "") or "0",
            "comment_count": getattr(n, "comment_count", "") or "0",
            "comments_count": getattr(n, "comment_count", "") or "0",
            "share_count": getattr(n, "share_count", "") or "0",
            "shared_count": getattr(n, "share_count", "") or "0",
            "create_time": getattr(n, "time", None),
            "last_modify_ts": getattr(n, "last_modify_ts", None) or getattr(n, "add_ts", None),
            "comments": getattr(n, "comments", "") or "",
            "quality_tag": getattr(n, "quality_tag", "normal") or "normal",
            "quality_reason": getattr(n, "quality_reason", "") or "",
            "ai_is_marketing": -1 if raw_ai_mkt is None else int(raw_ai_mkt),
            "has_real_user_voice": -1 if raw_real_voice is None else int(raw_real_voice),
            "real_user_voice_location": getattr(n, "real_user_voice_location", "") or "",
            "real_user_voice_times": getattr(n, "real_user_voice_times", "") or "",
            "real_user_voice_comments": getattr(n, "real_user_voice_comments", "") or "",
            "ai_tag_reason": getattr(n, "ai_tag_reason", "") or "",
            "ai_model": getattr(n, "ai_model", "") or "",
            "ai_tagged_ts": getattr(n, "ai_tagged_ts", 0) or 0,
            "creator_is_insurance_sales": -1 if raw_ins_sales is None else int(raw_ins_sales),
            "creator_insurance_reason": getattr(n, "creator_insurance_reason", "") or "",
            "insurance_type": getattr(n, "insurance_type", "") or "",
            "affluence_score": -1 if getattr(n, "affluence_score", None) is None else int(n.affluence_score),
            "affluence_reason": getattr(n, "affluence_reason", "") or "",
            "note_url": getattr(n, "note_url", "") or f"https://www.xiaohongshu.com/explore/{n.note_id}",
        }
        # 命中词归因：标记该笔记是否由派生词检索到，并归因到主关键词
        if primary_keywords:
            attr = attribute_monitor_keyword(
                normalized["source_keyword"],
                split_monitor_keywords(primary_keywords),
                derivation_map=derivation_map,
            )
            normalized.update({
                "keyword_is_derived": attr["is_derived"],
                "keyword_primary_kw": attr["primary_kw"],
                "keyword_attr_label": attr["label"],
            })
        deal = score_deal_opportunity(normalized)
        normalized.update({
            "deal_score": deal["score"],
            "deal_level": deal["level"],
            "deal_label": deal["label"],
            "deal_reason": deal["reason"],
            "deal_signals": deal["signals"],
        })
        return normalized

    def _merge_recent_notes(self, new_notes: List[Dict[str, Any]], limit: int = 50) -> None:
        """Merge newly dispatched notes into recent_notes, deduplicate, and keep real-voice-first recency sort."""
        merged: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()
        for item in list(new_notes or []) + list(self.recent_notes or []):
            nid = str((item or {}).get("note_id") or "").strip()
            dedup_key = f"nid:{nid}" if nid else f"fallback:{(item or {}).get('title', '')}:{(item or {}).get('create_time', '')}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            merged.append(item)
        self.recent_notes = sort_notes_by_real_user_voice(merged)[:limit]

    async def _load_test_email_sample_notes(self, keywords: str) -> tuple[List[Dict], str]:
        """优先读取数据库最近有效笔记（按真实声音优先+新旧排序取前3条）作为测试样本；若无数据则生成标准化示例数据"""
        sample_notes: List[Dict] = []
        try:
            async with get_session() as session:
                stmt = select(XhsNote).order_by(XhsNote.id.desc()).limit(12)
                db_res = await session.execute(stmt)
                for row in db_res.scalars().all():
                    if row.title and str(row.title).startswith("[重复]"):
                        continue
                    sample_notes.append(self._note_model_to_dict(row, keywords, self._active_derivation_map))
        except Exception as db_err:
            utils.logger.debug(f"[MonitorService] Load DB samples for test_email skipped: {db_err}")

        if sample_notes:
            return sort_notes_by_real_user_voice(sample_notes)[:3], "db"

        effective_kw = (keywords or "").strip() or DEFAULT_MONITOR_KEYWORDS
        now_ts = int(time.time())
        mock_notes = [
            {
                "id": 1,
                "platform_type": "xhs",
                "note_id": "test_sample_note_001",
                "source_keyword": effective_kw,
                "user_id": "test_user_001",
                "title": f"【测试样例1】{effective_kw} - 正文汇总表格与Excel附件预览",
                "desc": "此条为测试发信模拟笔记，用于验证正文表格渲染与自动导出 Excel 附件功能。",
                "content": "",
                "nickname": "测试号_铲屎官",
                "fans": "1200",
                "ip_location": "上海",
                "liked_count": "88",
                "comment_count": "16",
                "comments_count": "16",
                "share_count": "5",
                "shared_count": "5",
                "create_time": now_ts,
                "last_modify_ts": now_ts,
                "comments": "",
                "quality_tag": "normal",
                "quality_reason": "",
                "note_url": "https://www.xiaohongshu.com/explore/test_sample_note_001",
            },
            {
                "id": 2,
                "platform_type": "xhs",
                "note_id": "test_sample_note_002",
                "source_keyword": effective_kw,
                "user_id": "test_user_002",
                "title": f"【测试样例2】{effective_kw} - 126 SMTP 通道与附件投递验证",
                "desc": "若您在收件箱同时看到上方汇总表格与本封邮件附带的 .xlsx 文件，即说明发信全链路已就绪。",
                "content": "",
                "nickname": "测试号_巡检员",
                "fans": "560",
                "ip_location": "江苏",
                "liked_count": "32",
                "comment_count": "7",
                "comments_count": "7",
                "share_count": "2",
                "shared_count": "2",
                "create_time": now_ts - 600,
                "last_modify_ts": now_ts,
                "comments": "",
                "quality_tag": "normal",
                "quality_reason": "",
                "note_url": "https://www.xiaohongshu.com/explore/test_sample_note_002",
            },
        ]
        return mock_notes, "mock"

    async def test_email(
        self,
        sender_email: str,
        auth_code: str,
        receiver_emails: str = "",
        sender_pool: Any = "",
        receiver_rules: Any = None,
        keywords: str = "",
        include_sample_report: bool = True,
    ) -> Dict:
        """发送测试邮件验证 SMTP 配置：若填有多个发件箱，则使用全部已填邮箱逐一给目标收件箱实发验证"""
        clean_sender = sender_email.strip()
        clean_auth = auth_code.strip()
        super_receivers = parse_email_list(receiver_emails)
        norm_rules = normalize_receiver_rules(receiver_rules)
        fallback_rule_receivers: List[str] = []
        if not super_receivers:
            for rule in norm_rules:
                for addr in parse_email_list(rule.get("email", "")):
                    if addr.lower() not in {x.lower() for x in fallback_rule_receivers}:
                        fallback_rule_receivers.append(addr)
        receivers = super_receivers or fallback_rule_receivers
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not receivers:
            return {"success": False, "msg": "收件邮箱格式无效，请至少填写超级收件箱或一个有效分类收件箱"}

        pool = EmailSenderPool.from_config(
            sender_email=clean_sender,
            auth_code=clean_auth,
            sender_pool=sender_pool,
            sender_name=DEFAULT_BRAND_NAME,
            sender_cls=EmailSender,
        )
        if not pool.accounts:
            return {"success": False, "msg": "发件邮箱或授权码格式无效，请检查主发件箱与备用信箱池设置"}

        total_accounts = len(pool.accounts)

        def _send_one_account(
            acc_email: str,
            acc_auth: str,
            subj: str,
            html_body: str,
            text_body: str,
            attach_paths: Optional[List[str]] = None,
        ) -> Dict[str, Any]:
            sender_obj = EmailSender(
                sender_email=acc_email,
                auth_code=acc_auth,
                sender_name=DEFAULT_BRAND_NAME,
            )
            return sender_obj.send(
                receiver_emails=receivers,
                subject=subj,
                content_html=html_body,
                content_text=text_body,
                attachments=attach_paths,
            )

        if not include_sample_report:
            pool_checks: List[Dict[str, Any]] = []
            for idx, acc in enumerate(pool.accounts, 1):
                subj = (
                    f"【{DEFAULT_BRAND_NAME} 测试发信 {idx}/{total_accounts}】发件箱 {acc.sender_email} 连通性测试"
                    if total_accounts > 1
                    else f"【{DEFAULT_BRAND_NAME}】邮箱连通性测试成功"
                )
                test_html = f"""
                <div style="padding: 20px; font-family: sans-serif; background: #f8fafc; border-radius: 8px;">
                    <h3 style="color: #059669; margin-top: 0;">🎉 邮箱 SMTP 配置测试成功！</h3>
                    <p style="font-size: 14px; color: #334155;">
                        本测试邮件由发件箱 <strong>{acc.sender_email}</strong>（第 {idx}/{total_accounts} 个配置邮箱）发出。
                    </p>
                    <p style="font-size: 12px; color: #94a3b8;">
                        测试触发时间：{now_str}
                    </p>
                </div>
                """
                s_res = await asyncio.to_thread(
                    _send_one_account,
                    acc.sender_email,
                    acc.auth_code,
                    subj,
                    test_html,
                    f"{DEFAULT_BRAND_NAME} 邮箱连通性测试（发件箱: {acc.sender_email}，时间: {now_str}）",
                    None,
                )
                pool_checks.append({
                    "sender_email": acc.sender_email,
                    "success": bool(s_res and s_res.get("success")),
                    "code": 250 if (s_res and s_res.get("success")) else int((s_res or {}).get("smtp_code", 0) or 0),
                    "error_type": str((s_res or {}).get("error_type") or ""),
                    "msg": (s_res or {}).get("msg", ""),
                })

            succeeded = [c for c in pool_checks if c["success"]]
            failed = [c for c in pool_checks if not c["success"]]
            all_ok = len(failed) == 0
            any_ok = len(succeeded) > 0
            if total_accounts == 1:
                summary_msg = pool_checks[0]["msg"]
            elif all_ok:
                summary_msg = f"全部 {total_accounts} 个发件邮箱均已成功向 {', '.join(receivers)} 发送测试邮件！"
            elif any_ok:
                fail_desc = "；".join(f"{f['sender_email']}: {f['msg']}" for f in failed)
                summary_msg = f"{len(succeeded)}/{total_accounts} 个发件邮箱发送成功，另有 {len(failed)} 个失败（{fail_desc}）"
            else:
                fail_desc = "；".join(f"{f['sender_email']}: {f['msg']}" for f in failed)
                summary_msg = f"全部 {total_accounts} 个发件邮箱测试发送均失败（{fail_desc}）"
            return {
                "success": all_ok,
                "partial_success": any_ok and not all_ok,
                "msg": summary_msg,
                "sender_email": succeeded[0]["sender_email"] if succeeded else clean_sender,
                "receivers": receivers,
                "attachment_filename": "",
                "sample_count": 0,
                "sample_source": "none",
                "sender_pool_count": total_accounts,
                "succeeded_count": len(succeeded),
                "failed_count": len(failed),
                "pool_checks": pool_checks,
                "test_time": now_str,
            }

        import tempfile
        from pathlib import Path
        from tools.excel_exporter import build_notes_excel

        sample_notes, sample_source = await self._load_test_email_sample_notes(keywords)
        effective_kw = (keywords or "").strip() or (self.current_config or {}).get("keywords", "").strip() or DEFAULT_MONITOR_KEYWORDS
        now_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        attachment_filename = f"monitor_test_{now_tag}.xlsx"

        pool_checks = []
        used_attachment_name = ""
        export_ok = False
        with tempfile.TemporaryDirectory(prefix="mc_test_mail_") as tmp_dir:
            temp_xlsx_path = Path(tmp_dir) / attachment_filename
            try:
                await asyncio.to_thread(
                    build_notes_excel,
                    sample_notes,
                    temp_xlsx_path,
                    None,
                    False,
                    "测试发信汇总表",
                )
                export_ok = temp_xlsx_path.exists()
            except Exception as exp_err:
                utils.logger.warning(f"[MonitorService] Build test Excel failed: {exp_err}")

            used_attachment_name = attachment_filename if export_ok else ""
            attachments_list = [str(temp_xlsx_path)] if export_ok else None
            from config.db_config import sqlite_db_config
            report_html = render_monitor_new_notes_html(
                keyword=f"[测试发信] {effective_kw}",
                platform_name="小红书",
                new_notes=sample_notes,
                check_time=now_str,
                is_ongoing=False,
                batch_num=1,
                attachment_filename=used_attachment_name,
                db_path=sqlite_db_config.get("db_path"),
            )
            for idx, acc in enumerate(pool.accounts, 1):
                subj = (
                    f"【{DEFAULT_BRAND_NAME} 测试发信 {idx}/{total_accounts}】发件箱 {acc.sender_email} 验证 ({now_str})"
                    if total_accounts > 1
                    else f"【{DEFAULT_BRAND_NAME} 测试发信】正文表格与 Excel 附件验证 ({now_str})"
                )
                text_body = (
                    f"{DEFAULT_BRAND_NAME} 测试发信验证（第 {idx}/{total_accounts} 封｜发件箱: {acc.sender_email}，时间: {now_str}）："
                    f"本次包含 {len(sample_notes)} 条笔记汇总表格与 Excel 附件 {used_attachment_name}。"
                )
                s_res = await asyncio.to_thread(
                    _send_one_account,
                    acc.sender_email,
                    acc.auth_code,
                    subj,
                    report_html,
                    text_body,
                    attachments_list,
                )
                pool_checks.append({
                    "sender_email": acc.sender_email,
                    "success": bool(s_res and s_res.get("success")),
                    "code": 250 if (s_res and s_res.get("success")) else int((s_res or {}).get("smtp_code", 0) or 0),
                    "error_type": str((s_res or {}).get("error_type") or ""),
                    "msg": (s_res or {}).get("msg", ""),
                })

        succeeded = [c for c in pool_checks if c["success"]]
        failed = [c for c in pool_checks if not c["success"]]
        all_ok = len(failed) == 0
        any_ok = len(succeeded) > 0
        used_sender = succeeded[0]["sender_email"] if succeeded else clean_sender
        source_label = "数据库真实笔记" if sample_source == "db" else "内置测试样例"

        if total_accounts == 1:
            summary_msg = pool_checks[0]["msg"]
            if all_ok and export_ok:
                summary_msg = (
                    f"{summary_msg or '测试邮件发送成功！'}（已附带正文表格及 Excel 附件 {used_attachment_name}，"
                    f"共 {len(sample_notes)} 条{source_label}）"
                )
        elif all_ok:
            summary_msg = (
                f"全部 {total_accounts} 个发件邮箱均已成功向 {', '.join(receivers)} 实发测试邮件！"
                f"（均附带 {len(sample_notes)} 条{source_label}汇总表格"
                + (f"与附件 {used_attachment_name}" if used_attachment_name else "")
                + "）"
            )
        elif any_ok:
            fail_desc = "；".join(f"{f['sender_email']}: {f['msg']}" for f in failed)
            summary_msg = (
                f"{len(succeeded)}/{total_accounts} 个发件邮箱已实发成功，另有 {len(failed)} 个失败（{fail_desc}）"
            )
        else:
            fail_desc = "；".join(f"{f['sender_email']}: {f['msg']}" for f in failed)
            summary_msg = f"全部 {total_accounts} 个发件邮箱实发测试均失败（{fail_desc}）"

        return {
            "success": all_ok,
            "partial_success": any_ok and not all_ok,
            "msg": summary_msg,
            "sender_email": used_sender,
            "receivers": receivers,
            "attachment_filename": used_attachment_name,
            "sample_count": len(sample_notes),
            "sample_source": sample_source,
            "sender_pool_count": total_accounts,
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "pool_checks": pool_checks,
            "test_time": now_str,
        }

    async def start_monitor(self, config_data: Dict) -> Dict:
        """启动实时监控任务"""
        async with self._lock:
            if self.is_running:
                return {"success": False, "msg": "当前已有正在运行的监控任务，请先停止再启动"}

            keywords = re.sub(r"[，]+", ",", str(config_data.get("keywords") or "")).strip()
            if not keywords:
                return {"success": False, "msg": "请输入至少一个监控关键词"}

            sender_email = str(config_data.get("sender_email") or "pagetmore@126.com").strip()
            auth_code = str(config_data.get("auth_code") or "GQZhDcvnAWhE7mAz").strip()
            sender_pool = config_data.get("sender_pool", "")
            raw_receiver = config_data.get("receiver_emails")
            receiver_emails = (
                "pagetmore2@126.com" if raw_receiver is None else str(raw_receiver)
            ).strip()
            raw_classified_excl = config_data.get("classified_exclude_keywords")
            classified_exclude_keywords = ",".join(split_exclude_keywords(raw_classified_excl or ""))
            raw_rules_input = config_data.get("receiver_rules")
            receiver_rules = normalize_receiver_rules(raw_rules_input)
            if not parse_email_list(receiver_emails) and not receiver_rules:
                return {"success": False, "msg": "请至少填写超级收件箱或一个有效的分类收件箱"}
            interval_minutes = int(config_data.get("interval_minutes", 60) or 60)
            if interval_minutes < 1:
                interval_minutes = 1
            raw_dispatch_mode = str(config_data.get("email_dispatch_mode") or "interval").strip().lower()
            email_dispatch_mode = normalize_dispatch_mode(raw_dispatch_mode)
            email_schedule_times = normalize_schedule_times(
                config_data.get("email_schedule_times")
                if config_data.get("email_schedule_times") is not None
                else config_data.get("email_send_times")
            )
            raw_email_interval = config_data.get("email_interval_minutes")
            email_interval_minutes = int(raw_email_interval or interval_minutes)
            if email_interval_minutes < 1:
                email_interval_minutes = 1
            raw_email_first_delay = config_data.get("email_first_delay_minutes")
            email_first_delay_minutes = int(
                raw_email_first_delay
                if raw_email_first_delay is not None
                else (10 if raw_email_interval is None else email_interval_minutes)
            )
            if email_first_delay_minutes < 1:
                email_first_delay_minutes = 1
            raw_eval_batch = config_data.get("ai_eval_batch_size")
            ai_eval_batch_size = max(
                1,
                min(
                    200,
                    int(raw_eval_batch if raw_eval_batch is not None else DEFAULT_AI_EVAL_BATCH_SIZE),
                ),
            )
            # 单轮 AI 校验条数预算：到量就停，剩余留到下一轮，时间窗口只作兜底
            raw_tag_limit = config_data.get("ai_tag_batch_limit")
            ai_tag_batch_limit = max(1, min(100, int(raw_tag_limit if raw_tag_limit is not None else 12)))
            raw_real_threshold = config_data.get("email_real_voice_threshold")
            email_real_voice_threshold = max(
                1,
                min(
                    100,
                    int(
                        raw_real_threshold
                        if raw_real_threshold is not None
                        else DEFAULT_EMAIL_REAL_VOICE_THRESHOLD
                    ),
                ),
            )
            raw_max_wait = config_data.get("email_max_wait_minutes")
            email_max_wait_minutes = max(
                1,
                min(
                    10080,
                    int(raw_max_wait if raw_max_wait is not None else DEFAULT_EMAIL_MAX_WAIT_MINUTES),
                ),
            )

            max_notes_count = int(config_data.get("max_notes_count", 200) or 200)
            start_date = str(config_data.get("start_date") or "").strip()
            end_date = str(config_data.get("end_date") or "").strip()
            search_sort_type = str(config_data.get("search_sort_type") or "latest").strip() or "latest"
            raw_comments = config_data.get("enable_comments")
            enable_comments = True if raw_comments is None else bool(raw_comments)
            raw_sub_comments = config_data.get("enable_sub_comments")
            enable_sub_comments = True if raw_sub_comments is None else bool(raw_sub_comments)
            enable_peer_filter = bool(config_data.get("enable_peer_filter", True))
            peer_filter_action = str(config_data.get("peer_filter_action") or "tag").strip() or "tag"
            exclude_verified_users = bool(config_data.get("exclude_verified_users", True))
            real_user_keywords = str(config_data.get("real_user_keywords") or "").strip()
            peer_author_keywords = str(config_data.get("peer_author_keywords") or "").strip()
            peer_title_keywords = str(config_data.get("peer_title_keywords") or "").strip()
            peer_text_keywords = str(config_data.get("peer_text_keywords") or "").strip()
            raw_emoji = config_data.get("peer_emoji_threshold")
            peer_emoji_threshold = 3 if raw_emoji is None else int(raw_emoji)
            max_text_length = int(config_data.get("max_text_length", 0) or 0)
            main_mandatory_keyword = str(config_data.get("main_mandatory_keyword") or "").strip()
            exclude_keywords = str(config_data.get("exclude_keywords") or "").strip()
            raw_ai_tag = config_data.get("enable_ai_tag")
            enable_ai_tag = True if raw_ai_tag is None else bool(raw_ai_tag)
            raw_ins_check = config_data.get("enable_insurance_sales_check")
            enable_insurance_sales_check = True if raw_ins_check is None else bool(raw_ins_check)
            raw_only_real = config_data.get("only_send_real_user_voice")
            only_send_real_user_voice = True if raw_only_real is None else bool(raw_only_real)
            parsed_ai_models = _resolve_ai_models_from_payload(config_data)
            ai_models = parsed_ai_models or [DEFAULT_AI_MODEL]
            ai_model = ai_models[0]  # 向后兼容：单数字段保存首选模型
            ai_keep_alive = str(config_data.get("ai_keep_alive") or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE
            # UI 输入的 key 优先（可为逗号分隔多 key 池）；留空时回落到已提交的 NVIDIA NIM 默认池
            ai_api_key = str(
                config_data.get("ai_api_key") or DEFAULT_AI_API_KEYS_TEXT or DEFAULT_AI_API_KEY
            ).strip()
            if parsed_ai_models:
                # 前端启动弹窗已基于本轮实测结果勾选，直接采用（保持用户勾选顺序）
                ai_models = parsed_ai_models
                ai_model = ai_models[0]
            else:
                # 非弹窗来源（API 直调/恢复任务）：启动后自动实测选可用模型，免得依赖静态列表。
                try:
                    probe_result = await probe_available_remote_models(
                        api_key=ai_api_key,
                        log_fn=crawler_manager.add_system_log,
                    )
                    usable_remote = probe_result.get("available") or []
                    if usable_remote:
                        ai_models = usable_remote
                        ai_model = ai_models[0]
                    else:
                        await crawler_manager.add_system_log(
                            "⚠️ [AI模型自动探测] 无可用远程模型，沿用配置候选并依赖规则标签兜底",
                            "warning",
                        )
                except Exception as probe_err:
                    await crawler_manager.add_system_log(
                        f"⚠️ [AI模型自动探测] 探测异常，沿用配置候选: {probe_err}",
                        "warning",
                    )
            title = str(config_data.get("title") or "").strip() or f"小红书监控: {keywords}"

            # 保留上次未推送的存量笔记（is_pushed == 0），到发信点时只要符合时间范围与发信要求会一并发送
            self.monitor_start_ts = int(time.time() * 1000)
            target_keywords = self._effective_keywords(keywords)
            try:
                from database.db_session import create_tables
                await create_tables()
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Failed to ensure tables on start: {e}")

            self.last_crawl_started_ts = time.time()
            self.last_email_dispatch_ts = self.last_crawl_started_ts
            now_dt = datetime.now()
            started_local_date = now_dt.strftime("%Y-%m-%d")
            auto_roll_end_date = bool(end_date and end_date >= started_local_date)
            self.next_crawl_time = (now_dt + timedelta(minutes=interval_minutes)).strftime("%Y-%m-%d %H:%M:%S")
            if email_dispatch_mode == "count":
                self._count_window_start_ts = self.last_crawl_started_ts
                self.next_run_time = (now_dt + timedelta(minutes=email_max_wait_minutes)).strftime("%Y-%m-%d %H:%M:%S")
            elif email_dispatch_mode == "scheduled":
                self._count_window_start_ts = 0.0
                self.next_run_time = next_scheduled_datetime(email_schedule_times, now_dt).strftime("%Y-%m-%d %H:%M:%S")
            else:
                self._count_window_start_ts = 0.0
                self.next_run_time = (now_dt + timedelta(minutes=email_first_delay_minutes)).strftime("%Y-%m-%d %H:%M:%S")
            self._count_send_retry_after = 0.0
            self._pending_real_voice_count = 0
            self._pending_unevaluated_count = 0
            self._pending_total_unpushed = 0
            self._ai_eval_attempted_ids.clear()
            self._creator_backfill_attempted_uids.clear()

            extra_cfg_dict = {
                "max_notes_count": max_notes_count,
                "start_date": start_date,
                "end_date": end_date,
                "started_local_date": started_local_date,
                "auto_roll_end_date": auto_roll_end_date,
                "search_sort_type": search_sort_type,
                "enable_comments": enable_comments,
                "enable_sub_comments": enable_sub_comments,
                "enable_peer_filter": enable_peer_filter,
                "peer_filter_action": peer_filter_action,
                "exclude_verified_users": exclude_verified_users,
                "real_user_keywords": real_user_keywords,
                "peer_author_keywords": peer_author_keywords,
                "peer_title_keywords": peer_title_keywords,
                "peer_text_keywords": peer_text_keywords,
                "peer_emoji_threshold": peer_emoji_threshold,
                "max_text_length": max_text_length,
                "main_mandatory_keyword": main_mandatory_keyword,
                "exclude_keywords": exclude_keywords,
                "enable_ai_tag": enable_ai_tag,
                "enable_insurance_sales_check": enable_insurance_sales_check,
                "only_send_real_user_voice": only_send_real_user_voice,
                "ai_model": ai_model,
                "ai_models": ai_models,
                "ai_keep_alive": ai_keep_alive,
                "ai_api_key": ai_api_key,
                "email_dispatch_mode": email_dispatch_mode,
                "email_first_delay_minutes": email_first_delay_minutes,
                "email_interval_minutes": email_interval_minutes,
                "email_schedule_times": email_schedule_times,
                "ai_eval_batch_size": ai_eval_batch_size,
                "ai_tag_batch_limit": ai_tag_batch_limit,
                "email_real_voice_threshold": email_real_voice_threshold,
                "email_max_wait_minutes": email_max_wait_minutes,
                "count_window_start_ts": float(self._count_window_start_ts or 0.0),
                "sender_pool": sender_pool,
                "classified_exclude_keywords": classified_exclude_keywords,
                "receiver_rules": receiver_rules,
                "monitor_start_ts": self.monitor_start_ts,
                "next_crawl_time": self.next_crawl_time,
                "last_crawl_started_ts": self.last_crawl_started_ts,
                "current_round": 0,
                "round_dispatched_early": False,
                "was_crawling": False,
            }

            # 保存监控任务记录到数据库
            task_id = None
            try:
                async with get_session() as session:
                    if session:
                        task = MonitorTask(
                            title=title,
                            platform="xhs",
                            keywords=keywords,
                            interval_minutes=interval_minutes,
                            sender_email=sender_email,
                            auth_code=auth_code,
                            receiver_emails=receiver_emails,
                            status="running",
                            batch_count=0,
                            is_crawling=1,
                            last_run_time="",
                            next_run_time=self.next_run_time,
                            extra_config=json.dumps(extra_cfg_dict, ensure_ascii=False)
                        )
                        session.add(task)
                        await session.commit()
                        task_id = task.id
            except Exception as e:
                utils.logger.error(f"[MonitorService] Failed to create MonitorTask: {e}")

            self.active_task_id = task_id
            self.current_config = {
                "title": title,
                "keywords": keywords,
                "interval_minutes": interval_minutes,
                "email_dispatch_mode": email_dispatch_mode,
                "email_first_delay_minutes": email_first_delay_minutes,
                "email_interval_minutes": email_interval_minutes,
                "email_schedule_times": email_schedule_times,
                "ai_eval_batch_size": ai_eval_batch_size,
                "email_real_voice_threshold": email_real_voice_threshold,
                "email_max_wait_minutes": email_max_wait_minutes,
                "max_notes_count": max_notes_count,
                "start_date": start_date,
                "end_date": end_date,
                "started_local_date": started_local_date,
                "auto_roll_end_date": auto_roll_end_date,
                "search_sort_type": search_sort_type,
                "enable_comments": enable_comments,
                "enable_sub_comments": enable_sub_comments,
                "enable_peer_filter": enable_peer_filter,
                "peer_filter_action": peer_filter_action,
                "exclude_verified_users": exclude_verified_users,
                "real_user_keywords": real_user_keywords,
                "peer_author_keywords": peer_author_keywords,
                "peer_title_keywords": peer_title_keywords,
                "peer_text_keywords": peer_text_keywords,
                "peer_emoji_threshold": peer_emoji_threshold,
                "max_text_length": max_text_length,
                "main_mandatory_keyword": main_mandatory_keyword,
                "exclude_keywords": exclude_keywords,
                "enable_ai_tag": enable_ai_tag,
                "enable_insurance_sales_check": enable_insurance_sales_check,
                "only_send_real_user_voice": only_send_real_user_voice,
                "ai_model": ai_model,
                "ai_models": ai_models,
                "ai_keep_alive": ai_keep_alive,
                "sender_email": sender_email,
                "auth_code": auth_code,
                "sender_pool": sender_pool,
                "receiver_emails": receiver_emails,
                "classified_exclude_keywords": classified_exclude_keywords,
                "receiver_rules": receiver_rules,
            }
            self.current_ai_api_key = ai_api_key
            if raw_rules_input is not None or raw_receiver is not None or raw_classified_excl is not None:
                try:
                    await self.save_receiver_config(
                        super_receiver_emails=receiver_emails,
                        receiver_rules=receiver_rules,
                        classified_exclude_keywords=classified_exclude_keywords,
                        apply_to_running=False,
                    )
                except Exception as cfg_err:
                    utils.logger.warning(f"[MonitorService] Persist receiver config on start failed: {cfg_err}")
            self.sender_pool = None
            self._sender_pool_signature = None
            pool = self._get_or_build_sender_pool()
            self.is_running = True
            self.status = "running"
            self.is_crawling = False
            self.batch_count = 0
            self.current_round = 0
            self.round_dispatched_early = False
            self.total_runs = 0
            self.total_notes_found = 0
            self.total_emails_sent = 0
            self.last_run_time = ""
            self.monitor_log_file = ""
            if not os.getenv("PYTEST_CURRENT_TEST") and os.getenv("DISABLE_FILE_LOGGING") != "1":
                try:
                    mon_log_path = crawler_manager.start_monitor_log(task_id=task_id)
                    try:
                        self.monitor_log_file = str(mon_log_path.relative_to(crawler_manager._project_root))
                    except Exception:
                        self.monitor_log_file = str(mon_log_path)
                except Exception as mon_log_err:
                    utils.logger.warning(f"[MonitorService] Failed to start monitor log file: {mon_log_err}")
            self.consecutive_risk_count = 0
            self._consecutive_empty_rounds = 0
            self.error_message = ""
            self.recent_notes = []
            self.seen_note_ids.clear()
            self._seen_author_title_keys.clear()
            # 新任务重置派生来源，避免沿用上一轮任务的「模型不可用」状态
            self._active_derivation_map = {}
            self._active_derivation_source = ""
            self._active_derivation_reasoning = ""
            self._active_derivation_reasoning_model = ""
            crawler_manager.auth_expired = False
            crawler_manager.risk_controlled = False
            crawler_manager.verify_type = ""
            crawler_manager.has_error = False

            # 从数据库预加载所有历史上已推送过的 note_id，确保绝不重复发送
            try:
                async with get_session() as session:
                    if session:
                        pushed_res = await session.execute(
                            select(XhsNote.note_id).where(XhsNote.is_pushed == 1)
                        )
                        for nid in pushed_res.scalars().all():
                            if nid:
                                self.seen_note_ids.add(nid)
            except Exception as e:
                utils.logger.error(f"[MonitorService] Error preloading pushed note_ids: {e}")

            # 启动两个完全独立的并发调度队列：
            # 1. 独立发信调度队列（严格按 email_interval_minutes 轮转查库打标推送）
            self._timer_task = asyncio.create_task(self._timer_dispatch_loop())
            # 2. 独立爬虫轮次队列（严格按 interval_minutes 启动每轮抓取、处理提前结束与到时强制截止）
            self._crawler_task = asyncio.create_task(self._crawler_scheduler_loop())

            ai_modes = []
            if enable_ai_tag:
                ai_modes.append(f"帖子真实声音({ai_model}, 关闭思考)")
            if enable_insurance_sales_check:
                ai_modes.append(f"作者保险销售识别({ai_model}, 非硬广抓主页)")
            ai_mode_desc = " + ".join(ai_modes) if ai_modes else "关闭(纯规则原样)"
            pool_cnt = len(self.sender_pool.accounts) if self.sender_pool else 1
            crawl_label = _format_interval_label(interval_minutes)
            email_first_label = _format_interval_label(email_first_delay_minutes)
            email_label = _format_interval_label(email_interval_minutes)
            if email_dispatch_mode == "count":
                email_sched_desc = (
                    f"定量真实信息触发(每{ai_eval_batch_size}条AI判真 / 满{email_real_voice_threshold}条发信 / 最长{email_max_wait_minutes}分钟兜底)"
                )
            elif email_dispatch_mode == "scheduled":
                email_sched_desc = f"指定时刻({','.join(email_schedule_times)})定时汇总推送"
            else:
                email_sched_desc = (
                    f"首次{email_first_label}后 / 之后每{email_label}"
                    if email_first_delay_minutes != email_interval_minutes
                    else f"{email_label}/次"
                )
            await crawler_manager.add_system_log(
                f"📡 小红书增量监控已就绪(独立双队列)！关键词: {keywords} | 爬虫队列: 最长{crawl_label}/轮(提前结束短冷却续跑) | 发信队列: {email_sched_desc} | 发件信箱池: {pool_cnt}个 | 深度: 每词最多{max_notes_count}篇 | 本地AI打标: {ai_mode_desc} | 仅发真实声音: {'开启' if only_send_real_user_voice else '关闭'}",
                "success"
            )
            if self._acquire_sleep_guard():
                await crawler_manager.add_system_log(
                    "☕ [防休眠] 已开启系统防休眠（caffeinate），监控运行期间阻止电脑空闲休眠。",
                    "info",
                )
            if self.monitor_log_file:
                await crawler_manager.add_system_log(
                    f"📁 [本地日志] 本次监控完整运行日志同步保存至: {self.monitor_log_file} (最新快捷方式: logs/latest_monitor.log)",
                    "info",
                )

            return {"success": True, "msg": "监控任务已成功启动！", "task_id": task_id}

    async def _cancel_and_await_tasks(self) -> None:
        self.wake_count_dispatcher()
        tasks = []
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
            tasks.append(self._timer_task)
        self._timer_task = None

        if self._crawler_task and not self._crawler_task.done():
            self._crawler_task.cancel()
            tasks.append(self._crawler_task)
        self._crawler_task = None

        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pass

    async def stop_monitor(self) -> Dict:
        """停止实时监控任务"""
        async with self._lock:
            if not self.is_running:
                return {"success": False, "msg": "当前没有正在运行的监控任务"}

            self.is_running = False
            self.status = "stopped"
            self.is_crawling = False
            self.last_crawl_started_ts = 0.0
            self.next_crawl_time = ""
            self.sender_pool = None
            self._sender_pool_signature = None
            self.consecutive_risk_count = 0
            self._consecutive_empty_rounds = 0
            self._count_window_start_ts = 0.0
            self._count_send_retry_after = 0.0
            self._pending_real_voice_count = 0
            self._pending_unevaluated_count = 0
            self._pending_total_unpushed = 0
            self._ai_eval_attempted_ids.clear()
            self._creator_backfill_attempted_uids.clear()

            await self._cancel_and_await_tasks()

            # 若底层正在跑爬虫进程，优雅停止
            if crawler_manager.process and crawler_manager.process.poll() is None:
                await crawler_manager.stop()

            # 更新数据库
            if self.active_task_id:
                try:
                    async with get_session() as session:
                        if session:
                            await session.execute(
                                update(MonitorTask)
                                .where(MonitorTask.id == self.active_task_id)
                                .values(
                                    status="stopped",
                                    is_crawling=0,
                                    extra_config=self._build_extra_config_payload(was_crawling=False),
                                )
                            )
                            await session.commit()
                except Exception as e:
                    utils.logger.error(f"[MonitorService] Error updating DB on stop: {e}")

            released_guard = self._release_sleep_guard()
            await crawler_manager.add_system_log("🛑 实时监控任务已被主动停止。", "info")
            if released_guard:
                await crawler_manager.add_system_log("☕ [防休眠] 已释放系统防休眠。", "info")
            crawler_manager.stop_monitor_log("Monitor session stopped by user")
            return {"success": True, "msg": "监控任务已停止"}

    async def resume_after_login(self) -> Dict:
        """用户在 WebUI 扫码或手动点击唤醒恢复监控"""
        async with self._lock:
            if self.status in ("auth_expired", "cooling_down") and self.is_running:
                self.status = "running"
                self.error_message = ""
                self.consecutive_risk_count = 0
                crawler_manager.auth_expired = False
                crawler_manager.risk_controlled = False
                crawler_manager.verify_type = ""
                crawler_manager.has_error = False

                if not self.monitor_log_file and self.active_task_id and not os.getenv("PYTEST_CURRENT_TEST") and os.getenv("DISABLE_FILE_LOGGING") != "1":
                    try:
                        mon_log_path = crawler_manager.start_monitor_log(task_id=self.active_task_id)
                        try:
                            self.monitor_log_file = str(mon_log_path.relative_to(crawler_manager._project_root))
                        except Exception:
                            self.monitor_log_file = str(mon_log_path)
                    except Exception:
                        pass

                await crawler_manager.add_system_log("小红书状态已恢复，监控任务自动继续巡检！", "success")
                if self._acquire_sleep_guard():
                    await crawler_manager.add_system_log(
                        "☕ [防休眠] 已开启系统防休眠（caffeinate），监控运行期间阻止电脑空闲休眠。",
                        "info",
                    )

                # Ensure periodic timer loop is running (e.g., if restored after restart from auth_expired)
                if self._timer_task is None or self._timer_task.done():
                    now_ts = time.time()
                    next_email_ts = _parse_dt_str_ts(self.next_run_time)
                    if next_email_ts > now_ts:
                        email_wait = max(5.0, next_email_ts - now_ts)
                    else:
                        resume_mode = normalize_dispatch_mode(self.current_config.get("email_dispatch_mode"))
                        if resume_mode == "count":
                            email_wait = float(
                                max(
                                    1,
                                    int(
                                        self.current_config.get("email_max_wait_minutes")
                                        or DEFAULT_EMAIL_MAX_WAIT_MINUTES
                                    ),
                                )
                                * 60
                            )
                        elif resume_mode == "scheduled":
                            email_wait = seconds_until_next_schedule(
                                self.current_config.get("email_schedule_times")
                            )
                        else:
                            crawl_iv = int(self.current_config.get("interval_minutes", 60) or 60)
                            email_iv = max(1, int(self.current_config.get("email_interval_minutes") or crawl_iv or 5))
                            email_wait = float(email_iv * 60)
                    self._timer_task = asyncio.create_task(
                        self._timer_dispatch_loop(initial_delay_seconds=email_wait)
                    )

                # 若爬虫调度队列未在运行，重新拉起独立爬虫队列
                if not self.is_crawling and (self._crawler_task is None or self._crawler_task.done()):
                    self._crawler_task = asyncio.create_task(self._crawler_scheduler_loop())
                    await asyncio.sleep(0)

                await self._update_task_db(persist_checkpoint=True, was_crawling=False)
                return {"success": True, "msg": "监控已自动恢复运行！"}
            return {"success": True, "msg": "当前状态无需唤醒"}

    def _build_extra_config_payload(self, was_crawling: Optional[bool] = None) -> str:
        """Serialize runtime & filter config alongside restart checkpoint state."""
        cfg = dict(self.current_config or {})
        extra_keys = (
            "max_notes_count",
            "start_date",
            "end_date",
            "started_local_date",
            "auto_roll_end_date",
            "search_sort_type",
            "enable_comments",
            "enable_sub_comments",
            "enable_peer_filter",
            "peer_filter_action",
            "exclude_verified_users",
            "real_user_keywords",
            "peer_author_keywords",
            "peer_title_keywords",
            "peer_text_keywords",
            "peer_emoji_threshold",
            "max_text_length",
            "main_mandatory_keyword",
            "exclude_keywords",
            "enable_ai_tag",
            "enable_insurance_sales_check",
            "only_send_real_user_voice",
            "ai_model",
            "ai_models",
            "ai_keep_alive",
            "ai_api_key",
            "email_dispatch_mode",
            "email_first_delay_minutes",
            "email_interval_minutes",
            "email_schedule_times",
            "ai_eval_batch_size",
            "ai_tag_batch_limit",
            "email_real_voice_threshold",
            "email_max_wait_minutes",
            "sender_pool",
            "classified_exclude_keywords",
            "receiver_rules",
        )
        payload = {k: cfg[k] for k in extra_keys if k in cfg}
        payload["monitor_start_ts"] = int(self.monitor_start_ts or 0)
        payload["count_window_start_ts"] = float(self._count_window_start_ts or 0.0)
        payload["next_crawl_time"] = self.next_crawl_time or ""
        payload["last_crawl_started_ts"] = float(self.last_crawl_started_ts or 0.0)
        payload["current_round"] = int(self.current_round or 0)
        payload["round_dispatched_early"] = bool(self.round_dispatched_early)
        payload["was_crawling"] = bool(self.is_crawling if was_crawling is None else was_crawling)
        return json.dumps(payload, ensure_ascii=False)

    async def prepare_for_server_shutdown(self) -> None:
        """Save active monitor checkpoint and stop child crawler cleanly without marking DB stopped."""
        async with self._lock:
            if not self.is_running:
                return
            was_crawling = bool(
                self.is_crawling
                or (crawler_manager.process and crawler_manager.process.poll() is None)
            )
            self.is_running = False
            self.is_crawling = False
            self._release_sleep_guard()
            await self._cancel_and_await_tasks()
            await self._update_task_db(persist_checkpoint=True, was_crawling=was_crawling)

            if crawler_manager.process and crawler_manager.process.poll() is None:
                try:
                    await crawler_manager.stop()
                except Exception as exc:
                    utils.logger.warning(f"[MonitorService] Error stopping crawler on shutdown: {exc}")

            await crawler_manager.add_system_log(
                f"♻️ [监控现场保存] 服务端关闭/重启前已保存任务 #{self.active_task_id} 状态（下次发信={self.next_run_time or '待定'}），重启后将自动续跑。",
                "info",
            )
            crawler_manager.stop_monitor_log("Server shutdown checkpoint saved")

    async def resume_interrupted_task_on_startup(self, allow_auto_start: bool = True) -> Optional[Dict]:
        """Auto-resume the latest unstopped MonitorTask (`running`/`waiting`/`cooling_down`/`auth_expired`) after restart."""
        if not allow_auto_start or self.is_running:
            return None

        latest_task = None
        try:
            async with get_session() as session:
                if not session:
                    return None
                res = await session.execute(
                    select(MonitorTask)
                    .where(MonitorTask.status.in_(["running", "waiting", "cooling_down", "auth_expired"]))
                    .order_by(MonitorTask.id.desc())
                )
                active_rows = res.scalars().all()
                if not active_rows:
                    return None
                latest_task = active_rows[0]
                superseded_ids = [r.id for r in active_rows[1:] if r.id != latest_task.id]
                if superseded_ids:
                    await session.execute(
                        update(MonitorTask)
                        .where(MonitorTask.id.in_(superseded_ids))
                        .values(status="stopped", is_crawling=0)
                    )
                    await session.commit()
        except Exception as e:
            utils.logger.warning(f"[MonitorService] Auto-resume query failed: {e}")
            return None

        if not latest_task:
            return None

        extra: Dict = {}
        try:
            if latest_task.extra_config:
                extra = json.loads(latest_task.extra_config) or {}
        except Exception:
            extra = {}

        interval_minutes = max(1, int(getattr(latest_task, "interval_minutes", 60) or 60))
        email_dispatch_mode = normalize_dispatch_mode(extra.get("email_dispatch_mode"))
        email_schedule_times = normalize_schedule_times(
            extra.get("email_schedule_times")
            if extra.get("email_schedule_times") is not None
            else extra.get("email_send_times")
        )
        email_interval_minutes = max(
            1, int(extra.get("email_interval_minutes") or interval_minutes)
        )
        email_first_delay_minutes = max(
            1, int(extra.get("email_first_delay_minutes") or email_interval_minutes)
        )
        ai_eval_batch_size = max(
            1, min(200, int(extra.get("ai_eval_batch_size") or DEFAULT_AI_EVAL_BATCH_SIZE))
        )
        ai_tag_batch_limit = max(1, min(100, int(extra.get("ai_tag_batch_limit") or 12)))
        email_real_voice_threshold = max(
            1,
            min(
                100,
                int(extra.get("email_real_voice_threshold") or DEFAULT_EMAIL_REAL_VOICE_THRESHOLD),
            ),
        )
        email_max_wait_minutes = max(
            1,
            min(
                10080,
                int(extra.get("email_max_wait_minutes") or DEFAULT_EMAIL_MAX_WAIT_MINUTES),
            ),
        )

        resumed_rules = normalize_receiver_rules(extra.get("receiver_rules"))
        resumed_classified_excl = ",".join(
            split_exclude_keywords(extra.get("classified_exclude_keywords", ""))
        )
        raw_resumed_super = getattr(latest_task, "receiver_emails", None)
        if raw_resumed_super is None:
            resumed_super = "pagetmore2@126.com"
        elif not str(raw_resumed_super).strip() and not resumed_rules:
            resumed_super = "pagetmore2@126.com"
        else:
            resumed_super = str(raw_resumed_super).strip()

        self.active_task_id = latest_task.id
        resumed_end_date = str(extra.get("end_date", "") or "")
        created_dt = getattr(latest_task, "created_at", None)
        resumed_started_date = str(extra.get("started_local_date") or "").strip() or (
            created_dt.strftime("%Y-%m-%d") if created_dt else datetime.now().strftime("%Y-%m-%d")
        )
        raw_auto_roll = extra.get("auto_roll_end_date")
        resumed_auto_roll = (
            bool(resumed_end_date and resumed_started_date and resumed_end_date >= resumed_started_date)
            if raw_auto_roll is None
            else bool(raw_auto_roll)
        )

        self.current_config = {
            "title": latest_task.title or f"小红书监控: {latest_task.keywords or ''}",
            "keywords": latest_task.keywords or DEFAULT_MONITOR_KEYWORDS,
            "interval_minutes": interval_minutes,
            "email_dispatch_mode": email_dispatch_mode,
            "email_first_delay_minutes": email_first_delay_minutes,
            "email_interval_minutes": email_interval_minutes,
            "email_schedule_times": email_schedule_times,
            "ai_eval_batch_size": ai_eval_batch_size,
            "ai_tag_batch_limit": ai_tag_batch_limit,
            "email_real_voice_threshold": email_real_voice_threshold,
            "email_max_wait_minutes": email_max_wait_minutes,
            "max_notes_count": int(extra.get("max_notes_count", 200) or 200),
            "start_date": str(extra.get("start_date", "") or ""),
            "end_date": resumed_end_date,
            "started_local_date": resumed_started_date,
            "auto_roll_end_date": resumed_auto_roll,
            "search_sort_type": str(extra.get("search_sort_type", "latest") or "latest"),
            "enable_comments": bool(extra.get("enable_comments", True)),
            "enable_sub_comments": True if extra.get("enable_sub_comments") is None else bool(extra.get("enable_sub_comments")),
            "enable_peer_filter": bool(extra.get("enable_peer_filter", True)),
            "peer_filter_action": str(extra.get("peer_filter_action", "tag") or "tag"),
            "exclude_verified_users": bool(extra.get("exclude_verified_users", True)),
            "real_user_keywords": str(extra.get("real_user_keywords", "") or ""),
            "peer_author_keywords": str(extra.get("peer_author_keywords", "") or ""),
            "peer_title_keywords": str(extra.get("peer_title_keywords", "") or ""),
            "peer_text_keywords": str(extra.get("peer_text_keywords", "") or ""),
            "peer_emoji_threshold": int(extra.get("peer_emoji_threshold", 3) or 3),
            "max_text_length": int(extra.get("max_text_length", 0) or 0),
            "main_mandatory_keyword": str(extra.get("main_mandatory_keyword", "") or ""),
            "exclude_keywords": str(extra.get("exclude_keywords", "") or ""),
            "enable_ai_tag": True if extra.get("enable_ai_tag") is None else bool(extra.get("enable_ai_tag")),
            "enable_insurance_sales_check": (
                True
                if extra.get("enable_insurance_sales_check") is None
                else bool(extra.get("enable_insurance_sales_check"))
            ),
            "only_send_real_user_voice": (
                True
                if extra.get("only_send_real_user_voice") is None
                else bool(extra.get("only_send_real_user_voice"))
            ),
            "ai_model": str(extra.get("ai_model") or DEFAULT_AI_MODEL),
            "ai_keep_alive": str(extra.get("ai_keep_alive") or DEFAULT_KEEP_ALIVE),
            "sender_email": latest_task.sender_email or "pagetmore@126.com",
            "auth_code": latest_task.auth_code or "",
            "sender_pool": extra.get("sender_pool", ""),
            "receiver_emails": resumed_super,
            "classified_exclude_keywords": resumed_classified_excl,
            "receiver_rules": resumed_rules,
        }
        self.current_ai_api_key = str(
            extra.get("ai_api_key") or DEFAULT_AI_API_KEYS_TEXT or DEFAULT_AI_API_KEY
        ).strip()

        created_ms = 0
        if getattr(latest_task, "created_at", None):
            try:
                created_ms = int(latest_task.created_at.timestamp() * 1000)
            except Exception:
                created_ms = 0
        self.monitor_start_ts = int(extra.get("monitor_start_ts") or created_ms or (int(time.time() * 1000)))
        self.total_runs = int(getattr(latest_task, "total_runs", 0) or 0)
        self.total_notes_found = int(getattr(latest_task, "total_notes_found", 0) or 0)
        self.total_emails_sent = int(getattr(latest_task, "total_emails_sent", 0) or 0)
        self.batch_count = int(getattr(latest_task, "batch_count", 0) or 0)
        self.last_run_time = getattr(latest_task, "last_run_time", "") or ""
        self.error_message = getattr(latest_task, "error_message", "") or ""
        self.current_round = int(extra.get("current_round") or self.total_runs or 0)
        self.round_dispatched_early = bool(extra.get("round_dispatched_early", False))
        self.last_crawl_started_ts = float(extra.get("last_crawl_started_ts") or 0.0)
        self._count_window_start_ts = float(extra.get("count_window_start_ts") or 0.0)
        self._count_send_retry_after = 0.0
        self._pending_real_voice_count = 0
        self._pending_unevaluated_count = 0
        self._pending_total_unpushed = 0
        self._ai_eval_attempted_ids.clear()
        self._creator_backfill_attempted_uids.clear()
        self.sender_pool = None
        self._sender_pool_signature = None
        self._get_or_build_sender_pool()

        self.seen_note_ids.clear()
        self._seen_author_title_keys.clear()
        try:
            async with get_session() as session:
                if session:
                    pushed_res = await session.execute(
                        select(XhsNote.note_id).where(XhsNote.is_pushed == 1)
                    )
                    for nid in pushed_res.scalars().all():
                        if nid:
                            self.seen_note_ids.add(nid)
        except Exception as e:
            utils.logger.warning(f"[MonitorService] Error reloading seen_note_ids on resume: {e}")

        if latest_task.status == "auth_expired":
            self.is_running = True
            self.status = "auth_expired"
            self.is_crawling = False
            self.next_run_time = getattr(latest_task, "next_run_time", "") or ""
            self.next_crawl_time = str(extra.get("next_crawl_time", "") or "")
            self.monitor_log_file = ""
            if not os.getenv("PYTEST_CURRENT_TEST") and os.getenv("DISABLE_FILE_LOGGING") != "1":
                try:
                    mon_log_path = crawler_manager.start_monitor_log(task_id=latest_task.id)
                    try:
                        self.monitor_log_file = str(mon_log_path.relative_to(crawler_manager._project_root))
                    except Exception:
                        self.monitor_log_file = str(mon_log_path)
                except Exception:
                    pass
            await self._update_task_db(persist_checkpoint=True, was_crawling=False)
            await crawler_manager.add_system_log(
                f"🛡️ [重启现场恢复] 监控任务 #{latest_task.id} 重启前处于风控/登录暂停状态，已恢复控制台告警提示，待手动点击恢复运行。",
                "warning",
            )
            return {"resumed": True, "task_id": latest_task.id, "status": "auth_expired"}

        now_ts = time.time()
        next_email_str = getattr(latest_task, "next_run_time", "") or ""
        next_email_ts = _parse_dt_str_ts(next_email_str)
        if email_dispatch_mode == "scheduled":
            next_sched_dt = next_scheduled_datetime(email_schedule_times, datetime.now())
            initial_email_wait = max(5.0, (next_sched_dt - datetime.now()).total_seconds())
            self.next_run_time = next_sched_dt.strftime("%Y-%m-%d %H:%M:%S")
        elif next_email_ts > now_ts:
            initial_email_wait = max(5.0, next_email_ts - now_ts)
            self.next_run_time = next_email_str
        elif next_email_ts > 0:
            initial_email_wait = 5.0
            self.next_run_time = datetime.fromtimestamp(now_ts + initial_email_wait).strftime("%Y-%m-%d %H:%M:%S")
        else:
            if email_dispatch_mode == "count":
                initial_email_wait = float(email_max_wait_minutes * 60)
            else:
                fallback_min = email_first_delay_minutes if self.total_emails_sent == 0 else email_interval_minutes
                initial_email_wait = float(fallback_min * 60)
            self.next_run_time = datetime.fromtimestamp(now_ts + initial_email_wait).strftime("%Y-%m-%d %H:%M:%S")

        next_crawl_str = str(extra.get("next_crawl_time", "") or "")
        next_crawl_ts = _parse_dt_str_ts(next_crawl_str)
        was_crawling = bool(extra.get("was_crawling", False) or getattr(latest_task, "is_crawling", 0) == 1)
        if was_crawling:
            initial_crawl_wait = 5.0
            self.next_crawl_time = datetime.fromtimestamp(now_ts + initial_crawl_wait).strftime("%Y-%m-%d %H:%M:%S")
        elif next_crawl_ts > now_ts:
            initial_crawl_wait = max(5.0, next_crawl_ts - now_ts)
            self.next_crawl_time = next_crawl_str
        else:
            initial_crawl_wait = 5.0
            self.next_crawl_time = datetime.fromtimestamp(now_ts + initial_crawl_wait).strftime("%Y-%m-%d %H:%M:%S")

        self.is_running = True
        self.status = "running"
        self.is_crawling = False
        self.consecutive_risk_count = 0
        self.error_message = ""
        self.monitor_log_file = ""
        if not os.getenv("PYTEST_CURRENT_TEST") and os.getenv("DISABLE_FILE_LOGGING") != "1":
            try:
                mon_log_path = crawler_manager.start_monitor_log(task_id=latest_task.id)
                try:
                    self.monitor_log_file = str(mon_log_path.relative_to(crawler_manager._project_root))
                except Exception:
                    self.monitor_log_file = str(mon_log_path)
            except Exception as mon_log_err:
                utils.logger.warning(f"[MonitorService] Failed to attach monitor log on resume: {mon_log_err}")

        await self._update_task_db(persist_checkpoint=True, was_crawling=False)
        self._timer_task = asyncio.create_task(
            self._timer_dispatch_loop(initial_delay_seconds=initial_email_wait)
        )
        self._crawler_task = asyncio.create_task(
            self._crawler_scheduler_loop(initial_wait_seconds=initial_crawl_wait)
        )
        # 重启恢复后先对存量未打标笔记执行一次 AI 打标，避免 -1 积压
        asyncio.create_task(self._evaluate_interval_backlog(force_all=True))

        email_wait_desc = self._format_duration_cn(initial_email_wait)
        crawl_wait_desc = self._format_duration_cn(initial_crawl_wait)
        await crawler_manager.add_system_log(
            f"♻️ [监控自动续跑] 检测到服务端重启前仍在运行的任务 #{latest_task.id}（关键词: {self.current_config['keywords']}），已无缝恢复独立双队列！"
            f"下次发信: {self.next_run_time} (约{email_wait_desc}后) | 爬虫队列: 约{crawl_wait_desc}后继续。",
            "success",
        )
        if self._acquire_sleep_guard():
            await crawler_manager.add_system_log(
                "☕ [防休眠] 已开启系统防休眠（caffeinate），监控运行期间阻止电脑空闲休眠。",
                "info",
            )
        return {
            "resumed": True,
            "task_id": latest_task.id,
            "status": "running",
            "initial_email_wait_seconds": round(initial_email_wait, 1),
            "initial_crawl_wait_seconds": round(initial_crawl_wait, 1),
        }

    @staticmethod
    def _format_duration_cn(seconds: float) -> str:
        sec_int = max(0, int(round(seconds)))
        if sec_int < 60:
            return f"{sec_int}秒"
        mins, rem_s = divmod(sec_int, 60)
        if mins < 60:
            return f"{mins}分{rem_s}秒" if rem_s else f"{mins}分钟"
        hrs, rem_m = divmod(mins, 60)
        return f"{hrs}小时{rem_m}分" if rem_m else f"{hrs}小时"

    async def _send_status_notice_email(
        self,
        subject: str,
        status_title: str,
        status_summary: str,
        suggestion_text: str,
        metrics: Optional[List[tuple]] = None,
        tone: str = "info",
        check_time: str = "",
    ) -> bool:
        """发送轮次提前结束 / 到时强制结束等运维提示邮件（仅发送给超级收件箱）。"""
        receivers = self._get_super_receiver_emails()
        if not receivers:
            utils.logger.info("[MonitorService] Skip status notice email: no super inbox configured")
            return False
        pool = self._get_or_build_sender_pool()
        if not pool.accounts:
            return False
        ts_str = check_time or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        html_body = render_monitor_status_html(
            platform_name="小红书",
            check_time=ts_str,
            status_title=status_title,
            status_summary=status_summary,
            suggestion_text=suggestion_text,
            metrics=metrics,
            tone=tone,
        )
        lines = [
            status_title,
            f"触发时间: {ts_str}",
            status_summary,
            f"建议: {suggestion_text}",
        ]
        for k, v in (metrics or []):
            lines.append(f"- {k}: {v}")
        text_body = "\n".join(lines)
        res = await asyncio.to_thread(
            pool.send_with_failover,
            receiver_emails=receivers,
            subject=subject,
            content_html=html_body,
            content_text=text_body,
        )
        return bool(res and res.get("success"))

    def _complete_progress_names(self, prog: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """用本轮实际关键词顺序补全进度快照，明确给出「已爬」与「未爬」的完整名单。

        关键点：crawler_manager 的进度里只有「当前词 + 序号 + 已跑完词」，而本轮完整关键词
        顺序在 monitor_service 里。告警必须写清「已爬了哪些 / 还有哪些没爬」，因此这里按
        「当前词在本轮顺序中的位置」对齐，而不是用序号硬切（序号与名单来源可能不一致）。
        """
        out = dict(prog or {})
        order = [str(k) for k in (self._last_kw_order or []) if k]
        snap_done = [str(x) for x in (out.get("done_names") or []) if x]
        snap_pending = [str(x) for x in (out.get("pending_names") or []) if x]
        cur_name = str(out.get("current_name") or "").strip()
        cur_idx = int(out.get("current_index") or 0)
        snap_total = int(out.get("total") or 0)

        # 情形 1：快照自带的（已爬 + 未爬）名单已覆盖全部关键词 → 直接信任（最完整，含派生词）
        snapshot_full = bool(snap_total and (len(snap_done) + len(snap_pending)) >= snap_total
                             and (snap_done or snap_pending))
        if snapshot_full:
            done = list(dict.fromkeys(snap_done))
            done_set = set(done)
            pending = [k for k in dict.fromkeys(snap_pending) if k not in done_set]
            if cur_name and cur_name in pending:
                pending = [cur_name] + [k for k in pending if k != cur_name]
            out["all_names"] = list(dict.fromkeys(done + pending))
            out["done_names"] = done
            out["done_count"] = len(done)
            out["pending_names"] = pending
            out["pending_count"] = len(pending)
            out["total"] = max(snap_total, len(done) + len(pending))
            out["remaining_count"] = len(pending)
            return out

        # 情形 1.5：日志里已看到全部关键词（all_names 齐全）→ 按「当前词位置」精确切分
        snap_all = [str(x) for x in (out.get("all_names") or []) if x]
        if not snapshot_full and snap_total and len(snap_all) >= snap_total and cur_name in snap_all:
            pos_a = snap_all.index(cur_name)
            done_a = [k for k in snap_all[:pos_a] if k]
            for k in snap_done:
                if k not in done_a and k not in snap_all[pos_a:]:
                    done_a.append(k)
            done_set_a = set(done_a)
            pend_a = [k for k in snap_all if k not in done_set_a]
            pend_a = [cur_name] + [k for k in pend_a if k != cur_name]
            out["all_names"] = list(snap_all)
            out["done_names"] = done_a
            out["done_count"] = len(done_a)
            out["pending_names"] = pend_a
            out["pending_count"] = len(pend_a)
            out["total"] = len(snap_all)
            out["remaining_count"] = len(pend_a)
            return out

        # 情形 1.8：日志名单（all_names）里的词与当前词位置一致 → 以日志为准，
        #          再用本轮顺序（若存在）在「当前词之后」补充日志里还没打印出来的词
        snap_all0 = [str(x) for x in (out.get("all_names") or []) if x]
        if not snapshot_full and snap_all0 and cur_name in snap_all0 and cur_idx and cur_idx == snap_all0.index(cur_name) + 1:
            pos_l = snap_all0.index(cur_name)
            done_l = [k for k in snap_all0[:pos_l] if k]
            for k in snap_done:
                if k not in done_l and k not in snap_all0[pos_l:]:
                    done_l.append(k)
            done_set_l = set(done_l)
            tail = [k for k in order if k not in snap_all0]
            pend_l = [k for k in snap_all0 if k not in done_set_l] + [k for k in tail if k not in done_set_l]
            pend_l = [cur_name] + [k for k in pend_l if k != cur_name]
            out["all_names"] = list(dict.fromkeys(snap_all0 + tail))
            out["done_names"] = done_l
            out["done_count"] = len(done_l)
            out["pending_names"] = pend_l
            out["pending_count"] = len(pend_l)
            out["total"] = max(snap_total, len(done_l) + len(pend_l))
            out["remaining_count"] = len(pend_l)
            return out

        # 情形 2：按本轮顺序补全；若顺序缺失或与当前词对不上，则按当前配置只读重建
        need_rebuild = bool(
            not order or (cur_name and order and cur_name not in order)
            or (order and not cur_name and cur_idx and cur_idx > len(order))
        )
        if need_rebuild:
            try:
                rebuilt = self._build_round_keyword_order(split_monitor_keywords(self.current_config.get("keywords", "")))
            except Exception:
                rebuilt = []
            if rebuilt and (not cur_name or cur_name in rebuilt):
                order = rebuilt
        if not order:
            # 没有顺序信息：优先用日志里累积到的词（按出现顺序），不足再用已爬/未爬/当前词补齐
            order = list(dict.fromkeys(snap_all))
            for k in snap_done + snap_pending + ([cur_name] if cur_name else []):
                if k not in order:
                    order.append(k)
        if not order:
            return out

        done = list(dict.fromkeys(snap_done))
        done_set = set(done)
        pos = (order.index(cur_name) + 1) if (cur_name and cur_name in order) else 0
        if pos > 1:
            # 当前词之前的词都已跑完
            for k in order[: pos - 1]:
                if k and k not in done_set:
                    done.append(k)
                    done_set.add(k)
        if pos and pos < len(order):
            # 当前词之后且没有证据表明已跑完的词，统一归入未爬
            for k in order[pos:]:
                if k and k not in done_set and k not in snap_pending:
                    snap_pending.append(k)
            tail_done = order[pos:]
            done = [x for x in done if x not in tail_done]
            done_set = set(done)
        pending = [k for k in dict.fromkeys(snap_pending + order) if k and k not in done_set]
        if cur_name and cur_name not in done_set:
            pending = [cur_name] + [k for k in pending if k != cur_name]
        out["all_names"] = list(order)
        out["done_names"] = done
        out["done_count"] = len(done)
        out["pending_names"] = pending
        out["pending_count"] = len(pending)
        out["total"] = max(snap_total, len(done) + len(pending))
        out["remaining_count"] = len(pending)
        return out

    def _build_round_keyword_order(self, primary_kws: List[str]) -> List[str]:
        """计算本轮实际搜索词顺序（派生词展开 + 轮间均衡 + 断点续扫），不触碰任何状态。

        注意：`_run_crawler_worker` 里会重新计算一次顺序；告警渲染前需要知道「本轮完整
        关键词名单」，这里提供只读版本，避免依赖会被覆盖的 `_last_kw_order`。
        """
        try:
            all_round_kws = expand_monitor_keywords_from_map(primary_kws, self._active_derivation_map)
        except Exception:
            all_round_kws = list(primary_kws)
        if all_round_kws:
            never_crawled = [kw for kw in all_round_kws if int(self._keyword_last_round.get(kw, -1)) < 0]
            crawled = [kw for kw in all_round_kws if kw not in never_crawled]
            random.shuffle(never_crawled)
            random.shuffle(crawled)
            crawled.sort(key=lambda kw: int(self._keyword_last_round.get(kw, -1)))
            all_round_kws = never_crawled + crawled
        return list(all_round_kws)

    def _mark_keywords_round_done(self, crawl_progress: Optional[Dict[str, Any]], all_completed: bool = False) -> None:
        """登记本轮关键词的爬取情况，供下一轮乱序均衡排序使用。

        - 已跑完的关键词：记录为当前轮次（下次排后）
        - 未跑完（超时截断停在当前词）：只记录已跑完的词，当前词保留旧轮次 → 下一轮优先补它
        """
        prog = crawl_progress or {}
        done_names = [str(x) for x in (prog.get("done_names") or []) if x]
        cur_round = int(self.current_round or 0)
        if all_completed:
            # 正常结束：按本轮顺序全部视为已爬
            for kw in (self._last_kw_order or []):
                self._keyword_last_round[str(kw)] = cur_round
            for kw in done_names:
                self._keyword_last_round[kw] = cur_round
            return
        for kw in done_names:
            self._keyword_last_round[kw] = cur_round

    async def _handle_crawler_round_outcome(self, round_res: Dict[str, Any]) -> None:
        """处理单轮爬虫结束后的状态日志、提示邮件与流水归档。"""
        outcome = str(round_res.get("outcome") or "")
        if outcome not in ("early_finished", "timed_out"):
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        round_num = int(round_res.get("round_num") or self.current_round)
        crawl_interval = int(round_res.get("crawl_interval") or self.current_config.get("interval_minutes", 60) or 60)
        max_notes = int(round_res.get("max_notes") or self.current_config.get("max_notes_count", 20) or 20)
        collected_cnt = int(round_res.get("collected_cnt") or 0)
        elapsed_sec = float(round_res.get("elapsed_sec") or 0.0)
        round_start_ts = float(round_res.get("round_start_ts") or time.time())
        keywords = self.current_config.get("keywords", "")
        crawl_label = _format_interval_label(crawl_interval)
        elapsed_str = self._format_duration_cn(elapsed_sec)

        if outcome == "early_finished":
            next_delay_sec = float(round_res.get("next_round_delay_sec") or EARLY_FINISH_COOLDOWN_SECONDS)
            next_start_ts = float(round_res.get("next_round_start_ts") or (time.time() + next_delay_sec))
            next_start_dt = datetime.fromtimestamp(next_start_ts).strftime("%Y-%m-%d %H:%M:%S")
            next_delay_str = self._format_duration_cn(next_delay_sec)
            remaining_sec = float(round_res.get("remaining_sec") or max(0.0, crawl_interval * 60 - elapsed_sec))
            remaining_str = self._format_duration_cn(remaining_sec)
            msg = (
                f"ℹ️ [状态提醒] 第 {round_num} 轮时间未跑完已抓完/无更多可抓内容"
                f"（耗时 {elapsed_str} / 预设 {crawl_label}，采得 {collected_cnt} 条）。"
                f"不再空等剩余 {remaining_str}，将在约 {next_delay_str} 后自动开启第 {round_num + 1} 轮。"
            )
            await crawler_manager.add_system_log(msg, "info")

            title_txt = "任务已提前结束，将自动开启下一轮"
            summary_txt = (
                f"第 {round_num} 轮监控爬虫在设定时间间隔（{crawl_label}）尚未跑完前已停止抓取"
                f"（本轮仅用时 {elapsed_str}，实际采集 {collected_cnt} 条，已无更多待抓新内容或已提前完成）。"
            )
            suggestion_txt = (
                f"本轮提前结束后不再空等剩余 {remaining_str}：有新增时短冷却约 {next_delay_str} 后自动开启第 {round_num + 1} 轮；"
                f"连续 0 新增会自动拉长等待，避免频繁请求触发风控。"
            )
            early_metrics = [
                ("监控关键词", keywords or "-"),
                ("当前轮次", f"第 {round_num} 轮"),
                ("预设爬虫时间间隔", crawl_label),
                ("本轮实际耗时", elapsed_str),
                ("设定每词个数 / 已采总数", f"{max_notes} 篇/词 · 已采 {collected_cnt} 条"),
            ]
            eprog = round_res.get("crawl_progress") or {}
            e_total = int(eprog.get("total") or 0)
            if e_total:
                e_done = [str(x) for x in (eprog.get("done_names") or []) if x]
                e_done_cnt = int(eprog.get("done_count") or len(e_done) or 0)
                e_done_preview = "、".join(e_done[:20]) if e_done else "-"
                if len(e_done) > 20:
                    e_done_preview += f" 等共 {len(e_done)} 个"
                early_metrics.append(("本轮关键词进度", f"已完成 {e_done_cnt}/{e_total} 个"))
                early_metrics.append(("已爬完关键词", e_done_preview))
                early_metrics.append(("未爬关键词", "无（本轮已全部跑完）"))
                summary_txt += f"本轮已爬完关键词：{e_done_preview}。"
            early_metrics.append(("下轮预计启动时间", next_start_dt))
            sent = await self._send_status_notice_email(
                subject=f"【状态提醒】第 {round_num} 轮任务已提前结束，将自动开启下一轮",
                status_title=title_txt,
                status_summary=summary_txt,
                suggestion_text=suggestion_txt,
                metrics=early_metrics,
                tone="info",
                check_time=now_str,
            )
            await self._record_history(
                notes_count=collected_cnt,
                email_sent=1 if sent else 0,
                batch_type="round_early_finished",
                status="info",
                message=f"第 {round_num} 轮提前结束({elapsed_str})：约 {next_delay_str} 后自动开启第 {round_num + 1} 轮",
            )
        elif outcome == "timed_out":
            next_start_dt = (datetime.now() + timedelta(seconds=3)).strftime("%Y-%m-%d %H:%M:%S")
            prog = round_res.get("crawl_progress") or {}
            prog_total = int(prog.get("total") or 0)
            prog_cur_idx = int(prog.get("current_index") or 0)
            prog_cur_name = str(prog.get("current_name") or "").strip() or self._last_unfinished_keyword or ""
            prog_cur_collected = int(prog.get("current_collected") or 0)
            prog_done_names = [str(x) for x in (prog.get("done_names") or []) if x]
            prog_done_cnt = int(prog.get("done_count") or len(prog_done_names) or 0)
            prog_pending_names = [str(x) for x in (prog.get("pending_names") or []) if x]
            prog_remaining = int(
                prog.get("remaining_count")
                if prog.get("remaining_count") is not None
                else max(0, prog_total - prog_cur_idx + 1)
            )

            def _join_names(names: List[str], limit: int = 20) -> str:
                if not names:
                    return "-"
                txt = "、".join(names[:limit])
                if len(names) > limit:
                    txt += f" 等共 {len(names)} 个"
                return txt

            if prog_total:
                cur_label = f"第 {prog_cur_idx or prog_done_cnt + 1}/{prog_total} 个"
                if prog_cur_name:
                    cur_label += f"「{prog_cur_name}」"
                if prog_cur_collected:
                    cur_label += f"（该词已采 {prog_cur_collected} 篇）"
                progress_line = cur_label
                # 口径统一：未爬完 = 当前正在爬的词 + 其后的词（与「已爬完」互补，相加等于总数）
                pend_cnt = len(prog_pending_names) or prog_remaining
                if prog_done_cnt + pend_cnt == prog_total:
                    remain_line = f"还有 {pend_cnt} 个关键词未爬完"
                else:
                    remain_line = f"当前词及之后还有 {prog_remaining} 个关键词未跑完"
            else:
                progress_line = "关键词进度未采集到（日志缺失）"
                remain_line = ""
            # 把「已爬」和「未爬」都写全：已爬完的词 + 没爬完的词（当前正在爬的词计入未爬完）
            done_line = _join_names(prog_done_names)
            pending_line = _join_names(prog_pending_names)
            if prog_total:
                crawl_detail = (
                    f"已爬完 {prog_done_cnt}/{prog_total} 个关键词：{done_line}；"
                    f"还有 {len(prog_pending_names) or prog_remaining} 个没爬完：{pending_line}"
                    + (f"（当前正在爬第 {prog_cur_idx}/{prog_total} 个「{prog_cur_name}」）" if prog_cur_name else "")
                )
            else:
                crawl_detail = ""
            msg = (
                f"⏰ [到时强制结束] 第 {round_num} 轮已跑满时间间隔 {crawl_label} 但任务尚未跑完"
                f"（已采 {collected_cnt} 条，每词上限 {max_notes} 篇）。"
                f"停在{progress_line}，{remain_line}。"
                + (f"{crawl_detail}。" if crawl_detail else "")
                + "任务因为到时而提前结束，您可以增加时间间隔 或者 缩短任务个数。"
            )
            await crawler_manager.add_system_log(msg, "warning")

            title_txt = "任务因为到时而提前结束，您可以增加时间间隔 或者 缩短任务个数"
            summary_txt = (
                f"第 {round_num} 轮爬虫已到达设定时间间隔上限（{crawl_label}），"
                f"此时仍未抓取完毕（截止时已采集 {collected_cnt} 条，单轮每词目标 {max_notes} 篇）。"
                + (
                    f"当前进度：{progress_line}，{remain_line}。"
                    if prog_total else ""
                )
                + (f"{crawl_detail}。" if crawl_detail else "")
                + "为保障后续轮次节奏准时且与发信队列完全解耦，系统已自动结束本轮爬虫并准备开启下一轮。"
            )
            suggestion_txt = (
                f"任务因为到时而提前结束，您可以增加时间间隔（将当前 {crawl_label} 调大），"
                f"或者 缩短任务个数（降低每词最大采集数量，当前 {max_notes} 篇）。"
            )
            timeout_metrics = [
                ("监控关键词", keywords or "-"),
                ("当前轮次", f"第 {round_num} 轮"),
                ("预设爬虫时间间隔", crawl_label),
                ("本轮运行耗时", f"{elapsed_str} (已到时截断)"),
                ("设定每词个数 / 截止已采", f"{max_notes} 篇/词 · 已采 {collected_cnt} 条"),
            ]
            if prog_total:
                timeout_metrics.append(
                    ("本轮关键词进度", f"第 {prog_cur_idx or prog_done_cnt + 1}/{prog_total} 个" + (f"「{prog_cur_name}」" if prog_cur_name else ""))
                )
                timeout_metrics.append(("当前词已采", f"{prog_cur_collected} 篇" if prog_cur_collected else "-"))
                timeout_metrics.append(("已完成关键词数", f"{prog_done_cnt}/{prog_total} 个"))
                timeout_metrics.append(("已爬关键词", done_line))
                timeout_metrics.append(("剩余未爬关键词数", f"{len(prog_pending_names) or prog_remaining} 个"))
                timeout_metrics.append(("未爬关键词", pending_line))
            timeout_metrics.append(("下轮启动安排", f"立即接续开启第 {round_num + 1} 轮 ({next_start_dt})"))
            sent = await self._send_status_notice_email(
                subject=f"【状态提醒】第 {round_num} 轮任务因为到时而提前结束，可增加间隔或缩短个数",
                status_title=title_txt,
                status_summary=summary_txt,
                suggestion_text=suggestion_txt,
                metrics=timeout_metrics,
                tone="warning",
                check_time=now_str,
            )
            await self._record_history(
                notes_count=collected_cnt,
                email_sent=1 if sent else 0,
                batch_type="round_timeout",
                status="warning",
                message=(
                    f"第 {round_num} 轮到时截断({crawl_label})：{progress_line}，{remain_line}。"
                    + (f"已爬：{done_line}；未爬：{pending_line}。" if prog_total else "")
                    + "任务因为到时而提前结束，您可以增加时间间隔 或者 缩短任务个数"
                ),
            )

    async def _sleep_interruptible(self, seconds: float) -> None:
        """Sleep up to `seconds` in 1s slices while reacting immediately to stop or pause."""
        whole_secs = max(0, int(math.ceil(seconds)))
        for _ in range(whole_secs):
            if not self.is_running or self.status in ("auth_expired", "cooling_down"):
                break
            await asyncio.sleep(1)

    async def _crawler_scheduler_loop(
        self,
        max_rounds: Optional[int] = None,
        initial_wait_seconds: float = 0.0,
    ) -> None:
        """独立爬虫轮次调度队列：每轮最长按 interval_minutes 运行；提前结束则短冷却续跑。"""
        if initial_wait_seconds > 0 and self.is_running:
            await self._sleep_interruptible(initial_wait_seconds)
        rounds_done = 0
        while self.is_running:
            try:
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                crawl_interval = max(1, int(self.current_config.get("interval_minutes", 60) or 60))
                round_start_ts = time.time()
                deadline_ts = round_start_ts + crawl_interval * 60

                round_res = await self._run_crawler_worker(round_deadline_ts=deadline_ts)
                if not self.is_running or self.status in ("auth_expired", "cooling_down"):
                    break

                outcome = round_res.get("outcome") if isinstance(round_res, dict) else ""
                collected_cnt = int(round_res.get("collected_cnt") or 0) if isinstance(round_res, dict) else 0
                if collected_cnt > 0:
                    self._consecutive_empty_rounds = 0

                early_wait_sec: Optional[float] = None
                if outcome == "early_finished" and isinstance(round_res, dict):
                    remaining_sec = max(3.0, deadline_ts - time.time())
                    if collected_cnt > 0:
                        # 本轮有新增：短冷却后续跑，不空等剩余时间片
                        early_wait_sec = float(EARLY_FINISH_COOLDOWN_SECONDS)
                    else:
                        # 连续 0 新增：按 5/10/15 分钟退避，避免反复搜索触发风控
                        self._consecutive_empty_rounds += 1
                        backoff = EMPTY_ROUND_BACKOFF_BASE_SECONDS * (2 ** min(5, self._consecutive_empty_rounds - 1))
                        early_wait_sec = float(min(EMPTY_ROUND_BACKOFF_MAX_SECONDS, backoff))
                    early_wait_sec = min(max(3.0, early_wait_sec), remaining_sec)
                    round_res["next_round_delay_sec"] = early_wait_sec
                    round_res["next_round_start_ts"] = time.time() + early_wait_sec

                if isinstance(round_res, dict) and round_res.get("outcome"):
                    await self._handle_crawler_round_outcome(round_res)

                # 本轮抓完后补位：把本轮新增但仍为「未核查」的作者交给本地模型判定
                await self._backfill_creator_verdicts()

                rounds_done += 1
                if max_rounds is not None and rounds_done >= max_rounds:
                    break

                if outcome == "timed_out":
                    # 本轮已用尽时间片并被截止：短暂释放浏览器后立刻开启下一轮
                    self.next_crawl_time = (datetime.now() + timedelta(seconds=3)).strftime("%Y-%m-%d %H:%M:%S")
                    await self._update_task_db()
                    await self._sleep_interruptible(3)
                elif outcome == "early_finished" and early_wait_sec is not None:
                    # 提前结束：不空等剩余时间片，短冷却后自动开启下一轮
                    self.next_crawl_time = datetime.fromtimestamp(time.time() + early_wait_sec).strftime("%Y-%m-%d %H:%M:%S")
                    await self._update_task_db()
                    await self._sleep_interruptible(early_wait_sec)
                else:
                    # 异常或正常结束：等待本轮剩余时间片走完后再开启下一轮
                    remaining_sec = max(3.0, deadline_ts - time.time())
                    self.next_crawl_time = datetime.fromtimestamp(time.time() + remaining_sec).strftime("%Y-%m-%d %H:%M:%S")
                    await self._update_task_db()
                    await self._sleep_interruptible(remaining_sec)

            except asyncio.CancelledError:
                break
            except Exception as e:
                utils.logger.error(f"[MonitorService] Unexpected error in crawler scheduler loop: {e}")
                self.error_message = str(e)
                await asyncio.sleep(5)

    async def _run_crawler_worker(self, round_deadline_ts: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """后台爬虫 Worker：执行单轮小红书增量抓取，支持轮次到时截止控制"""
        if not self.is_running or self.status in ("auth_expired", "cooling_down"):
            return None

        self.is_crawling = True
        self.current_round += 1
        self.batch_count = 0
        self.round_dispatched_early = False
        round_start_ts = time.time()
        self.last_crawl_started_ts = round_start_ts
        crawl_interval = max(1, int(self.current_config.get("interval_minutes", 60) or 60))
        effective_deadline_ts = round_deadline_ts if round_deadline_ts is not None else (round_start_ts + crawl_interval * 60)
        self.next_crawl_time = datetime.fromtimestamp(effective_deadline_ts).strftime("%Y-%m-%d %H:%M:%S")
        await self._update_task_db()

        keywords = self.current_config.get("keywords", "")
        max_notes = int(self.current_config.get("max_notes_count", 20) or 20)
        sort_type = self.current_config.get("search_sort_type", "latest")

        # 关键词派生：每轮实时调用模型（远程 API Key -> 本地 Ollama -> config 静态词表）生成
        # 派生词，结果缓存到实例状态，供本轮搜索注入、发信过滤、展示与归因共用同一份。
        primary_kws = split_monitor_keywords(keywords)
        ai_models_cfg = self.current_config.get("ai_models") or []
        reasoning_out: Dict[str, str] = {}
        self._active_derivation_reasoning = ""
        self._active_derivation_reasoning_model = ""
        try:
            self._active_derivation_map, self._active_derivation_source = (
                await generate_monitor_derivation_async(
                    primary_kws,
                    ai_model=str(self.current_config.get("ai_model") or ""),
                    ai_models=[str(m.get("name") if isinstance(m, dict) else m) for m in ai_models_cfg] or None,
                    ai_base_url=str(self.current_config.get("ai_base_url") or ""),
                    ai_api_key=self.current_ai_api_key,
                    ai_provider=str(self.current_config.get("ai_provider") or ""),
                    timeout_seconds=20.0,
                    reasoning_out=reasoning_out,
                )
            )
            self._active_derivation_reasoning = str(reasoning_out.get("text") or "")
            self._active_derivation_reasoning_model = str(reasoning_out.get("model") or "")
        except Exception as derive_err:
            # 极端情况兜底，保证后续搜索不受影响
            self._active_derivation_map = build_monitor_derivation_map(primary_kws)
            self._active_derivation_source = "config"
            utils.logger.warning(f"[关键词派生] 生成异常已兜底: {derive_err}")

        all_round_kws = expand_monitor_keywords_from_map(primary_kws, self._active_derivation_map)
        derived_cnt = len(all_round_kws) - len(primary_kws)
        resume_mode = str(self.current_config.get("keyword_resume_mode") or "restart").strip().lower()
        # 每轮关键词顺序随机打乱（避免每轮都从同一个词开始、反复爬同一批内容）；
        # 同时轮间均衡：上一轮完全没爬到的词优先排前面，久未爬到的词优先，避免尾部词长期挨饿。
        if all_round_kws:
            # 两档排序：从未爬过的词优先（随机），其余按「距上次爬到的轮次越久越优先」，
            # 同档内随机打乱保证每轮顺序都不同。
            never_crawled = [kw for kw in all_round_kws if int(self._keyword_last_round.get(kw, -1)) < 0]
            crawled = [kw for kw in all_round_kws if kw not in never_crawled]
            random.shuffle(never_crawled)
            random.shuffle(crawled)
            crawled.sort(key=lambda kw: int(self._keyword_last_round.get(kw, -1)))
            all_round_kws = never_crawled + crawled
        if all_round_kws and resume_mode == "resume" and self._last_unfinished_keyword:
            try:
                r_idx = all_round_kws.index(self._last_unfinished_keyword)
            except ValueError:
                r_idx = 0
            if r_idx > 0:
                resume_kw = all_round_kws[r_idx]
                all_round_kws = all_round_kws[r_idx:] + all_round_kws[:r_idx]
                await crawler_manager.add_system_log(
                    f"▶️ [断点续扫] 上一轮未完成，本轮从第 {r_idx + 1}/{len(all_round_kws)} 个词「{resume_kw}」继续",
                    "info",
                )
            else:
                await crawler_manager.add_system_log(
                    f"▶️ [断点续扫] 从第 1/{len(all_round_kws)} 个词「{all_round_kws[0]}」开始",
                    "info",
                )
        elif all_round_kws:
            await crawler_manager.add_system_log(
                f"🔄 [乱序爬取] 本轮关键词随机排序，从第 1/{len(all_round_kws)} 个词「{all_round_kws[0]}」开始",
                "info",
            )
        # 记录本轮开始时间戳对应的轮次，用于轮间均衡（单词开始时登记）
        self._last_kw_order = list(all_round_kws)
        crawl_keywords = ",".join(all_round_kws)
        detail = "；".join(
            f"{primary} → {', '.join(terms)}" for primary, terms in self._active_derivation_map.items() if terms
        )
        src_label = "AI实时生成" if self._active_derivation_source == "ai" else "config静态兜底"
        await crawler_manager.add_system_log(
            f"🔎 [关键词派生·{src_label}] 本轮为 {keywords} 派生 {derived_cnt} 个搜索词，"
            f"共搜索 {len(split_monitor_keywords(crawl_keywords))} 个词以扩大召回（结果按主关键词等价归因）",
            "info"
        )
        if detail:
            await crawler_manager.add_system_log(f"🔎 [派生词清单] {detail}", "info")
        if self._active_derivation_reasoning:
            reasoning_brief = " ".join(self._active_derivation_reasoning.split())[:300]
            await crawler_manager.add_system_log(
                f"🧠 [派生思考·{self._active_derivation_reasoning_model or src_label}] {reasoning_brief}",
                "info",
            )

        if max_notes > 40:
            await crawler_manager.add_system_log(
                f"💡 [监控配置] 本轮将按您设定的深度 {max_notes} 运行（已自动开启已入库去重、0 评论跳过及宽幅随机人类停顿）",
                "info"
            )
        await crawler_manager.add_system_log(
            f"🚀 [监控后台爬虫] 启动第 {self.current_round} 轮小红书抓取: {keywords} "
            f"(排序: {sort_type}, 深度: {max_notes}, IP: {utils.get_current_ip_nonblocking()})",
            "info"
        )

        try:
            # 等待上一轮进程退出（如有）
            for _ in range(15):
                if crawler_manager.process is None or crawler_manager.process.poll() is not None:
                    break
                await asyncio.sleep(1)

            effective_end_date, end_rolled = resolve_monitor_end_date(self.current_config)
            if end_rolled:
                self.current_config["end_date"] = effective_end_date
                await self._update_task_db(persist_checkpoint=True)
                await crawler_manager.add_system_log(
                    f"📅 [跨零点自动续期] 监控已进入新的一天，发布时间结束上限自动延展至 {effective_end_date}，防止漏抓今日新帖",
                    "info",
                )

            req = CrawlerStartRequest(
                platform=PlatformEnum.XHS,
                login_type=LoginTypeEnum.QRCODE,
                crawler_type=CrawlerTypeEnum.SEARCH,
                keywords=crawl_keywords,
                start_page=1,
                max_notes_count=max_notes,
                start_date=self.current_config.get("start_date", ""),
                end_date=effective_end_date,
                search_sort_type=sort_type,
                enable_comments=bool(self.current_config.get("enable_comments", True)),
                enable_sub_comments=bool(self.current_config.get("enable_sub_comments", False)),
                weibo_exclude_verified_users=bool(self.current_config.get("exclude_verified_users", True)),
                max_text_length=int(self.current_config.get("max_text_length", 0) or 0),
                main_mandatory_keyword=self.current_config.get("main_mandatory_keyword", ""),
                exclude_keywords=self.current_config.get("exclude_keywords", ""),
                enable_peer_filter=bool(self.current_config.get("enable_peer_filter", True)),
                peer_filter_action=self.current_config.get("peer_filter_action", "tag"),
                real_user_keywords=self.current_config.get("real_user_keywords", ""),
                peer_author_keywords=self.current_config.get("peer_author_keywords", ""),
                peer_title_keywords=self.current_config.get("peer_title_keywords", ""),
                peer_text_keywords=self.current_config.get("peer_text_keywords", ""),
                peer_emoji_threshold=int(self.current_config.get("peer_emoji_threshold", 3) or 3),
                monitor_mode=True,
                enable_insurance_sales_check=bool(self.current_config.get("enable_insurance_sales_check", False)),
                collect_source="monitor",
                save_option=SaveDataOptionEnum.SQLITE,
                headless=False
            )

            started = await crawler_manager.start(req)
            if not started:
                utils.logger.error("[MonitorService] Failed to start crawler_manager")
                self.is_crawling = False
                await self._update_task_db()
                return {
                    "outcome": "error",
                    "round_num": self.current_round,
                    "collected_cnt": 0,
                    "elapsed_sec": round(time.time() - round_start_ts, 1),
                    "crawl_interval": crawl_interval,
                    "max_notes": max_notes,
                    "round_start_ts": round_start_ts,
                }

            # 持续监控底层爬虫进程、登录态以及轮次截止时间
            timed_out_by_deadline = False
            while self.is_running and self.is_crawling:
                if time.time() >= effective_deadline_ts:
                    timed_out_by_deadline = True
                    break

                await asyncio.sleep(1)

                # 优先检查是否触发了小红书临时频控/风控（避免 461 误走扫码逻辑）
                if crawler_manager.risk_controlled:
                    await self._handle_risk_controlled()
                    return {"outcome": "risk_controlled", "round_num": self.current_round}

                # 检查登录态是否真正失效（需重新扫码）
                if crawler_manager.auth_expired:
                    await self._handle_auth_expired()
                    return {"outcome": "auth_expired", "round_num": self.current_round}

                # 检查爬虫是否正常结束
                if crawler_manager.status == "idle" or (
                    crawler_manager.process and crawler_manager.process.poll() is not None
                ):
                    break

                if time.time() >= effective_deadline_ts:
                    timed_out_by_deadline = True
                    break

            if self.is_running and self.status not in ("auth_expired", "cooling_down"):
                # Wait briefly for CrawlerManager._read_output to finish draining trailing stdout and
                # setting risk_controlled / auth_expired / has_error / total_collected before branching.
                if not timed_out_by_deadline:
                    read_task = getattr(crawler_manager, "_read_task", None)
                    if isinstance(read_task, asyncio.Task) and not read_task.done():
                        try:
                            await asyncio.wait_for(asyncio.shield(read_task), timeout=5.0)
                        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                            pass
                    elif crawler_manager.status == "running":
                        for _ in range(50):
                            if crawler_manager.status != "running":
                                break
                            await asyncio.sleep(0.1)

                collected_cnt = int(getattr(crawler_manager, "total_collected", 0) or 0)
                crawl_progress: Dict[str, Any] = {}
                if timed_out_by_deadline:
                    await crawler_manager.stop()
                    collected_cnt = int(getattr(crawler_manager, "total_collected", collected_cnt) or collected_cnt)
                    for line in reversed(list(getattr(crawler_manager, "logs", []) or [])):
                        txt = line.get("message", "") if isinstance(line, dict) else str(line)
                        m_kw = re.search(r"Current search keyword \(\d+/\d+\):\s*([^\n(]+)", txt)
                        if m_kw:
                            self._last_unfinished_keyword = m_kw.group(1).strip()
                            break
                    try:
                        get_progress = getattr(crawler_manager, "get_keyword_progress", None)
                        if callable(get_progress):
                            crawl_progress = dict(get_progress() or {})
                    except Exception as prog_err:
                        utils.logger.warning(f"[MonitorService] 读取关键词进度失败: {prog_err}")
                    crawl_progress = self._complete_progress_names(crawl_progress)
                    self._mark_keywords_round_done(crawl_progress)

                self.is_crawling = False
                await self._update_task_db()
                if crawler_manager.risk_controlled:
                    await self._handle_risk_controlled()
                    return {"outcome": "risk_controlled", "round_num": self.current_round}
                elif crawler_manager.auth_expired:
                    await self._handle_auth_expired()
                    return {"outcome": "auth_expired", "round_num": self.current_round}
                elif timed_out_by_deadline:
                    elapsed_sec = round(time.time() - round_start_ts, 1)
                    dispatch_mode = normalize_dispatch_mode(self.current_config.get("email_dispatch_mode"))
                    email_iv = int(self.current_config.get("email_interval_minutes") or crawl_interval)
                    first_iv = int(self.current_config.get("email_first_delay_minutes") or email_iv)
                    effective_email_iv = first_iv if (self.total_emails_sent == 0 and self.batch_count == 0) else email_iv
                    if dispatch_mode == "count":
                        self.wake_count_dispatcher()
                    elif dispatch_mode == "scheduled":
                        # 指定时刻模式：到点由发信队列统一汇总推送，不因爬虫到时提前发信
                        pass
                    elif effective_email_iv <= crawl_interval:
                        self._completion_dispatch_is_timeout = True
                        try:
                            await self._dispatch_tick(start_next_crawler=False, triggered_by_completion=True)
                        finally:
                            self._completion_dispatch_is_timeout = False
                    return {
                        "outcome": "timed_out",
                        "round_num": self.current_round,
                        "collected_cnt": collected_cnt,
                        "elapsed_sec": elapsed_sec,
                        "remaining_sec": 0.0,
                        "crawl_interval": crawl_interval,
                        "max_notes": max_notes,
                        "round_start_ts": round_start_ts,
                        "crawl_progress": crawl_progress,
                    }
                elif crawler_manager.has_error or crawler_manager.status == "error":
                    err_msg = crawler_manager.last_error or "底层爬虫进程异常退出"
                    await crawler_manager.add_system_log(
                        f"⚠️ [监控后台爬虫] 第 {self.current_round} 轮数据抓取遭遇异常: {err_msg} "
                        f"(IP={utils.get_current_ip_nonblocking()})。将在下一周期继续重试。",
                        "warning"
                    )
                    return {
                        "outcome": "error",
                        "round_num": self.current_round,
                        "collected_cnt": collected_cnt,
                        "elapsed_sec": round(time.time() - round_start_ts, 1),
                        "crawl_interval": crawl_interval,
                        "max_notes": max_notes,
                        "round_start_ts": round_start_ts,
                    }
                else:
                    self.consecutive_risk_count = 0
                    elapsed_sec = round(time.time() - round_start_ts, 1)
                    remaining_sec = max(0.0, effective_deadline_ts - time.time())
                    dispatch_mode = normalize_dispatch_mode(self.current_config.get("email_dispatch_mode"))
                    email_iv = int(self.current_config.get("email_interval_minutes") or crawl_interval)
                    first_iv = int(self.current_config.get("email_first_delay_minutes") or email_iv)
                    effective_email_iv = first_iv if (self.total_emails_sent == 0 and self.batch_count == 0) else email_iv
                    if dispatch_mode == "count":
                        max_wait_m = max(
                            1,
                            int(
                                self.current_config.get("email_max_wait_minutes")
                                or DEFAULT_EMAIL_MAX_WAIT_MINUTES
                            ),
                        )
                        real_th = max(
                            1,
                            int(
                                self.current_config.get("email_real_voice_threshold")
                                or DEFAULT_EMAIL_REAL_VOICE_THRESHOLD
                            ),
                        )
                        await crawler_manager.add_system_log(
                            f"🏁 [监控后台爬虫] 第 {self.current_round} 轮数据抓取已完成 "
                            f"(耗时 {elapsed_sec}s, 采集 {collected_cnt} 条, IP={utils.get_current_ip_nonblocking()})，"
                            f"已通知定量发信队列检测（满 {real_th} 条真实信息或最长 {max_wait_m} 分钟兜底发送）",
                            "info",
                        )
                        await self._update_task_db()
                        self.wake_count_dispatcher()
                    elif dispatch_mode == "scheduled":
                        sched_label = ",".join(
                            normalize_schedule_times(self.current_config.get("email_schedule_times"))
                        )
                        await crawler_manager.add_system_log(
                            f"🏁 [监控后台爬虫] 第 {self.current_round} 轮数据抓取已完成 "
                            f"(耗时 {elapsed_sec}s, 采集 {collected_cnt} 条, IP={utils.get_current_ip_nonblocking()})，"
                            f"指定时刻模式({sched_label})：新帖已入库并提前打标，等待下一个定时时刻汇总推送",
                            "info",
                        )
                        await self._update_task_db()
                    elif effective_email_iv > crawl_interval:
                        await crawler_manager.add_system_log(
                            f"🏁 [监控后台爬虫] 第 {self.current_round} 轮数据抓取已完成 "
                            f"(耗时 {elapsed_sec}s, 采集 {collected_cnt} 条, IP={utils.get_current_ip_nonblocking()})，当前发信周期({_format_interval_label(effective_email_iv)})长于爬虫周期，新帖已入库等待发信队列汇总推送",
                            "info",
                        )
                        await self._update_task_db()
                    else:
                        await crawler_manager.add_system_log(
                            f"🏁 [监控后台爬虫] 第 {self.current_round} 轮数据抓取已完成 "
                            f"(耗时 {elapsed_sec}s, 采集 {collected_cnt} 条, IP={utils.get_current_ip_nonblocking()})，立即检查待发增量（无需等待下个周期节点）",
                            "info"
                        )
                        await self._dispatch_tick(start_next_crawler=False, triggered_by_completion=True)
                    early_progress: Dict[str, Any] = {}
                    try:
                        get_progress = getattr(crawler_manager, "get_keyword_progress", None)
                        if callable(get_progress):
                            early_progress = dict(get_progress() or {})
                    except Exception as prog_err:
                        utils.logger.warning(f"[MonitorService] 读取关键词进度失败: {prog_err}")
                    early_progress = self._complete_progress_names(early_progress)
                    # 正常结束：本轮词全部视为已爬，用于下一轮排序均衡
                    early_progress["done_names"] = list(self._last_kw_order or early_progress.get("done_names") or [])
                    early_progress["done_count"] = len(early_progress["done_names"])
                    early_progress["pending_names"] = []
                    early_progress["pending_count"] = 0
                    self._mark_keywords_round_done(early_progress, all_completed=True)
                    return {
                        "outcome": "early_finished" if remaining_sec >= 30 else "completed",
                        "round_num": self.current_round,
                        "collected_cnt": collected_cnt,
                        "elapsed_sec": elapsed_sec,
                        "remaining_sec": remaining_sec,
                        "crawl_interval": crawl_interval,
                        "max_notes": max_notes,
                        "round_start_ts": round_start_ts,
                        "crawl_progress": early_progress,
                    }

        except asyncio.CancelledError:
            self.is_crawling = False
        except Exception as e:
            utils.logger.error(f"[MonitorService] Error in crawler worker: {e}")
            self.is_crawling = False
            await self._update_task_db()
        return None

    async def _send_pause_alert_email(
        self,
        subject: str,
        content_text: str,
        check_time: str,
        alert_title: str = "",
        alert_reason: str = "",
        action_steps: Optional[List[str]] = None,
    ) -> bool:
        """发送监控自动暂停/滑块风控告警邮件（仅发送给超级收件箱，支持发件箱池自动容灾切换）"""
        receivers = self._get_super_receiver_emails()
        if not receivers:
            await crawler_manager.add_system_log(
                "⚠️ [未发告警邮件] 当前未配置超级收件箱，分类收件箱按规则不接收运维与风控告警。",
                "warning",
            )
            return False
        pool = self._get_or_build_sender_pool()
        alert_html = render_auth_expired_html(
            platform_name="小红书",
            check_time=check_time,
            alert_title=alert_title,
            alert_reason=alert_reason,
            action_steps=action_steps,
        )
        res = await asyncio.to_thread(
            pool.send_with_failover,
            receiver_emails=receivers,
            subject=subject,
            content_html=alert_html,
            content_text=content_text
        )
        return bool(res and res.get("success"))

    async def _handle_risk_controlled(self, cooldown_seconds: Optional[int] = None):
        """发现滑块 / 安全验证 / Cookie 上下文被覆写：立即暂停全部监控并发送邮件告警"""
        del cooldown_seconds  # 保留参数签名兼容调用方，策略已调整为立即暂停不冷却重试
        self.consecutive_risk_count += 1
        raw_vt = getattr(crawler_manager, "verify_type", "")
        verify_type = raw_vt.strip() if isinstance(raw_vt, str) else ""
        current_ip = utils.get_current_ip_nonblocking()

        # 立即停止当前被拦截的爬虫进程，防止继续请求加重 IP/账号惩罚
        await crawler_manager.stop()

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.status = "auth_expired"
        self.is_crawling = False

        if verify_type == "cookie_context":
            reason = "检测到浏览器 Cookie 上下文被覆写（xsecappid 非 xhs-pc-web）"
            subject = "【🛡️Cookie上下文异常】小红书监控已立即暂停：请刷新首页并确认状态"
            alert_title = "检测到 Cookie 上下文被覆写，监控已立即暂停"
            action_steps = [
                "打开已连接的 9223 调试 Chrome 浏览器，访问 https://www.xiaohongshu.com/explore 并刷新首页。",
                "若页面跳转到安全验证或登录页，请手动完成滑块验证或重新登录，确保恢复探索页。",
                "前往 MediaCrawler 控制台确认【🩺 检测当前环境】通过后，点击【🔄 处理完毕，点击恢复运行】。",
            ]
        elif verify_type == "124":
            reason = f"检测到 Verifytype=124 账号级强安全验证 (IP={current_ip})"
            subject = "【🚨发现强安全验证】小红书监控已立即暂停：请处理验证以保账号"
            alert_title = "检测到小红书 Verifytype=124 安全验证，监控已立即暂停"
            action_steps = [
                "打开正在调试的 Chrome 浏览器，进入 https://www.xiaohongshu.com/explore 手动完成页面安全验证。",
                "确认网络为国内直连 IP 且可正常打开帖子详情页。",
                "返回 MediaCrawler 控制台点击【🔄 处理完毕，点击恢复运行】继续巡检。",
            ]
        else:
            vt_label = verify_type or "slider"
            reason = f"检测到小红书滑块/安全验证拦截 (Verifytype={vt_label}, IP={current_ip})"
            subject = "【🚨发现滑块/安全验证】小红书监控已立即暂停：请手动过滑块后恢复"
            alert_title = "发现小红书滑块/安全验证，监控已立即暂停"
            action_steps = [
                "打开 9223 调试 Chrome 浏览器，访问 https://www.xiaohongshu.com/explore 并随便搜索一次关键词。",
                "如页面弹出滑块或安全验证，请手动滑动完成验证并确认搜索结果能正常加载。",
                "返回 MediaCrawler 控制台点击【🔄 处理完毕，点击恢复运行】即可从断点继续巡检。",
            ]

        self.error_message = f"🛡️ [风控熔断保护] {reason}，已立即暂停任务并发送邮件通知！"
        await self._update_task_db()
        await crawler_manager.add_system_log(
            f"🚨 [发现滑块/立即暂停] {reason}！系统已第一时间停止抓取并向您的邮箱发送告警，请手动处理验证后再点击恢复监控。",
            "error"
        )
        email_ok = await self._send_pause_alert_email(
            subject=subject,
            content_text=f"【立即暂停告警】{reason}，监控任务已于 {now_str} 自动暂停，请在浏览器手动过滑块/确认状态后点击恢复监控！",
            check_time=now_str,
            alert_title=alert_title,
            alert_reason=reason,
            action_steps=action_steps,
        )
        if not email_ok:
            await crawler_manager.add_system_log(
                "⚠️ 滑块/风控暂停告警邮件发送失败，请检查 126 邮箱授权码配置。",
                "warning"
            )
        await self._record_history(
            notes_count=0,
            email_sent=1 if email_ok else 0,
            batch_type="auth_expired",
            status="auth_expired",
            message=f"{reason}，已立即暂停" + ("并发送告警邮件" if email_ok else "（邮件发送失败）")
        )

    async def _handle_auth_expired(self):
        """登录态失效处理：停机、邮件告警、记录流水"""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.status = "auth_expired"
        self.is_crawling = False
        self.error_message = f"小红书登录态于 {now_str} 失效，已暂停监控，请重新扫码！"

        await crawler_manager.stop()
        await crawler_manager.add_system_log(
            "🚨 检测到小红书 Cookie/登录态已失效！已自动挂起监控任务，正发送紧急告警邮件...",
            "error"
        )

        email_ok = await self._send_pause_alert_email(
            subject="【🚨紧急提醒】小红书监控任务已暂停：登录态失效需重新扫码",
            content_text=f"【紧急提醒】小红书监控任务在 {now_str} 检测到登录态失效，请登录控制台重新扫码恢复！",
            check_time=now_str
        )
        if not email_ok:
            await crawler_manager.add_system_log(
                "⚠️ 登录态失效告警邮件发送失败，请检查发件箱授权码配置。",
                "warning",
            )

        await self._record_history(
            notes_count=0,
            email_sent=1 if email_ok else 0,
            batch_type="auth_expired",
            status="auth_expired",
            message="登录态失效，" + ("已向超级收件箱发送重新扫码告警" if email_ok else "告警邮件发送失败")
        )
        await self._update_task_db()

    async def _sleep_count_wait(self, seconds: float) -> None:
        """Sleep up to `seconds` or return early when woken by crawler completion/stop."""
        step = max(0.05, float(seconds or 0.05))
        ev = self._count_wakeup_event
        if ev is None:
            await self._sleep_interruptible(step)
            return
        try:
            await asyncio.wait_for(ev.wait(), timeout=step)
            ev.clear()
        except asyncio.TimeoutError:
            pass

    async def _count_dispatch_loop(self, initial_delay_seconds: Optional[float] = None):
        """定量真实信息发信调度：每M条触发一次Ollama判真，满N条真帖立刻发信，最长等待时间到兜底发送。"""
        self._count_wakeup_event = asyncio.Event()
        max_wait_min = max(
            1,
            int(
                self.current_config.get("email_max_wait_minutes")
                or DEFAULT_EMAIL_MAX_WAIT_MINUTES
            ),
        )
        max_wait_sec = float(max_wait_min * 60)
        now_ts = time.time()
        if initial_delay_seconds is not None:
            rem = max(0.0, float(initial_delay_seconds))
            window_start_ts = now_ts - max(0.0, max_wait_sec - rem)
        elif self._count_window_start_ts > 0:
            window_start_ts = self._count_window_start_ts
        else:
            window_start_ts = now_ts
        self._count_window_start_ts = window_start_ts
        self.last_email_dispatch_ts = window_start_ts
        self.next_run_time = datetime.fromtimestamp(window_start_ts + max_wait_sec).strftime("%Y-%m-%d %H:%M:%S")
        await self._update_task_db()

        while self.is_running:
            try:
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                max_wait_min = max(
                    1,
                    int(
                        self.current_config.get("email_max_wait_minutes")
                        or DEFAULT_EMAIL_MAX_WAIT_MINUTES
                    ),
                )
                max_wait_sec = float(max_wait_min * 60)
                now_ts = time.time()
                deadline_reached = (now_ts - window_start_ts) >= max_wait_sec

                window_done = await self._count_mode_tick(deadline_reached=deadline_reached)
                if not self.is_running:
                    break

                if window_done:
                    window_start_ts = time.time()
                    self._count_window_start_ts = window_start_ts
                    self.last_email_dispatch_ts = window_start_ts
                    self.next_run_time = datetime.fromtimestamp(window_start_ts + max_wait_sec).strftime("%Y-%m-%d %H:%M:%S")
                    await self._update_task_db()
                    continue

                poll_sec = max(0.02, float(getattr(self, "_count_poll_seconds", 5.0) or 5.0))
                rem_to_deadline = max(0.05, (window_start_ts + max_wait_sec) - time.time())
                await self._sleep_count_wait(min(poll_sec, rem_to_deadline))
            except asyncio.CancelledError:
                break
            except Exception as e:
                utils.logger.error(f"[MonitorService] Unexpected error in count dispatch loop: {e}")
                self.error_message = str(e)
                await asyncio.sleep(5)

    async def _timer_dispatch_loop(self, initial_delay_seconds: Optional[float] = None):
        """独立发信队列：按发信模式选择定量触发(count)、周期扫描(interval)或指定时刻(scheduled)推送。"""
        timer_mode = normalize_dispatch_mode((self.current_config or {}).get("email_dispatch_mode"))
        if timer_mode == "count":
            return await self._count_dispatch_loop(initial_delay_seconds=initial_delay_seconds)
        if timer_mode == "scheduled":
            return await self._scheduled_dispatch_loop(initial_delay_seconds=initial_delay_seconds)
        self.last_email_dispatch_ts = time.time()
        is_first_wait = True
        pending_initial_seconds = initial_delay_seconds
        while self.is_running:
            try:
                # 若当前处于登录态失效或冷却中挂起状态，先休眠让出 CPU 并避免反复刷库
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                crawl_interval = int(self.current_config.get("interval_minutes", 60) or 60)
                email_interval = max(1, int(self.current_config.get("email_interval_minutes") or crawl_interval or 5))
                first_delay = max(
                    1,
                    int(self.current_config.get("email_first_delay_minutes") or email_interval),
                )
                if pending_initial_seconds is not None:
                    wait_seconds = max(1.0, float(pending_initial_seconds))
                    if not self.next_run_time:
                        self.next_run_time = (datetime.now() + timedelta(seconds=wait_seconds)).strftime("%Y-%m-%d %H:%M:%S")
                    pending_initial_seconds = None
                else:
                    wait_minutes = first_delay if (is_first_wait and self.total_emails_sent == 0) else email_interval
                    wait_seconds = float(wait_minutes * 60)
                    next_email_dt = datetime.now() + timedelta(minutes=wait_minutes)
                    self.next_run_time = next_email_dt.strftime("%Y-%m-%d %H:%M:%S")
                await self._update_task_db()

                target_ts = time.time() + wait_seconds
                while self.is_running and time.time() < target_ts:
                    step_sleep = min(20.0, max(0.5, target_ts - time.time()))
                    await self._sleep_interruptible(step_sleep)
                    if not self.is_running:
                        break
                    if self.status in ("auth_expired", "cooling_down"):
                        continue
                    await self._evaluate_interval_backlog(force_all=False)
                if not self.is_running:
                    break

                # 休眠期间若切到暂停状态，等待下一轮检查，严禁无休眠 continue 空转
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                is_first_wait = False
                self.last_email_dispatch_ts = time.time()
                # 独立队列模式下，发信队列严禁越权拉起/重启爬虫（start_next_crawler=False）
                await self._dispatch_tick(start_next_crawler=False)

            except asyncio.CancelledError:
                break
            except Exception as e:
                utils.logger.error(f"[MonitorService] Unexpected error in timer loop: {e}")
                self.error_message = str(e)
                await asyncio.sleep(10)

    async def _scheduled_dispatch_loop(self, initial_delay_seconds: Optional[float] = None):
        """指定时刻发信队列：每天在配置的多个时刻点汇总推送，其余时间仅抓取入库并提前打标。"""
        # 指定时刻模式始终对齐下一个配置时刻；保留参数仅兼容统一调度入口签名
        del initial_delay_seconds
        self.last_email_dispatch_ts = time.time()
        while self.is_running:
            try:
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                schedule_times = normalize_schedule_times(
                    (self.current_config or {}).get("email_schedule_times")
                )
                next_dt = next_scheduled_datetime(schedule_times, datetime.now())
                self.next_run_time = next_dt.strftime("%Y-%m-%d %H:%M:%S")
                await self._update_task_db()

                target_ts = next_dt.timestamp()
                while self.is_running and time.time() < target_ts:
                    if self.status in ("auth_expired", "cooling_down"):
                        await asyncio.sleep(2)
                        continue
                    step_sleep = min(20.0, max(0.5, target_ts - time.time()))
                    await self._sleep_interruptible(step_sleep)
                    if not self.is_running:
                        break
                    if self.status in ("auth_expired", "cooling_down"):
                        continue
                    await self._evaluate_interval_backlog(force_all=False)
                if not self.is_running:
                    break
                if self.status in ("auth_expired", "cooling_down"):
                    await asyncio.sleep(2)
                    continue

                self.last_email_dispatch_ts = time.time()
                # 独立队列模式下，发信队列严禁越权拉起/重启爬虫（start_next_crawler=False）
                await self._dispatch_tick(start_next_crawler=False)
                # 轻量防抖：避免同一分钟内重复命中同一时刻
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                utils.logger.error(f"[MonitorService] Unexpected error in scheduled dispatch loop: {e}")
                self.error_message = str(e)
                await asyncio.sleep(10)

    async def _evaluate_interval_backlog(self, force_all: bool = False) -> None:
        """定时发信模式下按批（默认每10条）提前完成 AI 打标；启动恢复时也可先清存量。"""
        if not self.is_running or self.status in ("auth_expired", "cooling_down"):
            return
        enable_ai_tag = bool(self.current_config.get("enable_ai_tag", False))
        enable_ins_check = bool(self.current_config.get("enable_insurance_sales_check", False))
        if not (enable_ai_tag or enable_ins_check):
            return

        eval_batch_size = max(
            1,
            int(self.current_config.get("ai_eval_batch_size") or DEFAULT_AI_EVAL_BATCH_SIZE),
        )
        async with self._dispatch_lock:
            target_keywords = self._effective_keywords()
            try:
                async with get_session() as session:
                    if not session:
                        return
                    where_clauses = [
                        (XhsNote.is_pushed == 0) | (XhsNote.is_pushed == None),
                    ]
                    if target_keywords:
                        where_clauses.append(XhsNote.source_keyword.in_(target_keywords))
                    res = await session.execute(
                        select(XhsNote).where(*where_clauses).order_by(XhsNote.id.asc())
                    )
                    candidates = [
                        {c.name: getattr(row, c.name) for c in row.__table__.columns}
                        for row in res.scalars().all()
                    ]
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Interval backlog query failed: {e}")
                return

            def _needs_eval(n: Dict[str, Any]) -> bool:
                nid = str(n.get("note_id") or "")
                if enable_ai_tag:
                    if int(n.get("ai_tagged_ts") or 0) > 0:
                        return False
                    return nid not in self._ai_eval_attempted_ids
                if int(n.get("creator_is_insurance_sales", -1)) in (0, 1):
                    return False
                return nid not in self._ai_eval_attempted_ids

            unevaluated = [n for n in candidates if _needs_eval(n)]
            if not unevaluated:
                return
            if not force_all and len(unevaluated) < eval_batch_size:
                return

            tag_limit = max(len(unevaluated), self._ai_batch_limit()) if force_all else self._ai_batch_limit()
            to_eval = unevaluated[:tag_limit]
            for n in to_eval:
                nid = str(n.get("note_id") or "")
                if nid:
                    self._ai_eval_attempted_ids.add(nid)

            label = "启动存量打标" if force_all else f"累计满 {eval_batch_size} 条分批打标"
            await crawler_manager.add_system_log(
                f"🤖 [{label}] 发现 {len(unevaluated)} 条未打标新帖，本次先行 AI 判真 {len(to_eval)} 条...",
                "info",
            )
            try:
                await self._apply_ai_tagging_and_sort(
                    to_eval,
                    crawler_is_busy=self.is_crawling,
                    enable_post_tag=enable_ai_tag,
                    enable_insurance_sales_check=enable_ins_check,
                )
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Interval backlog AI tagging failed: {e}")

    async def _backfill_creator_verdicts(self) -> None:
        """轮次结束后为仍处于「未核查」的作者补跑一次作者核查。

        作者核查与是否发信无关，不应被「攒满 N 条 / 最长等待」的发信批次闸门卡住。
        补位时命中 xhs_creator 缓存或昵称规则几乎不耗模型调用，只有主页有保险信号
        的作者才会走一次本地 Ollama 判定，因此放在每轮抓取结束后执行。
        """
        if not self.is_running or self.status in ("auth_expired", "cooling_down"):
            return
        if not bool(self.current_config.get("enable_insurance_sales_check", False)):
            return

        # 与 _count_dispatch_tick 共享 _dispatch_lock，避免“定量主批次打标”和“作者补位”
        # 同时读同一批未核查笔记并用旧快照回写覆盖掉已标好的真实用户结果。
        async with self._dispatch_lock:
            target_keywords = self._effective_keywords()
            try:
                async with get_session() as session:
                    if not session:
                        return
                    where_clauses = [
                        XhsNote.creator_is_insurance_sales == -1,
                        XhsNote.add_ts >= self.monitor_start_ts - 5000,
                    ]
                    if target_keywords:
                        where_clauses.append(XhsNote.source_keyword.in_(target_keywords))
                    res = await session.execute(
                        select(XhsNote).where(*where_clauses).order_by(XhsNote.id.asc()).limit(80)
                    )
                    rows = res.scalars().all()
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Query creator-pending notes failed: {e}")
                return

            pending: List[Dict[str, Any]] = []
            seen_uids: Set[str] = set()
            for n in rows:
                uid = str(getattr(n, "user_id", "") or "").strip()
                if not uid or uid in seen_uids or uid in self._creator_backfill_attempted_uids:
                    continue
                seen_uids.add(uid)

                def _int_val(attr: str, default: int) -> int:
                    raw = getattr(n, attr, None)
                    try:
                        return default if raw is None else int(raw)
                    except (TypeError, ValueError):
                        return default

                pending.append({
                    "note_id": str(getattr(n, "note_id", "") or ""),
                    "user_id": uid,
                    "nickname": getattr(n, "nickname", "") or "",
                    "title": getattr(n, "title", "") or "",
                    "desc": getattr(n, "desc", "") or "",
                    "comments": getattr(n, "comments", "") or "",
                    # 原样带回既有 AI 结果，避免持久化时把已打好的帖子标签覆盖成 -1
                    "ai_is_marketing": _int_val("ai_is_marketing", -1),
                    "has_real_user_voice": _int_val("has_real_user_voice", -1),
                    "real_user_voice_location": getattr(n, "real_user_voice_location", "") or "",
                    "real_user_voice_times": getattr(n, "real_user_voice_times", "") or "",
                    "real_user_voice_comments": getattr(n, "real_user_voice_comments", "") or "",
                    "ai_tag_reason": getattr(n, "ai_tag_reason", "") or "",
                    "ai_model": getattr(n, "ai_model", "") or "",
                    "ai_tagged_ts": _int_val("ai_tagged_ts", 0),
                    "quality_tag": getattr(n, "quality_tag", "normal") or "normal",
                    "quality_reason": getattr(n, "quality_reason", "") or "",
                    "creator_is_insurance_sales": -1,
                    "creator_insurance_reason": "",
                    "insurance_type": getattr(n, "insurance_type", "") or "",
                    "affluence_score": _int_val("affluence_score", -1),
                    "affluence_reason": getattr(n, "affluence_reason", "") or "",
                })

            if not pending:
                return

            tag_limit = self._ai_batch_limit()
            batch = pending[:tag_limit]
            deferred = pending[tag_limit:]
            # 只给本轮真正处理的作者打 attempted 标记，剩余的下一轮还能再捞出来
            self._creator_backfill_attempted_uids.update(n["user_id"] for n in batch)
            defer_desc = f"，本轮预算 {len(batch)} 条，剩 {len(deferred)} 条作者留下轮" if deferred else ""
            await crawler_manager.add_system_log(
                f"🧾 [作者核查补位] 本轮结束后发现 {len(pending)} 条记录的作者仍为「未核查」，"
                f"立即补跑作者判定（命中缓存/规则时零模型调用）{defer_desc}...",
                "info",
            )
            try:
                await self._apply_ai_tagging_and_sort(
                    batch,
                    crawler_is_busy=False,
                    enable_post_tag=False,
                    enable_insurance_sales_check=True,
                )
            except Exception as e:
                utils.logger.warning(f"[MonitorService] Creator verdict backfill failed: {e}")

    async def _persist_ai_tags_to_db(
        self,
        notes: List[Dict],
        creator_results: Optional[Dict[str, Dict]] = None,
    ) -> None:
        """Persist local AI marketing, real-user-voice & creator insurance-sales results into DB."""
        tagged = [
            n for n in notes
            if n.get("note_id") and (
                n.get("ai_tagged_ts", 0) > 0
                or n.get("creator_is_insurance_sales", -1) in (0, 1)
            )
        ]
        creator_map = creator_results or {}
        if not tagged and not creator_map:
            return
        try:
            async with get_session() as session:
                if not session:
                    return
                for n in tagged:
                    tagged_ts = int(n.get("ai_tagged_ts", 0) or 0)
                    sales_flag = int(n.get("creator_is_insurance_sales", -1))
                    if tagged_ts > 0:
                        update_values = {
                            "ai_is_marketing": int(n.get("ai_is_marketing", -1)),
                            "has_real_user_voice": int(n.get("has_real_user_voice", -1)),
                            "real_user_voice_location": str(n.get("real_user_voice_location", "") or ""),
                            "real_user_voice_times": str(n.get("real_user_voice_times", "") or ""),
                            "real_user_voice_comments": str(n.get("real_user_voice_comments", "") or ""),
                            "ai_tag_reason": str(n.get("ai_tag_reason", "") or ""),
                            "ai_model": str(n.get("ai_model", "") or ""),
                            "ai_tagged_ts": tagged_ts,
                            "quality_tag": str(n.get("quality_tag", "normal") or "normal"),
                            "quality_reason": str(n.get("quality_reason", "") or ""),
                            "creator_is_insurance_sales": sales_flag,
                            "creator_insurance_reason": str(n.get("creator_insurance_reason", "") or ""),
                            "insurance_type": str(n.get("insurance_type", "") or ""),
                            "affluence_score": int(n.get("affluence_score", -1) or -1),
                            "affluence_reason": str(n.get("affluence_reason", "") or ""),
                        }
                    else:
                        # 仅作者核查补位（ai_tagged_ts=0）：绝不把主帖原有 has_real_user_voice / ai_tagged_ts 洗成 -1
                        update_values = {
                            "creator_is_insurance_sales": sales_flag,
                            "creator_insurance_reason": str(n.get("creator_insurance_reason", "") or ""),
                        }
                        if sales_flag == 1:
                            update_values["ai_is_marketing"] = int(n.get("ai_is_marketing", 1))
                            update_values["quality_tag"] = str(n.get("quality_tag", "peer_marketing") or "peer_marketing")
                            update_values["quality_reason"] = str(n.get("quality_reason", "") or "")
                    await session.execute(
                        update(XhsNote)
                        .where(XhsNote.note_id == str(n["note_id"]))
                        .values(**update_values)
                    )
                for uid, c_info in creator_map.items():
                    if c_info.get("source") == "cache":
                        continue
                    c_flag = int(c_info.get("is_insurance_sales", -1))
                    if c_flag not in (0, 1):
                        continue
                    await session.execute(
                        update(XhsCreator)
                        .where(XhsCreator.user_id == str(uid))
                        .values(
                            is_insurance_sales=c_flag,
                            insurance_sales_reason=str(c_info.get("reason", "") or ""),
                            insurance_sales_source=str(c_info.get("source", "") or ""),
                            insurance_checked_ts=int(c_info.get("checked_ts", 0) or 0),
                        )
                    )

                # 作者消费潜力缓存：同一作者下次不再重复评分（0 模型调用）
                for n in notes:
                    a_score = int(n.get("affluence_score", -1) or -1)
                    a_uid = str(n.get("user_id") or "").strip()
                    if not a_uid or a_score < 0 or str(n.get("affluence_source") or "") == "cache":
                        continue
                    now_ts = int(time.time() * 1000)
                    upd_res = await session.execute(
                        update(XhsCreator)
                        .where(XhsCreator.user_id == a_uid)
                        .values(
                            affluence_score=a_score,
                            affluence_reason=str(n.get("affluence_reason", "") or ""),
                            affluence_source=str(n.get("affluence_source") or "ai_homepage"),
                            affluence_checked_ts=int(n.get("ai_tagged_ts", 0) or 0),
                        )
                    )
                    if (getattr(upd_res, "rowcount", 0) or 0) == 0:
                        # 作者还没有主页画像行（例如未开启作者核查）：补一条最小记录，保证后续复用同一分数
                        session.add(
                            XhsCreator(
                                user_id=a_uid,
                                nickname=str(n.get("nickname", "") or ""),
                                add_ts=now_ts,
                                last_modify_ts=now_ts,
                                affluence_score=a_score,
                                affluence_reason=str(n.get("affluence_reason", "") or ""),
                                affluence_source=str(n.get("affluence_source") or "ai_homepage"),
                                affluence_checked_ts=int(n.get("ai_tagged_ts", 0) or 0),
                            )
                        )

                # 评论者消费潜力：只写真买家那几条评论（按 note_id + user_id 精确定位）
                for n in notes:
                    nid = str(n.get("note_id") or "")
                    if not nid:
                        continue
                    for c_aff in (n.get("comment_affluence") or []):
                        if not isinstance(c_aff, dict):
                            continue
                        c_score = int(c_aff.get("score", -1) or -1)
                        c_uid = str(c_aff.get("user_id") or "").strip()
                        if c_score < 0 or not c_uid:
                            continue
                        await session.execute(
                            update(XhsNoteComment)
                            .where(
                                XhsNoteComment.note_id == nid,
                                XhsNoteComment.user_id == c_uid,
                            )
                            .values(
                                affluence_score=c_score,
                                affluence_reason=str(c_aff.get("reason", "") or ""),
                            )
                        )
                await session.commit()
        except Exception as db_err:
            utils.logger.warning(f"[MonitorService] Persist AI tags to DB failed: {db_err}")

    def _ai_batch_limit(self) -> int:
        """单轮最多送多少条去跑本地模型（1~100），默认 12。

        节奏由「条数预算」驱动而不是整轮时间上限：每轮只处理预算内的帖子，
        剩余未打标的仍留在库里，下一轮继续，避免一次性长跑把 8GB 内存压到 Swap。
        """
        raw = self.current_config.get("ai_tag_batch_limit")
        if raw is None or raw == "":
            return 12
        try:
            return max(1, min(100, int(raw)))
        except (TypeError, ValueError):
            return 12

    async def _apply_ai_tagging_and_sort(
        self,
        notes: List[Dict],
        crawler_is_busy: bool,
        enable_post_tag: Optional[bool] = None,
        enable_insurance_sales_check: Optional[bool] = None,
    ) -> List[Dict]:
        """Run serial local Ollama tagging (post intent &/or insurance-sales creator), persist & sort."""
        from pathlib import Path
        from config.db_config import sqlite_db_config

        use_post_tag = bool(self.current_config.get("enable_ai_tag", False)) if enable_post_tag is None else bool(enable_post_tag)
        use_ins_check = (
            bool(self.current_config.get("enable_insurance_sales_check", False))
            if enable_insurance_sales_check is None
            else bool(enable_insurance_sales_check)
        )
        if not use_post_tag and not use_ins_check:
            return notes

        notes_to_tag = (
            [n for n in notes if int(n.get("ai_tagged_ts") or 0) <= 0]
            if use_post_tag
            else notes
        )
        if not notes_to_tag:
            return sort_notes_by_real_user_voice(notes)

        ai_models = _resolve_ai_model_candidates(self.current_config)
        if not ai_models:
            # 未配置模型时不静默跌到本地小模型，优先复用启动探测结果
            probe_result = await probe_available_remote_models(
                api_key=self.current_ai_api_key,
                log_fn=crawler_manager.add_system_log,
            )
            ai_models = probe_result.get("available") or []
        ai_model = ai_models[0] if ai_models else DEFAULT_AI_MODEL
        ai_keep_alive = (self.current_config.get("ai_keep_alive") or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE
        raw_db = sqlite_db_config.get("db_path")
        db_path_obj = Path(raw_db) if raw_db else None

        mode_parts = []
        if use_ins_check:
            mode_parts.append("作者保险销售识别")
        if use_post_tag:
            mode_parts.append("帖子真实声音校验")
        crawler_state_label = "爬虫仍在运行中" if crawler_is_busy else "爬虫已结束释放"
        _backend = resolve_ai_provider(model=ai_model)
        _backend_label = "本地 Ollama" if _backend == "ollama" else "远程 OpenAI 兼容 API"
        _model_label = ai_model if len(ai_models) <= 1 else f"{ai_model} (+{len(ai_models) - 1} 个备用，失败自动切换)"
        await crawler_manager.add_system_log(
            f"🤖 [开启模型打标: {' + '.join(mode_parts)}] 后端: {_backend_label} | 模型: {_model_label} (线性串行) | 共 {len(notes_to_tag)} 条 | {crawler_state_label}",
            "info",
        )
        summary = await tag_notes_batch_serially(
            notes=notes_to_tag,
            model=ai_model,
            models=ai_models,
            base_url=NVIDIA_NIM_BASE_URL,
            keep_alive=ai_keep_alive,
            api_key=self.current_ai_api_key,
            db_path=db_path_obj,
            log_fn=crawler_manager.add_system_log,
            enable_post_tag=use_post_tag,
            enable_insurance_sales_check=use_ins_check,
        )
        creator_results = (summary or {}).get("creator_results") or {}
        await self._persist_ai_tags_to_db(notes_to_tag, creator_results=creator_results)
        return sort_notes_by_real_user_voice(notes)

    async def _mark_notes_pushed(self, notes: List[Dict[str, Any]]) -> None:
        """Add note_ids to seen_note_ids and mark matching XhsNote rows as is_pushed=1."""
        for n in notes:
            nid = n.get("note_id")
            if nid:
                self.seen_note_ids.add(nid)
            # P2：真正发出的笔记才登记作者+标题去重键
            dedup_key = author_title_dedup_key(n.get("user_id"), n.get("title"))
            if dedup_key:
                self._seen_author_title_keys.add(dedup_key)
        pushed_ids = [n["id"] for n in notes if n.get("id")]
        if pushed_ids:
            try:
                async with get_session() as session:
                    if session:
                        await session.execute(
                            update(XhsNote)
                            .where(XhsNote.id.in_(pushed_ids))
                            .values(is_pushed=1)
                        )
                        await session.commit()
            except Exception as e:
                utils.logger.error(f"[MonitorService] Failed to mark notes pushed: {e}")

    async def _resolve_batch_theme(self, notes: List[Dict[str, Any]], keyword: str) -> str:
        """已按需求关闭邮件标题的全局打标总结，避免不同收件人共用同一个总结后缀。"""
        return ""

        # 主题只能由「真实声音」归纳：被剔除的营销/普通笔记不得参与总结，
        # 否则会出现"个人养老金"被搜索词带偏成"财产险"这类串题。
        notes = [
            n
            for n in notes
            if is_real_user_voice_note(n)
            and (str(n.get("title") or "").strip() or str(n.get("desc") or "").strip())
        ]
        if not notes:
            if len(self._batch_theme_cache) > 50:
                self._batch_theme_cache.clear()
            self._batch_theme_cache[signature] = ""
            return ""

        ai_models = _resolve_ai_model_candidates(self.current_config)
        if not ai_models:
            # 未配置模型时不静默跌到本地小模型，优先复用启动探测结果
            probe_result = await probe_available_remote_models(
                api_key=self.current_ai_api_key,
                log_fn=crawler_manager.add_system_log,
            )
            ai_models = probe_result.get("available") or []
        ai_model = ai_models[0] if ai_models else DEFAULT_AI_MODEL
        ai_keep_alive = (self.current_config.get("ai_keep_alive") or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE
        theme = ""
        try:
            theme = await infer_batch_theme(
                new_notes=notes,
                keyword=keyword,
                model=ai_model,
                models=ai_models,
                base_url=NVIDIA_NIM_BASE_URL,
                keep_alive=ai_keep_alive,
                api_key=self.current_ai_api_key,
            )
        except Exception as exc:
            utils.logger.warning(f"[MonitorService] 批次主题归纳失败: {exc}")
        if len(self._batch_theme_cache) > 50:
            self._batch_theme_cache.clear()
        self._batch_theme_cache[signature] = theme
        if theme:
            await crawler_manager.add_system_log(
                f"🏷️ [批次主题] 本批 {len(notes)} 条线索归纳为「{theme}」",
                "info",
            )
        return theme

    async def _deliver_target_batch(
        self,
        pool: EmailSenderPool,
        target: Dict[str, Any],
        is_ongoing: bool,
        batch_num: int,
        enable_ai_tag: bool,
        enable_insurance_check: bool,
        send_seq: int,
    ) -> Dict[str, Any]:
        """Render HTML/Excel for one target inbox group and send via failover pool."""
        import random
        import string
        from config.db_config import sqlite_db_config
        from tools.excel_exporter import build_notes_excel

        target_notes = target["notes"]
        target_kw = target["keyword_display"]
        target_emails = target["emails"]

        batch_theme = await self._resolve_batch_theme(target_notes, target_kw)
        email_meta = build_monitor_email_subject_and_preview(
            new_notes=target_notes,
            keyword=target_kw,
            is_ongoing=is_ongoing,
            batch_num=batch_num,
            enable_ai_tag=enable_ai_tag,
            check_time=self.last_run_time,
            send_seq=send_seq,
            batch_theme=batch_theme,
        )

        attachments_list: List[str] = []
        attachment_filename = ""
        try:
            now_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
            rand_suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
            target_key = re.sub(r"[^a-zA-Z0-9_-]+", "", str(target.get("key") or "mail")) or "mail"
            attachment_filename = (
                f"monitor_{now_tag}_{rand_suffix}.xlsx"
                if target.get("is_super")
                else f"monitor_{now_tag}_{target_key}_{rand_suffix}.xlsx"
            )
            export_dir = PROJECT_ROOT / "api" / "webui" / "exports"
            export_dir.mkdir(parents=True, exist_ok=True)
            export_path = export_dir / attachment_filename
            raw_db = sqlite_db_config.get("db_path")
            db_path_obj = Path(raw_db) if raw_db else None
            await asyncio.to_thread(
                build_notes_excel,
                target_notes,
                export_path,
                db_path_obj,
                True,
                "监控增量速报",
                enable_ai_tag,
                enable_insurance_check,
                None,
                None,
                None if enable_ai_tag else False,
            )
            if export_path.exists():
                attachments_list.append(str(export_path))
                try:
                    stale_exports = sorted(
                        export_dir.glob("*.xlsx"),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )[100:]
                    for stale in stale_exports:
                        stale.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception as exp_err:
            utils.logger.warning(f"[MonitorService] Auto-export Excel attachment failed: {exp_err}")
            attachment_filename = ""

        report_html = render_monitor_new_notes_html(
            keyword=target_kw,
            platform_name="小红书",
            new_notes=target_notes,
            check_time=self.last_run_time,
            is_ongoing=is_ongoing,
            batch_num=batch_num,
            attachment_filename=attachment_filename,
            show_ai_voice_col=enable_ai_tag,
            preheader_text=email_meta["preheader"],
            show_insurance_col=enable_insurance_check,
            db_path=sqlite_db_config.get("db_path"),
            show_insurance_type_col=(None if enable_ai_tag else False),
            batch_theme=batch_theme,
        )
        send_res = await asyncio.to_thread(
            pool.send_with_failover,
            receiver_emails=target_emails,
            subject=email_meta["subject"],
            content_html=report_html,
            content_text=email_meta["content_text"],
            attachments=attachments_list or None,
        )
        if send_res and send_res.get("success"):
            failover_cnt = int(send_res.get("failover_count", 0) or 0)
            if failover_cnt > 0:
                used_sender = send_res.get("sender_email") or self.current_config.get("sender_email", "")
                failed_list = ", ".join(
                    f.get("sender_email", "") for f in (send_res.get("failed_senders") or []) if f.get("sender_email")
                )
                await crawler_manager.add_system_log(
                    f"🔀 [发件箱容灾切换] {failed_list} 触发限流/异常并已进入冷却，立即切换备用发件箱 {used_sender} 成功发出 {target['label']} 邮件（{len(target_notes)} 条）！",
                    "warning",
                )
        return send_res or {"success": False, "msg": "未知错误"}

    async def _send_and_record_batch(
        self,
        notes_to_push: List[Dict[str, Any]],
        crawler_is_busy: bool,
        active_email_window: int,
        triggered_by_completion: bool,
        enable_ai_tag: bool,
        enable_insurance_check: bool,
        db_path_obj: Optional[Path],
        keywords: str,
        email_interval: int,
        custom_batch_type: str = "",
        custom_batch_desc: str = "",
        custom_log_msg: str = "",
    ) -> bool:
        """Build per-inbox dispatch batches, deliver emails with failover, and persist history."""
        from tools.local_ai_tagger import _lookup_db_comments

        now_clock = datetime.now().strftime("%H:%M:%S")
        if crawler_is_busy:
            self.batch_count += 1
            is_ongoing = True
            batch_num = self.batch_count
            batch_type = custom_batch_type or "chunk_ongoing"
            await crawler_manager.add_system_log(
                custom_log_msg
                or f"⏰ [到达 {now_clock} 发信时间点] 爬虫仍在执行中，准时提前推送第 {batch_num} 批捕获的 {len(notes_to_push)} 条笔记",
                "success" if custom_log_msg else "warning",
            )
        else:
            is_ongoing = False
            batch_num = self.batch_count or 1
            batch_type = custom_batch_type or "chunk_completed"
            if custom_log_msg:
                await crawler_manager.add_system_log(custom_log_msg, "success")
            elif triggered_by_completion:
                if self._completion_dispatch_is_timeout:
                    await crawler_manager.add_system_log(
                        f"⏰ [到达 {now_clock} 发信时间点] 到时收尾·立即发信：第 {self.current_round} 轮已达周期上限，立即汇总发送 {len(notes_to_push)} 条增量笔记",
                        "info"
                    )
                else:
                    await crawler_manager.add_system_log(
                        f"⚡ [到达 {now_clock} 发信时间点] 抓取结束·立即发信：第 {self.current_round} 轮已提前结束，无需等待周期节点，立即汇总发送 {len(notes_to_push)} 条增量笔记",
                        "success"
                    )
            else:
                await crawler_manager.add_system_log(
                    f"🎉 [到达 {now_clock} 发信时间点] 汇总发送 {len(notes_to_push)} 条未推/待补发增量笔记",
                    "success"
                )

        pool = self._get_or_build_sender_pool()
        classified_excl_raw = self.current_config.get("classified_exclude_keywords", "")
        cfg_rules = normalize_receiver_rules(self.current_config.get("receiver_rules", []))
        has_any_excl = bool(
            split_exclude_keywords(classified_excl_raw)
            or any(split_exclude_keywords(r.get("exclude_keywords", "")) for r in cfg_rules)
        )
        db_comments_map: Dict[str, str] = {}
        if has_any_excl and db_path_obj is not None:
            for n in notes_to_push:
                nid = str(n.get("note_id") or "").strip()
                if nid and nid not in db_comments_map:
                    try:
                        db_comments_map[nid] = await asyncio.to_thread(
                            _lookup_db_comments, db_path_obj, nid, limit=50
                        )
                    except Exception:
                        db_comments_map[nid] = ""

        dispatch_targets = build_content_dispatch_targets(
            notes=notes_to_push,
            super_receiver_emails=self.current_config.get("receiver_emails", ""),
            receiver_rules=cfg_rules,
            all_keywords=keywords,
            classified_exclude_keywords=classified_excl_raw,
            db_comments_by_note_id=db_comments_map,
            derivation_map=self._active_derivation_map,
        )

        titles_summary = "；".join([n.get("title", "") for n in notes_to_push[:5]])
        batch_desc = custom_batch_desc or (
            f"第 {batch_num} 批分段提前速报"
            if is_ongoing
            else (
                "到时截断增量速报"
                if (triggered_by_completion and self._completion_dispatch_is_timeout)
                else ("抓取完成立即速报" if triggered_by_completion else "抓取完成增量速报")
            )
        )

        if not dispatch_targets:
            await self._mark_notes_pushed(notes_to_push)
            self.total_notes_found += len(notes_to_push)
            self._merge_recent_notes(notes_to_push)
            if triggered_by_completion:
                self.round_dispatched_early = True
            await crawler_manager.add_system_log(
                f"💤 [未命中收件规则] 本批 {len(notes_to_push)} 条新帖未命中任何分类收件箱关键词或均被排除词拦截（且未配置超级收件箱），跳过发信并标记已处理",
                "info",
            )
            await self._record_history(
                notes_count=len(notes_to_push),
                email_sent=0,
                batch_type=batch_type,
                status="success",
                message="本批新帖未命中分类收件箱关键词或被排除词过滤，静默跳过",
                note_titles=titles_summary,
            )
            if not is_ongoing:
                self.batch_count = 0
            return True

        succeeded_targets: List[Dict[str, Any]] = []
        failed_targets: List[Dict[str, Any]] = []
        for target in dispatch_targets:
            send_seq = self.total_emails_sent + len(succeeded_targets) + 1
            send_res = await self._deliver_target_batch(
                pool=pool,
                target=target,
                is_ongoing=is_ongoing,
                batch_num=batch_num,
                enable_ai_tag=enable_ai_tag,
                enable_insurance_check=enable_insurance_check,
                send_seq=send_seq,
            )
            if send_res and send_res.get("success"):
                succeeded_targets.append({"target": target, "res": send_res})
            else:
                failed_targets.append({"target": target, "res": send_res})

        if succeeded_targets:
            await self._mark_notes_pushed(notes_to_push)

            self.total_notes_found += len(notes_to_push)
            self.total_emails_sent += len(succeeded_targets)
            self._merge_recent_notes(notes_to_push)
            if triggered_by_completion:
                self.round_dispatched_early = True

            delivery_parts = [
                f"{item['target']['label']}({','.join(item['target']['emails'])}: {len(item['target']['notes'])}篇)"
                for item in succeeded_targets
            ]
            used_senders = {
                str(item["res"].get("sender_email") or "").strip()
                for item in succeeded_targets
                if str(item["res"].get("sender_email") or "").strip()
            }
            sender_label = (
                f" (发件箱: {', '.join(sorted(used_senders))})"
                if len(pool.accounts) > 1 and used_senders
                else ""
            )
            fail_suffix = ""
            if failed_targets:
                fail_desc = "；".join(
                    f"{ft['target']['label']}({','.join(ft['target']['emails'])}): {ft['res'].get('msg', '未知错误')}"
                    for ft in failed_targets
                )
                fail_suffix = f"；部分分类收件箱失败: {fail_desc}"
                await crawler_manager.add_system_log(
                    f"⚠️ [部分分类发信失败] 以下收件箱发送失败（已成功收件箱不会重复发送）: {fail_desc}",
                    "warning",
                )

            await self._record_history(
                notes_count=len(notes_to_push),
                email_sent=len(succeeded_targets),
                batch_type=batch_type,
                status="success" if not failed_targets else "warning",
                message=f"成功发送{batch_desc}至 {'、'.join(delivery_parts)}{sender_label}{fail_suffix}",
                note_titles=titles_summary,
            )

            if not is_ongoing:
                self.batch_count = 0
            return True
        else:
            err_detail = "；".join(
                f"{ft['target']['label']}: {ft['res'].get('msg', '未知错误')}"
                for ft in failed_targets
            ) or "未知错误"
            await crawler_manager.add_system_log(
                f"❌ [发信失败] {batch_desc}发送失败 ({err_detail})，本批 {len(notes_to_push)} 条笔记暂未标记已推送，将在 {email_interval} 分钟后自动重发！",
                "error",
            )
            await self._record_history(
                notes_count=len(notes_to_push),
                email_sent=0,
                batch_type=batch_type,
                status="error",
                message=f"邮件发送失败: {err_detail}（下发信周期自动补发）",
                note_titles=titles_summary,
            )
            return False

    async def _fetch_candidate_unpushed_notes(
        self,
    ) -> Tuple[List[Dict[str, Any]], int, List[str], bool, Optional[Path], str]:
        """Query unpushed incremental notes for current monitor keywords, applying dedup & comment-wait protection."""
        from config.db_config import sqlite_db_config
        from tools.local_ai_tagger import _lookup_db_comments

        keywords = self.current_config.get("keywords", "")
        target_keywords = self._effective_keywords(keywords)
        target_keyword_set = {kw.lower() for kw in target_keywords}
        unpushed_notes = []
        try:
            async with get_session() as session:
                if session:
                    where_clauses = [
                        (XhsNote.is_pushed == 0) | (XhsNote.is_pushed == None),
                        # 只推送监控自己采的数据：采集中心（collection）/ 主题任务（topic）入库的帖子
                        # 不应被监控当成增量发出去；空值兼容历史数据。
                        (XhsNote.collect_source == "monitor")
                        | (XhsNote.collect_source == None)
                        | (XhsNote.collect_source == ""),
                    ]
                    if target_keywords:
                        where_clauses.append(XhsNote.source_keyword.in_(target_keywords))
                    res = await session.execute(
                        select(XhsNote)
                        .where(*where_clauses)
                        .order_by(XhsNote.id.asc())
                    )
                    unpushed_notes = res.scalars().all()
        except Exception as e:
            utils.logger.error(f"[MonitorService] Error querying unpushed notes: {e}")

        crawler_is_busy = bool(
            self.is_crawling and crawler_manager.process and crawler_manager.process.poll() is None
        )
        raw_db_path = sqlite_db_config.get("db_path")
        db_path_obj = Path(raw_db_path) if raw_db_path else None
        enable_comm = bool(self.current_config.get("enable_comments", True))
        now_ms = int(time.time() * 1000)

        notes_to_push: List[Dict[str, Any]] = []
        batch_seen_ids = set()
        batch_author_title_keys: Set[str] = set()
        skipped_duplicate_ids: List[str] = []
        deferred_comment_count = 0
        for n in unpushed_notes:
            note_kw = str(getattr(n, "source_keyword", "") or "").strip()
            if target_keyword_set and note_kw and note_kw.lower() not in target_keyword_set:
                continue
            if n.note_id in self.seen_note_ids or n.note_id in batch_seen_ids:
                skipped_duplicate_ids.append(n.note_id)
                continue
            if n.title and n.title.startswith("[重复]"):
                self.seen_note_ids.add(n.note_id)
                skipped_duplicate_ids.append(n.note_id)
                continue

            if crawler_is_busy and enable_comm:
                try:
                    c_cnt = int(str(getattr(n, "comment_count", "") or "0").strip() or "0")
                except (TypeError, ValueError):
                    c_cnt = 0
                age_ms = now_ms - int(getattr(n, "add_ts", 0) or 0)
                has_comm_txt = bool((getattr(n, "comments", "") or "").strip())
                if c_cnt > 0 and 0 <= age_ms < 90_000 and not has_comm_txt:
                    if db_path_obj is not None and not _lookup_db_comments(db_path_obj, n.note_id):
                        deferred_comment_count += 1
                        continue

            # P2：同作者同标题短期去重（跨派生词重发帖只推一次）
            dedup_key = author_title_dedup_key(getattr(n, "user_id", ""), getattr(n, "title", ""))
            if dedup_key and (dedup_key in self._seen_author_title_keys or dedup_key in batch_author_title_keys):
                skipped_duplicate_ids.append(n.note_id)
                utils.logger.info(
                    f"[MonitorService] 同作者同标题去重跳过 note_id={n.note_id} key={dedup_key}"
                )
                continue

            batch_seen_ids.add(n.note_id)
            if dedup_key:
                batch_author_title_keys.add(dedup_key)
            notes_to_push.append(self._note_model_to_dict(n, keywords, self._active_derivation_map))

        return (
            notes_to_push,
            deferred_comment_count,
            skipped_duplicate_ids,
            crawler_is_busy,
            db_path_obj,
            keywords,
        )

    async def _count_mode_tick(self, deadline_reached: bool = False) -> bool:
        """Incremental M-eval / N-real-send / T_max-fallback tick under _dispatch_lock."""
        async with self._dispatch_lock:
            if not self.is_running or self.status in ("auth_expired", "cooling_down"):
                return False

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            (
                notes_to_push,
                _deferred_cnt,
                skipped_duplicate_ids,
                crawler_is_busy,
                db_path_obj,
                keywords,
            ) = await self._fetch_candidate_unpushed_notes()

            if skipped_duplicate_ids:
                try:
                    async with get_session() as session:
                        if session:
                            await session.execute(
                                update(XhsNote)
                                .where(XhsNote.note_id.in_(skipped_duplicate_ids))
                                .values(is_pushed=1)
                            )
                            await session.commit()
                except Exception as dup_err:
                    utils.logger.warning(f"[MonitorService] Mark skipped duplicate notes failed: {dup_err}")

            eval_batch_size = max(
                1,
                int(self.current_config.get("ai_eval_batch_size") or DEFAULT_AI_EVAL_BATCH_SIZE),
            )
            real_threshold = max(
                1,
                int(
                    self.current_config.get("email_real_voice_threshold")
                    or DEFAULT_EMAIL_REAL_VOICE_THRESHOLD
                ),
            )
            max_wait_minutes = max(
                1,
                int(
                    self.current_config.get("email_max_wait_minutes")
                    or DEFAULT_EMAIL_MAX_WAIT_MINUTES
                ),
            )
            enable_ai_tag = bool(self.current_config.get("enable_ai_tag", False))
            enable_ins_check = bool(self.current_config.get("enable_insurance_sales_check", False))
            only_send_real_voice = bool(self.current_config.get("only_send_real_user_voice", False))
            ai_enabled = enable_ai_tag or enable_ins_check

            if deadline_reached:
                self._ai_eval_attempted_ids.clear()

            def _needs_eval(n: Dict[str, Any]) -> bool:
                if not ai_enabled:
                    return False
                nid = str(n.get("note_id") or "")
                if enable_ai_tag:
                    if int(n.get("ai_tagged_ts") or 0) > 0:
                        return False
                    return nid not in self._ai_eval_attempted_ids
                if int(n.get("creator_is_insurance_sales", -1)) in (0, 1):
                    return False
                return nid not in self._ai_eval_attempted_ids

            unevaluated_notes = [n for n in notes_to_push if _needs_eval(n)]
            evaluated_notes = [n for n in notes_to_push if not _needs_eval(n)]

            should_run_ai = ai_enabled and (
                len(unevaluated_notes) >= eval_batch_size
                or (deadline_reached and len(unevaluated_notes) > 0)
            )
            if should_run_ai:
                # 单轮条数预算：本轮只处理前 limit 条，其余保持未校验留到下一轮
                tag_limit = self._ai_batch_limit()
                to_eval = unevaluated_notes[:tag_limit]
                deferred = unevaluated_notes[tag_limit:]
                trigger_desc = (
                    f"达到最长等待 {max_wait_minutes} 分钟清仓校验({len(unevaluated_notes)} 条)"
                    if (deadline_reached and len(unevaluated_notes) < eval_batch_size)
                    else f"累计满 {eval_batch_size} 条待校验新帖(实有 {len(unevaluated_notes)} 条)"
                )
                defer_desc = f"，本轮预算 {len(to_eval)} 条，剩 {len(deferred)} 条留下轮" if deferred else ""
                await crawler_manager.add_system_log(
                    f"🤖 [定量触发AI校验] {trigger_desc}{defer_desc}，调用本地模型判定真实信息...",
                    "info",
                )
                for n in to_eval:
                    nid = str(n.get("note_id") or "")
                    if nid:
                        self._ai_eval_attempted_ids.add(nid)
                try:
                    to_eval = await self._apply_ai_tagging_and_sort(
                        to_eval,
                        crawler_is_busy=crawler_is_busy,
                        enable_post_tag=enable_ai_tag,
                        enable_insurance_sales_check=enable_ins_check,
                    )
                except Exception as ai_err:
                    utils.logger.warning(f"[MonitorService] Count-mode AI tagging failed: {ai_err}")

                evaluated_notes.extend(to_eval)
                unevaluated_notes = deferred

            if only_send_real_voice and evaluated_notes:
                newly_non_real = [
                    n for n in evaluated_notes
                    if not is_real_user_voice_note(n)
                    and (
                        not enable_ai_tag
                        or int(n.get("ai_tagged_ts") or 0) > 0
                        or deadline_reached
                    )
                ]
                if newly_non_real:
                    await self._mark_notes_pushed(newly_non_real)
                    non_real_ids = {n.get("note_id") for n in newly_non_real}
                    evaluated_notes = [n for n in evaluated_notes if n.get("note_id") not in non_real_ids]
                    if should_run_ai:
                        await crawler_manager.add_system_log(
                            f"🧹 [定量判真归档] 已自动归档 {len(newly_non_real)} 条非真实用户声音新帖，继续累计真实信息。",
                            "info",
                        )

            evaluated_notes = sort_notes_by_real_user_voice(evaluated_notes)
            real_ready = [n for n in evaluated_notes if is_real_user_voice_note(n)]

            self._pending_real_voice_count = len(real_ready)
            self._pending_unevaluated_count = len(unevaluated_notes)
            self._pending_total_unpushed = len(evaluated_notes) + len(unevaluated_notes)

            if self._count_send_retry_after > 0 and time.time() < self._count_send_retry_after:
                if deadline_reached:
                    return True
                return False

            count_reached = len(real_ready) >= real_threshold
            if not count_reached and not deadline_reached:
                return False

            send_list = real_ready if only_send_real_voice else evaluated_notes
            if not send_list:
                await crawler_manager.add_system_log(
                    f"💤 [最长等待{max_wait_minutes}分钟到期] 当前累计 {len(real_ready)}/{real_threshold} 条真实信息，暂无可发内容，重置计时继续等待",
                    "info",
                )
                await self._record_history(
                    notes_count=0,
                    email_sent=0,
                    batch_type="max_wait_fallback",
                    status="success",
                    message=f"最长等待 {max_wait_minutes} 分钟到期，无新增真实信息，静默跳过并重置窗口",
                )
                self._pending_real_voice_count = 0
                self._pending_unevaluated_count = 0
                self._pending_total_unpushed = 0
                return True

            self.last_run_time = now_str
            self.total_runs += 1
            now_clock = now_str[11:] if len(now_str) >= 19 else datetime.now().strftime("%H:%M:%S")
            if count_reached:
                custom_btype = "count_threshold"
                custom_bdesc = f"定量触发增量速报(满{real_threshold}条)"
                custom_log = (
                    f"🎯 [到达 {now_clock} 发信时间点 · 满{real_threshold}条真实信息立即发信] 已累计识别 {len(real_ready)} 条真实用户声音"
                    f"（AI批次阈值 M={eval_batch_size}），立即发出 {len(send_list)} 条增量笔记！"
                )
            else:
                custom_btype = "max_wait_fallback"
                custom_bdesc = f"超时兜底增量速报({max_wait_minutes}分钟)"
                custom_log = (
                    f"⏰ [到达 {now_clock} 发信时间点 · 最长等待{max_wait_minutes}分钟到期兜底发信] 当前累计 {len(real_ready)}/{real_threshold} 条真实信息，"
                    f"强制汇总发出 {len(send_list)} 条增量笔记！"
                )

            sent_ok = await self._send_and_record_batch(
                notes_to_push=send_list,
                crawler_is_busy=crawler_is_busy,
                active_email_window=max_wait_minutes,
                triggered_by_completion=False,
                enable_ai_tag=enable_ai_tag,
                enable_insurance_check=enable_ins_check,
                db_path_obj=db_path_obj,
                keywords=keywords,
                email_interval=max_wait_minutes,
                custom_batch_type=custom_btype,
                custom_batch_desc=custom_bdesc,
                custom_log_msg=custom_log,
            )
            if sent_ok:
                self._count_send_retry_after = 0.0
                sent_ids = {n.get("note_id") for n in send_list if n.get("note_id")}
                self._ai_eval_attempted_ids -= sent_ids
                self._pending_real_voice_count = 0
                self._pending_total_unpushed = len(unevaluated_notes)
                return True

            self._count_send_retry_after = time.time() + max(60.0, min(300.0, float(max_wait_minutes * 60)))
            return False

    async def _dispatch_tick(self, start_next_crawler: bool = True, triggered_by_completion: bool = False):
        """检查未推送笔记并按状态立即或周期性打标发信，必要时开启新一轮爬取"""
        async with self._dispatch_lock:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if not triggered_by_completion:
                self.last_run_time = now_str
                self.total_runs += 1

            # 1. 查询数据库中属于当前监控关键词的未推送增量笔记（严格按 source_keyword 隔离，防止串台）
            (
                notes_to_push,
                deferred_comment_count,
                skipped_duplicate_ids,
                crawler_is_busy,
                db_path_obj,
                keywords,
            ) = await self._fetch_candidate_unpushed_notes()

            if deferred_comment_count > 0:
                await crawler_manager.add_system_log(
                    f"💬 [防漏评保护] 有 {deferred_comment_count} 条新帖尚在补抓评论中，暂留待下个发信窗口合并校验推送",
                    "info",
                )

            if skipped_duplicate_ids:
                try:
                    async with get_session() as session:
                        if session:
                            await session.execute(
                                update(XhsNote)
                                .where(XhsNote.note_id.in_(skipped_duplicate_ids))
                                .values(is_pushed=1)
                            )
                            await session.commit()
                except Exception as dup_err:
                    utils.logger.warning(f"[MonitorService] Mark skipped duplicate notes failed: {dup_err}")

            # 提前结束但本轮无未推新帖：无需写空巡检记录或启动下一轮，静默等待下次周期窗口
            if triggered_by_completion and not notes_to_push:
                await crawler_manager.add_system_log(
                    "💤 [抓取结束·无新帖] 本轮抓取完毕且无待推增量笔记，静默等待下个周期再启动下一轮",
                    "info"
                )
                return

            now_clock = now_str[11:] if len(now_str) >= 19 else datetime.now().strftime("%H:%M:%S")
            crawl_interval = int(self.current_config.get("interval_minutes", 60) or 60)
            email_interval = int(self.current_config.get("email_interval_minutes") or crawl_interval)
            first_delay = int(self.current_config.get("email_first_delay_minutes") or email_interval)
            active_email_window = first_delay if (self.total_emails_sent == 0 and self.batch_count == 0) else email_interval
            crawl_elapsed = (
                (time.time() - self.last_crawl_started_ts)
                if self.last_crawl_started_ts > 0
                else (crawl_interval * 60 + 1)
            )
            crawl_due = (
                True
                if active_email_window == crawl_interval
                else (crawl_elapsed >= max(1, crawl_interval * 60 - 5))
            )
            keywords = self.current_config.get("keywords", "")

            # 情况 A：本批次有抓取到新数据
            if notes_to_push:
                self.last_run_time = now_str
                enable_ai_tag = bool(self.current_config.get("enable_ai_tag", False))
                enable_insurance_check = bool(self.current_config.get("enable_insurance_sales_check", False))
                if enable_ai_tag or enable_insurance_check:
                    try:
                        notes_to_push = await self._apply_ai_tagging_and_sort(
                            notes_to_push,
                            crawler_is_busy=crawler_is_busy,
                            enable_post_tag=enable_ai_tag,
                            enable_insurance_sales_check=enable_insurance_check,
                        )
                    except Exception as ai_err:
                        utils.logger.warning(f"[MonitorService] Local AI tagging failed, fallback to rule tags: {ai_err}")
                notes_to_push = sort_notes_by_real_user_voice(notes_to_push)

                only_send_real_voice = bool(self.current_config.get("only_send_real_user_voice", False))
                filtered_non_voice: List[Dict[str, Any]] = []
                if only_send_real_voice:
                    real_voice_notes = [n for n in notes_to_push if is_real_user_voice_note(n)]
                    filtered_non_voice = [n for n in notes_to_push if not is_real_user_voice_note(n)]
                    confirmed_non_voice = [
                        n for n in filtered_non_voice
                        if (not enable_ai_tag)
                        or int(n.get("has_real_user_voice", -1)) == 0
                        or int(n.get("ai_tagged_ts") or 0) > 0
                    ]
                    if confirmed_non_voice:
                        await self._mark_notes_pushed(confirmed_non_voice)
                    notes_to_push = real_voice_notes

                if not notes_to_push:
                    batch_type = "chunk_ongoing" if crawler_is_busy else "chunk_completed"
                    if triggered_by_completion:
                        self.round_dispatched_early = True
                    await crawler_manager.add_system_log(
                        f"🔇 [仅发真实声音] 本批 {len(filtered_non_voice)} 条新帖经校验均无真实用户声音，已跳过发信并标记已处理",
                        "info",
                    )
                    await self._record_history(
                        notes_count=0,
                        email_sent=0,
                        batch_type=batch_type,
                        status="success",
                        message=f"本批 {len(filtered_non_voice)} 条新帖无真实用户声音（已开启仅发真实声音），静默跳过",
                        note_titles="；".join([n.get("title", "") for n in filtered_non_voice[:5]]),
                    )
                    if not crawler_is_busy:
                        self.batch_count = 0
                else:
                    if filtered_non_voice:
                        await crawler_manager.add_system_log(
                            f"🎯 [仅发真实声音] 已过滤 {len(filtered_non_voice)} 条无真实声音帖子，本批仅发送 {len(notes_to_push)} 条真实声音笔记",
                            "info",
                        )
                    await self._send_and_record_batch(
                        notes_to_push=notes_to_push,
                        crawler_is_busy=crawler_is_busy,
                        active_email_window=active_email_window,
                        triggered_by_completion=triggered_by_completion,
                        enable_ai_tag=enable_ai_tag,
                        enable_insurance_check=enable_insurance_check,
                        db_path_obj=db_path_obj,
                        keywords=keywords,
                        email_interval=email_interval,
                    )

            else:
                # 情况 B：到达发信时间点但暂无新数据
                if crawler_is_busy:
                    await crawler_manager.add_system_log(
                        f"⏳ [到达 {now_clock} 巡检点] 爬虫正在后台抓取中，暂无本批新增入库笔记，保持静默",
                        "info"
                    )
                elif active_email_window != crawl_interval and not crawl_due:
                    self.round_dispatched_early = False
                    rem_min = max(1, math.ceil((crawl_interval * 60 - crawl_elapsed) / 60))
                    await crawler_manager.add_system_log(
                        f"💤 [到达 {now_clock} 巡检点] 暂无新帖或待补发笔记，保持静默（爬虫按 {crawl_interval} 分钟安全节奏休眠中，约 {rem_min} 分钟后开启下轮）",
                        "info"
                    )
                elif self.round_dispatched_early:
                    self.round_dispatched_early = False
                    self.batch_count = 0
                    await crawler_manager.add_system_log(
                        f"🔄 [到达{crawl_interval}分钟爬虫窗口] 本轮增量已在抓取完成时提前完成校验与发信，现准时启动新一轮抓取",
                        "info"
                    )
                else:
                    self.batch_count = 0
                    await crawler_manager.add_system_log(
                        f"💤 [到达{crawl_interval}分钟窗口] 巡检完成，暂无新增发布笔记，系统保持静默",
                        "info"
                    )
                    await self._record_history(
                        notes_count=0,
                        email_sent=0,
                        batch_type="chunk_completed",
                        status="success",
                        message="静默巡检完成，无新增发布"
                    )

            # 核心逻辑：仅在爬虫周期窗口到期 (crawl_due) 且爬虫空闲、状态正常时，启动新一轮抓取，保护账号节奏
            if start_next_crawler and crawl_due and not crawler_is_busy and self.status not in ("auth_expired", "cooling_down") and self.is_running:
                self.batch_count = 0
                self._crawler_task = asyncio.create_task(self._run_crawler_worker())

            await self._update_task_db()

    # 兼容单次测试或旧接口调用的 helper
    async def _execute_check_round(self):
        """兼容接口：返回 (success, new_notes, is_auth_error)"""
        return True, [], False

    async def _record_history(
        self,
        notes_count: int,
        email_sent: int,
        batch_type: str = "chunk_ongoing",
        status: str = "success",
        message: str = "",
        note_titles: str = ""
    ):
        """记录流水至 monitor_record"""
        try:
            async with get_session() as session:
                if session:
                    rec = MonitorRecord(
                        task_id=self.active_task_id or 0,
                        run_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        notes_count=notes_count,
                        email_sent=email_sent,
                        batch_type=batch_type,
                        status=status,
                        message=message,
                        note_titles=note_titles
                    )
                    session.add(rec)
                    await session.commit()
        except Exception as e:
            utils.logger.error(f"[MonitorService] Failed to record history: {e}")

    async def _update_task_db(
        self,
        persist_checkpoint: bool = False,
        was_crawling: Optional[bool] = None,
    ):
        """同步最新指标至 monitor_task 表（附带断点恢复所需的检查点信息）"""
        if not self.active_task_id:
            return
        try:
            async with get_session() as session:
                if session:
                    values = dict(
                        status=self.status,
                        is_crawling=1 if self.is_crawling else 0,
                        batch_count=self.batch_count,
                        last_run_time=self.last_run_time,
                        next_run_time=self.next_run_time,
                        total_runs=self.total_runs,
                        total_notes_found=self.total_notes_found,
                        total_emails_sent=self.total_emails_sent,
                        error_message=self.error_message,
                    )
                    if persist_checkpoint or self.current_config:
                        if "receiver_emails" in (self.current_config or {}):
                            values["receiver_emails"] = str(self.current_config.get("receiver_emails") or "")
                        values["extra_config"] = self._build_extra_config_payload(was_crawling=was_crawling)
                    await session.execute(
                        update(MonitorTask)
                        .where(MonitorTask.id == self.active_task_id)
                        .values(**values)
                    )
                    await session.commit()
        except Exception as e:
            utils.logger.error(f"[MonitorService] Failed to update MonitorTask db: {e}")

    async def get_records(self, limit: int = 20) -> List[Dict]:
        """获取监控历史流水"""
        try:
            async with get_session() as session:
                if session:
                    res = await session.execute(
                        select(MonitorRecord)
                        .order_by(MonitorRecord.id.desc())
                        .limit(limit)
                    )
                    recs = res.scalars().all()
                    return [
                        {
                            "id": r.id,
                            "run_time": r.run_time,
                            "notes_count": r.notes_count,
                            "email_sent": bool(r.email_sent),
                            "batch_type": getattr(r, "batch_type", "chunk_ongoing"),
                            "note_titles": r.note_titles,
                            "status": r.status,
                            "message": r.message
                        }
                        for r in recs
                    ]
        except Exception as e:
            utils.logger.error(f"[MonitorService] Failed to fetch records: {e}")
        return []


# 单例全局调度服务
monitor_service = MonitorService()
