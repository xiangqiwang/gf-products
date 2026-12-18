# -*- coding: utf-8 -*-
import asyncio
from datetime import datetime
import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.services.monitor_service import monitor_service
from database.models import XhsNote
from tools.email_sender import render_monitor_new_notes_html
from tools.excel_exporter import build_notes_excel
from tools.local_ai_tagger import (
    _clean_topic_tags,
    _filter_third_party_comments,
    build_real_user_voice_times_text,
    format_real_user_voice_label,
    format_resource_log,
    get_system_resource_snapshot,
    resolve_note_voice_times_display,
    should_block_non_insurance_comment_voice,
    sort_notes_by_real_user_voice,
    tag_notes_batch_serially,
)

client = TestClient(app)


def test_filter_third_party_comments_and_clean_topics():
    assert _clean_topic_tags("上海喂猫 #上门喂猫[话题]# #上海[话题]#") == "上海喂猫 #上门喂猫 #上海"
    raw = "1. [2026-10-10 18:17] June Bear: 有需要请私我\n2. [2026-10-10 19:00] 空评论: \n3. [2026-10-10 19:05] 路人甲: 请问春节多少钱"
    filtered = _filter_third_party_comments(raw, "June Bear")
    assert "June Bear" not in filtered
    assert "空评论" not in filtered
    assert "路人甲: 请问春节多少钱" in filtered
    assert _filter_third_party_comments("1. [2026-10-31 13:33] 傲慢与偏见: up", "傲慢与偏见") == ""


def test_real_user_voice_label_and_priority_sort():
    assert format_real_user_voice_label(-1, "") == "-"
    assert format_real_user_voice_label(0, "无") == "否"
    assert format_real_user_voice_label(1, "帖子") == "是（帖子）"
    assert format_real_user_voice_label(1, "评论区") == "是（评论区）"
    assert format_real_user_voice_label(1, "帖子和评论区") == "是（帖子和评论区）"

    notes = [
        {"note_id": "n_mkt", "ai_is_marketing": 1, "has_real_user_voice": 0, "real_user_voice_location": "无", "quality_tag": "peer_marketing"},
        {"note_id": "n_norm", "ai_is_marketing": 0, "has_real_user_voice": 0, "real_user_voice_location": "无", "quality_tag": "normal"},
        {"note_id": "n_comm", "ai_is_marketing": 1, "has_real_user_voice": 1, "real_user_voice_location": "评论区", "quality_tag": "peer_marketing"},
        {"note_id": "n_post", "ai_is_marketing": 0, "has_real_user_voice": 1, "real_user_voice_location": "帖子", "quality_tag": "real_user"},
        {"note_id": "n_both", "ai_is_marketing": 0, "has_real_user_voice": 1, "real_user_voice_location": "帖子和评论区", "quality_tag": "real_user"},
    ]
    sorted_notes = sort_notes_by_real_user_voice(notes)
    assert [n["note_id"] for n in sorted_notes] == ["n_both", "n_post", "n_comm", "n_norm", "n_mkt"]


def test_system_resource_snapshot_and_swap_alert_formatting():
    snap = get_system_resource_snapshot()
    assert snap["total_ram_mb"] > 0

    base = {
        "total_ram_mb": 8192.0,
        "free_ram_mb": 900.0,
        "available_ram_mb": 2600.0,
        "wired_mb": 2200.0,
        "compressed_mb": 500.0,
        "swap_total_mb": 8192.0,
        "swap_used_mb": 100.0,
        "swap_free_mb": 8092.0,
        "swap_ins": 10,
        "swap_outs": 5,
        "ollama_rss_mb": 1800.0,
        "python_rss_mb": 120.0,
        "pressure_level": "normal",
    }
    after = dict(base, swap_used_mb=260.0, swap_free_mb=7932.0, swap_outs=25, available_ram_mb=850.0, pressure_level="high_swap")
    msg, warn = format_resource_log(after, stage="AI打标完成", baseline=base)
    assert warn is True
    assert "可用" in msg
    assert "Swap交换区" in msg
    assert "+160.0MB" in msg
    assert "SwapOut +20页" in msg


@pytest.fixture(autouse=True)
def _no_batch_theme_model(monkeypatch):
    """测试默认不真正调用本地模型归纳批次主题，保证断言可重复。"""

    async def _fake_infer(*args, **kwargs):
        return ""

    monkeypatch.setattr("api.services.monitor_service.infer_batch_theme", _fake_infer)


@pytest.mark.asyncio
async def test_local_ai_tagger_serial_execution_and_think_false():
    notes_batch_1 = [
        {
            "note_id": "pure_ad_001",
            "nickname": "接单宠托师",
            "title": "上海临港上门喂养",
            "desc": "明码标价35元/次，私信我",
            "comments": "",
            "quality_tag": "normal",
        },
        {
            "note_id": "mkt_with_comment_voice_002",
            "nickname": "小丸子喂猫",
            "title": "上海上门喂养接单中",
            "desc": "接单啦，欢迎私信",
            "comments": "1. 猫主人A: 曹路这边要出门几天找人喂猫",
            "quality_tag": "normal",
        },
    ]
    notes_batch_2 = [
        {
            "note_id": "real_post_003",
            "nickname": "塞西",
            "title": "求闵行认真负责上门喂猫",
            "desc": "春节回家几天急找上门喂猫",
            "comments": "1. 路人B: 请问大概什么位置",
            "quality_tag": "normal",
        }
    ]

    in_flight = 0
    max_in_flight = 0
    seen_payloads = []

    async def fake_post(self, url, json=None, **kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            seen_payloads.append(json)
            await asyncio.sleep(0.02)
            assert json["think"] is False
            assert json["model"] == "qwen3.5:2b-q4_K_M"
            user_content = json["messages"][-1]["content"]

            if "评论内容：" in user_content:
                resp_obj = {"summary": "评论区存在真实咨询或需求", "has_ad_or_sitter_or_job_spam": False, "has_real_customer_inquiry": True}
            elif "求闵行认真负责" in user_content:
                resp_obj = {"author_goal": "普通用户求助找喂猫", "category": "消费者求服务或提问"}
            else:
                resp_obj = {"author_goal": "宠托师接单推广", "category": "供方接单或营销推广"}

            mock_resp = MagicMock()
            mock_resp.raise_for_status = MagicMock()
            mock_resp.json.return_value = {"message": {"content": __import__("json").dumps(resp_obj, ensure_ascii=False)}}
            return mock_resp
        finally:
            in_flight -= 1

    logs = []

    async def capture_log(msg, lvl="info"):
        logs.append((lvl, msg))

    with patch("httpx.AsyncClient.post", new=fake_post), \
         patch("tools.local_ai_tagger.get_system_resource_snapshot", return_value={
             "total_ram_mb": 8192.0, "free_ram_mb": 500.0, "available_ram_mb": 2400.0,
             "wired_mb": 2100.0, "compressed_mb": 400.0, "swap_total_mb": 8192.0,
             "swap_used_mb": 300.0, "swap_free_mb": 7892.0, "swap_ins": 0, "swap_outs": 10,
             "ollama_rss_mb": 1900.0, "python_rss_mb": 110.0, "pressure_level": "elevated",
         }):
        res1, res2 = await asyncio.gather(
            tag_notes_batch_serially(notes_batch_1, model="qwen3.5:2b-q4_K_M", log_fn=capture_log),
            tag_notes_batch_serially(notes_batch_2, model="qwen3.5:2b-q4_K_M", log_fn=capture_log),
        )

    assert max_in_flight == 1
    assert len(seen_payloads) == 5  # note1(1 call, no comments) + note2(2 calls) + note3(2 calls)
    assert res1["checked_count"] == 2
    assert res2["checked_count"] == 1

    assert notes_batch_1[0]["ai_is_marketing"] == 1
    assert notes_batch_1[0]["has_real_user_voice"] == 0
    assert notes_batch_1[0]["real_user_voice_location"] == "无"
    assert notes_batch_1[0]["quality_tag"] == "peer_marketing"

    assert notes_batch_1[1]["ai_is_marketing"] == 1
    assert notes_batch_1[1]["has_real_user_voice"] == 1
    assert notes_batch_1[1]["real_user_voice_location"] == "评论区"

    assert notes_batch_2[0]["ai_is_marketing"] == 0
    assert notes_batch_2[0]["has_real_user_voice"] == 1
    assert notes_batch_2[0]["real_user_voice_location"] == "帖子和评论区"
    assert notes_batch_2[0]["quality_tag"] == "real_user"

    assert any("Swap交换区" in m for _, m in logs)


@pytest.mark.asyncio
async def test_monitor_dispatch_with_ai_tag_enabled_and_disabled(tmp_path):
    note_ad = XhsNote(
        id=8001,
        note_id="ai_test_ad_1",
        title="上海上门喂猫接单",
        desc="明码标价私信我",
        nickname="宠托师A",
        ip_location="上海",
        liked_count="2",
        comment_count="0",
        comments="",
        quality_tag="normal",
        is_pushed=0,
        add_ts=int(1000 * 1000),
    )
    note_comment_voice = XhsNote(
        id=8002,
        note_id="ai_test_comm_2",
        title="闵行宠物上门喂养接单啦",
        desc="长期接单",
        nickname="宠托师B",
        ip_location="上海",
        liked_count="5",
        comment_count="1",
        comments="1. 用户X: 请问浦东这边怎么收费",
        quality_tag="normal",
        is_pushed=0,
        add_ts=int(1000 * 1000),
    )
    note_real_post = XhsNote(
        id=8003,
        note_id="ai_test_post_3",
        title="求上海靠谱上门喂猫",
        desc="春节回老家求推荐靠谱喂猫",
        nickname="猫主人C",
        ip_location="上海",
        liked_count="10",
        comment_count="2",
        comments="1. 路人Y: 也在蹲同小区",
        quality_tag="normal",
        is_pushed=0,
        add_ts=int(1000 * 1000),
    )

    # Case 1: AI Toggle OFF -> preserves exact existing behavior (no AI calls, original order, 22 Excel cols)
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "上海 上门喂猫",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "interval_minutes": 5,
        "enable_ai_tag": False,
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch("api.services.monitor_service.tag_notes_batch_serially", new_callable=AsyncMock) as mock_ai:
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_cm.process = mock_proc
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [note_ad, note_real_post]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        assert not mock_ai.called
        html_off = mock_send.call_args[1]["content_html"]
        assert "是否含有真实用户声音" not in html_off
        # Original order preserved: note_ad first
        assert html_off.index("上海上门喂猫接单") < html_off.index("求上海靠谱上门喂猫")
        att_off = Path(mock_send.call_args[1]["attachments"][0])
        wb_off = openpyxl.load_workbook(att_off)
        assert wb_off.active.max_column == 22
        att_off.unlink(missing_ok=True)

    # Case 2: AI Toggle ON -> runs serial AI, persists to DB, sorts real user voice first, adds column in HTML & 24-col Excel
    monitor_service.batch_count = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config["enable_ai_tag"] = True
    monitor_service.current_config["ai_model"] = "qwen3.5:2b-q4_K_M"

    async def fake_tag_batch(notes, **kwargs):
        for n in notes:
            if n["note_id"] == "ai_test_ad_1":
                n.update({
                    "ai_is_marketing": 1, "has_real_user_voice": 0, "real_user_voice_location": "无",
                    "ai_tag_reason": "帖子:纯接单广告", "ai_model": "qwen3.5:2b-q4_K_M",
                    "ai_tagged_ts": 123456, "quality_tag": "peer_marketing", "quality_reason": "[AI校验] 帖子:纯接单广告",
                })
            elif n["note_id"] == "ai_test_comm_2":
                n.update({
                    "ai_is_marketing": 1, "has_real_user_voice": 1, "real_user_voice_location": "评论区",
                    "ai_tag_reason": "帖子:接单 | 评论区:用户询价", "ai_model": "qwen3.5:2b-q4_K_M",
                    "ai_tagged_ts": 123457, "quality_tag": "peer_marketing", "quality_reason": "[AI校验] 帖子:接单 | 评论区:用户询价",
                })
            elif n["note_id"] == "ai_test_post_3":
                n.update({
                    "ai_is_marketing": 0, "has_real_user_voice": 1, "real_user_voice_location": "帖子和评论区",
                    "ai_tag_reason": "帖子:真实求助 | 评论区:用户讨论", "ai_model": "qwen3.5:2b-q4_K_M",
                    "ai_tagged_ts": 123458, "quality_tag": "real_user", "quality_reason": "[AI校验] 帖子:真实求助 | 评论区:用户讨论",
                })
        return {"checked_count": len(notes)}

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch("api.services.monitor_service.tag_notes_batch_serially", side_effect=fake_tag_batch) as mock_ai:
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_cm.process = mock_proc
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        # Deliberately feed [ad, comment_voice, real_post] in reverse priority order!
        mock_res.scalars.return_value.all.return_value = [note_ad, note_comment_voice, note_real_post]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        assert mock_ai.called
        assert mock_session.commit.called
        # Verify DB update statements were executed for the 3 tagged notes before is_pushed update
        assert mock_session.execute.call_count >= 5

        call_kwargs_on = mock_send.call_args[1]
        subject_on = call_kwargs_on["subject"]
        content_text_on = call_kwargs_on["content_text"]
        assert subject_on == "3条线索-2nd-上海 上门喂猫"
        assert "求上海靠谱上门喂猫" in content_text_on
        assert "闵行宠物上门喂养接单啦" in content_text_on

        html_on = call_kwargs_on["content_html"]
        assert "线索位置：" in html_on
        assert "主帖和评论" in html_on
        assert "评论" in html_on

        # Priority order verified: real_post -> comment_voice -> pure_ad
        idx_post = html_on.index("求上海靠谱上门喂猫")
        idx_comm = html_on.index("闵行宠物上门喂养接单啦")
        idx_ad = html_on.index("上海上门喂猫接单")
        assert idx_post < idx_comm < idx_ad

        att_on = Path(mock_send.call_args[1]["attachments"][0])
        wb_on = openpyxl.load_workbook(att_on)
        ws = wb_on.active
        assert ws.max_column == 25
        headers = [ws.cell(row=1, column=c).value for c in range(1, 26)]
        assert "是否含有真实用户声音" in headers
        assert "AI校验依据" in headers
        assert "真实客户评论内容" in headers
        # Row 2 in Excel must be real_post ("ai_test_post_3"), row 4 must be pure ad ("ai_test_ad_1")
        assert ws.cell(row=2, column=4).value == "ai_test_post_3"
        assert ws.cell(row=2, column=23).value == "是（帖子和评论区）"
        assert "路人Y" in (ws.cell(row=2, column=25).value or "")
        assert ws.cell(row=3, column=4).value == "ai_test_comm_2"
        assert ws.cell(row=3, column=23).value == "是（评论区）"
        assert "用户X" in (ws.cell(row=3, column=25).value or "")
        assert ws.cell(row=4, column=4).value == "ai_test_ad_1"
        assert ws.cell(row=4, column=23).value == "否"
        att_on.unlink(missing_ok=True)

    monitor_service.is_running = False


def test_api_monitor_start_accepts_enable_ai_tag_switch():
    with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):
        # Default model is the stronger qwen3.5:2b-q4_K_M
        res_default = client.post("/api/monitor/start", json={
            "keywords": "上海 上门喂猫",
            "enable_ai_tag": True,
        })
        assert res_default.status_code == 200
        status_def = client.get("/api/monitor/status").json()
        assert status_def["config"]["enable_ai_tag"] is True
        assert status_def["config"]["ai_model"] == "qwen3.5:2b-q4_K_M"
        client.post("/api/monitor/stop")

        # Switching to the lighter model works explicitly
        res = client.post("/api/monitor/start", json={
            "keywords": "上海 上门喂猫",
            "enable_ai_tag": True,
            "ai_model": "qwen3.5:0.8b-q8_0",
        })
        assert res.status_code == 200
        status = client.get("/api/monitor/status").json()
        assert status["config"]["enable_ai_tag"] is True
        assert status["config"]["ai_model"] == "qwen3.5:0.8b-q8_0"
        client.post("/api/monitor/stop")


def test_api_monitor_ai_models_list_and_merge():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "models": [
            {"name": "qwen3.5:2b-q4_K_M"},
            {"name": "qwen3.5:0.8b-q8_0"},
            {"name": "qwen3:1.7b"},
        ]
    }
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=mock_resp) as mock_get:
        res = client.get("/api/monitor/ai_models")
        assert res.status_code == 200
        data = res.json()
        assert data["default_model"] == "qwen3.5:2b-q4_K_M"
        assert data["ollama_reachable"] is True
        names = [m["name"] for m in data["models"]]
        assert names[:2] == ["qwen3.5:2b-q4_K_M", "qwen3.5:0.8b-q8_0"]
        assert "qwen3:1.7b" in names
        assert all(m["installed"] is True for m in data["models"])

        # UI 输入的 key 通过 POST 传入，并只打 NVIDIA NIM 的 /models
        res_key = client.post("/api/monitor/ai_models", json={"api_key": "ui-nim-key"})
        assert res_key.status_code == 200
        assert res_key.json()["base_url"] == "https://integrate.api.nvidia.com/v1"
        remote_calls = [
            c for c in mock_get.call_args_list
            if str(c.args[0]).startswith("https://integrate.api.nvidia.com/v1/models")
        ]
        assert len(remote_calls) >= 2  # GET + POST 各探测一次
        assert remote_calls[-1].kwargs.get("headers", {}).get("Authorization") == "Bearer ui-nim-key"


def test_webui_contains_ai_switch_and_real_voice_column():
    res_html = client.get("/")
    assert res_html.status_code == 200
    assert "<title>XQEyes UGC商机嗅探</title>" in res_html.text
    assert "<h1>XQEyes UGC商机嗅探</h1>" in res_html.text
    assert "monitor_enable_ai_tag" in res_html.text
    assert 'type="checkbox" id="monitor_enable_ai_tag" name="enable_ai_tag" class="ai-switch-control" switch aria-describedby="monitor-ai-tag-help" checked' in res_html.text
    assert 'type="checkbox" id="monitor_enable_insurance_sales_check" name="enable_insurance_sales_check" class="ai-switch-control" switch aria-describedby="monitor-ai-tag-help" checked' in res_html.text
    # 模型下拉由 JS 动态加载，HTML 里不得硬编码未安装的模型名
    assert '<option value="">⏳ 正在加载可用模型...</option>' in res_html.text
    assert 'qwen3.5:2b-q4_K_M' not in res_html.text
    assert 'qwen3.5:0.8b-q8_0' not in res_html.text
    assert "monitor_custom_ai_model" in res_html.text

    res_js = client.get("/static/app.js")
    assert res_js.status_code == 200
    assert "monitor_enable_ai_tag" in res_js.text
    assert "monitor_enable_insurance_sales_check" in res_js.text
    assert "/api/monitor/ai_models" in res_js.text
    assert "enable_ai_tag" in res_js.text
    assert "enable_insurance_sales_check" in res_js.text
    assert "realVoiceFormat" in res_js.text
    assert "realVoiceCommentsFormat" in res_js.text
    assert "真实客户评论内容" in res_js.text
    assert "insuranceSalesFormat" in res_js.text
    assert "博主是否保险销售" in res_js.text


def test_webui_contains_nvidia_nim_api_key_input():
    res_html = client.get("/")
    assert res_html.status_code == 200
    assert 'id="monitor_ai_api_key" name="ai_api_key"' in res_html.text
    # 默认 3 个 NIM key（多 key 轮询池）
    assert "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" in res_html.text
    assert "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" in res_html.text
    assert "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" in res_html.text
    assert "仅用于 NVIDIA NIM 云端模型" in res_html.text

    res_js = client.get("/static/app.js")
    assert "getNvidiaNimApiKey" in res_js.text
    assert "ai_api_key: getNvidiaNimApiKey()" in res_js.text


@pytest.mark.asyncio
async def test_ui_nim_key_and_nim_base_url_are_passed_to_tagger(monkeypatch):
    monkeypatch.setattr(monitor_service, "current_config", {
        "enable_ai_tag": True,
        "enable_insurance_sales_check": False,
        "ai_model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "ai_models": ["nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"],
    })
    monkeypatch.setattr(monitor_service, "current_ai_api_key", "nvapi-from-ui")
    monkeypatch.setattr(monitor_service, "_persist_ai_tags_to_db", AsyncMock())

    notes = [{"note_id": "n1", "title": "求推荐旅行险", "desc": "下周出国"}]
    with patch("api.services.monitor_service.tag_notes_batch_serially", new_callable=AsyncMock) as mock_tag, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm:
        mock_cm.add_system_log = AsyncMock()
        await monitor_service._apply_ai_tagging_and_sort(notes, crawler_is_busy=False)

    kwargs = mock_tag.call_args.kwargs
    assert kwargs["api_key"] == "nvapi-from-ui"
    assert kwargs["base_url"] == "https://integrate.api.nvidia.com/v1"


@pytest.mark.asyncio
async def test_crawler_completion_dispatches_ai_and_email_immediately_without_waiting_timer():
    """测试场景：爬虫提前完成抓取时，不等周期节点立即触发 AI 打标与发信，周期节点到达后再开下一轮且不重发"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.current_round = 0
    monitor_service.batch_count = 0
    monitor_service.round_dispatched_early = False
    monitor_service.seen_note_ids.clear()
    monitor_service.monitor_start_ts = 1000 * 1000
    monitor_service.current_config = {
        "keywords": "上海 上门喂猫",
        "interval_minutes": 30,
        "max_notes_count": 20,
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "enable_ai_tag": True,
        "ai_model": "qwen3.5:0.8b-q8_0",
    }

    note = XhsNote(
        id=9101,
        note_id="early_note_1",
        title="求浦东上门喂猫",
        desc="急找上门喂猫",
        nickname="猫主人",
        ip_location="上海",
        liked_count="3",
        comment_count="0",
        comments="",
        quality_tag="normal",
        is_pushed=0,
        add_ts=1001 * 1000,
    )

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch("api.services.monitor_service.tag_notes_batch_serially", new_callable=AsyncMock) as mock_ai:
        mock_cm.start = AsyncMock(return_value=True)
        mock_cm.process = MagicMock()
        mock_cm.process.poll.return_value = 0
        mock_cm.status = "idle"
        mock_cm.auth_expired = False
        mock_cm.risk_controlled = False
        mock_cm.has_error = False
        mock_cm.total_collected = 1
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        async def fake_ai(notes, **kwargs):
            for item in notes:
                item.update({
                    "ai_is_marketing": 0,
                    "has_real_user_voice": 1,
                    "real_user_voice_location": "帖子",
                    "ai_tag_reason": "真实求助",
                    "ai_model": "qwen3.5:0.8b-q8_0",
                    "ai_tagged_ts": 999999,
                    "quality_tag": "real_user",
                    "quality_reason": "[AI校验] 真实求助",
                })
            return {"checked_count": len(notes)}

        mock_ai.side_effect = fake_ai

        # Round 1 DB query yields [note]; subsequent timer tick yields [note] too (filtered via seen_note_ids!)
        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        # 1. Crawler finishes early -> immediately AI tags + sends email, without calling start() again!
        await monitor_service._run_crawler_worker()

        assert mock_cm.start.call_count == 1
        assert mock_ai.call_count == 1
        assert mock_send.call_count == 1
        assert monitor_service.round_dispatched_early is True
        assert "early_note_1" in monitor_service.seen_note_ids
        for att in mock_send.call_args[1].get("attachments") or []:
            Path(att).unlink(missing_ok=True)

        # 2. Scheduled timer window arrives -> skips duplicate email, resets flag, schedules Round 2!
        with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_next_worker:
            await monitor_service._dispatch_tick()
            assert mock_send.call_count == 1
            assert mock_ai.call_count == 1
            assert monitor_service.round_dispatched_early is False
            assert mock_next_worker.called

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_dispatch_tick_lock_prevents_double_send_on_race():
    """测试场景：抓取完成触发与定时器恰好同时到达时，互斥锁保障只发送 1 封邮件绝不重发"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.round_dispatched_early = False
    monitor_service.seen_note_ids.clear()
    monitor_service.monitor_start_ts = 1000 * 1000
    monitor_service.current_config = {
        "keywords": "上海 上门喂猫",
        "interval_minutes": 15,
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "enable_ai_tag": False,
    }

    note = XhsNote(
        id=9201,
        note_id="race_note_1",
        title="并发竞态测试帖",
        desc="上海找上门喂猫",
        nickname="用户R",
        ip_location="上海",
        liked_count="1",
        comment_count="0",
        is_pushed=0,
        add_ts=1001 * 1000,
    )

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):
        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await asyncio.gather(
            monitor_service._dispatch_tick(start_next_crawler=False, triggered_by_completion=True),
            monitor_service._dispatch_tick(),
        )

        assert mock_send.call_count == 1
        for att in mock_send.call_args[1].get("attachments") or []:
            Path(att).unlink(missing_ok=True)

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_insurance_sales_creator_cache_and_equivalence(tmp_path):
    """
    验证博主保险销售识别全链路：
    1) xhs_creator 数据库缓存命中（0 次 LLM 请求）
    2) 显性从业昵称直判（0 次 LLM 请求）
    3) 纯日常干净主页 0ms 排除（0 次 LLM 请求）
    4) 含保险词的新博主将简介+最近20条标题合并为单次本地 Qwen 调用，并写回缓存
    5) 博主是保险销售 => 等价于非真实用户声音（短路跳过单帖与评论模型调用），排序、标题计数、HTML与26列Excel同步体现
    """
    import sqlite3
    import openpyxl
    from tools.local_ai_tagger import tag_notes_batch_serially, sort_notes_by_real_user_voice
    from tools.email_sender import build_monitor_email_subject_and_preview, render_monitor_new_notes_html
    from tools.excel_exporter import build_notes_excel

    db_file = tmp_path / "ins_test.db"
    conn = sqlite3.connect(str(db_file))
    now_ms = int(time.time() * 1000)
    conn.execute(
        """
        CREATE TABLE xhs_creator (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id VARCHAR(255),
            nickname TEXT,
            desc TEXT,
            add_ts BIGINT,
            last_modify_ts BIGINT,
            is_insurance_sales INTEGER DEFAULT -1,
            insurance_sales_reason TEXT DEFAULT '',
            insurance_sales_source VARCHAR(32) DEFAULT '',
            insurance_checked_ts BIGINT DEFAULT 0,
            recent_note_titles TEXT DEFAULT ''
        )
        """
    )
    # u_cached: 已缓存判定为保险销售（1天前）
    conn.execute(
        "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, is_insurance_sales, insurance_sales_reason, insurance_sales_source, insurance_checked_ts, recent_note_titles) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("u_cached", "历史老销售", "关注家庭资产配置", now_ms, now_ms, 1, "历史缓存: 高频重疾险推销", "ai_homepage", now_ms - 86400 * 1000, "[]"),
    )
    # u_ai_sales: 未判定，但爬虫已抓简介和作品标题列表
    conn.execute(
        "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, is_insurance_sales, insurance_sales_reason, insurance_sales_source, insurance_checked_ts, recent_note_titles) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "u_ai_sales",
            "小鹿麻麻日记",
            "分享育儿生活和科学配置保障",
            now_ms,
            now_ms,
            -1,
            "",
            "homepage_fetched",
            now_ms,
            json.dumps([
                "30岁女性重疾险避坑指南",
                "百万医疗险横向测评",
                "增额终身寿怎么配置",
                "帮客户整理的家庭保单方案",
            ], ensure_ascii=False),
        ),
    )
    # u_clean_user: 未判定，但主页 0 保险词汇
    conn.execute(
        "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, is_insurance_sales, insurance_sales_reason, insurance_sales_source, insurance_checked_ts, recent_note_titles) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "u_clean_user",
            "上海养猫小王",
            "普通上班族",
            now_ms,
            now_ms,
            -1,
            "",
            "homepage_fetched",
            now_ms,
            json.dumps(["周末吃本帮菜", "我家英短绝育记录"], ensure_ascii=False),
        ),
    )
    conn.commit()
    conn.close()

    notes = [
        {
            "note_id": "n_cached_1",
            "user_id": "u_cached",
            "nickname": "历史老销售",
            "title": "普通人买了这份医疗险好纠结",
            "desc": "请问大家怎么看",
            "quality_tag": "real_user",
            "comments": "1. 路人A: 请问30岁一年保费多少钱，怎么投保",
        },
        {
            "note_id": "n_rule_nick_2",
            "user_id": "u_rule_nick",
            "nickname": "明亚保险经纪林姐",
            "title": "家庭保单避坑聊聊",
            "desc": "随便聊聊保障",
            "quality_tag": "normal",
            "comments": "",
        },
        {
            "note_id": "n_ai_sales_3",
            "user_id": "u_ai_sales",
            "nickname": "小鹿麻麻日记",
            "title": "作为宝妈说说我给孩子买保险的心得",
            "desc": "感觉重疾险还是很有必要的",
            "quality_tag": "normal",
            "comments": "1. 同行小陈: 写得真好互赞一下",
        },
        {
            "note_id": "n_clean_user_4",
            "user_id": "u_clean_user",
            "nickname": "上海养猫小王",
            "title": "求助！体检肺结节想买百万医疗险被拒保怎么办",
            "desc": "真心发问非广告",
            "quality_tag": "real_user",
            "comments": "",
        },
    ]

    llm_prompts = []

    async def fake_post(url, json=None, **kwargs):
        llm_prompts.append(json["messages"][-1]["content"])
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        user_txt = json["messages"][-1]["content"]
        if "近期作品标题(" in user_txt:
            payload = {"profile_summary": "近期高频发重疾/医疗险测评及帮客户配保单，属保险销售", "is_insurance_sales": True}
        elif "评论内容：" in user_txt:
            if "30岁一年保费" in user_txt:
                payload = {"summary": "真实客户在评论区询问保费与投保方式", "has_ad_or_sitter_or_job_spam": False, "has_real_customer_inquiry": True}
            else:
                payload = {"summary": "仅为同行互赞水评，无客户询价", "has_ad_or_sitter_or_job_spam": True, "has_real_customer_inquiry": False}
        else:
            payload = {"author_goal": "普通用户因结节求助投保推荐", "category": "消费者求服务或提问"}
        mock_resp.json.return_value = {"message": {"content": __import__("json").dumps(payload, ensure_ascii=False)}}
        return mock_resp

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        summary = await tag_notes_batch_serially(
            notes=notes,
            model="qwen3.5:0.8b-q8_0",
            db_path=db_file,
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )

    # 共 4 次 LLM 调用：u_ai_sales 主页画像(1) + n_cached_1 评论区(1) + n_ai_sales_3 评论区(1) + n_clean_user_4 正文(1)
    # 所有保险销售帖子的主帖正文均未浪费推理（全部跳过主帖正文，直接按供方营销处理，仅独立检出评论区真实买家）
    assert len(llm_prompts) == 4
    assert "30岁女性重疾险避坑指南" in llm_prompts[0]
    assert not any("请问大家怎么看" in p for p in llm_prompts)
    assert summary["insurance_sales_count"] == 3
    assert summary["real_voice_count"] == 2

    # 验证 u_ai_sales 已写回 SQLite 缓存
    conn_chk = sqlite3.connect(str(db_file))
    row = conn_chk.execute(
        "SELECT is_insurance_sales, insurance_sales_source FROM xhs_creator WHERE user_id='u_ai_sales'"
    ).fetchone()
    conn_chk.close()
    assert row == (1, "ai_homepage")

    # 排序验证：真实消费者发帖(Tier 0) -> 销售发帖但评论区有真实买家(Tier 1) -> 无声音销售帖(Tier 3)
    sorted_notes = sort_notes_by_real_user_voice(notes)
    assert sorted_notes[0]["note_id"] == "n_clean_user_4"
    assert sorted_notes[0]["creator_is_insurance_sales"] == 0
    assert sorted_notes[0]["has_real_user_voice"] == 1
    assert sorted_notes[0]["real_user_voice_location"] == "帖子"

    assert sorted_notes[1]["note_id"] == "n_cached_1"
    assert sorted_notes[1]["creator_is_insurance_sales"] == 1
    assert sorted_notes[1]["ai_is_marketing"] == 1
    assert sorted_notes[1]["has_real_user_voice"] == 1
    assert sorted_notes[1]["real_user_voice_location"] == "评论区"

    for s_note in sorted_notes[2:]:
        assert s_note["creator_is_insurance_sales"] == 1
        assert s_note["has_real_user_voice"] == 0

    # 邮件标题统计 2 条 UGC 声音（主帖1 + 销售帖评论区1）
    email_meta = build_monitor_email_subject_and_preview(
        new_notes=sorted_notes,
        keyword="百万医疗险",
        enable_ai_tag=True,
        send_seq=1,
    )
    assert email_meta["subject"].endswith("-1st-百万医疗险")
    assert "条真实发声" in email_meta["preheader"]

    # 验证仅开“作者保险销售”开关、关闭“帖子真实用户”开关时：互不越权（0次正文/评论LLM调用）
    notes_author_only = [
        {
            "note_id": "n_only_sales",
            "user_id": "u_cached",
            "nickname": "历史老销售",
            "title": "普通人买了这份医疗险好纠结",
            "desc": "请问大家怎么看",
            "quality_tag": "real_user",
            "comments": "1. 路人A: 请问多少钱",
        }
    ]
    llm_author_only = []

    async def fake_post_empty(url, json=None, **kwargs):
        llm_author_only.append(json)
        return MagicMock()

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post_empty):
        await tag_notes_batch_serially(
            notes=notes_author_only,
            model="qwen3.5:0.8b-q8_0",
            db_path=db_file,
            enable_post_tag=False,
            enable_insurance_sales_check=True,
        )
    assert len(llm_author_only) == 0
    assert notes_author_only[0]["creator_is_insurance_sales"] == 1
    assert notes_author_only[0]["quality_tag"] == "peer_marketing"
    assert notes_author_only[0].get("has_real_user_voice", -1) == -1

    html_out = render_monitor_new_notes_html(
        keyword="百万医疗险",
        platform_name="小红书",
        new_notes=sorted_notes,
        check_time="2026-12-01 16:00:00",
        show_ai_voice_col=True,
        show_insurance_col=True,
    )
    assert "博主为保险销售" in html_out
    assert "评论" in html_out

    xlsx_path = tmp_path / "ins_export.xlsx"
    build_notes_excel(
        items=sorted_notes,
        file_path=xlsx_path,
        include_ai_cols=True,
        include_insurance_cols=True,
    )
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    assert ws.max_column == 32
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "博主是否保险销售" in headers
    assert "保险销售判定依据" in headers
    assert "真实客户发声时间" in headers
    assert "真实客户评论内容" in headers
    assert "保险类型" in headers
    assert "成交机会评分" in headers
    assert "成交机会标签" in headers
    assert "成交机会打分原因" in headers
    assert ws.cell(row=2, column=25).value == "否"
    assert ws.cell(row=3, column=25).value == "是"
    assert ws.cell(row=3, column=23).value == "是（评论区）"
    assert "[评论·路人A]" in (ws.cell(row=3, column=27).value or "")
    assert "路人A" in (ws.cell(row=3, column=28).value or "")
    assert ws.cell(row=2, column=29).value == "医疗险"
    assert ws.cell(row=3, column=29).value == "医疗险"
    assert ws.cell(row=4, column=29).value == "-"
    assert ws.cell(row=5, column=29).value == "-"


@pytest.mark.asyncio
async def test_crawler_insurance_profile_skips_hard_ads_and_uses_list_api():
    """验证爬虫侧：非硬广才通过列表接口抓取约20条标题；硬广与命中缓存博主跳过网络请求"""
    import config
    from media_platform.xhs.core import XiaoHongShuCrawler

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_creator_info = AsyncMock(return_value={
        "basicInfo": {"nickname": "生活分享君", "desc": "关注家庭风险管理与健康配置"}
    })
    crawler.xhs_client.get_notes_by_creator = AsyncMock(return_value={
        "notes": [
            {"note_id": f"p_{i}", "display_title": f"百万医疗险测评第{i}篇"}
            for i in range(1, 22)
        ]
    })

    old_flag = getattr(config, "ENABLE_INSURANCE_SALES_CHECK", False)
    try:
        config.ENABLE_INSURANCE_SALES_CHECK = True

        # 1. 硬广帖在补抓预算内也会抓主页（避免作者长期停留在“未核查”）
        ad_note = {
            "note_id": "ad_1",
            "title": "全网最细重疾险横向对比",
            "desc": "私信我出单",
            "user": {"user_id": "u_ad", "nickname": "小王"},
        }
        budget_before = crawler._creator_backfill_remaining
        with patch("media_platform.xhs.core.xhs_store.get_cached_creator_insurance_profile", new_callable=AsyncMock, return_value=None), \
             patch("media_platform.xhs.core.xhs_store.save_creator_insurance_profile", new_callable=AsyncMock) as mock_save, \
             patch("asyncio.sleep", new_callable=AsyncMock):
            await crawler._enrich_note_creator_insurance_profile(ad_note)
        assert crawler.xhs_client.get_creator_info.called
        assert crawler.xhs_client.get_notes_by_creator.called
        assert mock_save.called
        assert crawler._creator_backfill_remaining == budget_before - 1

        # 1b. 补抓预算用尽后，硬广帖回到“跳过主页请求以降低风控”
        crawler.xhs_client.get_creator_info.reset_mock()
        crawler.xhs_client.get_notes_by_creator.reset_mock()
        crawler._creator_backfill_remaining = 0
        ad_note_exhausted = {
            "note_id": "ad_2",
            "title": "全网最细重疾险横向对比",
            "desc": "私信我出单",
            "user": {"user_id": "u_ad_exhausted", "nickname": "小王二号"},
        }
        with patch("media_platform.xhs.core.xhs_store.get_cached_creator_insurance_profile", new_callable=AsyncMock, return_value=None), \
             patch("media_platform.xhs.core.xhs_store.save_creator_insurance_profile", new_callable=AsyncMock) as mock_save_exhausted, \
             patch("asyncio.sleep", new_callable=AsyncMock):
            await crawler._enrich_note_creator_insurance_profile(ad_note_exhausted)
        assert not crawler.xhs_client.get_creator_info.called
        assert not crawler.xhs_client.get_notes_by_creator.called
        assert not mock_save_exhausted.called
        crawler._creator_backfill_remaining = budget_before

        # 2. 非硬广未知博主调用 get_creator_info + get_notes_by_creator (page_size=20)
        normal_note = {
            "note_id": "norm_1",
            "title": "今天去医院复查了",
            "desc": "记录一下",
            "xsec_token": "tok_note",
            "user": {"user_id": "u_norm", "nickname": "生活分享君"},
        }
        with patch("media_platform.xhs.core.xhs_store.get_cached_creator_insurance_profile", new_callable=AsyncMock, return_value=None), \
             patch("media_platform.xhs.core.xhs_store.save_creator_insurance_profile", new_callable=AsyncMock) as mock_save, \
             patch("asyncio.sleep", new_callable=AsyncMock):
            await crawler._enrich_note_creator_insurance_profile(normal_note)
        assert crawler.xhs_client.get_creator_info.called
        assert crawler.xhs_client.get_notes_by_creator.called
        assert crawler.xhs_client.get_notes_by_creator.call_args[1]["page_size"] == 20
        saved_titles = mock_save.call_args[1]["recent_titles"]
        assert len(saved_titles) == 20
        assert saved_titles[0] == "百万医疗险测评第1篇"

        # 3. 命中历史有效缓存 directly attaches verdict without network calls
        crawler.xhs_client.get_creator_info.reset_mock()
        crawler.xhs_client.get_notes_by_creator.reset_mock()
        cached_row = {
            "user_id": "u_cached",
            "is_insurance_sales": 1,
            "insurance_sales_reason": "历史判定为销售",
            "insurance_checked_ts": int(time.time() * 1000) - 1000,
        }
        cached_note = {
            "note_id": "norm_2",
            "title": "日常买水果",
            "desc": "好好吃",
            "user": {"user_id": "u_cached", "nickname": "苹果君"},
        }
        with patch("media_platform.xhs.core.xhs_store.get_cached_creator_insurance_profile", new_callable=AsyncMock, return_value=cached_row):
            await crawler._enrich_note_creator_insurance_profile(cached_note)
        assert not crawler.xhs_client.get_creator_info.called
        assert not crawler.xhs_client.get_notes_by_creator.called
        assert cached_note["creator_is_insurance_sales"] == 1
        assert cached_note["creator_insurance_reason"] == "历史判定为销售"
    finally:
        config.ENABLE_INSURANCE_SALES_CHECK = old_flag


def test_api_monitor_start_accepts_independent_ai_and_insurance_switches():
    with patch.object(monitor_service, "start_monitor", new_callable=AsyncMock) as mock_start:
        mock_start.return_value = {"success": True, "msg": "ok"}
        res = client.post("/api/monitor/start", json={
            "keywords": "百万医疗险",
            "enable_ai_tag": False,
            "enable_insurance_sales_check": True,
            "ai_model": "qwen3.5:2b-q4_K_M",
        })
        assert res.status_code == 200
        passed_cfg = mock_start.call_args[0][0]
        assert passed_cfg["enable_ai_tag"] is False
        assert passed_cfg["enable_insurance_sales_check"] is True
        assert passed_cfg["ai_model"] == "qwen3.5:2b-q4_K_M"


@pytest.mark.asyncio
async def test_real_user_voice_times_extraction_sorting_email_and_excel(tmp_path):
    """验证真实客户发声时间：精准过滤作者与同行广告评论、按倒序输出多行，并透传排序/邮件/Excel"""
    db_file = tmp_path / "voice_times.db"
    ts_old_spam = 1764400000000     # 最早（广告评论）
    ts_buyer_1 = 1764552600000      # 较早真实客户1
    ts_buyer_2 = 1764656100000      # 最新真实客户2
    ts_post_real = 1764660000000    # 最新真实主帖
    ts_comm_older = 1764500000000   # 较早评论（非主帖时间）

    fmt = lambda ms: datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")

    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """
            CREATE TABLE xhs_note_comment (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id TEXT,
                comment_id TEXT,
                nickname TEXT,
                content TEXT,
                create_time INTEGER,
                ip_location TEXT DEFAULT ''
            )
            """
        )
        # n_mixed：作者回复(应被过滤) + 同行广告(1) + 真实客户1(2) + 真实客户2(3)
        conn.executemany(
            "INSERT INTO xhs_note_comment (note_id, comment_id, nickname, content, create_time, ip_location) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("n_mixed", "c_author", "保险顾问小陈", "私信我发方案", ts_buyer_2 + 60000, "北京"),
                ("n_mixed", "c_spam", "同行小李", "我也是做重疾险的欢迎对比", ts_old_spam, "广东"),
                ("n_mixed", "c_buyer1", "焦虑妈妈", "请问30岁女生买哪个百万医疗险好", ts_buyer_1, "上海"),
                ("n_mixed", "c_buyer2", "打工人阿强", "家里老人有高血压能买吗求推荐", ts_buyer_2, "浙江"),
                ("n_post_and_comm", "c_buyer3", "路人丙", "同问这款怎么理赔", ts_comm_older, "江苏"),
                ("n_fallback_idx", "c_fb1", "网友丁", "预算有限求推荐一家人方案", ts_buyer_1, ""),
            ],
        )
        conn.commit()

    notes = [
        {
            "note_id": "n_mixed",
            "nickname": "保险顾问小陈",
            "title": "全网最全百万医疗险测评对比",
            "desc": "需要的私信我配置方案",
            "time": ts_old_spam,
            "quality_tag": "normal",
            "comments": (
                "1. 保险顾问小陈: 私信我发方案\n"
                "2. 同行小李: 我也是做重疾险的欢迎对比\n"
                "3. 焦虑妈妈: 请问30岁女生买哪个百万医疗险好\n"
                "4. 打工人阿强: 家里老人有高血压能买吗求推荐"
            ),
            "note_url": "https://www.xiaohongshu.com/explore/n_mixed",
        },
        {
            "note_id": "n_post_and_comm",
            "nickname": "普通宝妈",
            "title": "想给孩子买保险求助怎么选",
            "desc": "真不懂哪款适合，求建议",
            "time": ts_post_real,
            "quality_tag": "normal",
            "comments": "1. 路人丙: 同问这款怎么理赔",
            "note_url": "https://www.xiaohongshu.com/explore/n_post_and_comm",
        },
        {
            "note_id": "n_fallback_idx",
            "nickname": "经纪人老王",
            "title": "百万医疗险保单解读",
            "desc": "欢迎咨询",
            "time": ts_old_spam,
            "quality_tag": "normal",
            "comments": "1. 网友丁: 预算有限求推荐一家人方案",
            "note_url": "https://www.xiaohongshu.com/explore/n_fallback_idx",
        },
    ]

    async def fake_post(self, url, json=None, **kwargs):
        user_content = json["messages"][-1]["content"]
        if "评论内容：" in user_content:
            if "打工人阿强" in user_content:
                # 剔除作者小陈后：1=同行小李，2=焦虑妈妈，3=打工人阿强
                assert "保险顾问小陈" not in user_content
                resp_obj = {
                    "summary": "两位客户询问医疗险购买和健告",
                    "has_ad_or_sitter_or_job_spam": True,
                    "has_real_customer_inquiry": True,
                    "real_customer_indices": [2, 3],
                }
            elif "网友丁" in user_content:
                resp_obj = {
                    "summary": "评论有投保咨询",
                    "has_ad_or_sitter_or_job_spam": False,
                    "has_real_customer_inquiry": True,
                    "real_customer_indices": [1],
                }
            else:
                resp_obj = {
                    "summary": "评论追问理赔",
                    "has_ad_or_sitter_or_job_spam": False,
                    "has_real_customer_inquiry": True,
                    "real_customer_indices": [1],
                }
        elif "普通宝妈" in user_content:
            resp_obj = {"author_goal": "宝妈求助选保险", "category": "消费者求服务或提问"}
        else:
            resp_obj = {"author_goal": "从业者测评引流", "category": "供方接单或营销推广"}

        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"message": {"content": __import__("json").dumps(resp_obj, ensure_ascii=False)}}
        return mock_resp

    with patch("httpx.AsyncClient.post", new=fake_post), \
         patch("tools.local_ai_tagger.get_system_resource_snapshot", return_value={
             "total_ram_mb": 16384.0, "free_ram_mb": 4096.0, "available_ram_mb": 6000.0,
             "wired_mb": 2000.0, "compressed_mb": 100.0, "swap_total_mb": 8192.0,
             "swap_used_mb": 0.0, "swap_free_mb": 8192.0, "swap_ins": 0, "swap_outs": 0,
             "ollama_rss_mb": 900.0, "python_rss_mb": 100.0, "pressure_level": "normal",
         }):
        await tag_notes_batch_serially(
            notes=notes,
            model="qwen3.5:0.8b-q8_0",
            db_path=db_file,
        )

    # 1. n_mixed 只提取 [2, 3]，排除同行小李，且按时间倒序（阿强在前，焦虑妈妈在后）
    mixed_lines = notes[0]["real_user_voice_times"].splitlines()
    assert len(mixed_lines) == 2
    assert mixed_lines[0] == f"[评论·打工人阿强] {fmt(ts_buyer_2)}"
    assert mixed_lines[1] == f"[评论·焦虑妈妈] {fmt(ts_buyer_1)}"
    assert "同行小李" not in notes[0]["real_user_voice_times"]
    assert "[主帖]" not in notes[0]["real_user_voice_times"]

    # 2. n_post_and_comm 主帖更晚，主帖排第1行，评论排第2行
    post_comm_lines = notes[1]["real_user_voice_times"].splitlines()
    assert post_comm_lines == [
        f"[主帖] {fmt(ts_post_real)}",
        f"[评论·路人丙] {fmt(ts_comm_older)}",
    ]

    # 3. n_fallback_idx 精确命中 1 号网友丁且未知 IP 属地兜底展示为 未知
    assert notes[2]["real_user_voice_times"] == f"[评论·网友丁] {fmt(ts_buyer_1)}"

    # 4. 规则模式 real_user 无 AI 字段时自动回退展示 [主帖] 时间
    legacy_rule_note = {
        "note_id": "legacy_rule",
        "quality_tag": "real_user",
        "time": ts_post_real,
        "has_real_user_voice": -1,
    }
    assert resolve_note_voice_times_display(legacy_rule_note) == f"[主帖] {fmt(ts_post_real)}"

    # 5. 同梯队排序按最新发声时间倒序（评论区梯队内 n_mixed 最新是 ts_buyer_2 > n_fallback_idx ts_buyer_1）
    sorted_notes = sort_notes_by_real_user_voice([notes[2], notes[0], notes[1]])
    assert [n["note_id"] for n in sorted_notes] == ["n_post_and_comm", "n_mixed", "n_fallback_idx"]

    # 6. 邮件 HTML 输出多行发声时间列与卡片
    html_out = render_monitor_new_notes_html(
        keyword="百万医疗险",
        platform_name="小红书",
        new_notes=sorted_notes,
        check_time="2026-12-02 18:00:00",
        show_ai_voice_col=True,
    )
    assert "线索位置：" in html_out
    # 评论者信息与发声时间都保留在卡片里（昵称 · IP · 时间）
    assert "打工人阿强" in html_out
    assert "浙江" in html_out
    assert fmt(ts_buyer_2)[5:] in html_out
    assert "焦虑妈妈" in html_out
    assert "上海" in html_out
    assert "家里老人有高血压能买吗求推荐" in html_out
    assert "同行小李" not in notes[0]["real_user_voice_comments"]

    vc_mixed = json.loads(notes[0]["real_user_voice_comments"])
    assert len(vc_mixed) == 2
    assert vc_mixed[0]["username"] == "打工人阿强"
    assert vc_mixed[0]["ip_location"] == "浙江"
    assert vc_mixed[0]["time"] == fmt(ts_buyer_2)
    assert vc_mixed[0]["content"] == "家里老人有高血压能买吗求推荐"
    assert vc_mixed[1]["username"] == "焦虑妈妈"
    assert vc_mixed[1]["ip_location"] == "上海"

    # 7. Excel 自动导出 "真实客户发声时间" 与 "真实客户评论内容" 列并保留多行文本
    xlsx_path = tmp_path / "voice_times_export.xlsx"
    build_notes_excel(items=sorted_notes, file_path=xlsx_path, include_ai_cols=True)
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "真实客户发声时间" in headers
    assert "真实客户评论内容" in headers
    vt_col = headers.index("真实客户发声时间") + 1
    vc_col = headers.index("真实客户评论内容") + 1
    assert ws.cell(row=3, column=vt_col).value == f"[评论·打工人阿强] {fmt(ts_buyer_2)}\n[评论·焦虑妈妈] {fmt(ts_buyer_1)}"
    assert ws.cell(row=3, column=vt_col).alignment.wrap_text is True
    assert ws.cell(row=3, column=vc_col).value == (
        f"[{fmt(ts_buyer_2)} | IP:浙江] 打工人阿强: 家里老人有高血压能买吗求推荐\n"
        f"[{fmt(ts_buyer_1)} | IP:上海] 焦虑妈妈: 请问30岁女生买哪个百万医疗险好"
    )
    assert ws.cell(row=3, column=vc_col).alignment.wrap_text is True


def test_build_real_user_voice_times_text_limit_and_dedup():
    """超过 max_lines 行时按倒序保留前几条并附加剩余条数提示"""
    base = 1764600000000
    entries = [
        {"nickname": f"用户{i}", "create_time": base + i * 60000}
        for i in range(1, 9)
    ]
    # 重复同时间戳同昵称应去重
    entries.append({"nickname": "用户8", "create_time": base + 8 * 60000})

    text, latest = build_real_user_voice_times_text(
        post_has_real_voice=False,
        post_ts_raw=base,
        comment_entries=entries,
        max_lines=6,
    )
    lines = text.splitlines()
    assert len(lines) == 7
    assert lines[0].startswith("[评论·用户8] ")
    assert lines[5].startswith("[评论·用户3] ")
    assert lines[6] == "…其余 2 条真实客户留言"
    assert latest == base + 8 * 60000


@pytest.mark.asyncio
async def test_comment_ip_preserved_from_crawler_and_bracket_text():
    """验证爬虫写入评论文本时保留 IP 属地，以及离线文本格式可解析出完整四元组"""
    from store.xhs import batch_update_xhs_note_comments
    from tools.local_ai_tagger import _extract_third_party_comment_entries, build_real_user_voice_comments_list

    mock_store = MagicMock()
    mock_store.update_note_comments_only = AsyncMock()
    mock_store.store_comment = AsyncMock()

    ts_ms = 1764656100000
    expected_time = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d %H:%M")
    with patch("store.xhs.XhsStoreFactory.create_store", return_value=mock_store):
        await batch_update_xhs_note_comments(
            "note_ip_test",
            [
                {
                    "id": "c_ip_1",
                    "content": "请问小孩重疾险保费多少",
                    "create_time": ts_ms,
                    "ip_location": "广东",
                    "user_info": {"user_id": "u1", "nickname": "佛山宝妈"},
                }
            ],
            is_sub_comment=False,
        )

    saved_comment_item = mock_store.store_comment.call_args[0][0]
    assert saved_comment_item["ip_location"] == "广东"
    saved_comments_text = mock_store.update_note_comments_only.call_args[0][1]
    assert f"1. [{expected_time} | IP:广东] 佛山宝妈: 请问小孩重疾险保费多少" == saved_comments_text

    parsed_entries = _extract_third_party_comment_entries(saved_comments_text, "其它作者")
    vc_list = build_real_user_voice_comments_list(parsed_entries)
    assert len(vc_list) == 1
    assert vc_list[0]["username"] == "佛山宝妈"
    assert vc_list[0]["ip_location"] == "广东"
    assert vc_list[0]["time"] == expected_time
    assert vc_list[0]["content"] == "请问小孩重疾险保费多少"


@pytest.mark.asyncio
async def test_strict_sales_and_advisor_comment_filtering(tmp_path):
    """验证严格过滤评论区保险销售/同行/答疑建议，仅记录真正处于购买需求中的 UGC 用户"""
    from tools.local_ai_tagger import resolve_note_voice_comments_list

    db_file = tmp_path / "strict_filter.db"
    ts_post = 1764700000000
    fmt = lambda ms: datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")

    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """
            CREATE TABLE xhs_creator (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                nickname TEXT,
                is_insurance_sales INTEGER DEFAULT -1,
                insurance_sales_reason TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE xhs_note_comment (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id TEXT,
                comment_id TEXT,
                user_id TEXT,
                nickname TEXT,
                content TEXT,
                create_time INTEGER,
                ip_location TEXT DEFAULT ''
            )
            """
        )
        # 昵称普通但已在 xhs_creator 缓存判定为保险销售的评论者
        conn.execute(
            "INSERT INTO xhs_creator (user_id, nickname, is_insurance_sales, insurance_sales_reason) VALUES (?, ?, 1, '主页全是保险')",
            ("u_cached_sales_commenter", "邻家小姐姐"),
        )
        conn.executemany(
            "INSERT INTO xhs_note_comment (note_id, comment_id, user_id, nickname, content, create_time, ip_location) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("n_all_sales", "c1", "u1", "思宇（保险规划师）", "需要有经纪人帮你负责理赔服务", ts_post + 1000, "江西"),
                ("n_all_sales", "c2", "u2", "阿翁在明亚-销冠版", "优先配一份意外险再补充医疗险", ts_post + 2000, "福建"),
                ("n_all_sales", "c3", "u3", "15年保险人的读书笔记与理赔实录", "建议换成百万医疗", ts_post + 3000, "广东"),
                ("n_all_sales", "c4", "u_cached_sales_commenter", "邻家小姐姐", "欢迎私信交流", ts_post + 4000, "上海"),
                ("n_all_sales", "c5", "u5", "阿银的保藏笔记", "甲状腺具体什么问题能说说吗？", ts_post + 5000, "湖北"),
                ("n_empty_guard", "c6", "u6", "普通旁观者", "我觉得还是看个人情况", ts_post + 6000, "北京"),
            ],
        )
        conn.commit()

    notes = [
        {
            "note_id": "n_all_sales",
            "user_id": "u_momo",
            "nickname": "momo",
            "title": "求推荐｜百万医疗险，重疾险或者意外险",
            "desc": "父母年纪大了想给他们买保险，求推荐",
            "time": ts_post,
            "quality_tag": "normal",
            "comments": (
                "1. 思宇（保险规划师）: 需要有经纪人帮你负责理赔服务\n"
                "2. 阿翁在明亚-销冠版: 优先配一份意外险再补充医疗险\n"
                "3. 15年保险人的读书笔记与理赔实录: 建议换成百万医疗\n"
                "4. 邻家小姐姐: 欢迎私信交流\n"
                "5. 阿银的保藏笔记: 甲状腺具体什么问题能说说吗？"
            ),
        },
        {
            "note_id": "n_empty_guard",
            "user_id": "u_agent",
            "nickname": "测评号",
            "title": "医疗险对比",
            "desc": "产品对比",
            "time": ts_post,
            "quality_tag": "normal",
            "comments": "1. 普通旁观者: 我觉得还是看个人情况",
        },
    ]

    comment_llm_calls = []

    async def fake_post(self, url, json=None, **kwargs):
        user_content = json["messages"][-1]["content"]
        if "评论内容：" in user_content:
            comment_llm_calls.append(user_content)
            # 模拟小模型虽把 has_real_customer_inquiry 置 True 但 indices 为空 [] 的场景
            resp_obj = {
                "summary": "纯旁观评论",
                "has_ad_or_sitter_or_job_spam": False,
                "has_real_customer_inquiry": True,
                "real_customer_indices": [],
            }
        elif "momo" in user_content:
            resp_obj = {"author_goal": "求给父母推荐保险", "category": "消费者求服务或提问"}
        else:
            resp_obj = {"author_goal": "产品测评", "category": "供方接单或营销推广"}

        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"message": {"content": __import__("json").dumps(resp_obj, ensure_ascii=False)}}
        return mock_resp

    with patch("httpx.AsyncClient.post", new=fake_post), \
         patch("tools.local_ai_tagger.get_system_resource_snapshot", return_value={
             "total_ram_mb": 16384.0, "free_ram_mb": 4096.0, "available_ram_mb": 6000.0,
             "wired_mb": 2000.0, "compressed_mb": 100.0, "swap_total_mb": 8192.0,
             "swap_used_mb": 0.0, "swap_free_mb": 8192.0, "swap_ins": 0, "swap_outs": 0,
             "ollama_rss_mb": 900.0, "python_rss_mb": 100.0, "pressure_level": "normal",
         }):
        await tag_notes_batch_serially(notes=notes, model="qwen3.5:0.8b-q8_0", db_path=db_file)

    # 1. n_all_sales 所有评论均为销售/缓存销售，零评论调用 LLM，主帖仍保留为"帖子"真实需求
    assert len(comment_llm_calls) == 1  # 只调用过 n_empty_guard 的评论判断
    assert notes[0]["has_real_user_voice"] == 1
    assert notes[0]["real_user_voice_location"] == "帖子"
    assert notes[0]["real_user_voice_times"] == f"[主帖] {fmt(ts_post)}"
    assert notes[0]["real_user_voice_comments"] == ""

    # 2. n_empty_guard 模型返回 [] 时严禁把未核实评论全部倒出
    assert notes[1]["has_real_user_voice"] == 0
    assert notes[1]["real_user_voice_location"] == "无"
    assert notes[1]["real_user_voice_comments"] == ""

    # 3. 历史已入库含销售污染的 JSON/时间文本在展示解析层同样自动过滤
    polluted_note = {
        "has_real_user_voice": 1,
        "real_user_voice_location": "帖子和评论区",
        "real_user_voice_times": "[主帖] 2026-12-03 10:00\n[评论·思宇（保险规划师）] 2026-12-03 13:55\n[评论·打工人小李] 2026-12-03 14:00",
        "real_user_voice_comments": json.dumps([
            {"username": "思宇（保险规划师）", "ip_location": "江西", "time": "2026-12-03 13:55", "ts_ms": 1764741300000, "content": "需要有经纪人帮你负责理赔服务"},
            {"username": "打工人小李", "ip_location": "浙江", "time": "2026-12-03 14:00", "ts_ms": 1764741600000, "content": "同问我爸三高怎么买一年多少钱"},
        ], ensure_ascii=False),
    }
    clean_vc = resolve_note_voice_comments_list(polluted_note)
    assert [c["username"] for c in clean_vc] == ["打工人小李"]
    clean_vt = resolve_note_voice_times_display(polluted_note)
    assert "思宇" not in clean_vt
    assert "[主帖] 2026-12-03 10:00" in clean_vt
    assert "[评论·打工人小李] 2026-12-03 14:00" in clean_vt


def test_short_quote_offer_filtered_without_blocking_reimbursement_query():
    """验证“各家都可报”等简短报价抢单被精准过滤，同时不误杀“住院都能报吗”等真实医疗险询价"""
    from tools.local_ai_tagger import (
        is_obvious_sales_or_peer_comment,
        resolve_note_voice_comments_list,
        resolve_note_voice_times_display,
    )

    for bad_text in ("各家都可报", "各家都能报", "我这可出", "可以出单", "报个车牌我帮你报价"):
        hit, _ = is_obvious_sales_or_peer_comment(nickname="心家", content=bad_text)
        assert hit is True, f"Expected sales filter to block: {bad_text}"

    for legit_buyer in (
        "同问！我爸60岁买百万医疗住院都能报吗，大概多少钱一年",
        "请问门诊手术可报销吗，各家买哪家比较划算",
        "帮我算个价或者告诉我一年大概多少钱谢谢",
    ):
        hit, _ = is_obvious_sales_or_peer_comment(nickname="普通车主", content=legit_buyer)
        assert hit is False, f"Expected sales filter NOT to block legit buyer: {legit_buyer}"

    # 历史入库坏案例：主帖正常求推荐，评论区混入“心家: 各家都可报”，展示解析层应彻底剔除该评论与对应时间戳行
    legacy_bad_case = {
        "has_real_user_voice": 1,
        "real_user_voice_location": "帖子和评论区",
        "real_user_voice_times": "[评论·心家] 2026-12-04 13:17\n[主帖] 2026-12-04 12:20",
        "real_user_voice_comments": json.dumps(
            [
                {
                    "username": "心家",
                    "ip_location": "福建",
                    "time": "2026-12-04 13:17",
                    "ts_ms": 1796361420000,
                    "content": "各家都可报",
                }
            ],
            ensure_ascii=False,
        ),
    }
    assert resolve_note_voice_comments_list(legacy_bad_case) == []
    assert resolve_note_voice_times_display(legacy_bad_case) == "[主帖] 2026-12-04 12:20"


def test_voice_first_then_latest_time_sort_and_red_bold_styling(tmp_path):
    """验证排序优先级（真实发声优先 -> 最新时间倒序，主帖+评论取最新）以及真实用户发帖时间标红加粗"""
    import openpyxl
    from tools.email_sender import render_monitor_new_notes_html
    from tools.excel_exporter import build_notes_excel
    from tools.local_ai_tagger import sort_notes_by_real_user_voice

    t_07 = 1796338800000  # 07:00
    t_08 = 1796342400000  # 08:00
    t_10 = 1796349600000  # 10:00
    t_13 = 1796360400000  # 13:00
    t_14 = 1796364000000  # 14:00
    t_15 = 1796367600000  # 15:00
    t_16 = 1796371200000  # 16:00
    t_17 = 1796374800000  # 17:00
    t_18 = 1796378400000  # 18:00
    fmt = lambda ms: datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")

    notes = [
        # 无声音营销帖 (18:00 最新时间，但无真实发声，必须排最后)
        {
            "note_id": "n_no_voice_mkt",
            "title": "保险方案全网对比",
            "nickname": "资深经纪",
            "time": t_18,
            "ai_is_marketing": 1,
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
            "quality_tag": "peer_marketing",
            "note_url": "https://xhs.com/n_no_voice_mkt",
        },
        # 较早的帖子+评论区 (主帖 08:00 + 真实评论 10:00 -> 帖子最新时间 10:00)
        {
            "note_id": "n_old_both",
            "title": "重疾险求推荐",
            "nickname": "普通用户A",
            "time": t_08,
            "ai_is_marketing": 0,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子和评论区",
            "real_user_voice_times": f"[评论·买家中] {fmt(t_10)}\n[主帖] {fmt(t_08)}",
            "quality_tag": "real_user",
            "note_url": "https://xhs.com/n_old_both",
        },
        # 销售主帖(16:00)但评论区有真实买家(14:00) -> 按买家时间 14:00 排序，不能用销售的 16:00
        {
            "note_id": "n_new_comm_only",
            "title": "百万医疗怎么挑",
            "nickname": "顾问小张",
            "time": t_16,
            "ai_is_marketing": 1,
            "creator_is_insurance_sales": 1,
            "has_real_user_voice": 1,
            "real_user_voice_location": "评论区",
            "real_user_voice_times": f"[评论·小王] {fmt(t_14)}",
            "real_user_voice_comments": json.dumps(
                [{"username": "小王", "ip_location": "上海", "time": fmt(t_14), "ts_ms": t_14, "content": "同问多少钱一年"}],
                ensure_ascii=False,
            ),
            "quality_tag": "peer_marketing",
            "note_url": "https://xhs.com/n_new_comm_only",
        },
        # 普通无声音帖 (17:00，排在所有有真实发声之后、无声音营销之前)
        {
            "note_id": "n_no_voice_norm",
            "title": "今天去体检了",
            "nickname": "路人",
            "time": t_17,
            "ai_is_marketing": 0,
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
            "quality_tag": "normal",
            "note_url": "https://xhs.com/n_no_voice_norm",
        },
        # 纯主帖真实发声 (13:00)
        {
            "note_id": "n_new_post",
            "title": "车险续保求推荐",
            "nickname": "车主李",
            "time": t_13,
            "ai_is_marketing": 0,
            "creator_is_insurance_sales": 0,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "real_user_voice_times": f"[主帖] {fmt(t_13)}",
            "quality_tag": "real_user",
            "note_url": "https://xhs.com/n_new_post",
        },
        # 既有主帖(07:00)又有评论区(15:00) -> 取最新 15:00，因此排第一
        {
            "note_id": "n_newer_both",
            "title": "给父母买医疗险求助",
            "nickname": "孝顺女儿",
            "time": t_07,
            "ai_is_marketing": 0,
            "creator_is_insurance_sales": 0,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子和评论区",
            "real_user_voice_times": f"[评论·跟帖宝妈] {fmt(t_15)}\n[主帖] {fmt(t_07)}",
            "real_user_voice_comments": json.dumps(
                [{"username": "跟帖宝妈", "ip_location": "北京", "time": fmt(t_15), "ts_ms": t_15, "content": "同求推荐一家三口方案"}],
                ensure_ascii=False,
            ),
            "quality_tag": "real_user",
            "note_url": "https://xhs.com/n_newer_both",
        },
    ]

    sorted_notes = sort_notes_by_real_user_voice(notes)
    assert [n["note_id"] for n in sorted_notes] == [
        "n_newer_both",     # 有声音, 最新 15:00 (max(07:00, 15:00))
        "n_new_comm_only",  # 有声音, 最新 14:00 (评论区真实客户，压过 13:00 主帖，且不误取 16:00 销售主帖时间)
        "n_new_post",       # 有声音, 最新 13:00
        "n_old_both",       # 有声音, 最新 10:00
        "n_no_voice_norm",  # 无声音普通帖 17:00
        "n_no_voice_mkt",   # 无声音营销帖 18:00
    ]

    html_out = render_monitor_new_notes_html(
        keyword="保险推荐",
        platform_name="小红书",
        new_notes=sorted_notes,
        check_time="2026-12-04 18:30:00",
        show_ai_voice_col=True,
    )
    assert "共 " in html_out
    assert fmt(t_07)[5:] in html_out
    assert fmt(t_13)[5:] in html_out

    xlsx_path = tmp_path / "sorted_red_times.xlsx"
    build_notes_excel(items=sorted_notes, file_path=xlsx_path, include_ai_cols=True)
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    vt_col = headers.index("真实客户发声时间") + 1
    pub_col = headers.index("发布时间") + 1
    # Row 2 对应第 1 条 n_newer_both：真实客户发声时间与发布时间均为红色加粗
    assert ws.cell(row=2, column=vt_col).font.bold is True
    assert str(ws.cell(row=2, column=vt_col).font.color.rgb).endswith("DC2626")
    assert ws.cell(row=2, column=pub_col).font.bold is True
    assert str(ws.cell(row=2, column=pub_col).font.color.rgb).endswith("DC2626")
    # Row 3 对应 n_new_comm_only（销售主帖）：评论发声时间为红色加粗，但主帖发布时间不是红字
    assert ws.cell(row=3, column=vt_col).font.bold is True
    assert str(ws.cell(row=3, column=vt_col).font.color.rgb).endswith("DC2626")
    assert ws.cell(row=3, column=pub_col).font.bold is not True


def test_short_ascii_token_boundary_and_zhongan_sales_whitelist_bypass():
    """回归：PA 不误杀 Mrpanda；众安尊享不再作为硬特征词，但仍应被通用同行营销规则拦截。"""
    from tools.data_filter import classify_note_quality, match_token_in_text
    from tools.local_ai_tagger import match_obvious_insurance_sales_profile

    assert match_token_in_text("PA", "Mrpanda") is False
    assert match_token_in_text("PA", "SPA体验") is False
    assert match_token_in_text("PA", "PA顾问") is True
    assert match_token_in_text("PA", "平安 PA 代理人") is True

    # 新硬词表只保留用户指定词；「众安尊享」不再走硬特征直判
    is_sales, _ = match_obvious_insurance_sales_profile("众安尊享中高端", "")
    assert is_sales is False
    hard_hit, hard_reason = match_obvious_insurance_sales_profile("明亚小李", "")
    assert hard_hit is True and "明亚" in hard_reason

    zhongan_note = {
        "note_id": "6b111034000000001203e066",
        "title": "给娃买中高端医疗险，真的有用吗?",
        "desc": (
            "是不是很多家长都在纠结：给孩子买保险，到底有没有必要升级到中高端医疗？\n"
            "*本产品由众安在线财产保险股份有限公司承保"
        ),
        "nickname": "众安尊享中高端",
    }
    tag, tag_reason = classify_note_quality(zhongan_note, platform="xhs")
    assert tag != "real_user", f"众安官方推广文不应靠保护词「纠结」直接放行: {tag} / {tag_reason}"
    assert tag in ("marketing", "peer_marketing")


@pytest.mark.asyncio
async def test_monitor_dispatch_defers_fresh_note_missing_comments_while_crawling(tmp_path):
    """回归：爬虫仍在页内抓数时，comment_count>0 但评论尚未入库的新帖应暂缓推送，避免漏评。"""
    import config

    from config.db_config import sqlite_db_config

    old_db_path = sqlite_db_config.get("db_path")
    old_enable_comments = getattr(config, "ENABLE_GET_COMMENTS", True)

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.last_crawl_started_ts = time.time()
    monitor_service.sender_pool = None
    monitor_service._sender_pool_signature = None
    monitor_service.current_config = {
        "keywords": "医疗险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "test_auth",
        "receiver_emails": "pagetmore2@126.com",
        "interval_minutes": 60,
        "email_interval_minutes": 5,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }

    now_ms = int(time.time() * 1000)
    note_pending_comments = XhsNote(
        id=99801,
        note_id="pending_015",
        title="求相似背景的哥姐分享经验",
        desc="安徽惠民保如何？众安百万医疗险如何？",
        nickname="🐟🐂🐺",
        ip_location="安徽",
        liked_count="1",
        comment_count="15",
        comments="",
        is_pushed=0,
        add_ts=now_ms,
    )
    note_zero_comments = XhsNote(
        id=99802,
        note_id="ready_000",
        title="求推荐少儿医疗险",
        desc="宝宝一岁半想买医疗险求推荐",
        nickname="普通家长",
        ip_location="安徽",
        liked_count="0",
        comment_count="0",
        comments="",
        is_pushed=0,
        add_ts=now_ms,
    )

    pushed_batches = []

    def fake_send(self_sender, **kwargs):
        for p in kwargs.get("attachments") or []:
            Path(p).unlink(missing_ok=True)
        pushed_batches.append(kwargs.get("subject", ""))
        return {"success": True, "msg": "ok"}

    try:
        sqlite_db_config["db_path"] = str(tmp_path / "empty_comments.db")
        config.ENABLE_GET_COMMENTS = True

        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_send):
            mock_cm.process = MagicMock(returncode=None)
            mock_cm.process.poll.return_value = None
            mock_cm.add_system_log = AsyncMock()

            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = [note_pending_comments, note_zero_comments]
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            # Tick 1：爬虫仍在跑，pending_015 有 15 条评论但 comments 尚未落库 -> 暂缓，只推 ready_000
            await monitor_service._dispatch_tick()
            assert "ready_000" in monitor_service.seen_note_ids
            assert "pending_015" not in monitor_service.seen_note_ids
            assert len(pushed_batches) == 1
            assert any("防漏评保护" in str(c.args[0]) for c in mock_cm.add_system_log.call_args_list)

            # Tick 2：评论入库或本轮爬虫结束 -> pending_015 放行补推
            note_pending_comments.comments = "1. [2026-12-04 23:55 | IP:安徽] 路人: 爸妈适合买哪个"
            mock_res.scalars.return_value.all.return_value = [note_pending_comments]
            await monitor_service._dispatch_tick()
            assert "pending_015" in monitor_service.seen_note_ids
            assert len(pushed_batches) == 2
    finally:
        if old_db_path is not None:
            sqlite_db_config["db_path"] = old_db_path
        config.ENABLE_GET_COMMENTS = old_enable_comments
        monitor_service.is_running = False
        monitor_service.status = "idle"
        monitor_service.is_crawling = False
        monitor_service.seen_note_ids.clear()
        monitor_service.current_config = {}


def test_default_2b_model_and_sales_quote_comment_filters():
    """回归：默认模型锁定 2B，补充“可以报价”与车险“发行驶证给我/免费核算报价”硬规则拦截。"""
    from tools.data_filter import classify_note_quality
    from tools.local_ai_tagger import DEFAULT_AI_MODEL, is_obvious_sales_or_peer_comment

    assert DEFAULT_AI_MODEL == "qwen3.5:2b-q4_K_M"

    for content in ("买了吗，可以报价", "可以报价的", "免费给你核算报价", "发行驶证我给你算下"):
        hit, _ = is_obvious_sales_or_peer_comment(nickname="路人车主", content=content)
        assert hit is True, f"应命中销售报价评论规则: {content}"

    car_ad_note = {
        "note_id": "6b1276a9000000000902c32e",
        "title": "开车久了，才懂车险真正的意义🚘",
        "desc": "做车险14年，车险到期可以发行驶证给我，免费给你核算报价，对比不吃亏。",
        "nickname": "我母鸡啊",
    }
    qtag, _ = classify_note_quality(car_ad_note, platform="xhs")
    assert qtag == "peer_marketing"


@pytest.mark.asyncio
async def test_insurance_type_classification_and_propagation(tmp_path):
    """验证开启AI真实声音打标时，一并计算8大保险类型并透传至入库、邮件HTML与Excel。"""
    import httpx
    import openpyxl
    from tools.local_ai_tagger import (
        INSURANCE_TYPES,
        LocalOllamaTagger,
        infer_insurance_types_from_text,
        normalize_insurance_type,
        resolve_combined_insurance_type,
    )
    from tools.email_sender import render_monitor_new_notes_html
    from tools.excel_exporter import build_notes_excel

    assert INSURANCE_TYPES == ("健康险", "意外险", "医疗险", "寿险", "投资保险", "宠物险", "财产险", "车险")

    # 1. Deterministic coverage across all 8 types + edge cases
    cases = [
        ("30岁女性重疾险避坑指南", "健康险"),
        ("给员工买团体意外险还是学平险", "意外险"),
        ("求推荐百万医疗险，尊享e生怎么样", "医疗险"),
        ("房贷30年想买定期寿险选定海柱", "寿险"),
        ("增额终身寿和快返年金险哪个IRR高", "投资保险"),  # must NOT misclassify as 寿险
        ("猫咪宠物医疗险一年多少钱", "宠物险"),          # must NOT misclassify as 医疗险
        ("刚装修新房有必要买家庭财产险吗", "财产险"),
        ("给我家小学生买学平险，最好带第三者责任险", "意外险"),
        ("第三年续保只买交强险和三者险", "车险"),
    ]
    for sample_text, expected_type in cases:
        hits = infer_insurance_types_from_text(sample_text)
        assert hits == [expected_type], f"{sample_text} -> {hits}"

    assert normalize_insurance_type("宠物保险") == "宠物险"
    assert normalize_insurance_type("分红险") == "投资保险"
    assert normalize_insurance_type("非保险") == "非保险"

    # Spam pet ad under 意外险 post must NOT pollute 意外险 when comment_has_real_voice=False
    assert resolve_combined_insurance_type(
        post_text="给员工买意外险",
        comment_text="要不要看看平安的爱宠保障卡 2.0",
        post_llm_raw="意外险",
        comment_llm_raw="意外险",
        comment_has_real_voice=False,
    ) == "意外险"

    # Non-specific post filled from customer comment
    assert resolve_combined_insurance_type(
        post_text="想买保险求推荐",
        comment_text="请问猫咪宠物保险一年多少钱",
        post_llm_raw="未明确",
        comment_llm_raw="宠物险",
        comment_has_real_voice=True,
    ) == "宠物险"

    # Gate: without real user voice, insurance type stays empty even if post/comment mentions insurance keywords
    assert resolve_combined_insurance_type(
        post_text="职工个税专项附加扣除 #税优健康险",
        post_llm_raw="健康险",
        post_has_real_voice=False,
        comment_has_real_voice=False,
    ) == ""

    # Comment-only real voice prioritizes real buyer comment's insurance type over unrelated post topic
    assert resolve_combined_insurance_type(
        post_text="意外险科普分享",
        comment_text="请问我想给家里猫买宠物险多少钱",
        post_llm_raw="意外险",
        comment_llm_raw="宠物险",
        post_has_real_voice=False,
        comment_has_real_voice=True,
    ) == "宠物险"

    # 2. LocalOllamaTagger.classify_single_note integrates LLM insurance_type + rules cleanly
    tagger = LocalOllamaTagger(model="qwen3.5:2b-q4_K_M", keep_alive="0")

    async def fake_post(url, json=None, **kwargs):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        user_txt = json["messages"][-1]["content"]
        if "评论内容：" in user_txt:
            if "宠物保险" in user_txt:
                payload = {
                    "summary": "1号想给猫咪买宠物保险",
                    "has_ad_or_sitter_or_job_spam": False,
                    "has_real_customer_inquiry": True,
                    "real_customer_indices": [1],
                    "insurance_type": "宠物险",
                }
            else:
                payload = {
                    "summary": "1号是真实车主询问车险保费",
                    "has_ad_or_sitter_or_job_spam": False,
                    "has_real_customer_inquiry": True,
                    "real_customer_indices": [1],
                    "insurance_type": "车险",
                }
        elif "喂猫" in user_txt:
            payload = {
                "author_goal": "找人过年上门喂猫",
                "category": "消费者求服务或提问",
                "insurance_type": "非保险",
            }
        elif "专项附加扣除" in user_txt:
            payload = {
                "author_goal": "分享个税专项附加扣除和税优健康险知识科普",
                "category": "纯观点讨论",
                "insurance_type": "健康险",
            }
        elif "保单的4种用法" in user_txt:
            payload = {
                "author_goal": "保险自媒体科普重疾险和保单用途",
                "category": "供方接单或营销推广",
                "insurance_type": "健康险",
            }
        else:
            payload = {
                "author_goal": "车主想买第一年新车保险求推荐",
                "category": "消费者求服务或提问",
                "insurance_type": "车险",
            }
        mock_resp.json.return_value = {"message": {"content": __import__("json").dumps(payload, ensure_ascii=False)}}
        return mock_resp

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        async with httpx.AsyncClient() as client:
            res_auto = await tagger.classify_single_note(
                client,
                {
                    "note_id": "ins_type_1",
                    "nickname": "提车小白",
                    "title": "刚提新车第一年保费花了5800贵吗",
                    "desc": "坐标上海求推荐靠谱方案",
                    "comments": "1. [2026-12-06 10:00 | IP:上海] 小张: 同问新能源第一年续保多少钱",
                },
            )
            assert res_auto["insurance_type"] == "车险"
            assert res_auto["has_real_user_voice"] == 1

            res_non_ins = await tagger.classify_single_note(
                client,
                {
                    "note_id": "ins_type_2",
                    "nickname": "铲屎官",
                    "title": "求浦东上门喂猫",
                    "desc": "过年回家五天",
                    "comments": "",
                },
            )
            assert res_non_ins["insurance_type"] == "非保险"

            # Pure discussion / knowledge sharing with NO real voice -> insurance_type MUST be ""
            res_no_voice = await tagger.classify_single_note(
                client,
                {
                    "note_id": "ins_type_3",
                    "nickname": "小丁",
                    "title": "职工个税专项附加扣除",
                    "desc": "#税优健康险",
                    "comments": "",
                },
            )
            assert res_no_voice["has_real_user_voice"] == 0
            assert res_no_voice["insurance_type"] == ""

            # Marketing post with NO real voice in post, BUT real customer inquiry in comment -> uses comment's type
            res_comm_voice = await tagger.classify_single_note(
                client,
                {
                    "note_id": "ins_type_4",
                    "nickname": "娜姐的百保箱",
                    "title": "一张保单的4种用法，买对健康险钱不白花",
                    "desc": "#重疾险",
                    "comments": "1. [2026-12-06 10:10 | IP:上海] 猫奴: 请问宠物保险有推荐吗",
                },
            )
            assert res_comm_voice["has_real_user_voice"] == 1
            assert res_comm_voice["real_user_voice_location"] == "评论区"
            assert res_comm_voice["insurance_type"] == "宠物险"

    # 3. Verify HTML + Excel rendering shows 保险类型 ONLY on real-voice rows, and omits column if none exist
    export_rows = [
        {
            "note_id": "row_car",
            "title": "新车保费求对比",
            "desc": "交强险加三者300",
            "nickname": "车主A",
            "quality_tag": "real_user",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子和评论区",
            "insurance_type": "车险",
            "ai_tag_reason": "真实买车险求助",
        },
        {
            "note_id": "row_pet",
            "title": "小猫体检",
            "desc": "想顺便看宠物险",
            "nickname": "猫奴B",
            "quality_tag": "real_user",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "insurance_type": "宠物险",
            "ai_tag_reason": "真实宠物投保求助",
        },
        {
            "note_id": "row_no_voice_stale",
            "title": "职工个税专项附加扣除",
            "desc": "#税优健康险",
            "nickname": "小丁",
            "quality_tag": "normal",
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
            "insurance_type": "健康险",  # even if stale in DB, display must suppress it!
            "ai_tag_reason": "知识科普",
        },
    ]
    html_with = render_monitor_new_notes_html(
        keyword="求推荐保险",
        platform_name="小红书",
        new_notes=export_rows,
        check_time="2026-12-07 09:30:00",
        show_ai_voice_col=True,
    )
    assert "相关险种：" in html_with
    assert "车险" in html_with
    assert "宠物险" in html_with
    assert "💚 健康险" not in html_with
    assert "险种:健康险" not in html_with

    html_all_no_voice = render_monitor_new_notes_html(
        keyword="健康险",
        platform_name="小红书",
        new_notes=[export_rows[2]],
        check_time="2026-12-07 09:30:00",
        show_ai_voice_col=True,
    )
    assert "保险类型" not in html_all_no_voice

    html_without = render_monitor_new_notes_html(
        keyword="求推荐保险",
        platform_name="小红书",
        new_notes=[{"note_id": "plain", "title": "普通贴", "quality_tag": "normal"}],
        check_time="2026-12-07 09:30:00",
        show_ai_voice_col=False,
    )
    assert "保险类型" not in html_without

    xlsx_path = tmp_path / "ins_type_export.xlsx"
    build_notes_excel(items=export_rows, file_path=xlsx_path, include_ai_cols=True)
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "保险类型" in headers
    col_it = headers.index("保险类型") + 1
    assert ws.cell(row=2, column=col_it).value == "车险"
    assert ws.cell(row=3, column=col_it).value == "宠物险"
    assert ws.cell(row=4, column=col_it).value == "-"


def test_sort_real_voice_comment_missing_ts_falls_back_to_post_time():
    """评论区有真实声音但未能解析出评论时间戳时，应回退使用主帖时间排序，而非按 0 沉底。"""
    t_09 = 1796605200000
    t_12 = 1796616000000
    t_15 = 1796626800000

    notes = [
        {
            "note_id": "post_09",
            "title": "早上求推荐",
            "time": t_09,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "real_user_voice_times": "",
            "creator_is_insurance_sales": 0,
        },
        {
            "note_id": "comm_no_ts_15",
            "title": "下午贴评论有真实需求但缺评论时间戳",
            "time": t_15,
            "has_real_user_voice": 1,
            "real_user_voice_location": "评论区",
            "real_user_voice_times": "",
            "real_user_voice_comments": "",
            "creator_is_insurance_sales": 0,
        },
        {
            "note_id": "post_12",
            "title": "中午求推荐",
            "time": t_12,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "real_user_voice_times": "",
            "creator_is_insurance_sales": 0,
        },
    ]
    sorted_notes = sort_notes_by_real_user_voice(notes)
    assert [n["note_id"] for n in sorted_notes] == ["comm_no_ts_15", "post_12", "post_09"]


@pytest.mark.asyncio
async def test_model_fallback_switches_on_failure(monkeypatch):
    """首选模型失败时自动切到下一个候选模型，并记录最终真正生效的模型。"""
    from tools import utils
    from tools.local_ai_tagger import LocalOllamaTagger

    schema = {"type": "object", "properties": {"intent": {"type": "string"}}, "required": ["intent"]}
    calls = []
    infos: list[str] = []
    monkeypatch.setattr(utils.logger, "info", lambda msg: infos.append(str(msg)))

    async def fake_post(url, json=None, headers=None, **kw):
        calls.append(json["model"])
        mock_resp = MagicMock()
        if json["model"] == "BAD-MODEL:1":
            mock_resp.status_code = 500
            mock_resp.text = "overloaded"
            mock_resp.json.return_value = {}
        else:
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "message": {"content": '{"intent": "明确求购"}'}
            }
        return mock_resp

    tagger = LocalOllamaTagger(models=["BAD-MODEL:1", "qwen3.5:4b"])
    client = httpx.AsyncClient()
    client.post = fake_post
    result = await tagger._chat_json(client, "sys", "user", schema)

    assert result == {"intent": "明确求购"}
    assert calls == ["BAD-MODEL:1", "qwen3.5:4b"]
    assert tagger.model == "qwen3.5:4b"
    assert any(
        "AI调用 最终使用模型: qwen3.5:4b" in msg and "备用接管" in msg
        for msg in infos
    ), infos


def test_model_candidates_route_local_and_remote():
    """多选候选按模型名各自路由：本地 tag -> ollama，远程命名空间 -> openai。"""
    from tools.local_ai_tagger import LocalOllamaTagger

    tagger = LocalOllamaTagger(models=["z-ai/glm-5.3-flash", "qwen3.5:4b"])
    assert tagger.model_names == ["z-ai/glm-5.3-flash", "qwen3.5:4b"]
    cands = tagger._candidates
    assert cands[0]["provider"] == "openai"
    assert cands[0]["is_remote"] is True
    assert cands[1]["provider"] == "ollama"
    assert "11434" in cands[1]["base_url"]  # 本地模型强制回落本机 Ollama
    # 单值向后兼容
    single = LocalOllamaTagger(model="qwen3.5:2b-q4_K_M")
    assert single.model_names == ["qwen3.5:2b-q4_K_M"]








def test_eol_model_names_normalized_to_successors():
    """已下线模型的旧配置名自动映射到后继版本。"""
    from tools.local_ai_tagger import LocalOllamaTagger, normalize_model_name

    assert normalize_model_name("z-ai/glm-5.3") == "z-ai/glm-5.3-flash"
    assert normalize_model_name("moonshotai/kimi-k2.6") == "moonshotai/kimi-k3.1-pro"
    assert normalize_model_name("qwen3.5:4b") == "qwen3.5:4b"
    tagger = LocalOllamaTagger(models=["z-ai/glm-5.3"])
    assert tagger.model_names == ["z-ai/glm-5.3-flash"]


def test_add_local_fallbacks_appends_only_local_installed():
    """本地兜底只追加未重复的本地模型，去重且不覆盖首选。"""
    from tools.local_ai_tagger import LocalOllamaTagger

    tagger = LocalOllamaTagger(models=["z-ai/glm-5.3-flash"])
    added = tagger.add_local_fallbacks(["qwen3.5:4b", "qwen3.5:4b", "z-ai/glm-5.3-flash"])
    assert added == 1
    assert tagger.model_names == ["z-ai/glm-5.3-flash", "qwen3.5:4b"]
    assert tagger._candidates[1]["provider"] == "ollama"
    assert "11434" in tagger._candidates[1]["base_url"]


def test_payload_log_compact_and_detailed_format():
    """结构化 payload 日志：终端压成单行摘要，文件展开为缩进 JSON。"""
    from tools.utils import (
        CompactFormatter,
        DetailedFormatter,
        _format_payload_compact,
        _format_payload_detailed,
    )

    note = {
        "note_id": "abc123", "title": "支付宝宠物保险避雷", "type": "normal",
        "source_keyword": "宠物险", "avatar": "http://x/" + "a" * 100,
        "desc": "很长" * 50, "quality_tag": "normal",
    }
    msg = f"[store.xhs.update_xhs_note] xhs note: {note}"

    compact = _format_payload_compact(msg)
    assert "\n" not in compact
    assert "note_id=abc123" in compact
    assert "title=支付宝宠物保险避雷" in compact
    assert "a" * 100 not in compact  # 长字段被截断，不刷屏
    assert "(+" in compact  # 提示还有更多字段

    detailed = _format_payload_detailed(msg)
    assert "\n" in detailed
    assert '"note_id": "abc123"' in detailed
    assert '"title": "支付宝宠物保险避雷"' in detailed

    # 普通消息不受影响
    assert _format_payload_compact("普通日志一条") == "普通日志一条"
    assert _format_payload_detailed("普通日志一条") == "普通日志一条"


def test_payload_log_compact_and_detailed_format():
    """结构化 payload 日志：终端压成单行摘要，文件展开为缩进 JSON。"""
    from tools.utils import (
        CompactFormatter,
        DetailedFormatter,
        _format_payload_compact,
        _format_payload_detailed,
    )

    note = {
        "note_id": "abc123", "title": "支付宝宠物保险避雷", "type": "normal",
        "source_keyword": "宠物险", "avatar": "http://x/" + "a" * 100,
        "desc": "很长" * 50, "quality_tag": "normal",
    }
    msg = f"[store.xhs.update_xhs_note] xhs note: {note}"

    compact = _format_payload_compact(msg)
    assert "\n" not in compact
    assert "note_id=abc123" in compact
    assert "title=支付宝宠物保险避雷" in compact
    assert "a" * 100 not in compact  # 长字段被截断，不刷屏
    assert "(+" in compact  # 提示还有更多字段

    detailed = _format_payload_detailed(msg)
    assert "\n" in detailed
    assert '"note_id": "abc123"' in detailed
    assert '"title": "支付宝宠物保险避雷"' in detailed

    # 普通消息不受影响
    assert _format_payload_compact("普通日志一条") == "普通日志一条"
    assert _format_payload_detailed("普通日志一条") == "普通日志一条"


def test_ai_api_config_file_fallback_and_env_override(monkeypatch, tmp_path):
    """云端 AI API 配置随仓库同步：环境变量 > config/ai_api_config.json；空串视为未设置。"""
    from tools import local_ai_tagger as tagger

    monkeypatch.setattr(tagger, "_AI_API_FILE_CFG", {
        "provider": "openai",
        "base_url": "https://example.com/v1",
        "api_key": "file-key",
        "model": "z-ai/glm-5.3-flash",
        "reasoning_effort": "low",
        "auto_local_fallback": True,
    })
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("AI_API_KEY", raising=False)
    # 无环境变量时用仓库配置兜底
    assert tagger._ai_setting("AI_MODEL", "model") == "z-ai/glm-5.3-flash"
    assert tagger._ai_setting("AI_API_KEY", "api_key") == "file-key"

    # 本机环境变量优先
    monkeypatch.setenv("AI_MODEL", "qwen3.5:4b")
    monkeypatch.setenv("AI_API_KEY", "env-key")
    assert tagger._ai_setting("AI_MODEL", "model") == "qwen3.5:4b"
    assert tagger._ai_setting("AI_API_KEY", "api_key") == "env-key"

    # 空字符串视为未设置，回落仓库配置
    monkeypatch.setenv("AI_API_KEY", "")
    assert tagger._ai_setting("AI_API_KEY", "api_key") == "file-key"

    # 可指定配置文件路径；显式空串则禁用（测试隔离）
    cfg = tmp_path / "ai.json"
    cfg.write_text('{"provider":"openai","api_key":"k1"}', encoding="utf-8")
    monkeypatch.setenv("AI_API_CONFIG_FILE", str(cfg))
    assert tagger._load_ai_api_config().get("api_key") == "k1"
    monkeypatch.setenv("AI_API_CONFIG_FILE", "")
    assert tagger._load_ai_api_config() == {}


@pytest.mark.asyncio
async def test_remote_fallback_precedes_sorted_local_models(monkeypatch):
    """远程首选 -> 其它远程模型 -> 本机 Ollama（大参数模型排在 0.8b 前）。"""
    from tools import local_ai_tagger as tagger

    t = tagger.LocalOllamaTagger(
        models=["nvidia/nemotron-3-ultra-550b-a55b"],
        api_key="test-key",
    )
    ordered_local = sorted(
        ["qwen3.5:0.8b-q8_0", "qwen3.5:2b-q4_K_M"],
        key=tagger._ollama_model_sort_key,
    )
    assert ordered_local == ["qwen3.5:2b-q4_K_M", "qwen3.5:0.8b-q8_0"]

    monkeypatch.setattr(tagger, "probe_installed_ollama_models", AsyncMock(return_value=ordered_local))
    remote_added, local_added = await tagger._attach_default_fallbacks(t)
    assert remote_added >= 1 and local_added == 2
    names = t.model_names
    assert names[0] == "nvidia/nemotron-3-ultra-550b-a55b"
    assert names[-2:] == ["qwen3.5:2b-q4_K_M", "qwen3.5:0.8b-q8_0"]
    assert all("/" in n for n in names[:-2])


def test_extract_creator_info_from_minified_html_with_trailing_script():
    """同含多个 <script> 的压缩 HTML 不再因贪婪正则吞掉后续脚本而 JSON 解析失败。"""
    from media_platform.xhs.extractor import XiaoHongShuExtractor

    html = (
        '<html><script>window.__INITIAL_STATE__={"user":{"userPageData":'
        '{"basicInfo":{"nickname":"泰菲TaiF","desc":"养狗日常"},"interactions":[]}}}'
        '</script><script>window.__EXTRA__=1;</script></html>'
    )
    res = XiaoHongShuExtractor().extract_creator_info_from_html(html)
    assert res == {"basicInfo": {"nickname": "泰菲TaiF", "desc": "养狗日常"}, "interactions": []}


def test_strong_buyer_signal_covers_group_buy_and_broker_seek():
    from tools.local_ai_tagger import _match_strong_buyer_signal

    assert _match_strong_buyer_signal("求靠谱的保险经纪人", "想为家人挑选医疗险")
    assert _match_strong_buyer_signal("友友们，才发现平安宠物险拼团🔥🔥", "人多便宜，有一起的嘛？")


@pytest.mark.asyncio
async def test_openai_none_reasoning_and_400_fallback(monkeypatch):
    """默认发送 reasoning_effort=none + enable_thinking=false，遇到 400 自动逐级剥离重试。"""
    from tools import local_ai_tagger as tagger

    monkeypatch.setattr(tagger, "DEFAULT_AI_REASONING_EFFORT", "none")
    sent_payloads = []

    async def fake_post(url, json=None, headers=None, **kw):
        sent_payloads.append(dict(json or {}))
        mock_resp = MagicMock()
        if "chat_template_kwargs" in (json or {}):
            mock_resp.status_code = 400
            mock_resp.text = "unsupported chat_template_kwargs"
            return mock_resp
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]
        }
        return mock_resp

    t = tagger.LocalOllamaTagger(models=["nvidia/nemotron-3-ultra-550b-a55b"], api_key="k")
    client = tagger.httpx.AsyncClient()
    client.post = fake_post
    res = await t._chat_json_openai(
        client, [{"role": "user", "content": "hi"}], {"type": "object"}, max_predict=256
    )
    assert res == {"ok": True}
    assert sent_payloads[0]["reasoning_effort"] == "none"
    assert sent_payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent_payloads[0]["max_tokens"] >= 1536
    assert "chat_template_kwargs" not in sent_payloads[1]


def test_extract_creator_info_handles_new_set_js_literal():
    """作者主页 __INITIAL_STATE__ 含 new Set([]) 等 JS 字面量时仍能正常解析。"""
    from media_platform.xhs.extractor import XiaoHongShuExtractor

    html = (
        '<html><script>window.__INITIAL_STATE__={"user":{"userPageData":'
        '{"basicInfo":{"nickname":"测试作者","desc":"简介"},"interactions":[]}},'
        '"documentPip":{"pendingNoteIds":new Set([]),"errors":{},"x":undefined}}'
        '</script></html>'
    )
    res = XiaoHongShuExtractor().extract_creator_info_from_html(html)
    assert res == {"basicInfo": {"nickname": "测试作者", "desc": "简介"}, "interactions": []}


@pytest.mark.asyncio
async def test_failed_model_skipped_during_cooldown(monkeypatch):
    """模型失败后进入冷却：同批次后续调用直接跳过，不再反复重试拖慢整批。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "MODEL_FAIL_COOLDOWN_SECONDS", 120.0)
    calls = []

    async def fake_post(url, json=None, headers=None, **kw):
        calls.append(json["model"])
        resp = MagicMock()
        if json["model"] == "BAD:1":
            resp.status_code = 500
            resp.text = "overloaded"
            resp.json.return_value = {}
        else:
            resp.status_code = 200
            resp.json.return_value = {"message": {"content": '{"intent": "求购"}'}}
        return resp

    t = tagger_mod.LocalOllamaTagger(models=["BAD:1", "qwen3.5:4b"])
    client = tagger_mod.httpx.AsyncClient()
    client.post = fake_post
    schema = {"type": "object", "properties": {"intent": {"type": "string"}}}

    r1 = await t._chat_json(client, "sys", "u", schema)
    r2 = await t._chat_json(client, "sys", "u", schema)
    assert r1 == r2 == {"intent": "求购"}
    assert calls == ["BAD:1", "qwen3.5:4b", "qwen3.5:4b"]


@pytest.mark.asyncio
async def test_remote_request_uses_shorter_timeout(monkeypatch):
    """远程模型单次请求使用独立短超时（默认 30s），不再沿用本地 90s。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "REMOTE_AI_TIMEOUT_SECONDS", 25.0)
    seen_timeouts = []

    async def fake_post(url, json=None, headers=None, **kw):
        seen_timeouts.append(kw.get("timeout"))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]
        }
        return resp

    t = tagger_mod.LocalOllamaTagger(models=["nvidia/nemotron-3-ultra-550b-a55b"], api_key="k")
    client = tagger_mod.httpx.AsyncClient()
    client.post = fake_post
    res = await t._chat_json_openai(
        client, [{"role": "user", "content": "hi"}], {"type": "object"}, max_predict=256
    )
    assert res == {"ok": True}
    assert seen_timeouts and seen_timeouts[0].read == 25.0


def test_auto_remote_fallbacks_capped(monkeypatch):
    """自动追加的备用远程模型有上限，避免候选链过长。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "MAX_AUTO_REMOTE_FALLBACKS", 2)
    t = tagger_mod.LocalOllamaTagger(models=["z-ai/glm-5.3-flash"], api_key="k")
    added = t.add_remote_fallbacks()
    assert added == 2
    assert len(t.model_names) == 3


def test_extract_creator_info_handles_new_set_js_literal():
    """作者主页 __INITIAL_STATE__ 含 new Set([]) 等 JS 字面量时仍能正常解析。"""
    from media_platform.xhs.extractor import XiaoHongShuExtractor

    html = (
        '<html><script>window.__INITIAL_STATE__={"user":{"userPageData":'
        '{"basicInfo":{"nickname":"测试作者","desc":"简介"},"interactions":[]}},'
        '"documentPip":{"pendingNoteIds":new Set([]),"errors":{},"x":undefined}}'
        '</script></html>'
    )
    res = XiaoHongShuExtractor().extract_creator_info_from_html(html)
    assert res == {"basicInfo": {"nickname": "测试作者", "desc": "简介"}, "interactions": []}


@pytest.mark.asyncio
async def test_failed_model_skipped_during_cooldown(monkeypatch):
    """模型失败后进入冷却：同批次后续调用直接跳过，不再反复重试拖慢整批。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "MODEL_FAIL_COOLDOWN_SECONDS", 120.0)
    calls = []

    async def fake_post(url, json=None, headers=None, **kw):
        calls.append(json["model"])
        resp = MagicMock()
        if json["model"] == "BAD:1":
            resp.status_code = 500
            resp.text = "overloaded"
            resp.json.return_value = {}
        else:
            resp.status_code = 200
            resp.json.return_value = {"message": {"content": '{"intent": "求购"}'}}
        return resp

    t = tagger_mod.LocalOllamaTagger(models=["BAD:1", "qwen3.5:4b"])
    client = tagger_mod.httpx.AsyncClient()
    client.post = fake_post
    schema = {"type": "object", "properties": {"intent": {"type": "string"}}}

    r1 = await t._chat_json(client, "sys", "u", schema)
    r2 = await t._chat_json(client, "sys", "u", schema)
    assert r1 == r2 == {"intent": "求购"}
    assert calls == ["BAD:1", "qwen3.5:4b", "qwen3.5:4b"]


@pytest.mark.asyncio
async def test_remote_request_uses_shorter_timeout(monkeypatch):
    """远程模型单次请求使用独立短超时（默认 30s），不再沿用本地 90s。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "REMOTE_AI_TIMEOUT_SECONDS", 25.0)
    seen_timeouts = []

    async def fake_post(url, json=None, headers=None, **kw):
        seen_timeouts.append(kw.get("timeout"))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]
        }
        return resp

    t = tagger_mod.LocalOllamaTagger(models=["nvidia/nemotron-3-ultra-550b-a55b"], api_key="k")
    client = tagger_mod.httpx.AsyncClient()
    client.post = fake_post
    res = await t._chat_json_openai(
        client, [{"role": "user", "content": "hi"}], {"type": "object"}, max_predict=256
    )
    assert res == {"ok": True}
    assert seen_timeouts and seen_timeouts[0].read == 25.0


def test_auto_remote_fallbacks_capped(monkeypatch):
    """自动追加的备用远程模型有上限，避免候选链过长。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "MAX_AUTO_REMOTE_FALLBACKS", 2)
    t = tagger_mod.LocalOllamaTagger(models=["z-ai/glm-5.3-flash"], api_key="k")
    added = t.add_remote_fallbacks()
    assert added == 2
    assert len(t.model_names) == 3


def test_final_used_model_is_highlighted_in_console_only(monkeypatch):
    """最终模型只在终端高亮；日志文件/非 TTY 保持纯文本，便于检索。"""
    import logging
    from tools import utils as u

    rec = logging.LogRecord(
        "MediaCrawler", logging.INFO, __file__, 1,
        "🎯 [AI打标] 笔记 abc 主帖 最终使用模型: z-ai/glm-5.3-flash（候选 1/3）", (), None,
    )

    monkeypatch.setattr(u, "_USE_COLOR", True)
    out = u.CompactFormatter().format(rec)
    assert "\033[1;35m最终使用模型: z-ai/glm-5.3-flash\033[0m" in out
    assert "候选 " in out  # 其它高亮规则仍正常工作

    monkeypatch.setattr(u, "_USE_COLOR", False)
    plain = u.CompactFormatter().format(rec)
    assert "\033" not in plain
    assert "最终使用模型: z-ai/glm-5.3-flash" in plain

    detailed = u.DetailedFormatter().format(rec)
    assert "\033" not in detailed
    assert "最终使用模型: z-ai/glm-5.3-flash" in detailed


def test_action_words_and_ai_conclusion_are_highlighted(monkeypatch):
    """动作词（抓取/跳过/等待/打标）与 AI 打标结论都要在终端高亮。"""
    import logging
    from tools import utils as u

    monkeypatch.setattr(u, "_USE_COLOR", True)

    rec = logging.LogRecord(
        "MediaCrawler", logging.INFO, __file__, 1,
        "🤖 [AI打标 1/10] abc123 《宠物险求助》 => 非营销 | 真实用户声音: 帖子 | 保险类型: 宠物险 | 耗时 1.2s",
        (), None,
    )
    out = u.CompactFormatter().format(rec)
    assert "\033[1;36m打标\033[0m" in out
    assert "\033[1;32m=> 非营销 | 真实用户声音: 帖子 | 保险类型: 宠物险" in out

    for verb in ("抓取", "跳过", "等待"):
        line = u.colorize_console_line(f"CRAWLER: [{verb}] 任务进行中")
        assert f"\033[1;36m{verb}\033[0m" in line


@pytest.mark.asyncio
async def test_remote_api_batch_does_not_log_local_performance(monkeypatch):
    """远程 API 打标不采集、不展示本机内存/Swap 性能信息。"""
    from tools import local_ai_tagger as tagger_mod

    notes = [{
        "note_id": "remote_note_1",
        "user_id": "remote_user_1",
        "nickname": "路人甲",
        "title": "宠物险怎么买",
        "desc": "想给猫买份保险",
        "comments": "",
    }]
    logs: list[str] = []

    async def fake_log(msg, level="info"):
        logs.append(str(msg))

    def fail_snapshot():
        raise AssertionError("远程 API 模式不应采集本机性能快照")

    async def no_fallback(tagger):
        return 0, 0

    class FakeResp:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "intent": "明确求购",
                            "insurance_type": "宠物险",
                            "post_is_marketing": False,
                            "post_has_real_voice": True,
                            "reason": "想给宠物买保险",
                        }, ensure_ascii=False)
                    }
                }]
            }

    async def fake_post(self, url, json=None, **kwargs):
        return FakeResp()

    monkeypatch.setattr(tagger_mod, "get_system_resource_snapshot", fail_snapshot)
    monkeypatch.setattr(tagger_mod, "_attach_default_fallbacks", no_fallback)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    summary = await tagger_mod.tag_notes_batch_serially(
        notes=notes,
        model="z-ai/glm-5.3-flash",
        api_key="k",
        enable_post_tag=True,
        log_fn=fake_log,
    )

    assert summary["checked_count"] == 1
    assert any("远程API" in msg for msg in logs), logs
    assert not any(
        token in msg
        for msg in logs
        for token in ("内存", "Swap", "Ollama", "可用", "keep_alive")
    ), logs


def test_failure_log_lines_are_red_in_console(monkeypatch):
    """失败日志整行标红：Python 日志 / CRAWLER / SYSTEM 统一走同一判定，说明性文案不误伤。"""
    import logging
    from tools import utils as u

    monkeypatch.setattr(u, "_USE_COLOR", True)

    # 1) 关键词命中 -> 整行红
    line = u.colorize_console_line("CRAWLER: 14:13:54 WRN crawler [保险销售排查] 获取作者主页简介失败 (uid): Expecting value")
    assert line.startswith("\033[1;31m") and line.endswith("\033[0m")
    # 2) error 级别 SYSTEM 行 -> 整行红
    assert u.colorize_console_line("SYSTEM: ❌ [发信失败] xxx", level="error").startswith("\033[1;31m")
    # 3) 普通信息不标红
    normal = "CRAWLER: 14:14:21 INF crawler [PROGRESS] item 5/200 collected: xxx"
    out_normal = u.colorize_console_line(normal)
    assert not out_normal.startswith("\033[1;31m")
    assert "\033[1;33m5/200\033[0m" in out_normal  # 通用高亮已覆盖 CRAWLER/SYSTEM 行
    # 4) 说明性文案“失败自动切换”/正常停顿“防风控”不误伤
    assert u.is_failure_log_line("[AI打标] 候选模型链（失败自动切换）: a -> b") is False
    assert u.is_failure_log_line("抓下一篇前停顿（防风控）") is False
    assert u.is_failure_log_line("模型 z-ai/glm-5.3-flash 失败(ReadTimeout): timeout") is True

    # 5) CompactFormatter：失败行整行红，非失败行保持原有级别色
    rec_fail = logging.LogRecord(
        "x", logging.WARNING, __file__, 1,
        "[AI打标] 模型 z-ai/glm-5.3-flash 失败(ReadTimeout): timeout", (), None,
    )
    out_fail = u.CompactFormatter().format(rec_fail)
    assert "\033[1;31m" in out_fail and "失败" in out_fail
    rec_ok = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "候选模型链（失败自动切换）: a -> b", (), None,
    )
    out_ok = u.CompactFormatter().format(rec_ok)
    assert not out_ok.startswith("\033[1;31m")

    # 6) 非 TTY（文件/重定向）不输出 ANSI
    monkeypatch.setattr(u, "_USE_COLOR", False)
    assert u.colorize_console_line("SYSTEM: 发送失败") == "SYSTEM: 发送失败"

    # 7) crawler_manager 日志分级：中文失败行判为 error
    from api.services.crawler_manager import crawler_manager
    assert crawler_manager._parse_log_level("[保险销售排查] 获取作者主页简介失败") == "error"
    assert crawler_manager._parse_log_level("[AI打标] 候选模型链（失败自动切换）: a -> b") != "error"


def test_failure_log_lines_are_red_in_console(monkeypatch):
    """失败日志整行标红：Python 日志 / CRAWLER / SYSTEM 统一走同一判定，说明性文案不误伤。"""
    import logging
    from tools import utils as u

    monkeypatch.setattr(u, "_USE_COLOR", True)

    # 1) 关键词命中 -> 整行红
    line = u.colorize_console_line("CRAWLER: 14:13:54 WRN crawler [保险销售排查] 获取作者主页简介失败 (uid): Expecting value")
    assert line.startswith("\033[1;31m") and line.endswith("\033[0m")
    # 2) error 级别 SYSTEM 行 -> 整行红
    assert u.colorize_console_line("SYSTEM: ❌ [发信失败] xxx", level="error").startswith("\033[1;31m")
    # 3) 普通信息不标红
    normal = "CRAWLER: 14:14:21 INF crawler [PROGRESS] item 5/200 collected: xxx"
    out_normal = u.colorize_console_line(normal)
    assert not out_normal.startswith("\033[1;31m")
    assert "\033[1;33m5/200\033[0m" in out_normal  # 通用高亮已覆盖 CRAWLER/SYSTEM 行
    # 4) 说明性文案“失败自动切换”/正常停顿“防风控”不误伤
    assert u.is_failure_log_line("[AI打标] 候选模型链（失败自动切换）: a -> b") is False
    assert u.is_failure_log_line("抓下一篇前停顿（防风控）") is False
    assert u.is_failure_log_line("模型 z-ai/glm-5.3-flash 失败(ReadTimeout): timeout") is True

    # 5) CompactFormatter：失败行整行红，非失败行保持原有级别色
    rec_fail = logging.LogRecord(
        "x", logging.WARNING, __file__, 1,
        "[AI打标] 模型 z-ai/glm-5.3-flash 失败(ReadTimeout): timeout", (), None,
    )
    out_fail = u.CompactFormatter().format(rec_fail)
    assert "\033[1;31m" in out_fail and "失败" in out_fail
    rec_ok = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "候选模型链（失败自动切换）: a -> b", (), None,
    )
    out_ok = u.CompactFormatter().format(rec_ok)
    assert not out_ok.startswith("\033[1;31m")

    # 6) 非 TTY（文件/重定向）不输出 ANSI
    monkeypatch.setattr(u, "_USE_COLOR", False)
    assert u.colorize_console_line("SYSTEM: 发送失败") == "SYSTEM: 发送失败"

    # 7) crawler_manager 日志分级：中文失败行判为 error
    from api.services.crawler_manager import crawler_manager
    assert crawler_manager._parse_log_level("[保险销售排查] 获取作者主页简介失败") == "error"
    assert crawler_manager._parse_log_level("[AI打标] 候选模型链（失败自动切换）: a -> b") != "error"


def test_obvious_insurance_marketing_note_rule_catches_brochure_cta_and_ignores_buyer_inquiry():
    """产品册报价/保障拆解 + 留言测算应判营销；普通消费者询价不能误伤。"""
    from tools.local_ai_tagger import detect_obvious_insurance_marketing_note

    title = "出国7天才RM31？旅游险别再乱买了"
    desc = (
        "我把 Great Eastern 的 Travel For More+ 整本册子啃完了，重点帮你们划好：\n"
        "7天一个人 RM31 起（计划A）；计划B 海外医疗最高 RM300,000；航班延误每6小时 RM200；\n"
        "既往病症不保，须符合条款与条件，详情以保单合同为准。\n"
        "想知道你的行程多少钱？留言「目的地 + 天数」，我帮你算。"
    )
    hit, reason = detect_obvious_insurance_marketing_note(title, desc)
    assert hit is True
    assert "转化引导" in reason

    # 普通消费者询价：没有销售转化入口与产品册结构，不应命中
    hit2, _ = detect_obvious_insurance_marketing_note(
        "旅游险多少钱？求推荐",
        "想买旅游险，去日本7天大概多少钱？有靠谱的推荐吗？",
    )
    assert hit2 is False


def test_insurance_advisor_profile_rule_requires_professional_bio_and_titles():
    """简介含保险知识 + 规划定位，且近期至少 2 篇保险作品，应零 token 判销售。"""
    from tools.local_ai_tagger import match_insurance_advisor_profile

    hit, reason = match_insurance_advisor_profile(
        nickname="Sifu Louis",
        bio_desc=(
            "🇲🇾 Sifu Louis｜Life Planning\n"
            "🛡️ 保险知识：孕期、医疗、旅行\n"
            "🏠 房产经验：买房、分租、报税"
        ),
        recent_titles=[
            "出国7天才RM31？旅游险别再乱买了",
            "买房3年内卖，利润要缴30%税？",
            "看不懂医疗卡？搞懂这6个词就不会买错",
            "买了保险≠有保障！这5处不查等于白买",
        ],
    )
    assert hit is True
    assert "保险专业/规划定位" in reason

    # 仅一句“保险知识学习中”、没有规划/服务定位，不直判
    hit2, _ = match_insurance_advisor_profile(
        nickname="普通用户",
        bio_desc="保险知识学习中，记录生活",
        recent_titles=["百万医疗险怎么选", "周末去哪儿玩"],
    )
    assert hit2 is False


@pytest.mark.asyncio
async def test_brochure_sales_post_overrides_llm_experience_recommendation():
    """即使模型误判为「经验推荐」，规则兜底也要把产品册销售帖改判为营销。"""
    from tools.local_ai_tagger import LocalOllamaTagger

    tagger = LocalOllamaTagger(model="qwen3.5:2b-q4_K_M", keep_alive="0")

    async def fake_post(url, json=None, **kwargs):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        payload = {
            "author_goal": "博主以自身研究体验向他人推荐旅游险产品及方案选择，属主动推荐型真实线索",
            "intent": "经验推荐",
            "category": "消费者求服务或提问",
            "insurance_type": "意外险",
            "affluence_score": -1,
            "affluence_evidence": [],
            "affluence_reason": "未发现消费力证据",
        }
        mock_resp.json.return_value = {
            "message": {"content": __import__("json").dumps(payload, ensure_ascii=False)}
        }
        return mock_resp

    note = {
        "note_id": "brochure_sales_1",
        "nickname": "Sifu Louis",
        "title": "出国7天才RM31？旅游险别再乱买了",
        "desc": (
            "把某旅游险册子啃完了帮你们划重点：7天RM31起（计划A）；计划B海外医疗最高RM300,000；"
            "航班延误每6小时RM200；既往病症不保，须符合条款与条件，详情以保单合同为准。"
            "想知道你的行程多少钱？留言「目的地 + 天数」，我帮你算。"
        ),
        "comments": "",
        "creator_is_insurance_sales": 0,
    }
    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        async with httpx.AsyncClient() as client:
            res = await tagger.classify_single_note(client, note)

    assert res["ai_is_marketing"] == 1
    assert res["has_real_user_voice"] == 0
    assert res["quality_tag"] == "peer_marketing"
    assert "规则识别为保险营销内容" in res["ai_tag_reason"]


def test_manual_sales_mark_suppresses_stale_real_voice_and_deal_score():
    """人工标记为销售后，即使历史 has_real_user_voice=1，也不能继续算真实线索或成交机会。"""
    from tools.local_ai_tagger import is_real_user_voice_note, score_deal_opportunity

    note = {
        "note_id": "manual_sales_stale_voice",
        "creator_is_insurance_sales": 1,
        "has_real_user_voice": 1,
        "real_user_voice_location": "帖子",
        "ai_is_marketing": 0,
        "quality_tag": "peer_marketing",
        "title": "出国7天才RM31？旅游险别再乱买了",
        "desc": "留言目的地+天数我帮你算",
        "ip_location": "浙江",
        "insurance_type": "意外险",
    }
    assert is_real_user_voice_note(note) is False
    deal = score_deal_opportunity(note)
    assert deal["score"] == 0
    assert deal["level"] == "none"


@pytest.mark.asyncio
async def test_post_marketing_rule_promotes_author_to_sales_without_homepage_ai():
    """当前帖子本身是广告时，直接反推作者为保险销售，不再调用作者主页模型。"""
    calls = []

    async def fake_post(url, json=None, **kwargs):
        calls.append(json)
        raise AssertionError("帖子规则已判广告，不应再调用模型")

    notes = [{
        "note_id": "post_ad_promote_1",
        "user_id": "u_post_ad",
        "nickname": "生活记录者",
        "_creator_desc": "记录生活与读书笔记",
        "_creator_recent_titles": json.dumps(["周末逛街", "美食分享"], ensure_ascii=False),
        "title": "出国7天才RM31？旅游险别再乱买了",
        "desc": (
            "把某旅游险册子啃完了帮你们划重点：7天RM31起（计划A）；计划B海外医疗最高RM300,000；"
            "航班延误每6小时RM200；既往病症不保，须符合条款与条件，详情以保单合同为准。"
            "想知道你的行程多少钱？留言「目的地 + 天数」，我帮你算。"
        ),
        "comments": "",
        "creator_is_insurance_sales": -1,
    }]

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        summary = await tag_notes_batch_serially(
            notes,
            model="qwen3.5:0.8b-q8_0",
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )

    assert calls == []
    verdict = summary["creator_results"]["u_post_ad"]
    assert verdict["is_insurance_sales"] == 1
    assert verdict["source"] == "rule_post_marketing"
    assert notes[0]["creator_is_insurance_sales"] == 1
    assert notes[0]["ai_is_marketing"] == 1
    assert notes[0]["quality_tag"] == "peer_marketing"
    assert summary["insurance_sales_count"] == 1


@pytest.mark.asyncio
async def test_ai_post_marketing_promotes_author_when_homepage_looks_normal():
    """主页看起来正常，但主帖被模型判为推广营销时，也应把作者反推为保险销售。"""
    calls = []

    async def fake_post(url, json=None, **kwargs):
        calls.append(json)
        body = json or {}
        messages = body.get("messages") or []
        system = str(messages[0].get("content") if messages else "")
        if "保险销售" in system and "主页" in system:
            resp_obj = {"is_insurance_sales": False, "profile_summary": "普通生活博主"}
        elif "author_goal" in str(body.get("format") or ""):
            resp_obj = {
                "author_goal": "博主整理保险思路并引导咨询，属获客推广",
                "intent": "推广营销",
                "category": "供方接单或营销推广",
                "insurance_type": "未明确",
                "affluence_score": -1,
                "affluence_evidence": [],
                "affluence_reason": "未发现消费力证据",
            }
        else:
            resp_obj = {"has_real_customer_inquiry": False, "summary": "无真实客户"}
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "message": {"content": __import__("json").dumps(resp_obj, ensure_ascii=False)}
        }
        return mock_resp

    notes = [{
        "note_id": "post_ai_promote_1",
        "user_id": "u_post_ai",
        "nickname": "生活记录者",
        "_creator_desc": "记录生活与读书笔记",
        "_creator_recent_titles": json.dumps(["周末逛街", "读书笔记"], ensure_ascii=False),
        "title": "聊聊保险这件事",
        "desc": "最近整理了一些保险思路，分享一下",
        "comments": "",
        "creator_is_insurance_sales": -1,
    }]

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        summary = await tag_notes_batch_serially(
            notes,
            model="qwen3.5:0.8b-q8_0",
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )

    verdict = summary["creator_results"]["u_post_ai"]
    assert verdict["is_insurance_sales"] == 1
    assert verdict["source"] == "ai_post_marketing"
    assert notes[0]["creator_is_insurance_sales"] == 1
    assert notes[0]["quality_tag"] == "peer_marketing"


@pytest.mark.asyncio
async def test_manual_non_sales_is_not_overridden_by_post_ad_rule():
    """人工撤销标记为「非销售」时，帖子广告规则不得再次把作者改回销售。"""

    async def fake_post(url, json=None, **kwargs):
        payload = {
            "author_goal": "博主分享保险思路",
            "intent": "推广营销",
            "category": "供方接单或营销推广",
            "insurance_type": "未明确",
            "affluence_score": -1,
            "affluence_evidence": [],
            "affluence_reason": "未发现消费力证据",
        }
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "message": {"content": __import__("json").dumps(payload, ensure_ascii=False)}
        }
        return mock_resp

    notes = [{
        "note_id": "post_ad_manual_unmark",
        "user_id": "u_manual_unmark",
        "nickname": "人工确认非销售",
        "_creator_desc": "记录生活",
        "_creator_recent_titles": json.dumps(["周末逛街"], ensure_ascii=False),
        "title": "出国7天才RM31？旅游险别再乱买了",
        "desc": "7天RM31起（计划A），留言目的地+天数我帮你算。",
        "comments": "",
        "creator_is_insurance_sales": 0,
        "creator_insurance_reason": "人工标记：运营确认为非保险销售（撤销自动判定）",
    }]

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        summary = await tag_notes_batch_serially(
            notes,
            model="qwen3.5:0.8b-q8_0",
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )

    assert notes[0]["creator_is_insurance_sales"] == 0
    assert summary["creator_results"]["u_manual_unmark"]["is_insurance_sales"] == 0


@pytest.mark.asyncio
async def test_timed_out_remote_model_demoted_to_end_across_batches():
    """超时过的远程模型在后续批/新建实例里自动置后（但仍在本地兜底之前）。"""
    from tools import local_ai_tagger as tagger_mod

    calls_batch1 = []
    calls_batch2 = []

    async def fake_post_1(url, json=None, headers=None, **kw):
        calls_batch1.append(json["model"])
        if json["model"] == "z-ai/glm-5.3-flash":
            raise httpx.ReadTimeout("timed out")
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]}
        return resp

    t1 = tagger_mod.LocalOllamaTagger(
        models=["z-ai/glm-5.3-flash", "minimaxai/minimax-m3.1-flash", "qwen3.5:2b-q4_K_M"],
        api_key="k",
    )
    c1 = httpx.AsyncClient()
    c1.post = fake_post_1
    res1 = await t1._chat_json(c1, "sys", "u", {"type": "object"})
    assert res1 == {"ok": True}
    assert calls_batch1 == ["z-ai/glm-5.3-flash", "minimaxai/minimax-m3.1-flash"]

    # 即使冷却时间已过（新实例 + 清空冷却计时），只要仍在降权期内，glm 仍排在健康远程之后、本地之前
    tagger_mod._MODEL_HEALTH_STATE["z-ai/glm-5.3-flash"]["cooldown_until"] = 0.0
    t2 = tagger_mod.LocalOllamaTagger(
        models=["z-ai/glm-5.3-flash", "minimaxai/minimax-m3.1-flash", "qwen3.5:2b-q4_K_M"],
        api_key="k",
    )
    assert t2.ordered_model_names == [
        "minimaxai/minimax-m3.1-flash",
        "z-ai/glm-5.3-flash",
        "qwen3.5:2b-q4_K_M",
    ]

    async def fake_post_2(url, json=None, headers=None, **kw):
        calls_batch2.append(json["model"])
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]}
        return resp

    c2 = httpx.AsyncClient()
    c2.post = fake_post_2
    res2 = await t2._chat_json(c2, "sys", "u", {"type": "object"})
    assert res2 == {"ok": True}
    assert calls_batch2 == ["minimaxai/minimax-m3.1-flash"]


def test_accuracy_guards_for_practitioner_and_non_recommend_experience():
    """拦截第一人称从业理赔教学、明确非推荐自述及无推荐科普帖；保留正常求购/推荐。"""
    from tools.local_ai_tagger import (
        detect_obvious_insurance_marketing_note,
        _should_downgrade_experience_recommend,
    )

    hit_prac, _ = detect_obvious_insurance_marketing_note(
        "儿童保险正确配置顺序✅90%宝妈都买错了",
        "做少儿理赔这么多年，我经手的孩子理赔，80%都是医疗险理赔。新手宝妈直接抄作业👇",
    )
    assert hit_prac is True

    dg1, _ = _should_downgrade_experience_recommend(
        "两岁娃一磕碰，我立刻补了意外险",
        "我家这份是一年期少儿意外险：这里只分享我的实际配置，不是产品推荐。",
        "博主分享自己配置经历",
    )
    assert dg1 is True

    dg2, _ = _should_downgrade_experience_recommend(
        "大雪遛毛孩子真的别大意",
        "翻出宠物险才发现有等待期和既往症，别等去完医院才看条款。",
        "博主科普等待期规则，无提问无销售入口",
    )
    assert dg2 is True

    dg_keep, _ = _should_downgrade_experience_recommend(
        "两次平安意外险踩坑记录",
        "第一次摔跤门诊还没结束，推荐大家可以买一个。",
        "博主分享理赔经历并推荐大家买意外险",
    )
    assert dg_keep is False


def test_note_title_with_failure_keyword_not_flagged_as_error_log():
    from tools.utils import is_failure_log_line

    assert is_failure_log_line("[PROGRESS] Xiaohongshu collected: 用了4.5年的平安宠物保险续保失败🙄... | note=123") is False
    assert is_failure_log_line("[store.xhs.update_xhs_note] xhs note: note_id=123 | title=用了4.5年的平安宠物保险续保失败🙄 | kw=宠物险") is False
    assert is_failure_log_line("[AI打标] 模型 z-ai/glm-5.3-flash 失败(ReadTimeout): ReadTimeout(无详细信息)") is True


@pytest.mark.asyncio
async def test_persist_creator_only_does_not_wipe_tagged_post(tmp_path):
    """作者核查补位（ai_tagged_ts=0, sales=0）写库时不能把已判真的主帖洗回 -1。"""
    import config
    from database.db_session import get_session
    from database.models import XhsNote
    from sqlalchemy import delete, select
    from api.services.monitor_service import monitor_service as svc

    old_opt = config.SAVE_DATA_OPTION
    config.SAVE_DATA_OPTION = "sqlite"
    nid = "persist_no_wipe_case_001"
    now_ms = int(time.time() * 1000)
    try:
        async with get_session() as sess:
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == nid))
            sess.add(XhsNote(
                note_id=nid, user_id="u_nw", nickname="半自动", title="非广",
                time=now_ms, last_update_time=now_ms,
                ai_is_marketing=0, has_real_user_voice=1,
                real_user_voice_location="帖子和评论区",
                ai_model="minimaxai/minimax-m3.1-flash",
                ai_tagged_ts=now_ms, quality_tag="real_user",
                creator_is_insurance_sales=-1,
            ))
            await sess.commit()

        # 模拟并发旧快照只完成了作者画像(ai_tagged_ts=0, sales=0)
        await svc._persist_ai_tags_to_db([{
            "note_id": nid,
            "user_id": "u_nw",
            "ai_is_marketing": -1,
            "has_real_user_voice": -1,
            "ai_tagged_ts": 0,
            "quality_tag": "normal",
            "creator_is_insurance_sales": 0,
            "creator_insurance_reason": "普通个人生活号",
        }])

        async with get_session() as sess:
            row = (await sess.execute(select(XhsNote).where(XhsNote.note_id == nid))).scalar_one()
            assert row.has_real_user_voice == 1
            assert row.quality_tag == "real_user"
            assert row.ai_tagged_ts == now_ms
            assert row.creator_is_insurance_sales == 0
    finally:
        async with get_session() as sess:
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == nid))
            await sess.commit()
        config.SAVE_DATA_OPTION = old_opt


def test_should_block_non_insurance_comment_voice():
    """P0 护栏：主帖非保险 + 评论判非保险/未明确时阻断晋升；真保险线索不拦截。"""
    # 集运贴误召回案例：主帖未明确、评论未明确 -> 拦截
    blocked, reason = should_block_non_insurance_comment_voice("未明确", "未明确", False)
    assert blocked is True and "阻断" in reason
    # 主帖非保险、评论非保险 -> 拦截
    blocked, _ = should_block_non_insurance_comment_voice("非保险", "非保险", False)
    assert blocked is True
    # 评论未返回保险类型(空值) -> 不拦截（兼容旧响应格式，避免误伤真实评论线索）
    blocked, _ = should_block_non_insurance_comment_voice("", "", False)
    assert blocked is False
    # 真保险线索：主帖有保险求购声音 -> 不拦截
    blocked, _ = should_block_non_insurance_comment_voice("意外险", "未明确", True)
    assert blocked is False
    # 评论给出明确险种 -> 不拦截（即便是评论声音）
    blocked, _ = should_block_non_insurance_comment_voice("未明确", "宠物险", False)
    assert blocked is False
    # 主帖明确险种、评论未明确 -> 不拦截
    blocked, _ = should_block_non_insurance_comment_voice("医疗险", "未明确", False)
    assert blocked is False


def test_non_insurance_few_shot_no_longer_teaches_true():
    """few-shot 不再示范『非保险场景 has_real_customer_inquiry=true』。"""
    from tools.local_ai_tagger import COMM_FEW_SHOT_MESSAGES
    bad = [m for m in COMM_FEW_SHOT_MESSAGES if '"has_real_customer_inquiry":true' in str(m.get("content")) and '"insurance_type":"非保险"' in str(m.get("content"))]
    assert bad == []


def test_parse_api_keys_supports_comma_newline_list_and_dedup():
    """多 key 解析：逗号/分号/空白/换行分隔均可，list 直通，去重保序，忽略空项。"""
    from tools.local_ai_tagger import parse_api_keys

    assert parse_api_keys("k1,k2,k3") == ["k1", "k2", "k3"]
    assert parse_api_keys("k1\nk2\nk3") == ["k1", "k2", "k3"]
    assert parse_api_keys("k1; k2  k3") == ["k1", "k2", "k3"]
    assert parse_api_keys(["k1", "k2", "k1", " "]) == ["k1", "k2"]
    assert parse_api_keys("k1,k1,k2") == ["k1", "k2"]
    assert parse_api_keys("") == []
    assert parse_api_keys(None) == []


def test_tagger_rotates_api_keys_round_robin():
    """LocalOllamaTagger 每次请求按轮询池轮换 Authorization key。"""
    from tools import local_ai_tagger as tagger_mod

    t = tagger_mod.LocalOllamaTagger(
        models=["nvidia/nemotron-3-ultra-550b-a55b"],
        api_key="k1,k2,k3",
    )
    assert t.api_keys == ["k1", "k2", "k3"]
    auths = [t._headers()["Authorization"] for _ in range(7)]
    assert auths == [
        "Bearer k1", "Bearer k2", "Bearer k3",
        "Bearer k1", "Bearer k2", "Bearer k3", "Bearer k1",
    ]


def test_tagger_skips_cooled_key_and_recovers_after_cooldown(monkeypatch):
    """key 冷却期内被轮询跳过；冷却到期后重新可用。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "API_KEY_FAIL_COOLDOWN_SECONDS", 60.0)
    t = tagger_mod.LocalOllamaTagger(
        models=["nvidia/nemotron-3-ultra-550b-a55b"],
        api_key="k1,k2,k3",
    )
    # 冷却 k2 后，轮询只会在 k1/k3 之间交替
    t._cooldown_api_key("k2", 429)
    auths = [t._headers()["Authorization"] for _ in range(4)]
    assert auths == ["Bearer k1", "Bearer k3", "Bearer k1", "Bearer k3"]
    assert "k2" in t._key_cooldown_until
    # 冷却到期 -> k2 重新可用
    t._key_cooldown_until["k2"] = 0.0
    auths_after = [t._headers()["Authorization"] for _ in range(3)]
    assert "Bearer k2" in auths_after


@pytest.mark.asyncio
async def test_openai_switches_to_next_key_on_401_and_429(monkeypatch):
    """某 key 返回 401/429 时自动冷却并切换下一个 key 重试，最终成功。"""
    from tools import local_ai_tagger as tagger_mod

    monkeypatch.setattr(tagger_mod, "API_KEY_FAIL_COOLDOWN_SECONDS", 60.0)
    seen_auth = []

    async def fake_post(url, json=None, headers=None, **kw):
        auth = (headers or {}).get("Authorization", "")
        seen_auth.append(auth)
        resp = MagicMock()
        if auth == "Bearer k1":
            resp.status_code = 401
            resp.text = "unauthorized"
        elif auth == "Bearer k2":
            resp.status_code = 429
            resp.text = "too many requests"
        else:
            resp.status_code = 200
            resp.json.return_value = {
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]
            }
        return resp

    t = tagger_mod.LocalOllamaTagger(
        models=["nvidia/nemotron-3-ultra-550b-a55b"],
        api_key="k1,k2,k3",
    )
    client = tagger_mod.httpx.AsyncClient()
    client.post = fake_post
    res = await t._chat_json_openai(
        client, [{"role": "user", "content": "hi"}], {"type": "object"}, max_predict=128
    )
    assert res == {"ok": True}
    assert seen_auth[:3] == ["Bearer k1", "Bearer k2", "Bearer k3"]
    assert "k1" in t._key_cooldown_until and "k2" in t._key_cooldown_until


@pytest.mark.asyncio
async def test_list_available_ai_models_probes_next_key_when_first_fails(monkeypatch):
    """模型列表探测：多 key 时第一个 key 401 不会误判远程不可达，继续用下一个 key 探测。"""
    from tools import local_ai_tagger as tagger_mod

    seen_auth = []

    async def fake_get(self, url, headers=None, **kw):
        resp = MagicMock()
        if str(url).startswith(tagger_mod.NVIDIA_NIM_BASE_URL):
            auth = (headers or {}).get("Authorization", "")
            seen_auth.append(auth)
            resp.status_code = 401 if auth == "Bearer bad" else 200
        else:
            resp.status_code = 200
            resp.json.return_value = {"models": []}
        return resp

    monkeypatch.setattr(tagger_mod.httpx.AsyncClient, "get", fake_get)
    result = await tagger_mod.list_available_ai_models(api_key="bad,good")
    assert result["remote_reachable"] is True
    assert seen_auth == ["Bearer bad", "Bearer good"]
