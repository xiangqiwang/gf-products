# -*- coding: utf-8 -*-
"""作者保险销售判定：人工标记 / 撤销、口语化昵称规则、轮次结束后核查补位。"""

import asyncio
import sqlite3
import time

from fastapi.testclient import TestClient

from api.main import app
from api.routers.data import get_sqlite_db_path
from tools.local_ai_tagger import (
    classify_sales_keyword_hit,
    has_insurance_homepage_signal,
    load_sales_keyword_config,
    match_obvious_insurance_sales_profile,
)

client = TestClient(app)

MARK_UID = "u_manual_mark_test"
BACKFILL_UID = "u_backfill_test"
BACKFILL_KEYWORD = "人工核查关键词"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(str(get_sqlite_db_path()))


def _cleanup() -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id IN (?, ?)", (MARK_UID, BACKFILL_UID))
        conn.execute("DELETE FROM xhs_creator WHERE user_id IN (?, ?)", (MARK_UID, BACKFILL_UID))
        conn.commit()
    finally:
        conn.close()


def _seed_mark_note() -> int:
    now_ms = int(time.time() * 1000)
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id = ?", (MARK_UID,))
        conn.execute("DELETE FROM xhs_creator WHERE user_id = ?", (MARK_UID,))
        conn.execute(
            "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
            "last_modify_ts, quality_tag, quality_reason, creator_is_insurance_sales, "
            "creator_insurance_reason, ai_tagged_ts, has_real_user_voice) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("manual_mark_note_1", MARK_UID, "测试博主", "测试标题", "测试正文",
             now_ms, now_ms, now_ms, "normal", "", -1, "", 123, 1),
        )
        conn.commit()
    finally:
        conn.close()
    return now_ms


def test_rule_matches_hard_keyword_nickname():
    """硬特征词（机构/身份）零 token 直判；弱特征词不再直判，降级为疑似信号交模型裁决。"""
    # “讲保险”已升级为硬特征：零 token 直判
    hit, reason = match_obvious_insurance_sales_profile(nickname="婷婷饮茶讲保险")
    assert hit is True and "讲保险" in reason
    level, kw = classify_sales_keyword_hit(nickname="婷婷饮茶讲保险")
    assert (level, kw) == ("hard", "讲保险")

    # 机构/身份类硬词仍直判
    hit2, reason2 = match_obvious_insurance_sales_profile(nickname="明亚保险经纪小李")
    assert hit2 is True
    assert ("明亚" in reason2) or ("保险经纪" in reason2)
    level_hard, _ = classify_sales_keyword_hit(nickname="明亚保险经纪小李")
    assert level_hard == "hard"

    # 「理财规划师」按用户要求同为硬特征
    level2, kw2 = classify_sales_keyword_hit(nickname="深圳二胎宝妈理财规划师")
    assert (level2, kw2) == ("hard", "理财规划师")
    hit3, _ = match_obvious_insurance_sales_profile(nickname="深圳二胎宝妈理财规划师")
    assert hit3 is True

    # 「风险管理师」按用户要求已升级为硬特征
    level3, kw3 = classify_sales_keyword_hit(nickname="风险管理师阿May")
    assert (level3, kw3) == ("hard", "风险管理师")
    hit4, _ = match_obvious_insurance_sales_profile(nickname="风险管理师阿May")
    assert hit4 is True


def test_editable_keyword_config_hot_reload(tmp_path, monkeypatch):
    """词表来自可编辑配置文件：写入后按 mtime 热加载，缺失时回退内置默认。"""
    cfg_file = tmp_path / "keywords.json"
    cfg_file.write_text(
        '{"hard_keywords": ["测试机构"], "weak_keywords": ["测试疑似"]}', encoding="utf-8"
    )
    monkeypatch.setenv("XQE_SALES_KEYWORDS_PATH", str(cfg_file))

    from tools import local_ai_tagger

    local_ai_tagger._sales_keyword_config_cache["mtime_ns"] = None
    cfg = load_sales_keyword_config()
    assert cfg["hard"] == ["测试机构"]
    assert classify_sales_keyword_hit(nickname="测试机构专员") == ("hard", "测试机构")
    assert classify_sales_keyword_hit(nickname="测试疑似用户") == ("weak", "测试疑似")

    # 修改文件后无需重启即可生效
    import json as _json

    time.sleep(0.01)
    cfg_file.write_text(
        _json.dumps({"hard_keywords": ["另一家"], "weak_keywords": []}), encoding="utf-8"
    )
    cfg2 = load_sales_keyword_config()
    assert cfg2["hard"] == ["另一家"]
    assert classify_sales_keyword_hit(nickname="测试机构专员") == ("", "")

    # 文件损坏时回退默认词表，不抛异常
    time.sleep(0.01)
    cfg_file.write_text("{ not json", encoding="utf-8")
    fallback = load_sales_keyword_config()
    assert "明亚" in fallback["hard"]

    monkeypatch.delenv("XQE_SALES_KEYWORDS_PATH")


def test_homepage_signal_detects_single_insurance_title():
    """少量作品里只要出现保险内容，也应进入本地模型判定流程。"""
    assert has_insurance_homepage_signal("小明", "还没有简介", ["百万医疗险怎么选"]) is True


def test_manual_mark_creator_as_insurance_sales():
    _seed_mark_note()
    resp = client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "xhs", "user_id": MARK_UID, "nickname": "测试博主", "action": "mark"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["action"] == "mark"

    conn = _connect()
    try:
        note = conn.execute(
            "SELECT creator_is_insurance_sales, quality_tag, quality_reason, ai_tagged_ts, "
            "has_real_user_voice FROM xhs_note WHERE note_id = 'manual_mark_note_1'"
        ).fetchone()
        creator = conn.execute(
            "SELECT is_insurance_sales, insurance_sales_source, insurance_sales_reason "
            "FROM xhs_creator WHERE user_id = ?",
            (MARK_UID,),
        ).fetchone()
    finally:
        conn.close()

    assert note[0] == 1
    assert note[1] == "peer_marketing"
    assert "人工标记" in (note[2] or "")
    # 人工标记不得破坏已有 AI 帖子打标结果
    assert note[3] == 123
    assert note[4] == 1
    assert creator[0] == 1
    assert creator[1] == "manual"
    assert "人工标记" in (creator[2] or "")


def test_manual_unmark_restores_quality_tag():
    _seed_mark_note()
    client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "xhs", "user_id": MARK_UID, "action": "mark"},
    )
    resp = client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "xhs", "user_id": MARK_UID, "action": "unmark"},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is True

    conn = _connect()
    try:
        note = conn.execute(
            "SELECT creator_is_insurance_sales, quality_tag FROM xhs_note "
            "WHERE note_id = 'manual_mark_note_1'"
        ).fetchone()
        creator = conn.execute(
            "SELECT is_insurance_sales, insurance_sales_source FROM xhs_creator WHERE user_id = ?",
            (MARK_UID,),
        ).fetchone()
    finally:
        conn.close()

    assert note[0] == 0
    assert note[1] == "normal"
    assert creator[0] == 0
    assert creator[1] == "manual"


def test_manual_mark_rejects_invalid_payload():
    resp = client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "xhs", "user_id": MARK_UID, "action": "unknown"},
    )
    assert resp.status_code == 400

    resp_no_uid = client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "xhs", "action": "mark"},
    )
    assert resp_no_uid.status_code == 400

    resp_dy = client.post(
        "/api/data/mark_creator_sales",
        json={"platform": "dy", "user_id": MARK_UID, "action": "mark"},
    )
    assert resp_dy.status_code == 400


def test_backfill_creator_verdicts_selects_pending_authors(monkeypatch):
    """轮次结束后的补位应挑出「未核查」作者，且只跑作者核查、带上既有帖子打标结果。"""
    from api.services import monitor_service as monitor_module

    _cleanup()
    now_ms = int(time.time() * 1000)
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
            "last_modify_ts, source_keyword, quality_tag, quality_reason, "
            "creator_is_insurance_sales, ai_tagged_ts, ai_is_marketing, has_real_user_voice) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("backfill_note_1", BACKFILL_UID, "补位博主", "补位标题", "补位正文",
             now_ms, now_ms, now_ms, BACKFILL_KEYWORD, "normal", "", -1, 321, 0, 1),
        )
        conn.commit()
    finally:
        conn.close()

    service = monitor_module.MonitorService()
    service.is_running = True
    service.status = "running"
    service.monitor_start_ts = now_ms - 60_000
    service.current_config = {
        "enable_insurance_sales_check": True,
        "keywords": BACKFILL_KEYWORD,
    }

    captured = {}

    async def fake_apply(notes, **kwargs):
        captured["notes"] = notes
        captured["kwargs"] = kwargs
        return notes

    async def fake_log(_msg, _level="info"):
        return None

    monkeypatch.setattr(service, "_apply_ai_tagging_and_sort", fake_apply)
    monkeypatch.setattr(monitor_module.crawler_manager, "add_system_log", fake_log)

    try:
        asyncio.run(service._backfill_creator_verdicts())
    finally:
        _cleanup()

    assert captured.get("notes"), "补位没有挑出任何待核查记录"
    assert captured["kwargs"]["enable_post_tag"] is False
    assert captured["kwargs"]["enable_insurance_sales_check"] is True
    target = next(n for n in captured["notes"] if n["note_id"] == "backfill_note_1")
    assert target["creator_is_insurance_sales"] == -1
    # 既有帖子打标结果必须原样带回，避免持久化时被覆盖
    assert target["ai_tagged_ts"] == 321
    assert target["has_real_user_voice"] == 1
    assert BACKFILL_UID in service._creator_backfill_attempted_uids


def test_backfill_creator_verdicts_noop_when_switch_off(monkeypatch):
    from api.services import monitor_service as monitor_module

    service = monitor_module.MonitorService()
    service.is_running = True
    service.status = "running"
    service.current_config = {"enable_insurance_sales_check": False, "keywords": BACKFILL_KEYWORD}

    called = {"hit": False}

    async def fake_apply(notes, **kwargs):  # pragma: no cover - should never run
        called["hit"] = True
        return notes

    monkeypatch.setattr(service, "_apply_ai_tagging_and_sort", fake_apply)
    asyncio.run(service._backfill_creator_verdicts())
    assert called["hit"] is False


def test_crawler_respects_manual_mark_even_when_cache_expired():
    """人工标记必须压过规则与模型：即便缓存时间早已超过 TTL，也不再发起主页请求重新判定。"""
    from unittest.mock import AsyncMock, MagicMock, patch

    import config
    from media_platform.xhs.core import XiaoHongShuCrawler

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_creator_info = AsyncMock()
    crawler.xhs_client.get_notes_by_creator = AsyncMock()

    old_flag = getattr(config, "ENABLE_INSURANCE_SALES_CHECK", False)
    config.ENABLE_INSURANCE_SALES_CHECK = True
    try:
        manual_row = {
            "user_id": "u_human_marked",
            "nickname": "普通人",
            "is_insurance_sales": 0,
            "insurance_sales_reason": "人工标记：运营确认为非保险销售（撤销自动判定）",
            "insurance_sales_source": "manual",
            # 远超 7 天非销售 TTL
            "insurance_checked_ts": int(time.time() * 1000) - 400 * 24 * 3600 * 1000,
            "recent_note_titles": "[]",
        }
        note = {
            "note_id": "manual_1",
            "title": "今天天气不错",
            "desc": "随便记录一下",
            "user": {"user_id": "u_human_marked", "nickname": "普通人"},
        }
        with patch(
            "media_platform.xhs.core.xhs_store.get_cached_creator_insurance_profile",
            new_callable=AsyncMock,
            return_value=manual_row,
        ):
            asyncio.run(crawler._enrich_note_creator_insurance_profile(note))

        assert note["creator_is_insurance_sales"] == 0
        assert "人工标记" in note["creator_insurance_reason"]
        assert not crawler.xhs_client.get_creator_info.called
        assert not crawler.xhs_client.get_notes_by_creator.called
    finally:
        config.ENABLE_INSURANCE_SALES_CHECK = old_flag
