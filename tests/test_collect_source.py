# -*- coding: utf-8 -*-
"""采集来源隔离：采集中心 / 主题任务入库的数据，不得被实时监控当成增量发信。"""

import asyncio
import sqlite3
import time

from api.routers.data import get_sqlite_db_path
from api.schemas import CrawlerStartRequest, CrawlerTypeEnum, LoginTypeEnum, PlatformEnum
from api.services.crawler_manager import CrawlerManager
from api.services.monitor_service import MonitorService

KEYWORD = "来源隔离测试"
UID = "u_collect_source_test"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(str(get_sqlite_db_path()))


def _seed_notes() -> int:
    now_ms = int(time.time() * 1000)
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id = ?", (UID,))
        for idx, source in enumerate(("monitor", "", "collection", "topic")):
            conn.execute(
                "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
                "last_modify_ts, source_keyword, quality_tag, is_pushed, collect_source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (f"src_note_{idx}", UID, "作者", f"标题{idx}", "正文",
                 now_ms, now_ms, now_ms, KEYWORD, "real_user", source),
            )
        conn.commit()
    finally:
        conn.close()
    return now_ms


def _cleanup() -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id = ?", (UID,))
        conn.commit()
    finally:
        conn.close()


def test_monitor_candidates_skip_collection_and_topic():
    start_ts = _seed_notes()

    service = MonitorService()
    service.is_running = True
    service.status = "running"
    service.monitor_start_ts = start_ts - 1000
    service.current_config = {"keywords": KEYWORD, "enable_comments": False}

    try:
        notes, *_rest = asyncio.run(service._fetch_candidate_unpushed_notes())
    finally:
        _cleanup()

    sources = {n.get("collect_source", "") for n in notes}
    ids = {n.get("note_id") for n in notes}
    # 监控自己采的 + 历史空值 会进入候选
    assert "src_note_0" in ids
    assert "src_note_1" in ids
    # 采集中心 / 主题任务的数据必须被排除
    assert "src_note_2" not in ids
    assert "src_note_3" not in ids
    assert sources <= {"monitor", ""}


def test_build_command_passes_collect_source():
    manager = CrawlerManager()
    req = CrawlerStartRequest(
        platform=PlatformEnum.XHS,
        login_type=LoginTypeEnum.QRCODE,
        crawler_type=CrawlerTypeEnum.SEARCH,
        keywords="意外险",
        monitor_mode=True,
        collect_source="monitor",
    )
    cmd = manager._build_command(req)
    assert "--collect_source" in cmd
    assert cmd[cmd.index("--collect_source") + 1] == "monitor"

    # 未显式指定时按 monitor_mode 推导
    req2 = CrawlerStartRequest(
        platform=PlatformEnum.XHS,
        login_type=LoginTypeEnum.QRCODE,
        crawler_type=CrawlerTypeEnum.SEARCH,
        keywords="意外险",
        collect_source="topic",
    )
    cmd2 = manager._build_command(req2)
    assert cmd2[cmd2.index("--collect_source") + 1] == "topic"


def test_store_writes_collect_source(monkeypatch):
    """爬虫落库时必须把当前来源写进 xhs_note.collect_source。"""
    import config
    from store.xhs import update_xhs_note

    monkeypatch.setattr(config, "COLLECT_SOURCE", "collection", raising=False)
    now_ms = int(time.time() * 1000)
    item = {
        "note_id": "cs_store_note_1",
        "type": "normal",
        "title": "求推荐百万医疗险，爸妈50多岁怎么买",
        "desc": "想给爸妈买一份医疗险，预算充足，求推荐合适的险种，谢谢大家",
        "time": now_ms,
        "user": {"user_id": "u_cs_store", "nickname": "测试号", "avatar": ""},
        "interact_info": {"liked_count": "1", "collected_count": "0", "comment_count": "0", "share_count": "0"},
        "image_list": [],
        "tag_list": [],
    }
    asyncio.run(update_xhs_note(item))

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT collect_source FROM xhs_note WHERE note_id = ?", ("cs_store_note_1",)
        ).fetchone()
        conn.execute("DELETE FROM xhs_note WHERE note_id = ?", ("cs_store_note_1",))
        conn.commit()
    finally:
        conn.close()

    assert row is not None
    assert row[0] == "collection"


def test_collect_source_is_first_touch_sticky(monkeypatch):
    """采集中心先入库的帖子，被监控重新采到时来源不能被改写成 monitor。"""
    import config
    from store.xhs import update_xhs_note

    now_ms = int(time.time() * 1000)
    item = {
        "note_id": "cs_store_note_2",
        "type": "normal",
        "title": "求推荐百万医疗险，怎么选比较划算",
        "desc": "给爸妈配一份医疗险，预算充足，希望听听大家建议，谢谢",
        "time": now_ms,
        "user": {"user_id": "u_cs_store2", "nickname": "测试号2", "avatar": ""},
        "interact_info": {"liked_count": "1", "collected_count": "0", "comment_count": "0", "share_count": "0"},
        "image_list": [],
        "tag_list": [],
    }

    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE note_id = 'cs_store_note_2'")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(config, "COLLECT_SOURCE", "collection", raising=False)
    asyncio.run(update_xhs_note(item))

    monkeypatch.setattr(config, "COLLECT_SOURCE", "monitor", raising=False)
    asyncio.run(update_xhs_note(item))

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT collect_source FROM xhs_note WHERE note_id = 'cs_store_note_2'"
        ).fetchone()
        conn.execute("DELETE FROM xhs_note WHERE note_id = 'cs_store_note_2'")
        conn.commit()
    finally:
        conn.close()

    assert row is not None
    assert row[0] == "collection"
