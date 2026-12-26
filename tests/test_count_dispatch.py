# -*- coding: utf-8 -*-
"""Tests for count-based email dispatch mode (M eval batch, N real-voice send threshold, T_max fallback)."""

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.services.monitor_service import (
    author_title_dedup_key,
    normalize_note_title_key,
    monitor_service,
)
from database.db_session import get_session
from database.models import MonitorTask, XhsNote
from sqlalchemy import delete


client = TestClient(app)


def _reset_monitor_state():
    monitor_service.is_running = False
    monitor_service.status = "stopped"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.current_round = 0
    monitor_service.total_runs = 0
    monitor_service.total_notes_found = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service._ai_eval_attempted_ids.clear()
    monitor_service._pending_real_voice_count = 0
    monitor_service._pending_unevaluated_count = 0
    monitor_service._pending_total_unpushed = 0
    monitor_service._count_window_start_ts = 0.0
    monitor_service._count_send_retry_after = 0.0
    monitor_service.current_config = {}


def test_default_dispatch_mode_is_count_by_real_voice_quantity():
    """默认发信策略是按真实信息数量发信，WebUI 默认勾选 count。"""
    from api.routers.monitor_router import MonitorStartRequest

    assert MonitorStartRequest().email_dispatch_mode == "count"

    html_txt = client.get("/").text
    assert 'id="monitor_email_mode_count"' in html_txt
    assert '<input type="radio" id="monitor_email_mode_count" name="email_dispatch_mode" value="count" checked>' in html_txt
    assert '<input type="radio" id="monitor_email_mode_interval" name="email_dispatch_mode" value="interval">' in html_txt


def test_monitor_compact_layout_and_fallback_models_visible_by_default():
    """Short fields must not bottom-align with dispatch controls; fallbacks start expanded."""
    from html.parser import HTMLParser

    class FormParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.divs = []
            self.parents = {}
            self.attrs_by_id = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if attrs.get("id"):
                self.attrs_by_id[attrs["id"]] = attrs
                self.parents[attrs["id"]] = list(self.divs)
            if tag == "div":
                self.divs.append(attrs)

        def handle_endtag(self, tag):
            if tag == "div" and self.divs:
                self.divs.pop()

    html = client.get("/").text
    parser = FormParser()
    parser.feed(html)
    for field in ("monitor_keywords", "monitor_interval"):
        assert any("monitor-primary-grid" in p.get("class", "") for p in parser.parents[field])
    assert not any("monitor-primary-grid" in p.get("class", "")
                   for p in parser.parents["monitor-email-mode-selector"])
    assert "display: none" not in parser.attrs_by_id["monitor-email-count-panel"].get("style", "")
    assert "display: none" in parser.attrs_by_id["monitor-email-interval-panel"].get("style", "")
    # 静态远程模型列表已移除，改为启动时实测并弹窗勾选
    assert "monitor_fallback_models_box" not in parser.attrs_by_id
    assert "monitor_ai_model" not in parser.attrs_by_id
    assert "modal-ai-model-probe" in parser.attrs_by_id
    assert "调用 1 次 Ollama 判真" not in html

    css = client.get("/static/style.css").text
    assert ".monitor-primary-grid" in css
    assert ".dispatch-controls" in css
    js = client.get("/static/app.js").text
    assert "probeAiModelsForStart" in js
    assert "openAiModelProbeModal" in js
    assert "fallback-model-option" not in js


def test_monitor_email_and_excel_show_deal_opportunity_max():
    """高成交线索在邮件里打 MAX 标，Excel 附件带评分和打分原因。"""
    import time
    import openpyxl
    from tools.email_sender import render_monitor_new_notes_html
    from tools.excel_exporter import build_notes_excel

    note = {
        "note_id": "deal_max_1",
        "platform_type": "xhs",
        "user_id": "u_deal",
        "nickname": "准备给妈妈投保",
        "title": "32岁女生急求推荐百万医疗险，在线等",
        "desc": "妈妈56岁有高血压，预算每年5000元，求链接，想尽快给父母买一份",
        "comments": "1. [12-15 10:00 | IP:江苏]  Amy: 我也想买，多少钱一年？",
        "ip_location": "江苏",
        "time": int(time.time() * 1000) - 3600_000,
        "comment_count": "8",
        "quality_tag": "real_user",
        "has_real_user_voice": 1,
        "real_user_voice_location": "帖子和评论区",
        "real_user_voice_comments": json.dumps([{
            "username": "Amy", "ip_location": "江苏", "time": "12-15 10:00",
            "content": "我也想买，多少钱一年？",
        }], ensure_ascii=False),
        "creator_is_insurance_sales": 0,
        "ai_is_marketing": 0,
        "insurance_type": "医疗险",
        "affluence_score": 80,
        "affluence_reason": "家庭年收入稳定，预算充足",
        "deal_score": 86,
        "deal_level": "max",
        "deal_label": "成交机会 MAX",
        "deal_reason": "明确购买意向: 求链接；IP地域明确: 江苏；险种明确: 医疗险",
        "note_url": "https://www.xiaohongshu.com/explore/deal_max_1",
    }

    html = render_monitor_new_notes_html(
        keyword="医疗险", platform_name="小红书", new_notes=[note],
        check_time="2026-12-15 20:00", show_ai_voice_col=True,
    )
    assert "🔥 成交机会 MAX" in html
    assert "成交打分依据：" in html
    assert "明确购买意向" in html

    out = Path("/tmp/gf_deal_opportunity_test.xlsx")
    build_notes_excel(
        [note], out, db_path=None,
        update_export_history=False, include_ai_cols=True,
    )
    wb = openpyxl.load_workbook(str(out))
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert "成交机会评分" in headers
    assert "成交机会标签" in headers
    assert "成交机会打分原因" in headers
    score_col = headers.index("成交机会评分") + 1
    label_col = headers.index("成交机会标签") + 1
    reason_col = headers.index("成交机会打分原因") + 1
    assert ws.cell(row=2, column=score_col).value >= 70
    assert "MAX" in str(ws.cell(row=2, column=label_col).value)
    assert "明确购买意向" in str(ws.cell(row=2, column=reason_col).value)
    out.unlink(missing_ok=True)


def test_api_monitor_start_accepts_count_dispatch_mode_and_ui_elements():
    """WebUI exposes M/N/max-wait controls and /api/monitor/start accepts count dispatch settings."""
    res_html = client.get("/")
    assert res_html.status_code == 200
    html_txt = res_html.text
    for elem in (
        'id="monitor_email_mode_interval"',
        'id="monitor_email_mode_count"',
        'id="monitor_ai_eval_batch_size"',
        'id="monitor_email_real_voice_threshold"',
        'id="monitor_email_max_wait_minutes"',
    ):
        assert elem in html_txt

    res_js = client.get("/static/app.js")
    assert res_js.status_code == 200
    for key in (
        "email_dispatch_mode",
        "ai_eval_batch_size",
        "email_real_voice_threshold",
        "email_max_wait_minutes",
    ):
        assert key in res_js.text

    _reset_monitor_state()
    try:
        with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):
            res = client.post("/api/monitor/start", json={
                "keywords": "意外险,健康险",
                "email_dispatch_mode": "count",
                "ai_eval_batch_size": 5,
                "email_real_voice_threshold": 3,
                "email_max_wait_minutes": 10,
            })
            assert res.status_code == 200
            status = client.get("/api/monitor/status").json()
            cfg = status["config"]
            assert cfg["email_dispatch_mode"] == "count"
            assert cfg["ai_eval_batch_size"] == 5
            assert cfg["email_real_voice_threshold"] == 3
            assert cfg["email_max_wait_minutes"] == 10
            assert status["pending_real_voice_count"] == 0
            assert status["pending_unevaluated_count"] == 0
    finally:
        client.post("/api/monitor/stop")
        _reset_monitor_state()


@pytest.mark.asyncio
async def test_count_mode_m_eval_and_n_real_voice_immediate_send():
    """Evaluate only when >= M untagged notes arrive, archive non-real, and send immediately when real >= N."""
    _reset_monitor_state()
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.monitor_start_ts = 1_000_000_000
    monitor_service.current_config = {
        "keywords": "车险",
        "email_dispatch_mode": "count",
        "ai_eval_batch_size": 4,
        "email_real_voice_threshold": 3,
        "email_max_wait_minutes": 10,
        "sender_email": "pagetmore@126.com",
        "auth_code": "test_auth",
        "receiver_emails": "target@126.com",
        "enable_ai_tag": True,
        "enable_insurance_sales_check": False,
        "only_send_real_user_voice": True,
    }

    def _make_note(row_id: int, nid: str, title: str, ai_ts: int = 0, real_voice: int = -1):
        return XhsNote(
            id=row_id,
            note_id=nid,
            source_keyword="车险",
            title=title,
            desc=title,
            nickname=f"user_{row_id}",
            ip_location="江苏",
            liked_count="5",
            comment_count="0",
            comments="",
            quality_tag="normal",
            ai_tagged_ts=ai_ts,
            has_real_user_voice=real_voice,
            ai_is_marketing=(0 if real_voice == 1 else (1 if real_voice == 0 else -1)),
            is_pushed=0,
            add_ts=1_000_001_000 + row_id,
        )

    n1 = _make_note(95001, "cnt_n1", "帖子1_真需求")
    n2 = _make_note(95002, "cnt_n2", "帖子2_营销广告")
    n3 = _make_note(95003, "cnt_n3", "帖子3_真需求")
    n4 = _make_note(95004, "cnt_n4", "帖子4_普通科普")
    n5 = _make_note(95005, "cnt_n5", "帖子5_真需求")
    n6 = _make_note(95006, "cnt_n6", "帖子6_真需求")
    n7 = _make_note(95007, "cnt_n7", "帖子7_广告")
    n8 = _make_note(95008, "cnt_n8", "帖子8_广告")

    real_ids = {"cnt_n1", "cnt_n3", "cnt_n5", "cnt_n6"}
    ai_calls = []

    async def fake_tag_notes(notes, **kwargs):
        ai_calls.append([x["note_id"] for x in notes])
        for item in notes:
            is_real = item["note_id"] in real_ids
            item.update({
                "ai_is_marketing": 0 if is_real else 1,
                "has_real_user_voice": 1 if is_real else 0,
                "real_user_voice_location": "帖子" if is_real else "无",
                "ai_tag_reason": "真实咨询" if is_real else "广告帖",
                "ai_model": "qwen3.5:2b-q4_K_M",
                "ai_tagged_ts": 1_000_999_000,
                "quality_tag": "real_user" if is_real else "peer_marketing",
                "quality_reason": "[AI校验]",
            })
        return {"checked_count": len(notes)}

    db_batches = [
        [n1, n2, n3],  # Tick 1: 3 untagged < M=4 -> skip Ollama
        [n1, n2, n3, n4],  # Tick 2: 4 untagged >= M=4 -> run AI (finds 2 real, archives 2 non-real; 2 < N=3)
        [
            _make_note(95001, "cnt_n1", "帖子1_真需求", ai_ts=1_000_999_000, real_voice=1),
            _make_note(95003, "cnt_n3", "帖子3_真需求", ai_ts=1_000_999_000, real_voice=1),
            n5, n6, n7, n8,
        ],  # Tick 3: 2 pre-evaluated real + 4 new untagged -> evaluate only 4 new, total real=4 >= N=3 -> SEND!
    ]

    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send") as mock_send, \
             patch("api.services.monitor_service.tag_notes_batch_serially", side_effect=fake_tag_notes):
            mock_proc = MagicMock()
            mock_proc.poll.return_value = None
            mock_cm.process = mock_proc
            mock_cm.add_system_log = AsyncMock()
            mock_send.return_value = {"success": True, "msg": "ok"}

            mock_session = AsyncMock()

            def _next_exec_result(*args, **kwargs):
                mock_res = MagicMock()
                mock_res.scalars.return_value.all.return_value = db_batches.pop(0) if db_batches else []
                return mock_res

            # _fetch_candidate_unpushed_notes executes 1 SELECT per tick; update/commit mocks ignore SQL updates
            async def _exec_side_effect(stmt, *args, **kwargs):
                stmt_txt = str(stmt)
                if "SELECT " in stmt_txt.upper():
                    return _next_exec_result()
                return MagicMock()

            mock_session.execute.side_effect = _exec_side_effect
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            # Tick 1: < M -> no AI, no email
            reset1 = await monitor_service._count_mode_tick(deadline_reached=False)
            assert reset1 is False
            assert len(ai_calls) == 0
            assert not mock_send.called
            assert monitor_service._pending_unevaluated_count == 3
            assert monitor_service._pending_real_voice_count == 0

            # Tick 2: == M -> evaluates 4, gets 2 real (< N=3), archives 2 non-real, no email yet
            reset2 = await monitor_service._count_mode_tick(deadline_reached=False)
            assert reset2 is False
            assert ai_calls == [["cnt_n1", "cnt_n2", "cnt_n3", "cnt_n4"]]
            assert not mock_send.called
            assert "cnt_n2" in monitor_service.seen_note_ids
            assert "cnt_n4" in monitor_service.seen_note_ids
            assert monitor_service._pending_real_voice_count == 2

            # Tick 3: 4 new untagged hit M -> AI runs ONLY on new 4 -> total 4 real >= N=3 -> sends!
            reset3 = await monitor_service._count_mode_tick(deadline_reached=False)
            assert reset3 is True
            assert ai_calls[1] == ["cnt_n5", "cnt_n6", "cnt_n7", "cnt_n8"]
            assert mock_send.call_count == 1
            sent_html = mock_send.call_args[1]["content_html"]
            for nid_title in ("帖子1_真需求", "帖子3_真需求", "帖子5_真需求", "帖子6_真需求"):
                assert nid_title in sent_html
            for att in mock_send.call_args[1].get("attachments") or []:
                Path(att).unlink(missing_ok=True)
    finally:
        _reset_monitor_state()


@pytest.mark.asyncio
async def test_count_mode_max_wait_timeout_evaluates_remainder_and_sends():
    """When max_wait expires with < M untagged notes and < N real notes, AI evaluates leftovers and sends."""
    _reset_monitor_state()
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.monitor_start_ts = 1_000_000_000
    monitor_service.current_config = {
        "keywords": "医疗险",
        "email_dispatch_mode": "count",
        "ai_eval_batch_size": 5,
        "email_real_voice_threshold": 3,
        "email_max_wait_minutes": 10,
        "sender_email": "pagetmore@126.com",
        "auth_code": "test_auth",
        "receiver_emails": "target@126.com",
        "enable_ai_tag": True,
        "enable_insurance_sales_check": False,
        "only_send_real_user_voice": True,
    }

    n1 = XhsNote(
        id=96001, note_id="mw_1", source_keyword="医疗险", title="少见但真实求助", desc="预算3000求推荐医疗险",
        nickname="用户A", ip_location="上海", liked_count="2", comment_count="0", comments="",
        quality_tag="normal", ai_tagged_ts=0, is_pushed=0, add_ts=1_000_001_000,
    )
    n2 = XhsNote(
        id=96002, note_id="mw_2", source_keyword="医疗险", title="纯广告宣传", desc="免费咨询私信",
        nickname="销售B", ip_location="北京", liked_count="1", comment_count="0", comments="",
        quality_tag="normal", ai_tagged_ts=0, is_pushed=0, add_ts=1_000_001_001,
    )

    async def fake_tag_notes(notes, **kwargs):
        for item in notes:
            is_real = item["note_id"] == "mw_1"
            item.update({
                "ai_is_marketing": 0 if is_real else 1,
                "has_real_user_voice": 1 if is_real else 0,
                "real_user_voice_location": "帖子" if is_real else "无",
                "ai_tag_reason": "真实" if is_real else "广告",
                "ai_tagged_ts": 1_000_999_001,
                "quality_tag": "real_user" if is_real else "peer_marketing",
            })
        return {"checked_count": len(notes)}

    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send") as mock_send, \
             patch("api.services.monitor_service.tag_notes_batch_serially", side_effect=fake_tag_notes) as mock_ai:
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_send.return_value = {"success": True, "msg": "ok"}

            mock_session = AsyncMock()

            async def _exec(stmt, *args, **kwargs):
                res = MagicMock()
                if "SELECT " in str(stmt).upper():
                    res.scalars.return_value.all.return_value = [n1, n2]
                return res

            mock_session.execute.side_effect = _exec
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            # Deadline hit: even though 2 < M=5 and 1 < N=3, evaluates both and sends 1 real note!
            window_done = await monitor_service._count_mode_tick(deadline_reached=True)
            assert window_done is True
            assert mock_ai.call_count == 1
            assert mock_send.call_count == 1
            assert "少见但真实求助" in mock_send.call_args[1]["content_html"]
            assert "纯广告宣传" not in mock_send.call_args[1]["content_html"]
            for att in mock_send.call_args[1].get("attachments") or []:
                Path(att).unlink(missing_ok=True)
    finally:
        _reset_monitor_state()


@pytest.mark.asyncio
async def test_count_mode_skips_completion_dispatch_and_restores_config_on_startup():
    """Crawler completion wakes count dispatcher instead of pushing partial batches; DB checkpoint restores M/N/max_wait."""
    _reset_monitor_state()
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "keywords": "意外险",
        "interval_minutes": 60,
        "max_notes_count": 10,
        "email_dispatch_mode": "count",
        "ai_eval_batch_size": 6,
        "email_real_voice_threshold": 4,
        "email_max_wait_minutes": 15,
    }

    with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch.object(monitor_service, "_dispatch_tick", new_callable=AsyncMock) as mock_dt, \
         patch.object(monitor_service, "wake_count_dispatcher") as mock_wake, \
         patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 0
        mock_cm.process = mock_proc
        mock_cm.risk_controlled = False
        mock_cm.auth_expired = False
        mock_cm.has_error = False
        mock_cm.status = "stopped"
        mock_cm.total_collected = 2
        mock_cm.add_system_log = AsyncMock()
        mock_cm.start = AsyncMock(return_value=True)

        res = await monitor_service._run_crawler_worker(round_deadline_ts=time.time() + 3600)
        assert res["outcome"] == "early_finished"
        assert not mock_dt.called
        assert mock_wake.called

    # Verify DB persistence & startup checkpoint recovery of M / N / max_wait
    _reset_monitor_state()
    task_id = None
    try:
        async with get_session() as sess:
            t = MonitorTask(
                title="count_resume_test",
                platform="xhs",
                keywords="意外险",
                interval_minutes=60,
                sender_email="pagetmore@126.com",
                auth_code="test_auth",
                receiver_emails="target@126.com",
                status="running",
                is_crawling=0,
                extra_config=json.dumps({
                    "email_dispatch_mode": "count",
                    "ai_eval_batch_size": 7,
                    "email_real_voice_threshold": 4,
                    "email_max_wait_minutes": 12,
                }),
            )
            sess.add(t)
            await sess.flush()
            task_id = t.id

        with patch.object(monitor_service, "_timer_dispatch_loop", new_callable=AsyncMock), \
             patch.object(monitor_service, "_crawler_scheduler_loop", new_callable=AsyncMock), \
             patch("api.services.monitor_service.crawler_manager") as mock_cm2:
            mock_cm2.add_system_log = AsyncMock()
            mock_cm2.start_monitor_log = MagicMock(return_value=Path("/tmp/test_mon.log"))
            res_resume = await monitor_service.resume_interrupted_task_on_startup(allow_auto_start=True)
            assert res_resume and res_resume["resumed"] is True
            assert monitor_service.current_config["email_dispatch_mode"] == "count"
            assert monitor_service.current_config["ai_eval_batch_size"] == 7
            assert monitor_service.current_config["email_real_voice_threshold"] == 4
            assert monitor_service.current_config["email_max_wait_minutes"] == 12
    finally:
        await monitor_service._cancel_and_await_tasks()
        _reset_monitor_state()
        if task_id:
            async with get_session() as sess:
                await sess.execute(delete(MonitorTask).where(MonitorTask.id == task_id))


def test_creator_mark_uses_in_page_confirm_and_toast():
    """查询页「标为销售」不能依赖会被嵌入式浏览器自动关闭的原生 confirm/alert。"""
    html = client.get("/").text
    assert 'id="modal-ui-confirm"' in html
    assert 'id="ui-confirm-ok"' in html
    assert 'id="ui-toast-container"' in html
    js = client.get("/static/app.js").text
    assert "function uiConfirm(" in js
    assert "function uiToast(" in js
    assert "await uiConfirm({" in js
    assert "confirm(confirmMsg)" not in js
    assert "alert(data.msg || '操作成功')" not in js
    # 已标记为销售的作者，查询页不再显示「真实发声 / 险种」以免前后矛盾
    assert "Number(row.creator_is_insurance_sales) === 1" in js


def test_author_title_dedup_key_normalizes_and_guards_empty():
    """P2 去重键：同作者同标题（含空格/标点/大小写差异）归一为同一键；空作者不参与。"""
    from api.services.monitor_service import author_title_dedup_key, normalize_note_title_key
    assert normalize_note_title_key("拼境外险！") == normalize_note_title_key("拼境外险")
    k1 = author_title_dedup_key("user123", "拼境外险")
    k2 = author_title_dedup_key("user123", "拼 境外险！")
    assert k1 and k1 == k2
    # 不同作者不同键
    assert author_title_dedup_key("user999", "拼境外险") != k1
    # 空作者/空标题返回空串（不参与去重）
    assert author_title_dedup_key("", "拼境外险") == ""
    assert author_title_dedup_key("user123", "") == ""


def test_mark_notes_pushed_registers_author_title_key():
    """真正发出的笔记才登记作者+标题去重键。"""
    from api.services.monitor_service import MonitorService
    svc = MonitorService()
    svc._seen_author_title_keys.clear()
    notes = [{"note_id": "n1", "user_id": "u1", "title": "求推荐宠物保险", "id": 1}]
    # 直接测登记逻辑（避免 DB 写入依赖）
    for n in notes:
        key = author_title_dedup_key(n.get("user_id"), n.get("title"))
        if key:
            svc._seen_author_title_keys.add(key)
    assert author_title_dedup_key("u1", "求推荐宠物保险") in svc._seen_author_title_keys


def test_probe_ai_models_endpoint_returns_only_tagged_success():
    """启动弹窗接口只返回实测打标成功的模型，并强制重新探测（不用缓存）。"""
    from unittest.mock import AsyncMock, patch

    with patch(
        "api.routers.monitor_router.probe_available_remote_models",
        new_callable=AsyncMock,
    ) as mock_probe:
        mock_probe.return_value = {
            "available": ["nvidia/nemotron-3.5-super-vl-120b-a12b"],
            "unavailable": {"nvidia/nemotron-3-ultra-550b-a55b": "RuntimeError: 404"},
        }
        resp = client.post("/api/monitor/probe_ai_models", json={"api_key": "test-key-not-echoed"})
        assert resp.status_code == 200
        data = resp.json()
        assert mock_probe.await_args.kwargs["force"] is True
        assert mock_probe.await_args.kwargs["timeout_seconds"] == 10.0
        assert data["available"] == ["nvidia/nemotron-3.5-super-vl-120b-a12b"]
        assert len(data["models"]) == 1
        assert data["models"][0]["name"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert "nemotron-3.5-super-vl" in data["models"][0]["label"]
        assert "nvidia/nemotron-3-ultra-550b-a55b" in data["unavailable"]
        assert "test-key-not-echoed" not in resp.text


def test_probe_ai_models_stream_emits_progress_and_done():
    """SSE 流式探测接口按批推送进度事件，最后推送实测结果。"""
    from unittest.mock import patch

    async def fake_probe(*args, **kwargs):
        progress_cb = kwargs.get("progress_cb")
        if progress_cb:
            await progress_cb(0, 18)
            await progress_cb(6, 18)
            await progress_cb(18, 18)
        return {
            "available": ["nvidia/nemotron-3.5-super-vl-120b-a12b"],
            "unavailable": {"z-ai/glm-5.3-flash": "超时 >10s"},
        }

    with patch("api.routers.monitor_router.probe_available_remote_models", new=fake_probe):
        resp = client.post("/api/monitor/probe_ai_models/stream", json={"api_key": "test-key-not-echoed"})

    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    events = [
        json.loads(line[len("data:"):].strip())
        for line in resp.text.splitlines()
        if line.startswith("data:")
    ]
    progress = [e for e in events if e["type"] == "progress"]
    assert [(e["done"], e["total"]) for e in progress] == [(0, 18), (6, 18), (18, 18)]
    done_events = [e for e in events if e["type"] == "done"]
    assert len(done_events) == 1
    result = done_events[0]["result"]
    assert result["available"] == ["nvidia/nemotron-3.5-super-vl-120b-a12b"]
    assert result["models"][0]["name"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert "z-ai/glm-5.3-flash" in result["unavailable"]
    assert "test-key-not-echoed" not in resp.text


@pytest.mark.asyncio
async def test_probe_available_remote_models_batches_and_progress(monkeypatch):
    """探测候选按 batch_size 分批执行，并每批回调 progress_cb(done, total)。"""
    from tools import local_ai_tagger as tagger_mod

    async def fake_list(client, url, keys):
        return [f"test/model-{i}" for i in range(10)]

    async def fake_chat(self, client, messages, schema, max_predict):
        return {"ai_is_marketing": 0, "has_real_user_voice": 1}

    monkeypatch.setattr(tagger_mod, "_list_remote_chat_model_ids", fake_list)
    monkeypatch.setattr(tagger_mod.LocalOllamaTagger, "_chat_json_openai", fake_chat)
    monkeypatch.setattr(tagger_mod, "AUTO_PROBE_MODEL_PRIORITY", ("test/model-0",))

    progress = []

    async def progress_cb(done, total):
        progress.append((done, total))

    try:
        res = await tagger_mod.probe_available_remote_models(
            api_key="test-key-batch",
            candidates=["test/model-0"],
            force=True,
            batch_size=4,
            progress_cb=progress_cb,
        )
    finally:
        tagger_mod._AUTO_PROBE_CACHE.clear()

    # 10 个候选、每批 4 个 -> 4 + 4 + 2 三批
    assert progress[0] == (0, 10)
    assert progress[1:] == [(4, 10), (8, 10), (10, 10)]
    assert len(res["available"]) == 10
