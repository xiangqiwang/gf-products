# -*- coding: utf-8 -*-
"""Regression tests for crash-audit fixes across crawler, storage, monitor, and signing."""

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import config
from database.db_session import get_session
from database.models import XhsNote, XhsNoteComment, XhsNoteMetaCache
from sqlalchemy import delete, select


@pytest.mark.asyncio
async def test_process_log_line_ignores_data_payloads_and_hex_300012():
    """Scraped content dumps and hex IDs containing 300012 must not false-trigger risk/auth."""
    from api.services.crawler_manager import CrawlerManager

    cm = CrawlerManager()
    cm._current_log_file = None
    cm._monitor_log_file = None

    # 1. Data payloads & hex ID containing 300012
    await cm._process_log_line(
        "[store.xhs.update_xhs_note_comment] xhs note comment:"
        "{'comment_id': '6937300012abcd1234', 'content': 'HTTP 461 触发安全验证 未登录 请扫码'}"
    )
    await cm._process_log_line(
        "[store.xhs.update_xhs_note] xhs note: {'desc': '遇到请求过于频繁 HTTP 461 AuthExpiredError'}"
    )
    await cm._process_log_line("🤖 [AI打标] reasoning mentions 未登录 / HTTP 461 / 300012")
    await cm._process_log_line("Normal trace id 6937300012abcd should not trigger")

    assert cm.risk_controlled is False
    assert cm.auth_expired is False
    assert cm.has_error is False

    # 2. Genuine boundary-matched 300012 error triggers risk_controlled
    await cm._process_log_line("[XiaoHongShuClient.request] API 异常 code=300012, URL=https://edith.xiaohongshu.com")
    assert cm.risk_controlled is True


@pytest.mark.asyncio
async def test_run_crawler_worker_awaits_read_task_before_branching():
    """Monitor worker must wait for _read_task to finish draining stdout before inspecting flags."""
    from api.services.monitor_service import monitor_service

    old_state = (
        monitor_service.is_running,
        monitor_service.status,
        monitor_service.is_crawling,
        dict(monitor_service.current_config),
        monitor_service.current_round,
    )
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.current_round = 1
    monitor_service.current_config = {
        "keywords": "意外险",
        "interval_minutes": 60,
        "max_notes_count": 10,
    }

    with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch.object(monitor_service, "_handle_risk_controlled", new_callable=AsyncMock) as mock_risk, \
         patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock):
        mock_proc = MagicMock()
        # Process exits immediately with code 0
        mock_proc.poll.return_value = 0
        mock_cm.process = mock_proc
        mock_cm.risk_controlled = False
        mock_cm.auth_expired = False
        mock_cm.has_error = False
        mock_cm.status = "running"
        mock_cm.total_collected = 0
        mock_cm.add_system_log = AsyncMock()
        mock_cm.start = AsyncMock(return_value=True)

        async def delayed_stdout_drain():
            await asyncio.sleep(0.05)
            mock_cm.risk_controlled = True
            mock_cm.verify_type = "slider"
            mock_cm.status = "stopped"

        read_task = asyncio.create_task(delayed_stdout_drain())
        mock_cm._read_task = read_task

        try:
            res = await monitor_service._run_crawler_worker(round_deadline_ts=time.time() + 60)
            assert res["outcome"] == "risk_controlled"
            assert mock_risk.called
        finally:
            if not read_task.done():
                read_task.cancel()
            (
                monitor_service.is_running,
                monitor_service.status,
                monitor_service.is_crawling,
                monitor_service.current_config,
                monitor_service.current_round,
            ) = old_state


@pytest.mark.asyncio
async def test_xhs_search_splits_chinese_commas_and_resume_restarts_timer():
    """XHS search handles Chinese commas, and resume_after_login restarts stopped _timer_task."""
    from media_platform.xhs.core import XiaoHongShuCrawler
    from api.services.monitor_service import monitor_service

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_note_by_keyword = AsyncMock(return_value={"has_more": False, "items": []})
    crawler.batch_get_note_comments = AsyncMock()

    old_kw = config.KEYWORDS
    old_sort = config.SEARCH_SORT_TYPE
    old_max = config.CRAWLER_MAX_NOTES_COUNT
    try:
        config.KEYWORDS = "车险，医疗险,重疾险"
        config.SEARCH_SORT_TYPE = "latest"
        config.CRAWLER_MAX_NOTES_COUNT = 5
        with patch("asyncio.sleep", new_callable=AsyncMock):
            await crawler.search()
        seen_keywords = [c.kwargs["keyword"] for c in crawler.xhs_client.get_note_by_keyword.call_args_list]
        assert seen_keywords == ["车险", "医疗险", "重疾险"]
    finally:
        config.KEYWORDS = old_kw
        config.SEARCH_SORT_TYPE = old_sort
        config.CRAWLER_MAX_NOTES_COUNT = old_max

    old_m_state = (
        monitor_service.is_running,
        monitor_service.status,
        monitor_service.is_crawling,
        monitor_service._timer_task,
        monitor_service._crawler_task,
        monitor_service.next_run_time,
        dict(monitor_service.current_config),
        monitor_service.active_task_id,
    )
    monitor_service.is_running = True
    monitor_service.status = "auth_expired"
    monitor_service.is_crawling = False
    monitor_service._timer_task = None
    monitor_service._crawler_task = None
    monitor_service.next_run_time = ""
    monitor_service.active_task_id = None
    monitor_service.current_config = {"interval_minutes": 60, "email_interval_minutes": 60}

    try:
        with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock), \
             patch.object(monitor_service, "_timer_dispatch_loop", new_callable=AsyncMock), \
             patch.object(monitor_service, "_crawler_scheduler_loop", new_callable=AsyncMock):
            mock_cm.add_system_log = AsyncMock()
            res = await monitor_service.resume_after_login()
            assert res["success"] is True
            assert monitor_service.status == "running"
            assert monitor_service._timer_task is not None
            await asyncio.sleep(0)
    finally:
        await monitor_service._cancel_and_await_tasks()
        (
            monitor_service.is_running,
            monitor_service.status,
            monitor_service.is_crawling,
            monitor_service._timer_task,
            monitor_service._crawler_task,
            monitor_service.next_run_time,
            monitor_service.current_config,
            monitor_service.active_task_id,
        ) = old_m_state


@pytest.mark.asyncio
async def test_xhs_store_concurrent_meta_cache_and_unpushed_duplicate_guard():
    """Concurrent meta cache saves must not collide, and unpushed notes must never get '[重复]'."""
    from store.xhs import (
        batch_update_xhs_note_comments,
        get_note_date_cache_batch,
        save_note_date_cache,
    )
    from store.xhs._store_impl import XhsDbStoreImplement

    note_id = "audit_unpushed_note_001"
    meta_ids = ["audit_concurrent_001", "audit_concurrent_002"]

    old_opt = config.SAVE_DATA_OPTION
    config.SAVE_DATA_OPTION = "sqlite"
    try:
        async with get_session() as sess:
            await sess.execute(delete(XhsNoteComment).where(XhsNoteComment.note_id == note_id))
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == note_id))
            await sess.execute(delete(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id.in_(meta_ids)))

        # 1. Concurrent meta cache writes on same & distinct IDs
        ts_ms = 1764656100000
        await asyncio.gather(
            save_note_date_cache(meta_ids[0], ts_ms, "车险"),
            save_note_date_cache(meta_ids[0], ts_ms, "医疗险"),
            save_note_date_cache(meta_ids[1], ts_ms, "车险"),
        )
        cached = await get_note_date_cache_batch(meta_ids)
        assert set(cached.keys()) == set(meta_ids)

        # 2. Unpushed note update preserves clean title; pushed note gets "[重复]"
        store = XhsDbStoreImplement()
        base_item = {
            "note_id": note_id,
            "type": "normal",
            "title": "求推荐靠谱重疾险",
            "desc": "预算有限怎么选",
            "time": ts_ms,
            "last_update_time": ts_ms,
            "user_id": "u_audit",
            "nickname": "小王",
            "liked_count": "3",
            "collected_count": "1",
            "comment_count": "2",
            "share_count": "0",
            "image_list": "",
            "tag_list": "重疾险",
            "note_url": f"https://www.xiaohongshu.com/explore/{note_id}",
            "source_keyword": "重疾险",
        }
        await store.store_content(base_item)
        # Re-crawl while still unpushed (is_pushed == 0)
        await store.store_content({**base_item, "liked_count": "15"})

        async with get_session() as sess:
            row = (await sess.execute(select(XhsNote).where(XhsNote.note_id == note_id))).scalar_one()
            assert row.title == "求推荐靠谱重疾险"
            assert not row.title.startswith("[重复]")
            row.is_pushed = 1

        # Re-crawl after push (is_pushed == 1)
        await store.store_content({**base_item, "liked_count": "20"})
        async with get_session() as sess:
            row2 = (await sess.execute(select(XhsNote).where(XhsNote.note_id == note_id))).scalar_one()
            assert row2.title == "[重复] 求推荐靠谱重疾险"

        # 3. Multi-page comment batching merges rather than wipes prior comments
        await batch_update_xhs_note_comments(
            note_id,
            [{"id": "ac_1", "content": "第一页评论", "user_info": {"user_id": "u1", "nickname": "甲"}}],
            is_sub_comment=False,
        )
        await batch_update_xhs_note_comments(
            note_id,
            [{"id": "ac_2", "content": "第二页评论", "user_info": {"user_id": "u2", "nickname": "乙"}}],
            is_sub_comment=False,
        )
        async with get_session() as sess:
            row3 = (await sess.execute(select(XhsNote).where(XhsNote.note_id == note_id))).scalar_one()
            assert "第一页评论" in row3.comments
            assert "第二页评论" in row3.comments
    finally:
        async with get_session() as sess:
            await sess.execute(delete(XhsNoteComment).where(XhsNoteComment.note_id == note_id))
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == note_id))
            await sess.execute(delete(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id.in_(meta_ids)))
        config.SAVE_DATA_OPTION = old_opt


@pytest.mark.asyncio
async def test_playwright_sign_preserves_a1_and_client_handles_null_selfinfo_result():
    """Malformed cookies preserve a1 & Mac s0=3; -104 with result:null raises AuthExpiredError cleanly."""
    from xhshow.utils.encoder import Base64Encoder
    from media_platform.xhs.client import XiaoHongShuClient
    from media_platform.xhs.exception import AuthExpiredError
    from media_platform.xhs.playwright_sign import XhsSignContext

    ctx = XhsSignContext(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/158.0.0.0 Safari/537.36",
        platform_hint='"macOS"',
        browser_b1="fake_b1_val",
    )
    # Unquoted JSON cookie before a1 breaks stdlib SimpleCookie; manual parser keeps a1
    dirty_cookie = 'bad_pref={"k": 1, "x": "a"}; a1=' + ("z" * 52) + '; web_session=0400xyz'
    signs = ctx.sign(uri="/api/sns/web/v1/feed", data={"source_note_id": "n1"}, cookie_str=dirty_cookie, method="POST")
    enc = Base64Encoder(ctx.config)
    xsc_json = json.loads(enc.decode(signs["x-s-common"]))
    assert xsc_json["x5"] == ("z" * 52)
    assert xsc_json["s0"] == 3

    client = XiaoHongShuClient(
        headers={"User-Agent": "Mozilla/5.0", "Cookie": dirty_cookie},
        playwright_page=MagicMock(),
        cookie_dict={"a1": "z" * 52, "web_session": "0300guest"},
    )
    client.query_self = AsyncMock(return_value={"code": -104, "success": False, "data": {"guest": True, "result": None}})

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.headers = {}
    mock_resp.text = '{"code": -104, "success": false, "msg": "无登录信息"}'
    mock_resp.json.return_value = {"code": -104, "success": False, "msg": "无登录信息"}

    mock_http_client = AsyncMock()
    mock_http_client.request = AsyncMock(return_value=mock_resp)
    mock_ctx_mgr = AsyncMock()
    mock_ctx_mgr.__aenter__.return_value = mock_http_client
    mock_ctx_mgr.__aexit__.return_value = None

    with patch("media_platform.xhs.client.make_async_client", return_value=mock_ctx_mgr):
        with pytest.raises(AuthExpiredError):
            await client.post("/api/sns/web/v1/feed", {"source_note_id": "n1"})
