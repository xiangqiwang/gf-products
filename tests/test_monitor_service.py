# -*- coding: utf-8 -*-
import asyncio
import json
import time
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from fastapi.testclient import TestClient
from api.main import app
from tools.email_sender import render_monitor_new_notes_html, render_auth_expired_html
from api.services.monitor_service import monitor_service
from database.models import XhsNote


client = TestClient(app)


def test_monitor_html_renderers():
    sample_notes = [
        {
            "note_id": "test12345",
            "title": "上海专业上门喂猫",
            "desc": "春节假期可接单，提供视频反馈",
            "nickname": "阿花",
            "ip_location": "上海",
            "liked_count": 55,
            "comment_count": 12,
            "note_url": "https://www.xiaohongshu.com/explore/test12345"
        }
    ]
    # 1. 测试抓取中分段速报
    html_ongoing = render_monitor_new_notes_html(
        keyword="上海 上门喂猫",
        platform_name="小红书",
        new_notes=sample_notes,
        check_time="2026-11-24 14:00:00",
        is_ongoing=True,
        batch_num=1
    )
    assert "上海专业上门喂猫" in html_ongoing
    assert "阿花" in html_ongoing
    assert "第 1 批" in html_ongoing
    assert "线索位置：" in html_ongoing

    # 2. 测试阶段完成汇总速报
    html_completed = render_monitor_new_notes_html(
        keyword="上海 上门喂猫",
        platform_name="小红书",
        new_notes=sample_notes,
        check_time="2026-11-24 14:05:00",
        is_ongoing=False
    )
    assert "汇总" in html_completed

    # 3. 测试登录失效告警
    html_expired = render_auth_expired_html(
        platform_name="小红书",
        check_time="2026-11-24 14:00:00",
        webui_url="http://127.0.0.1:8080"
    )
    assert "登录态失效" in html_expired
    assert "http://127.0.0.1:8080" in html_expired


def test_api_monitor_status():
    res = client.get("/api/monitor/status")
    assert res.status_code == 200
    data = res.json()
    assert "is_running" in data
    assert "status" in data


def test_api_monitor_test_email():
    import email
    with patch("smtplib.SMTP_SSL") as mock_smtp:
        mock_server = MagicMock()
        mock_smtp.return_value = mock_server

        res = client.post("/api/monitor/test_email", json={
            "sender_email": "pagetmore@126.com",
            "auth_code": "GQZhDcvnAWhE7mAz",
            "receiver_emails": "pagetmore@126.com",
            "keywords": "上海 猫咪",
        })
        assert res.status_code == 200
        data = res.json()
        assert data["success"] is True
        assert data["attachment_filename"].startswith("monitor_test_")
        assert data["attachment_filename"].endswith(".xlsx")
        assert data["sample_count"] >= 1

        # 检查发出的 MIME 邮件同时包含 HTML 汇总表格与 Excel 附件
        assert mock_server.sendmail.called
        raw_mime = mock_server.sendmail.call_args[0][2]
        parsed = email.message_from_string(raw_mime)
        html_parts = []
        attachment_names = []
        for part in parsed.walk():
            ctype = part.get_content_type()
            fname = part.get_filename()
            if fname:
                from email.header import decode_header
                decoded = "".join(
                    seg.decode(enc or "utf-8") if isinstance(seg, bytes) else seg
                    for seg, enc in decode_header(fname)
                )
                attachment_names.append(decoded)
            elif ctype == "text/html":
                html_parts.append(part.get_payload(decode=True).decode("utf-8", errors="ignore"))

        joined_html = "\n".join(html_parts)
        assert "条线索" in joined_html
        # 新版邮件不再展示附件文件名，只在页脚提示"明细见附件"
        assert "明细见附件" in joined_html
        assert data["attachment_filename"] in attachment_names


def test_api_monitor_start_and_stop():
    monitor_service.total_emails_sent = 5
    with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
        # 1. Start monitor
        res = client.post("/api/monitor/start", json={
            "title": "测试喂猫监控",
            "keywords": "上海 上门喂猫",
            "interval_minutes": 5,
            "sender_email": "pagetmore@126.com",
            "auth_code": "GQZhDcvnAWhE7mAz",
            "receiver_emails": "pagetmore@126.com"
        })
        assert res.status_code == 200
        assert res.json()["success"] is True

        # Check status (重启新任务后发信序号/计数归零，下一封从 1st 开始)
        status_res = client.get("/api/monitor/status")
        assert status_res.status_code == 200
        status_data = status_res.json()
        assert status_data["is_running"] is True
        assert status_data["total_emails_sent"] == 0

        # 2. Stop monitor
        stop_res = client.post("/api/monitor/stop")
        assert stop_res.status_code == 200
        assert stop_res.json()["success"] is True

        # Check status again
        status_res2 = client.get("/api/monitor/status")
        assert status_res2.json()["is_running"] is False


@pytest.mark.asyncio
async def test_monitor_migrated_filter_parameters():
    """测试从采集中心迁移的清洗与高级参数完整透传至爬虫"""
    config_payload = {
        "title": "全功能监控测试",
        "keywords": "上海 上门喂猫",
        "interval_minutes": 5,
        "max_notes_count": 30,
        "start_date": "2026-05-01",
        "end_date": "2026-12-31",
        "search_sort_type": "latest,general",
        "enable_comments": True,
        "enable_sub_comments": False,
        "enable_peer_filter": True,
        "peer_filter_action": "tag",
        "exclude_verified_users": True,
        "real_user_keywords": "广告勿扰, 求推荐",
        "peer_author_keywords": "保险, 顾问",
        "peer_title_keywords": "全网最细, 一张图",
        "peer_text_keywords": "私信我, 评论区留言",
        "peer_emoji_threshold": 4,
        "max_text_length": 500,
        "main_mandatory_keyword": "上门",
        "exclude_keywords": "中介",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com"
    }

    with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
        res = client.post("/api/monitor/start", json=config_payload)
        assert res.status_code == 200
        assert res.json()["success"] is True

        # 检查 monitor_service 的内部配置是否完整保存了采集中心迁移参数
        cfg = monitor_service.current_config
        assert cfg["max_notes_count"] == 30
        assert cfg["start_date"] == "2026-05-01"
        assert cfg["end_date"] == "2026-12-31"
        assert cfg["search_sort_type"] == "latest,general"
        assert cfg["enable_peer_filter"] is True
        assert cfg["peer_filter_action"] == "tag"
        assert cfg["real_user_keywords"] == "广告勿扰, 求推荐"
        assert cfg["peer_emoji_threshold"] == 4
        assert cfg["max_text_length"] == 500
        assert cfg["main_mandatory_keyword"] == "上门"

    # 测试 _run_crawler_worker 构造并传递给 crawler_manager.start 的 Request 对象
    with patch("api.services.monitor_service.crawler_manager") as mock_cm:
        mock_cm.start = AsyncMock(return_value=True)
        mock_cm.process = MagicMock()
        mock_cm.process.poll.return_value = 0
        mock_cm.status = "idle"
        mock_cm.auth_expired = False
        mock_cm.risk_controlled = False
        mock_cm.has_error = False
        mock_cm.add_system_log = AsyncMock()

        monitor_service.is_running = True
        await monitor_service._run_crawler_worker()

        assert mock_cm.start.called
        req = mock_cm.start.call_args[0][0]
        assert req.max_notes_count == 30
        assert req.monitor_mode is True
        assert req.start_date == "2026-05-01"
        assert req.end_date == "2026-12-31"
        assert req.search_sort_type == "latest,general"
        assert req.enable_peer_filter is True
        assert req.peer_filter_action == "tag"
        assert req.real_user_keywords == "广告勿扰, 求推荐"
        assert req.peer_emoji_threshold == 4
        assert req.max_text_length == 500
        assert req.main_mandatory_keyword == "上门"

    # 清理停止
    client.post("/api/monitor/stop")


@pytest.fixture(autouse=True)
def _no_batch_theme_model(monkeypatch):
    """测试默认不真正调用本地模型归纳批次主题，保证断言可重复。"""

    async def _fake_infer(*args, **kwargs):
        return ""

    monkeypatch.setattr("api.services.monitor_service.infer_batch_theme", _fake_infer)


@pytest.mark.asyncio
async def test_dispatch_tick_ongoing_chunk():
    """测试场景：爬虫仍在运行，5分钟周期到达，提前发送第1批速报"""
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
        "interval_minutes": 5
    }

    # 模拟未推送的笔记对象
    fake_note = XhsNote(
        id=99991,
        note_id="fake_note_001",
        title="浦东上门喂猫",
        desc="专业喂猫上门服务",
        nickname="猫咪铲屎官",
        ip_location="上海",
        liked_count="20",
        comment_count="5",
        is_pushed=0,
        add_ts=int(1000 * 1000)
    )

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme", new=AsyncMock(return_value="")), \
         patch("api.services.monitor_service.EmailSender.send") as mock_send:
        
        # 爬虫模拟活跃
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_cm.process = mock_proc
        mock_cm.add_system_log = AsyncMock()

        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [fake_note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        # 验证提前分段发送、正文汇总表格与自动导出 Excel 附件
        assert monitor_service.batch_count == 1
        assert mock_send.called
        call_kwargs = mock_send.call_args[1]
        assert call_kwargs["subject"].startswith("1条线索-第1批")
        assert "条线索" in call_kwargs["content_html"]
        assert "查看原帖" in call_kwargs["content_html"]
        assert call_kwargs.get("attachments") and len(call_kwargs["attachments"]) == 1
        from pathlib import Path
        att_path = Path(call_kwargs["attachments"][0])
        assert att_path.exists() and att_path.suffix == ".xlsx"
        att_path.unlink(missing_ok=True)

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_dispatch_tick_completed_round():
    """测试场景：爬虫已执行结束，5分钟周期到达，汇总发送并开启新一轮"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 1
    monitor_service.total_emails_sent = 1
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "上海 上门喂猫",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "interval_minutes": 5
    }

    fake_note = XhsNote(
        id=99992,
        note_id="fake_note_002",
        title="静安上门喂猫",
        desc="过年不回家可预约",
        nickname="喵星人",
        ip_location="上海",
        liked_count="50",
        comment_count="10",
        is_pushed=0,
        add_ts=int(1000 * 1000)
    )

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
        
        # 爬虫模拟已结束
        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [fake_note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        # 验证汇总发送与重置批次
        assert monitor_service.batch_count == 0
        assert mock_send.called
        call_kwargs = mock_send.call_args[1]
        assert call_kwargs["subject"].startswith("1条线索-第2批")
        assert "条线索" in call_kwargs["content_html"]
        assert "查看原帖" in call_kwargs["content_html"]
        for p in call_kwargs.get("attachments") or []:
            from pathlib import Path
            Path(p).unlink(missing_ok=True)

        # 验证在新周期启动了新一轮爬虫
        assert mock_worker.called

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_auth_expired_handling():
    """测试场景：登录态失效告警与暂停"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.current_config = {
        "keywords": "上海 上门喂猫",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com"
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme", new=AsyncMock(return_value="")), \
         patch("api.services.monitor_service.EmailSender.send") as mock_send:
        
        mock_cm.stop = AsyncMock()
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}
        mock_session = AsyncMock()
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._handle_auth_expired()

        assert monitor_service.status == "auth_expired"
        assert monitor_service.is_crawling is False
        assert mock_send.called
        call_kwargs = mock_send.call_args[1]
        assert "【🚨紧急提醒】" in call_kwargs["subject"]
        assert "登录态失效" in call_kwargs["subject"]

    # 测试 resume 恢复（确保无论成功或异常都清理后台任务，防止泄漏到事件循环）
    try:
        with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
            res = await monitor_service.resume_after_login()
            assert res["success"] is True
            assert monitor_service.status == "running"
            await asyncio.sleep(0)
            assert mock_worker.called
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        if monitor_service._crawler_task and not monitor_service._crawler_task.done():
            monitor_service._crawler_task.cancel()
            try:
                await monitor_service._crawler_task
            except asyncio.CancelledError:
                pass
            monitor_service._crawler_task = None


@pytest.mark.asyncio
async def test_dispatch_tick_strict_deduplication():
    """测试场景：10点已推送的笔记A，10点05再次发现时坚决不重复推送"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "美女",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "interval_minutes": 5
    }

    # 模拟：A是已发过的（在seen_note_ids中），B是标记为[重复]的历史帖，C是全新笔记
    monitor_service.seen_note_ids.add("note_A")

    note_a = XhsNote(id=1, note_id="note_A", title="A帖子", is_pushed=0, add_ts=1000)
    note_b = XhsNote(id=2, note_id="note_B", title="[重复] B帖子", is_pushed=0, add_ts=1000)
    note_c = XhsNote(id=3, note_id="note_C", title="全新C帖子", is_pushed=0, add_ts=1000)

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme", new=AsyncMock(return_value="")), \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):

        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [note_a, note_b, note_c]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        # 验证：发信只发了唯一的全新 C 帖子，A 和 B 均被拦截
        assert mock_send.called
        call_kwargs = mock_send.call_args[1]
        assert call_kwargs["subject"].startswith("1条线索-第1批")
        assert "全新C帖子" in call_kwargs["content_html"]
        assert "A帖子" not in call_kwargs["content_html"]
        assert "B帖子" not in call_kwargs["content_html"]
        for p in call_kwargs.get("attachments") or []:
            from pathlib import Path
            Path(p).unlink(missing_ok=True)

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_risk_controlled_cooldown_and_retry():
    """测试场景：遇到滑块/217安全验证时，不再等待冷却，而是立即暂停监控任务并第一时间发送邮件"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.consecutive_risk_count = 0
    monitor_service.current_config = {
        "keywords": "上海 猫咪",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com"
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:

        mock_cm.stop = AsyncMock()
        mock_cm.add_system_log = AsyncMock()
        mock_cm.risk_controlled = True
        mock_cm.verify_type = "217"
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._handle_risk_controlled()

        # 立即暂停任务并发送滑块告警邮件，绝不重试
        assert monitor_service.status == "auth_expired"
        assert monitor_service.is_crawling is False
        assert mock_cm.stop.called
        assert mock_send.called
        assert "滑块" in mock_send.call_args[1]["subject"]
        assert not mock_worker.called

    monitor_service.is_running = False
    monitor_service.status = "stopped"
    monitor_service.consecutive_risk_count = 0


@pytest.mark.asyncio
async def test_dispatch_tick_email_failure_does_not_mark_pushed():
    """测试场景：邮件发送失败时，不应将笔记加入 seen_note_ids 或更新 is_pushed=1，以便下周期补发"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "英伟达",
        "sender_email": "pagetmore@126.com",
        "auth_code": "bad_code",
        "receiver_emails": "pagetmore@126.com",
        "interval_minutes": 5
    }

    fake_note = XhsNote(
        id=99993,
        note_id="fail_note_001",
        title="发信失败测试笔记",
        desc="测试内容",
        nickname="测试用户",
        ip_location="北京",
        liked_count="10",
        comment_count="2",
        is_pushed=0,
        add_ts=int(1000 * 1000)
    )

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):

        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()
        mock_send.return_value = {"success": False, "msg": "SMTP Auth Failed"}

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [fake_note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        assert "fail_note_001" not in monitor_service.seen_note_ids
        assert monitor_service.total_emails_sent == 0
        for p in mock_send.call_args[1].get("attachments") or []:
            from pathlib import Path
            Path(p).unlink(missing_ok=True)

    monitor_service.is_running = False


@pytest.mark.asyncio
async def test_dispatch_tick_respects_cooling_down():
    """测试场景：处于 cooling_down 状态时，_dispatch_tick 不会违规拉起新一轮爬虫"""
    monitor_service.is_running = True
    monitor_service.status = "cooling_down"
    monitor_service.is_crawling = False
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "英伟达",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
        "interval_minutes": 5
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:

        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = []
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()
        assert not mock_worker.called

    monitor_service.is_running = False
    monitor_service.status = "stopped"


@pytest.mark.asyncio
async def test_crawler_manager_process_log_line_remaining_and_network_error():
    """测试场景：尾部日志仍能检测风控/登录态，且普通网络错误不误判为风控"""
    from api.services.crawler_manager import CrawlerManager

    cm = CrawlerManager()
    cm.risk_controlled = False
    cm.auth_expired = False

    await cm._process_log_line("Network connection error: timeout", is_remaining=True)
    assert cm.risk_controlled is False

    await cm._process_log_line("HTTP 461 触发安全验证", is_remaining=True)
    assert cm.risk_controlled is True

    await cm._process_log_line("waiting for scan code login", is_remaining=True)
    assert cm.auth_expired is True

    await cm._process_log_line("触发安全验证(HTTP 461), Verifytype=124", is_remaining=False)
    assert cm.verify_type == "124"

    await cm._process_log_line("[XiaoHongShuCrawler] CDP 浏览器连接失败 (端口 9223)", is_remaining=False)
    assert cm.has_error is True


@pytest.mark.asyncio
async def test_risk_circuit_breaker_on_verifytype_124():
    """测试场景：检测到 Verifytype=124 账号级安全验证时，立即熔断暂停并发告警邮件，不再继续重试"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.consecutive_risk_count = 0
    monitor_service.current_config = {
        "keywords": "约拍",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com"
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:

        mock_cm.stop = AsyncMock()
        mock_cm.add_system_log = AsyncMock()
        mock_cm.verify_type = "124"
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._handle_risk_controlled(cooldown_seconds=1)

        assert monitor_service.status == "auth_expired"
        assert monitor_service.is_crawling is False
        assert mock_send.called
        assert "安全验证" in mock_send.call_args[1]["subject"]
        assert not mock_worker.called

    monitor_service.is_running = False
    monitor_service.status = "stopped"
    monitor_service.consecutive_risk_count = 0


@pytest.mark.asyncio
async def test_risk_circuit_breaker_on_three_consecutive_hits():
    """测试场景：连续第 3 次触发风控时自动熔断暂停，避免无限重撞把号撞掉线"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.consecutive_risk_count = 2
    monitor_service.current_config = {
        "keywords": "约拍",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com"
    }

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send") as mock_send, \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:

        mock_cm.stop = AsyncMock()
        mock_cm.add_system_log = AsyncMock()
        mock_cm.verify_type = ""
        mock_send.return_value = {"success": True, "msg": "ok"}

        mock_session = AsyncMock()
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._handle_risk_controlled(cooldown_seconds=1)

        assert monitor_service.status == "auth_expired"
        assert mock_send.called
        assert not mock_worker.called

    monitor_service.is_running = False
    monitor_service.status = "stopped"
    monitor_service.consecutive_risk_count = 0


@pytest.mark.asyncio
async def test_xhs_client_461_no_retry_and_raises_risk_control():
    """测试场景：XiaoHongShuClient 遇到 HTTP 461 时立即抛出 RiskControlError，且不会触发 @retry 连撞 3 次"""
    from media_platform.xhs.client import XiaoHongShuClient
    from media_platform.xhs.exception import RiskControlError

    client_obj = XiaoHongShuClient(
        headers={"Cookie": "web_session=0400abcd1234; a1=18f3xyz"},
        playwright_page=MagicMock(),
        cookie_dict={"web_session": "0400abcd1234", "a1": "18f3xyz"},
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 461
    mock_resp.headers = {"Verifytype": "124", "Verifyuuid": "uuid-test"}
    mock_resp.text = '{"code": 461}'

    mock_http_client = AsyncMock()
    mock_http_client.request = AsyncMock(return_value=mock_resp)
    mock_cm = MagicMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_http_client)
    mock_cm.__aexit__ = AsyncMock(return_value=False)

    with patch("media_platform.xhs.client.make_async_client", return_value=mock_cm):
        with pytest.raises(RiskControlError) as exc_info:
            await client_obj.request("POST", "https://edith.xiaohongshu.com/api/sns/web/v1/feed")

    assert mock_http_client.request.call_count == 1
    assert exc_info.value.verify_type == "124"


def test_api_monitor_test_email_auth_failure_550():
    """测试场景：126 SMTP 登录报 550 用户无权登陆时，测试发信接口清晰返回解码后的错误说明"""
    import smtplib
    with patch("smtplib.SMTP_SSL") as mock_smtp:
        mock_server = MagicMock()
        mock_server.login.side_effect = smtplib.SMTPAuthenticationError(
            550, b"\xd3\xc3\xbb\xa7\xce\xde\xc8\xa8\xb5\xc7\xc2\xbd"
        )
        mock_smtp.return_value = mock_server

        res = client.post("/api/monitor/test_email", json={
            "sender_email": "pagetmore@126.com",
            "auth_code": "bad_auth_code",
            "receiver_emails": "pagetmore@126.com"
        })
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "550" in detail
        assert "用户无权登陆" in detail


@pytest.mark.asyncio
async def test_monitor_caps_high_depth_at_safe_ceiling_and_preserves_end_date():
    """测试场景：完全尊重用户设定的深度=100（不再强截30），开启monitor_mode并保留选定的end_date"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_round = 0
    monitor_service.current_config = {
        "keywords": "上海 猫咪",
        "interval_minutes": 30,
        "max_notes_count": 100,
        "start_date": "2026-08-01",
        "end_date": "2026-11-25",
        "search_sort_type": "latest",
        "enable_comments": False,
        "enable_sub_comments": False,
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore@126.com",
    }

    with patch("api.services.monitor_service.crawler_manager") as mock_cm:
        mock_cm.start = AsyncMock(return_value=True)
        mock_cm.process = MagicMock()
        mock_cm.process.poll.return_value = 0
        mock_cm.status = "idle"
        mock_cm.auth_expired = False
        mock_cm.risk_controlled = False
        mock_cm.has_error = False
        mock_cm.total_collected = 10
        mock_cm.add_system_log = AsyncMock()

        await monitor_service._run_crawler_worker()

        assert mock_cm.start.called
        req = mock_cm.start.call_args[0][0]
        assert req.max_notes_count == 100
        assert req.monitor_mode is True
        assert req.end_date == "2026-11-25"

    monitor_service.is_running = False
    monitor_service.status = "stopped"


def test_xhs_sign_context_aligns_macos_headers_and_b1():
    """测试场景：macOS UA 下生成的 x-s 与 x-s-common（含真实 b1）与外层头一致，无 Windows/Edg 冲突"""
    import json
    from xhshow.utils.encoder import Base64Encoder
    from media_platform.xhs.playwright_sign import XhsSignContext

    ctx = XhsSignContext(
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
        platform_hint='"macOS"',
        xsec_appid="xhs-pc-web",
        browser_b1="real_chrome_b1_token_abc",
    )
    signs = ctx.sign(
        uri="/api/sns/web/v1/search/notes",
        data={"keyword": "猫咪", "page": 1},
        cookie_str="a1=" + ("a" * 52) + "; web_session=0400xyz; xsecappid=xhs-pc-web",
        method="POST",
    )

    enc = Base64Encoder(ctx.config)
    xs_json = json.loads(enc.decode(signs["x-s"].removeprefix("XYS_")))
    xsc_json = json.loads(enc.decode(signs["x-s-common"]))

    assert xs_json["x2"] == "Mac OS"
    assert xs_json["x1"] == "xhs-pc-web"
    assert xsc_json["x2"] == "Mac OS"
    assert xsc_json["x3"] == "xhs-pc-web"
    assert xsc_json["x8"] == "real_chrome_b1_token_abc"
    assert "Windows" not in json.dumps(xs_json)
    assert "Windows" not in json.dumps(xsc_json)


def test_xhs_cookie_context_and_slider_detection():
    """测试场景：精准识别被覆写的 xsecappid=fe-login 与浏览器滑块验证页，并在日志处理器触发风控"""
    from media_platform.xhs.help import inspect_xhs_cookie_context, is_xhs_verify_or_captcha_page

    polluted = inspect_xhs_cookie_context(
        {"web_session": "0400abcd", "a1": "1a21xyz", "xsecappid": "fe-login"},
        page_url="https://www.xiaohongshu.com/explore",
    )
    assert polluted["ok"] is False
    assert polluted["code"] == "polluted_xsecappid"
    assert polluted["polluted_xsecappid"] is True

    healthy = inspect_xhs_cookie_context(
        {"web_session": "0400abcd", "a1": "1a21xyz", "xsecappid": "xhs-pc-web"},
        page_url="https://www.xiaohongshu.com/explore",
    )
    assert healthy["ok"] is True

    assert is_xhs_verify_or_captcha_page("https://www.xiaohongshu.com/website-login/captcha", "") is True
    assert is_xhs_verify_or_captcha_page("https://www.xiaohongshu.com/explore", "请通过安全验证") is True
    assert is_xhs_verify_or_captcha_page("https://www.xiaohongshu.com/explore", "请向右滑动完成拼图") is True
    # 回归断言：正常 /explore 页面内嵌脚本包含 red-captcha / 安全验证 字面量时绝不误判为滑块
    assert is_xhs_verify_or_captcha_page(
        "https://www.xiaohongshu.com/explore",
        '<html><script>const tag="red-captcha"; const msg="安全验证";</script><div>清华大学校园风景</div></html>',
    ) is False


@pytest.mark.asyncio
async def test_xhs_monitor_skips_unpushed_existing_db_note():
    """测试场景：MONITOR_MODE=True 时，数据库已存在的未推送历史帖不再请求 /v1/feed 与评论（避免重复回炉）"""
    import config
    from media_platform.xhs.core import XiaoHongShuCrawler

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_note_by_keyword = AsyncMock(side_effect=[
        {
            "has_more": False,
            "items": [
                {"id": "dup_unpushed_001", "xsec_source": "pc_search", "xsec_token": "tok1"}
            ],
        },
        {"has_more": False, "items": []},
    ])
    crawler.get_note_detail_async_task = AsyncMock()
    crawler.batch_get_note_comments = AsyncMock()

    old_mode = getattr(config, "MONITOR_MODE", False)
    old_kw = config.KEYWORDS
    old_max = config.CRAWLER_MAX_NOTES_COUNT
    old_sort = config.SEARCH_SORT_TYPE
    try:
        config.MONITOR_MODE = True
        config.KEYWORDS = "猫咪"
        config.CRAWLER_MAX_NOTES_COUNT = 20
        config.SEARCH_SORT_TYPE = "latest"

        with patch("media_platform.xhs.core.xhs_store.check_note_state", new_callable=AsyncMock) as mock_state, \
             patch("asyncio.sleep", new_callable=AsyncMock):
            mock_state.return_value = {"exists": True, "is_pushed": False, "title": "旧未推送帖子"}
            collected = await crawler.search()

        assert collected == 0
        assert not crawler.get_note_detail_async_task.called
        assert crawler.batch_get_note_comments.call_args[0][0] == []
    finally:
        config.MONITOR_MODE = old_mode
        config.KEYWORDS = old_kw
        config.CRAWLER_MAX_NOTES_COUNT = old_max
        config.SEARCH_SORT_TYPE = old_sort


@pytest.mark.asyncio
async def test_xhs_zero_comment_notes_skip_comment_api():
    """测试场景：comment_count 为 0 或空串的帖子不加入评论抓取队列，仅对有评论帖调评论接口"""
    import config
    from media_platform.xhs.core import XiaoHongShuCrawler

    assert XiaoHongShuCrawler._has_zero_comments({"interact_info": {"comment_count": "0"}}) is True
    assert XiaoHongShuCrawler._has_zero_comments({"interact_info": {"comment_count": ""}}) is True
    assert XiaoHongShuCrawler._has_zero_comments({"interact_info": {"comment_count": 0}}) is True
    assert XiaoHongShuCrawler._has_zero_comments({"interact_info": {"comment_count": "5"}}) is False

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_note_by_keyword = AsyncMock(side_effect=[
        {
            "has_more": False,
            "items": [
                {"id": "note_zero_1", "xsec_source": "pc_search", "xsec_token": "t1"},
                {"id": "note_blank_2", "xsec_source": "pc_search", "xsec_token": "t2"},
                {"id": "note_real_3", "xsec_source": "pc_search", "xsec_token": "t3"},
            ],
        },
        {"has_more": False, "items": []},
    ])
    crawler.get_note_detail_async_task = AsyncMock(side_effect=[
        {
            "note_id": "note_zero_1",
            "title": "0评论测试帖",
            "desc": "上海上门喂猫",
            "xsec_token": "t1",
            "interact_info": {"comment_count": "0"},
            "user": {"nickname": "用户1"},
        },
        {
            "note_id": "note_blank_2",
            "title": "空评论数测试帖",
            "desc": "上海上门喂猫",
            "xsec_token": "t2",
            "interact_info": {"comment_count": ""},
            "user": {"nickname": "用户2"},
        },
        {
            "note_id": "note_real_3",
            "title": "有6条评论测试帖",
            "desc": "上海上门喂猫",
            "xsec_token": "t3",
            "interact_info": {"comment_count": "6"},
            "user": {"nickname": "用户3"},
        },
    ])
    crawler.get_notice_media = AsyncMock()
    crawler.batch_get_note_comments = AsyncMock()

    old_mode = getattr(config, "MONITOR_MODE", False)
    old_kw = config.KEYWORDS
    old_max = config.CRAWLER_MAX_NOTES_COUNT
    old_sort = config.SEARCH_SORT_TYPE
    old_comments = config.ENABLE_GET_COMMENTS
    try:
        config.MONITOR_MODE = True
        config.KEYWORDS = "猫咪"
        config.CRAWLER_MAX_NOTES_COUNT = 10
        config.SEARCH_SORT_TYPE = "latest"
        config.ENABLE_GET_COMMENTS = True

        with patch("media_platform.xhs.core.xhs_store.check_note_state", new_callable=AsyncMock, return_value={"exists": False, "is_pushed": False, "title": ""}), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", new_callable=AsyncMock), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected = await crawler.search()

        assert collected == 3
        queued_comment_notes = crawler.batch_get_note_comments.call_args[0][0]
        assert queued_comment_notes == ["note_real_3"]
    finally:
        config.MONITOR_MODE = old_mode
        config.KEYWORDS = old_kw
        config.CRAWLER_MAX_NOTES_COUNT = old_max
        config.SEARCH_SORT_TYPE = old_sort
        config.ENABLE_GET_COMMENTS = old_comments


def test_xhs_human_delay_distribution_is_wide_and_varied():
    """测试场景：各类拟人沉默延时具备宽幅非固定分布，避免机械固定秒数特征"""
    from media_platform.xhs.core import XiaoHongShuCrawler
    from media_platform.xhs.client import XiaoHongShuClient

    detail_samples = [XiaoHongShuCrawler._calc_human_delay("detail") for _ in range(40)]
    batch_samples = [XiaoHongShuCrawler._calc_human_delay("batch_pause") for _ in range(30)]
    page_samples = [XiaoHongShuCrawler._calc_human_delay("page") for _ in range(30)]
    comment_samples = [XiaoHongShuCrawler._calc_human_delay("comment", 8.0) for _ in range(40)]

    assert min(detail_samples) >= 4.2 and max(detail_samples) <= 42.0
    assert max(detail_samples) - min(detail_samples) > 8.0
    assert min(batch_samples) >= 15.0 and max(batch_samples) <= 65.0
    assert min(page_samples) >= 10.0 and max(page_samples) <= 48.0
    assert min(comment_samples) >= 3.5 and max(comment_samples) > 10.0
    assert len(set(detail_samples)) > 15

    assert XiaoHongShuClient._jittered_comment_sleep(0) == 0.0
    client_jitters = [XiaoHongShuClient._jittered_comment_sleep(8.0) for _ in range(30)]
    assert len(set(client_jitters)) > 12
    assert min(client_jitters) >= 4.0


def test_monitor_default_interval_and_receiver_email():
    """验证监控默认配置：截图关键词、60分钟爬虫、定量发信 M=10/N=5/15分钟兜底、深度200、评论+子评论+仅发真实声音全默认开启"""
    import config
    from tools.local_ai_tagger import DEFAULT_AI_API_KEY

    expected_crawl_kw = "车险,意外险,健康险,医疗险,宠物保险,想买保险,求推荐保险"
    expected_monitor_kw = "宠物险,旅游险,意外险,家财险,百万医疗"
    res_html = client.get("/")
    assert res_html.status_code == 200
    assert '<option value="60" selected>' in res_html.text
    assert 'id="monitor_email_first_delay" name="email_first_delay_minutes"' in res_html.text
    assert 'value="10"' in res_html.text
    assert 'id="monitor_ai_eval_batch_size" name="ai_eval_batch_size"' in res_html.text
    assert 'id="monitor_email_real_voice_threshold" name="email_real_voice_threshold"' in res_html.text
    assert 'id="monitor_email_max_wait_minutes" name="email_max_wait_minutes"' in res_html.text
    assert 'value="10" min="1" max="200"' in res_html.text
    assert 'value="5" min="1" max="100"' in res_html.text
    assert 'value="15" min="1" max="10080"' in res_html.text
    assert 'id="monitor_max_notes_count" name="monitor_max_notes_count" placeholder="默认200" value="200"' in res_html.text
    assert 'id="monitor_enable_comments" name="monitor_enable_comments" checked' in res_html.text
    assert 'id="monitor_enable_sub_comments" name="monitor_enable_sub_comments" checked' in res_html.text
    assert 'id="monitor_only_send_real_user_voice" name="only_send_real_user_voice" class="ai-switch-control" switch aria-describedby="monitor-ai-tag-help" checked' in res_html.text
    assert 'id="monitor_receiver_emails" value="pagetmore2@126.com"' in res_html.text
    assert 'id="monitor_sender_email" value="pagetmore@126.com"' in res_html.text
    assert f'id="monitor_keywords" placeholder="例如：{expected_monitor_kw}" value="{expected_monitor_kw}"' in res_html.text
    assert f'id="keyword" name="keyword"' in res_html.text and f'value="{expected_crawl_kw}"' in res_html.text
    assert config.KEYWORDS == expected_crawl_kw

    with patch.object(monitor_service, "start_monitor", new_callable=AsyncMock) as mock_start:
        mock_start.return_value = {"success": True, "msg": "ok"}
        res_api = client.post("/api/monitor/start", json={})
        assert res_api.status_code == 200
        passed_cfg = mock_start.call_args[0][0]
        assert passed_cfg["keywords"] == expected_monitor_kw
        assert passed_cfg["interval_minutes"] == 60
        assert passed_cfg["email_dispatch_mode"] == "count"
        assert passed_cfg["ai_eval_batch_size"] == 10
        assert passed_cfg["email_real_voice_threshold"] == 5
        assert passed_cfg["email_max_wait_minutes"] == 15
        assert passed_cfg["email_first_delay_minutes"] == 10
        assert passed_cfg["email_interval_minutes"] == 60
        assert passed_cfg["max_notes_count"] == 200
        assert passed_cfg["enable_comments"] is True
        assert passed_cfg["enable_sub_comments"] is True
        assert passed_cfg["only_send_real_user_voice"] is True
        assert passed_cfg["ai_api_key"] == DEFAULT_AI_API_KEY
        assert passed_cfg["receiver_emails"] == "pagetmore2@126.com"
        assert passed_cfg["sender_email"] == "pagetmore@126.com"
        assert "ip_region" not in passed_cfg


def test_nvidia_nim_api_key_is_not_exposed_in_status(monkeypatch):
    """NVIDIA NIM Key 只保存在私有属性，不进入 /api/monitor/status 的 config。"""
    monkeypatch.setattr(monitor_service, "current_config", {"keywords": "宠物险", "ai_model": "x/y"})
    monkeypatch.setattr(monitor_service, "current_ai_api_key", "nvapi-private-key-for-test")

    res = client.get("/api/monitor/status")
    assert res.status_code == 200
    assert "ai_api_key" not in res.json().get("config", {})
    assert "nvapi-private-key-for-test" not in json.dumps(res.json(), ensure_ascii=False)


@pytest.mark.asyncio
async def test_ip_region_feature_completely_removed():
    """验证无效的指定地域伪装选项已从前后端、CLI 与配置彻底移除"""
    import config
    from tools import utils
    from api.schemas.crawler import CrawlerStartRequest, PlatformEnum, CrawlerTypeEnum
    from api.services.crawler_manager import CrawlerManager
    from database.db_session import create_tables

    res_html = client.get("/")
    assert res_html.status_code == 200
    assert "指定地域" not in res_html.text
    assert 'id="ip_region"' not in res_html.text
    assert 'id="monitor_region"' not in res_html.text

    res_js = client.get("/static/app.js")
    assert res_js.status_code == 200
    assert "ip_region" not in res_js.text
    assert "monitor_region" not in res_js.text

    assert not hasattr(config, "IP_REGION")
    assert not hasattr(utils, "get_region_info")
    assert not hasattr(utils, "get_region_geo_options")

    cm = CrawlerManager()
    req = CrawlerStartRequest(
        platform=PlatformEnum.XHS,
        crawler_type=CrawlerTypeEnum.SEARCH,
        keywords="百万医疗险",
    )
    cmd = cm._build_command(req)
    assert "--ip_region" not in cmd

    await create_tables()


@pytest.mark.asyncio
async def test_xhs_search_multi_keyword_independent_quota():
    """验证英文逗号分隔的多关键词一轮任务：每个关键词分别搜一次、各自独立计数"""
    import config
    from media_platform.xhs.core import XiaoHongShuCrawler
    from var import source_keyword_var

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()
    searched_keywords = []
    seen_db_ids = set()

    async def fake_search(keyword, search_id, page, sort):
        searched_keywords.append((keyword, page))
        if keyword == "车险续保":
            return {
                "items": [
                    {"id": "k1_1", "xsec_source": "pc_search", "xsec_token": "t1"},
                    {"id": "k1_2", "xsec_source": "pc_search", "xsec_token": "t2"},
                    {"id": "k1_3", "xsec_source": "pc_search", "xsec_token": "t3"},
                ]
            }
        # 第二个词里故意混入 k1_1(跨词去重应跳过)，同时还有自身独立的新帖 k2_1、k2_2
        return {
            "items": [
                {"id": "k1_1", "xsec_source": "pc_search", "xsec_token": "t1"},
                {"id": "k2_1", "xsec_source": "pc_search", "xsec_token": "t4"},
                {"id": "k2_2", "xsec_source": "pc_search", "xsec_token": "t5"},
            ]
        }

    crawler.xhs_client.get_note_by_keyword = AsyncMock(side_effect=fake_search)

    async def fake_detail(note_id, xsec_source, xsec_token, semaphore):
        return {
            "note_id": note_id,
            "title": f"笔记_{note_id}",
            "desc": "普通求助",
            "time": 1796361420000,
            "interact_info": {"comment_count": "0"},
            "user": {"user_id": f"u_{note_id}", "nickname": "车主"},
        }

    crawler.get_note_detail_async_task = AsyncMock(side_effect=fake_detail)
    crawler.get_notice_media = AsyncMock()
    crawler.batch_get_note_comments = AsyncMock()

    async def fake_check_state(nid):
        return {"exists": nid in seen_db_ids, "is_pushed": False, "title": ""}

    async def fake_update_note(detail):
        seen_db_ids.add(detail["note_id"])

    orig_kw = config.KEYWORDS
    orig_max = config.CRAWLER_MAX_NOTES_COUNT
    orig_sort = config.SEARCH_SORT_TYPE
    orig_mon = getattr(config, "MONITOR_MODE", False)
    orig_start = config.START_DATE
    orig_end = config.END_DATE
    try:
        config.KEYWORDS = "车险续保, 百万医疗险"
        config.CRAWLER_MAX_NOTES_COUNT = 2
        config.SEARCH_SORT_TYPE = "latest"
        config.MONITOR_MODE = True
        config.START_DATE = ""
        config.END_DATE = ""

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_check_state), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", side_effect=fake_update_note), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            total = await crawler.search()

        # 两个词各自按 2 条上限分别采满 2 条，总共 4 条；不再被第 1 个词吃满配额截断第 2 个词
        assert total == 4
        assert [k for k, _ in searched_keywords] == ["车险续保", "百万医疗险"]
        assert seen_db_ids == {"k1_1", "k1_2", "k2_1", "k2_2"}
        assert source_keyword_var.get() == "百万医疗险"
    finally:
        config.KEYWORDS = orig_kw
        config.CRAWLER_MAX_NOTES_COUNT = orig_max
        config.SEARCH_SORT_TYPE = orig_sort
        config.MONITOR_MODE = orig_mon
        config.START_DATE = orig_start
        config.END_DATE = orig_end


@pytest.mark.asyncio
async def test_monitor_decoupled_email_interval_and_sender_failover():
    """验证 5 分钟高频发信 + 多信箱限流自动切换，且爬虫仍维持 60 分钟原有安全节奏不提前开新轮"""
    import time as pytime
    from pathlib import Path

    # 1. 验证前端与启动接口透传发信周期与备用信箱池，同时保留默认 60 分钟爬虫安全周期
    res_html = client.get("/")
    assert res_html.status_code == 200
    assert 'id="monitor_email_interval"' in res_html.text
    assert 'id="monitor_sender_pool"' in res_html.text
    assert 'id="monitor-sender-pool-rows"' in res_html.text
    assert 'id="btn-add-sender-row"' in res_html.text
    assert 'id="btn-toggle-bulk-sender-paste"' in res_html.text

    with patch.object(monitor_service, "start_monitor", new_callable=AsyncMock) as mock_start:
        mock_start.return_value = {"success": True, "msg": "ok"}
        res_api = client.post("/api/monitor/start", json={
            "keywords": "车险续保,百万医疗险",
            "interval_minutes": 60,
            "email_interval_minutes": 5,
            "sender_pool": "bak1@126.com,bak_code_1",
        })
        assert res_api.status_code == 200
        passed = mock_start.call_args[0][0]
        assert passed["interval_minutes"] == 60
        assert passed["email_interval_minutes"] == 5
        assert passed["sender_pool"] == "bak1@126.com,bak_code_1"

    # 2. 模拟实际调度：第 1 轮爬虫刚启动 5 分钟前已抓完，5 分钟发信窗口到达
    #    - 主信箱 pagetmore@126.com 限流倒下 -> 当场自动切换 bak1@126.com 发成功
    #    - 且因为未满 60 分钟，严禁重启新一轮爬虫
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.last_crawl_started_ts = pytime.time() - 300  # 距上轮仅过 5 分钟
    monitor_service.sender_pool = None
    monitor_service._sender_pool_signature = None
    monitor_service.current_config = {
        "keywords": "车险续保,百万医疗险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "sender_pool": "bak1@126.com,bak_code_1",
        "receiver_emails": "pagetmore2@126.com",
        "interval_minutes": 60,
        "email_interval_minutes": 5,
    }

    fake_note = XhsNote(
        id=99995,
        note_id="failover_note_001",
        title="车险续保求推荐",
        desc="保单快到期求建议",
        nickname="普通车主",
        ip_location="福建",
        liked_count="1",
        comment_count="0",
        is_pushed=0,
        add_ts=int(pytime.time() * 1000),
    )

    attempted_senders = []

    def fake_sender_send(self_sender, **kwargs):
        for p in kwargs.get("attachments") or []:
            Path(p).unlink(missing_ok=True)
        attempted_senders.append(self_sender.sender_email)
        if self_sender.sender_email == "pagetmore@126.com":
            return {"success": False, "smtp_code": 554, "error_type": "rate_limit", "msg": "554 DT:SPM frequency limit"}
        return {"success": True, "msg": "ok"}

    with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
         patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_sender_send), \
         patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
        mock_cm.process = None
        mock_cm.add_system_log = AsyncMock()

        mock_session = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = [fake_note]
        mock_session.execute.return_value = mock_res
        mock_session_ctx.return_value.__aenter__.return_value = mock_session

        await monitor_service._dispatch_tick()

        assert attempted_senders == ["pagetmore@126.com", "bak1@126.com"]
        assert monitor_service.total_emails_sent == 1
        assert "failover_note_001" in monitor_service.seen_note_ids
        # 未满 60 分钟，绝不能提前启动第 2 轮爬虫
        assert not mock_worker.called

        # 再模拟 5 分钟窗口无新帖且仍未满 60 分钟：保持静默且仍不开爬虫
        mock_res.scalars.return_value.all.return_value = []
        await monitor_service._dispatch_tick()
        assert not mock_worker.called

        # 当真正达到 60 分钟爬虫安全周期窗口时，才按原节奏拉起第 2 轮爬虫
        monitor_service.last_crawl_started_ts = pytime.time() - 3605
        await monitor_service._dispatch_tick()
        assert mock_worker.called

    monitor_service.is_running = False
    monitor_service.last_crawl_started_ts = 0.0
    monitor_service.sender_pool = None
    monitor_service._sender_pool_signature = None


def test_api_monitor_test_email_sends_from_all_pool_mailboxes():
    """验证填写多个发件邮箱时，点击测试发信会用全部已填邮箱逐一给目标收件箱实发一封测试邮件"""
    sent_records = []

    def fake_send(self_sender, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
        sent_records.append((self_sender.sender_email, list(receiver_emails), subject))
        if self_sender.sender_email == "bak_bad@163.com":
            return {"success": False, "smtp_code": 550, "error_type": "auth", "msg": "550 auth failed"}
        return {"success": True, "msg": "ok"}

    with patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_send):
        # 1. 全部 3 个发件箱均正常发送 -> 3 封全部实发到目标信箱
        res_all_ok = client.post("/api/monitor/test_email", json={
            "sender_email": "main@126.com",
            "auth_code": "code_main",
            "sender_pool": "bak1@163.com,code_1\nbak2@qq.com,code_2",
            "receiver_emails": "pagetmore2@126.com",
            "keywords": "车险续保",
        })
        assert res_all_ok.status_code == 200
        d1 = res_all_ok.json()
        assert d1["success"] is True
        assert d1["sender_pool_count"] == 3
        assert d1["succeeded_count"] == 3
        assert [r[0] for r in sent_records] == ["main@126.com", "bak1@163.com", "bak2@qq.com"]
        assert all(r[1] == ["pagetmore2@126.com"] for r in sent_records)
        assert [c["success"] for c in d1["pool_checks"]] == [True, True, True]

        # 2. 若其中 1 个备用箱授权码失效，仍逐一试发并返回逐邮箱明细（partial_success=True）
        sent_records.clear()
        res_partial = client.post("/api/monitor/test_email", json={
            "sender_email": "main@126.com",
            "auth_code": "code_main",
            "sender_pool": "bak_bad@163.com,bad_code\nbak2@qq.com,code_2",
            "receiver_emails": "pagetmore2@126.com",
            "include_sample_report": False,
        })
        assert res_partial.status_code == 200
        d2 = res_partial.json()
        assert d2["success"] is False
        assert d2["partial_success"] is True
        assert d2["succeeded_count"] == 2
        assert d2["failed_count"] == 1
        assert [r[0] for r in sent_records] == ["main@126.com", "bak_bad@163.com", "bak2@qq.com"]
        assert d2["pool_checks"][1]["success"] is False
        assert d2["pool_checks"][1]["sender_email"] == "bak_bad@163.com"


@pytest.mark.asyncio
async def test_run_logger_captures_terminal_and_monitor_logs(tmp_path):
    """验证终端标准输出/错误输出、logger日志与监控全周期(SYSTEM+CRAWLER)均同步落盘本地log文件"""
    from pathlib import Path
    import sys
    from api.services.crawler_manager import CrawlerManager
    from tools import utils
    from tools.run_logger import (
        get_active_run_log_path,
        setup_run_logging,
        teardown_run_logging,
    )

    cm = CrawlerManager()
    cm._project_root = tmp_path
    monitor_log_path = cm.start_monitor_log(task_id=88, log_dir=tmp_path)
    assert monitor_log_path.exists()
    assert (tmp_path / "latest_monitor.log").is_symlink()

    sess = setup_run_logging(
        prefix="server",
        log_dir=tmp_path,
        extra_sink_getter=cm.get_monitor_log_file,
    )
    try:
        assert Path(get_active_run_log_path()) == sess.log_file
        assert (tmp_path / "latest_server.log").is_symlink()

        print("\x1b[32mSHELL_STDOUT_MARKER_123\x1b[0m")
        sys.stderr.write("SHELL_STDERR_MARKER_456\n")
        utils.logger.info("LOGGER_INFO_MARKER_789")

        await cm.add_system_log("监控系统测试_SYSTEM_LINE", "info")
        await cm._process_log_line("2026-12-06 20:30:00 MediaCrawler INFO - 爬虫单行测试_CRAWLER_LINE")
        cm.stop_monitor_log("Test completed")

        server_text = sess.log_file.read_text(encoding="utf-8")
        assert "SHELL_STDOUT_MARKER_123" in server_text
        assert "\x1b[32m" not in server_text
        assert "SHELL_STDERR_MARKER_456" in server_text
        assert server_text.count("LOGGER_INFO_MARKER_789") == 1
        assert "SYSTEM: 监控系统测试_SYSTEM_LINE" in server_text
        assert "CRAWLER: 2026-12-06 20:30:00 MediaCrawler INFO - 爬虫单行测试_CRAWLER_LINE" in server_text

        mon_text = monitor_log_path.read_text(encoding="utf-8")
        assert "SYSTEM: 监控系统测试_SYSTEM_LINE" in mon_text
        assert "CRAWLER: 2026-12-06 20:30:00 MediaCrawler INFO - 爬虫单行测试_CRAWLER_LINE" in mon_text
        assert "LOGGER_INFO_MARKER_789" in mon_text
        assert "Test completed" in mon_text
    finally:
        cm.stop_monitor_log()
        teardown_run_logging()
        assert get_active_run_log_path() == ""


@pytest.mark.asyncio
async def test_monitor_intervals_include_2h_4h_8h_and_long_email_schedule():
    """验证前端爬虫周期与发信频率均支持 2h(120)、4h(240)、8h(480) 选项，且调度正确支持全部组合"""
    import time as pytime
    from api.services.monitor_service import _format_interval_label

    res_html = client.get("/")
    assert res_html.status_code == 200
    assert "no-store" in (res_html.headers.get("cache-control") or "").lower()
    html_text = res_html.text

    res_js = client.get("/static/app.js?v=20261206_v4")
    assert res_js.status_code == 200
    assert "no-store" in (res_js.headers.get("cache-control") or "").lower()

    crawl_section = html_text.split('id="monitor_interval"')[1].split("</select>")[0]
    for mins in ("120", "240", "480"):
        assert f'value="{mins}"' in crawl_section

    email_section = html_text.split('id="monitor_email_interval"')[1].split("</select>")[0]
    for mins in ("120", "240", "480"):
        assert f'value="{mins}"' in email_section

    assert _format_interval_label(60) == "60分钟"
    assert _format_interval_label(120) == "2小时(120分钟)"
    assert _format_interval_label(240) == "4小时(240分钟)"
    assert _format_interval_label(480) == "8小时(480分钟)"

    with patch.object(monitor_service, "start_monitor", new_callable=AsyncMock) as mock_start:
        mock_start.return_value = {"success": True, "msg": "ok"}
        res_api = client.post("/api/monitor/start", json={
            "keywords": "百万医疗险",
            "interval_minutes": 480,
            "email_interval_minutes": 240,
        })
        assert res_api.status_code == 200
        passed = mock_start.call_args[0][0]
        assert passed["interval_minutes"] == 480
        assert passed["email_interval_minutes"] == 240

    # 当发信周期(240分钟=4h) > 爬虫周期(120分钟=2h) 时，若距上轮仅过 60 分钟，不应提前重开爬虫
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.seen_note_ids.clear()
    monitor_service.last_crawl_started_ts = pytime.time() - 3600
    monitor_service.current_config = {
        "keywords": "百万医疗险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "code",
        "receiver_emails": "pagetmore2@126.com",
        "interval_minutes": 120,
        "email_interval_minutes": 240,
    }
    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock) as mock_worker:
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = []
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick()
            assert not mock_worker.called

            # 当距上轮超过 2 小时 (7210s) 时，正确触发下一轮爬虫
            monitor_service.last_crawl_started_ts = pytime.time() - 7210
            await monitor_service._dispatch_tick()
            assert mock_worker.called
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.last_crawl_started_ts = 0.0
        monitor_service.seen_note_ids.clear()
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_independent_crawler_queue_early_finish_and_timeout_emails():
    """验证独立爬虫队列的两种边界状态提示：1) 时间没跑完抓不到了/提前结束；2) 到时未跑完强制收尾并开下一轮。"""
    import time as pytime
    from pathlib import Path

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.current_round = 0
    monitor_service.batch_count = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.monitor_start_ts = int(pytime.time() * 1000)
    monitor_service.sender_pool = None
    monitor_service._sender_pool_signature = None
    monitor_service.current_config = {
        "keywords": "百万医疗险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "code_main",
        "receiver_emails": "pagetmore2@126.com",
        "interval_minutes": 60,
        "email_interval_minutes": 5,
        "max_notes_count": 20,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }

    sent_emails = []

    def fake_send(self_sender, **kwargs):
        for p in kwargs.get("attachments") or []:
            Path(p).unlink(missing_ok=True)
        sent_emails.append({
            "subject": kwargs.get("subject", ""),
            "html": kwargs.get("content_html", ""),
            "text": kwargs.get("content_text", ""),
        })
        return {"success": True, "msg": "ok"}

    try:
        # 场景 1：时间没跑完 (60分钟) 就已提前抓完/无更多可抓 -> 提示“任务已提前结束，将自动开启下一轮”并短冷却续跑
        sleep_calls = []

        async def capture_sleep_and_stop(sec):
            sleep_calls.append(sec)
            monitor_service.is_running = False

        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_send), \
             patch.object(monitor_service, "_sleep_interruptible", side_effect=capture_sleep_and_stop):
            mock_cm.start = AsyncMock(return_value=True)
            mock_cm.stop = AsyncMock()
            mock_cm.process = MagicMock()
            mock_cm.process.poll.return_value = 0  # 已完成
            mock_cm.status = "idle"
            mock_cm.auth_expired = False
            mock_cm.risk_controlled = False
            mock_cm.has_error = False
            mock_cm.total_collected = 4
            mock_cm.add_system_log = AsyncMock()

            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = []
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._crawler_scheduler_loop(max_rounds=2)

            assert len(sent_emails) == 1
            assert "任务已提前结束" in sent_emails[0]["subject"]
            assert "将自动开启下一轮" in sent_emails[0]["subject"]
            assert "将自动开启下一轮" in sent_emails[0]["html"]
            assert "已采 4 条" in sent_emails[0]["html"]
            # 不再空等剩余 60 分钟时间片：有新增时短冷却约 180 秒后开启下一轮
            assert len(sleep_calls) == 1 and 150 <= sleep_calls[0] <= 200

        # 场景 2：到了时间间隔 (round_deadline_ts 已到) 但爬虫仍在运行未跑完 -> 强制停掉本轮并提醒“任务因为到时而提前结束...”
        monitor_service.is_running = True
        sent_emails.clear()
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_send):
            mock_cm.start = AsyncMock(return_value=True)
            mock_cm.stop = AsyncMock()
            mock_cm.process = MagicMock()
            mock_cm.process.poll.return_value = None  # 仍在抓数
            mock_cm.status = "running"
            mock_cm.auth_expired = False
            mock_cm.risk_controlled = False
            mock_cm.has_error = False
            mock_cm.total_collected = 12
            mock_cm.add_system_log = AsyncMock()

            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = []
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            res = await monitor_service._run_crawler_worker(round_deadline_ts=pytime.time() - 0.1)
            assert res is not None and res["outcome"] == "timed_out"
            assert mock_cm.stop.called

            await monitor_service._handle_crawler_round_outcome(res)
            assert len(sent_emails) == 1
            assert "任务因为到时而提前结束" in sent_emails[0]["subject"]
            assert "任务因为到时而提前结束，您可以增加时间间隔 或者 缩短任务个数" in sent_emails[0]["html"]
            assert "已采 12 条" in sent_emails[0]["html"]
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.is_crawling = False
        monitor_service.last_crawl_started_ts = 0.0
        monitor_service.seen_note_ids.clear()
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_timeout_alert_email_includes_keyword_progress():
    """到时截断告警邮件应写清：当前爬到第几个关键词、还剩几个关键词没爬、已完成哪些词。"""
    import time as pytime

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = True
    monitor_service.current_round = 4
    monitor_service.batch_count = 0
    monitor_service.current_config = {
        "keywords": "宠物险,旅游险,意外险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "code_main",
        "receiver_emails": "super@126.com",
        "interval_minutes": 60,
        "email_interval_minutes": 60,
        "max_notes_count": 20,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }
    monitor_service._last_unfinished_keyword = "意外险"
    monitor_service.total_emails_sent = 0
    # 本用例直接模拟"已派生出 9 个搜索词"的快照，这里同步本轮关键词顺序（第 3 个为当前词「意外险」）
    monitor_service._last_kw_order = [
        "宠物险", "旅游险", "意外险", "家财险", "百万医疗",
        "猫看病贵", "狗看病贵", "猫粮", "狗粮",
    ]
    # 固定本轮派生结果为主词本身（不派生），保证断言稳定且不触发外部模型调用
    monitor_service._active_derivation_map = {"宠物险": [], "旅游险": [], "意外险": []}
    monitor_service._active_derivation_source = "config"

    sent_emails = []

    def fake_send(self_sender, **kwargs):
        sent_emails.append({
            "subject": kwargs.get("subject", ""),
            "html": kwargs.get("content_html", ""),
            "text": kwargs.get("content_text", ""),
        })
        return {"success": True, "msg": "ok"}

    progress_snapshot = {
        "total": 9,
        "current_index": 3,
        "current_name": "意外险",
        "current_collected": 7,
        "done_names": ["宠物险", "旅游险"],
        "done_count": 2,
        "pending_names": ["意外险", "家财险", "百万医疗", "猫看病贵", "狗看病贵", "猫粮", "狗粮"],
        "pending_count": 7,
        "remaining_count": 7,
        "collected_map": {},
        "collected_total": 110,
    }
    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.generate_monitor_derivation_async", new=AsyncMock(return_value=({}, "config"))), \
             patch("api.services.monitor_service.EmailSender.send", autospec=True, side_effect=fake_send):
            mock_cm.start = AsyncMock(return_value=True)
            mock_cm.stop = AsyncMock()
            mock_cm.process = MagicMock()
            mock_cm.process.poll.return_value = None
            mock_cm.status = "running"
            mock_cm.auth_expired = False
            mock_cm.risk_controlled = False
            mock_cm.has_error = False
            mock_cm.total_collected = 110
            mock_cm.add_system_log = AsyncMock()
            mock_cm.get_keyword_progress = MagicMock(return_value=progress_snapshot)

            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = []
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            res = await monitor_service._run_crawler_worker(round_deadline_ts=pytime.time() - 0.1)
            assert res is not None and res["outcome"] == "timed_out"
            assert res["crawl_progress"]["current_index"] == 3
            assert res["crawl_progress"]["remaining_count"] == 7

            await monitor_service._handle_crawler_round_outcome(res)
            assert len(sent_emails) == 1
            html = sent_emails[0]["html"]
            text = sent_emails[0]["text"]
            # 邮件要写清：已爬了哪些、还有哪些没爬
            assert "第 3/9 个" in html
            assert "意外险" in html
            assert "还剩 7 个关键词未爬完" in html or "剩余未爬关键词数" in html
            assert "已爬关键词" in html
            assert "宠物险、旅游险" in html
            assert "未爬关键词" in html
            assert "家财险、百万医疗" in html
            assert "已爬完 2/9 个关键词" in html
            assert "第 3/9 个" in text
            assert "还有 7 个关键词未爬完" in text
            assert "未爬" in text and "家财险" in text
            # 超时后当前词记为未完成：下一轮应优先补它（不写入 keyword_last_round）
            cur_round = monitor_service.current_round
            assert monitor_service._keyword_last_round.get("宠物险") == cur_round
            assert monitor_service._keyword_last_round.get("意外险") is None
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.is_crawling = False
        monitor_service._last_unfinished_keyword = ""
        monitor_service._keyword_last_round.clear()
        monitor_service._last_kw_order = []
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_keyword_order_shuffles_each_round_and_balances_stragglers():
    """每轮关键词顺序应随机打乱；上一轮没爬到（停在超时词）的一批词下轮优先补。"""
    monitor_service.current_config = {"keywords": "a,b,c,d,e"}
    monitor_service.current_round = 1
    monitor_service._keyword_last_round = {}
    monitor_service._last_kw_order = []
    # 第 1 轮：全部视为已爬（正常结束）
    monitor_service._last_kw_order = ["a", "b", "c", "d", "e"]
    monitor_service._mark_keywords_round_done({"done_names": []}, all_completed=True)
    assert all(monitor_service._keyword_last_round[k] == 1 for k in "abcde")

    # 第 2 轮：只爬到前两个词就超时
    monitor_service.current_round = 2
    monitor_service._mark_keywords_round_done({"done_names": ["a", "b"]})
    assert monitor_service._keyword_last_round["a"] == 2
    assert monitor_service._keyword_last_round["c"] == 1

    # 第 3 轮排序：c/d/e（较久没爬）应排在 a/b 之前
    kws = ["a", "b", "c", "d", "e"]
    never = [k for k in kws if monitor_service._keyword_last_round.get(k, -1) < 0]
    crawled = [k for k in kws if k not in never]
    crawled.sort(key=lambda k: monitor_service._keyword_last_round.get(k, -1))
    # 同档位随机，但整体档位必须满足：1 轮词全在 2 轮词之前
    assert set(crawled[:3]) == {"c", "d", "e"}
    assert set(crawled[3:]) == {"a", "b"}


@pytest.mark.asyncio
async def test_independent_email_queue_dispatches_without_starting_crawler():
    """验证独立发信队列按 email_interval_minutes 运行，只调用 _dispatch_tick(start_next_crawler=False)。"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "interval_minutes": 120,
        "email_interval_minutes": 5,
    }

    observed_calls = []

    async def fake_dispatch(start_next_crawler=True, triggered_by_completion=False):
        observed_calls.append((start_next_crawler, triggered_by_completion))
        monitor_service.is_running = False

    try:
        with patch.object(monitor_service, "_sleep_interruptible", new_callable=AsyncMock) as mock_sleep, \
             patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock), \
             patch.object(monitor_service, "_dispatch_tick", side_effect=fake_dispatch):
            await monitor_service._timer_dispatch_loop()

        assert mock_sleep.call_args[0][0] == 300
        assert observed_calls == [(False, False)]
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}









@pytest.mark.asyncio
async def test_ai_switches_default_enabled_and_two_stage_editable_email_schedule():
    """验证：1) 两个本地模型开关默认开启；2) 发信频率支持编辑‘第一次X分钟后、之后每Y分钟一次’。"""
    res_html = client.get("/")
    assert res_html.status_code == 200
    html_txt = res_html.text
    assert 'id="monitor_email_first_delay"' in html_txt
    assert 'name="email_first_delay_minutes"' in html_txt
    assert 'id="monitor_email_first_preset"' in html_txt
    assert 'id="monitor_email_interval_input"' in html_txt
    assert 'name="email_interval_minutes"' in html_txt
    assert 'id="monitor_email_interval"' in html_txt
    assert 'id="monitor-email-schedule-preview"' in html_txt
    assert 'id="monitor_enable_ai_tag" name="enable_ai_tag" class="ai-switch-control" switch aria-describedby="monitor-ai-tag-help" checked' in html_txt
    assert 'id="monitor_enable_insurance_sales_check" name="enable_insurance_sales_check" class="ai-switch-control" switch aria-describedby="monitor-ai-tag-help" checked' in html_txt

    res_js = client.get("/static/app.js")
    assert res_js.status_code == 200
    assert "monitor_email_first_delay" in res_js.text
    assert "email_first_delay_minutes" in res_js.text
    assert "bindEmailSchedulePair" in res_js.text

    # 1. 不显式传两个 AI 开关时默认都为 True，且支持自定义非预设分钟数 (如首次 3 分钟、之后每 25 分钟)
    with patch.object(monitor_service, "_run_crawler_worker", new_callable=AsyncMock):
        res_start = client.post("/api/monitor/start", json={
            "keywords": "车险,医疗险",
            "interval_minutes": 60,
            "email_first_delay_minutes": 3,
            "email_interval_minutes": 25,
        })
        assert res_start.status_code == 200
        status_data = client.get("/api/monitor/status").json()
        cfg = status_data["config"]
        assert cfg["enable_ai_tag"] is True
        assert cfg["enable_insurance_sales_check"] is True
        assert cfg["email_first_delay_minutes"] == 3
        assert cfg["email_interval_minutes"] == 25
        client.post("/api/monitor/stop")

    # 2. _timer_dispatch_loop 严格第 1 次按 3 分钟(180s)，第 2、3 次按 25 分钟(1500s)
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "interval_minutes": 60,
        "email_first_delay_minutes": 3,
        "email_interval_minutes": 25,
    }
    sleep_secs = []
    dispatched = []

    async def fake_sleep(sec):
        sleep_secs.append(sec)

    async def fake_dispatch(start_next_crawler=True, triggered_by_completion=False):
        dispatched.append(start_next_crawler)
        if len(dispatched) >= 3:
            monitor_service.is_running = False

    try:
        with patch.object(monitor_service, "_sleep_interruptible", side_effect=fake_sleep), \
             patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock), \
             patch.object(monitor_service, "_dispatch_tick", side_effect=fake_dispatch):
            await monitor_service._timer_dispatch_loop()

        assert sleep_secs == [180, 1500, 1500]
        assert dispatched == [False, False, False]
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}









def test_start_sh_disables_reload_and_pytest_db_isolated():
    """验证 start.sh 默认不启用 --reload，且 pytest 完全隔离于正式数据库之外。"""
    from pathlib import Path
    from config.db_config import sqlite_db_config
    from api.routers.data import get_sqlite_db_path

    start_script = (Path(__file__).resolve().parent.parent / "start.sh").read_text(encoding="utf-8")
    assert "DEV_RELOAD" in start_script
    assert "    uv run uvicorn api.main:app --port 8080 --host 0.0.0.0 --no-access-log" in start_script

    prod_db = (Path(__file__).resolve().parent.parent / "database" / "sqlite_tables.db").resolve()
    assert Path(sqlite_db_config["db_path"]).resolve() != prod_db
    assert get_sqlite_db_path().resolve() != prod_db


@pytest.mark.asyncio
async def test_server_restart_preserves_and_auto_resumes_monitor_task():
    """
    验证服务端优雅关闭与重启自动续跑：
    1) prepare_for_server_shutdown() 保留 DB status='running' 与下次发信目标时间，并清理子爬虫进程；
    2) 新进程启动调用 resume_interrupted_task_on_startup() 自动恢复双队列、原计数与剩余发信倒计时；
    3) 主动 stop_monitor() 停止的任务重启后不会误拉起。
    """
    from datetime import datetime, timedelta
    import asyncio
    from sqlalchemy import select
    from database.db_session import get_session
    from database.models import MonitorTask

    # Pre-seed a stale abandoned task and a live interrupted task
    now_dt = datetime.now()
    future_email_dt = now_dt + timedelta(hours=4)
    future_email_str = future_email_dt.strftime("%Y-%m-%d %H:%M:%S")

    async with get_session() as session:
        stale_task = MonitorTask(
            title="陈旧遗留任务",
            platform="xhs",
            keywords="喂猫",
            interval_minutes=60,
            sender_email="pagetmore@126.com",
            auth_code="code",
            receiver_emails="pagetmore2@126.com",
            status="running",
        )
        session.add(stale_task)
        await session.commit()
        stale_id = stale_task.id

    try:
        with patch.object(monitor_service, "_timer_dispatch_loop", new_callable=AsyncMock), \
             patch.object(monitor_service, "_crawler_scheduler_loop", new_callable=AsyncMock):
            start_res = await monitor_service.start_monitor({
                "keywords": "车险,意外险,健康险,医疗险,宠物保险",
                "interval_minutes": 60,
                "email_first_delay_minutes": 30,
                "email_interval_minutes": 300,
                "enable_ai_tag": True,
                "enable_insurance_sales_check": True,
                "sender_email": "pagetmore@126.com",
                "auth_code": "code",
                "receiver_emails": "pagetmore2@126.com",
            })
        assert start_res["success"] is True
        active_id = monitor_service.active_task_id
        assert active_id is not None and active_id > stale_id

        # Simulate batch 1 already sent and next send scheduled 4 hours later while crawler was running
        monitor_service.total_runs = 1
        monitor_service.total_notes_found = 39
        monitor_service.total_emails_sent = 1
        monitor_service.last_run_time = "2026-12-07 10:38:20"
        monitor_service.next_run_time = future_email_str
        monitor_service.is_crawling = True
        saved_start_ts = monitor_service.monitor_start_ts

        # Shutdown preserves DB status='running', saves was_crawling=True, and stops child crawler
        with patch("api.services.monitor_service.crawler_manager") as mock_cm:
            mock_proc = MagicMock()
            mock_proc.poll.return_value = None
            mock_cm.process = mock_proc
            mock_cm.stop = AsyncMock()
            mock_cm.add_system_log = AsyncMock()
            mock_cm.stop_monitor_log = MagicMock()

            await monitor_service.prepare_for_server_shutdown()
            assert mock_cm.stop.called
            assert monitor_service.is_running is False

        # Wipe in-memory state as a fresh uvicorn worker PID would see it
        monitor_service.active_task_id = None
        monitor_service.current_config = {}
        monitor_service.total_emails_sent = 0
        monitor_service.total_notes_found = 0
        monitor_service.monitor_start_ts = 0
        monitor_service.next_run_time = ""

        captured_timer_args = {}
        captured_crawl_args = {}

        async def fake_timer_loop(initial_delay_seconds=None):
            captured_timer_args["initial_delay_seconds"] = initial_delay_seconds

        async def fake_crawl_loop(max_rounds=None, initial_wait_seconds=0.0):
            captured_crawl_args["initial_wait_seconds"] = initial_wait_seconds

        with patch.object(monitor_service, "_timer_dispatch_loop", side_effect=fake_timer_loop), \
             patch.object(monitor_service, "_crawler_scheduler_loop", side_effect=fake_crawl_loop), \
             patch("api.services.monitor_service.crawler_manager") as mock_cm2:
            mock_cm2.add_system_log = AsyncMock()
            mock_cm2.start_monitor_log = MagicMock()
            resumed = await monitor_service.resume_interrupted_task_on_startup(allow_auto_start=True)

        assert resumed is not None
        assert resumed["resumed"] is True
        assert resumed["task_id"] == active_id
        assert monitor_service.is_running is True
        assert monitor_service.status == "running"
        assert monitor_service.active_task_id == active_id
        assert monitor_service.total_emails_sent == 1
        assert monitor_service.total_notes_found == 39
        assert monitor_service.monitor_start_ts == saved_start_ts
        assert monitor_service.next_run_time == future_email_str
        assert monitor_service.current_config["email_interval_minutes"] == 300
        assert monitor_service.current_config["enable_ai_tag"] is True

        # Wait loops cleanly before exiting asyncio tasks cleanly
        await asyncio.sleep(0)
        assert 14000 <= (captured_timer_args.get("initial_delay_seconds") or 0) <= 14500
        assert captured_crawl_args.get("initial_wait_seconds") == 5.0

        # Superseded stale task was automatically closed as stopped
        async with get_session() as session:
            stale_row = (await session.execute(select(MonitorTask).where(MonitorTask.id == stale_id))).scalar_one()
            assert stale_row.status == "stopped"

        # Explicit user stop -> DB becomes stopped -> restart does NOT resume
        with patch("api.services.monitor_service.crawler_manager") as mock_cm3:
            mock_cm3.process = None
            mock_cm3.add_system_log = AsyncMock()
            mock_cm3.stop_monitor_log = MagicMock()
            await monitor_service.stop_monitor()

        resumed_after_stop = await monitor_service.resume_interrupted_task_on_startup(allow_auto_start=True)
        assert resumed_after_stop is None
        assert monitor_service.is_running is False
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.is_crawling = False
        monitor_service.active_task_id = None
        monitor_service.current_config = {}
        monitor_service._timer_task = None
        monitor_service._crawler_task = None


@pytest.mark.asyncio
async def test_classified_inbox_keyword_routing_and_empty_keywords_all_content():
    """验证分类收件箱按 source_keyword 独立分流（含正文+Excel），关键词留空收全部内容、0命中静默不发。"""
    from pathlib import Path
    import openpyxl

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.total_notes_found = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "车险,健康险,医疗险,宠物险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "super@126.com",
        "receiver_rules": [
            {"name": "收件箱1", "email": "box1@126.com", "keywords": "健康险，医疗险"},
            {"name": "收件箱2", "email": "box2@126.com", "keywords": "宠物险"},
            {"name": "收件箱3", "email": "box3@126.com", "keywords": ""},
        ],
        "interval_minutes": 60,
        "email_first_delay_minutes": 60,
        "email_interval_minutes": 60,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }

    notes = [
        XhsNote(
            id=88001,
            note_id="route_car_1",
            source_keyword="车险",
            title="汽车保险续保报价对比",
            desc="车险快到期了",
            nickname="车主小王",
            ip_location="广东",
            liked_count="5",
            comment_count="1",
            is_pushed=0,
            add_ts=1700000001000,
        ),
        XhsNote(
            id=88002,
            note_id="route_health_2",
            source_keyword="健康险",
            title="重疾健康险怎么配置",
            desc="给家人看健康险",
            nickname="健康用户",
            ip_location="上海",
            liked_count="8",
            comment_count="2",
            is_pushed=0,
            add_ts=1700000002000,
        ),
        XhsNote(
            id=88003,
            note_id="route_med_3",
            source_keyword="医疗险",
            title="百万医疗险理赔问题",
            desc="甲状腺结节投保",
            nickname="医疗买家",
            ip_location="北京",
            liked_count="6",
            comment_count="3",
            is_pushed=0,
            add_ts=1700000003000,
        ),
    ]

    sent_batches = []

    def fake_send(self_sender, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
        sent_batches.append({
            "receivers": list(receiver_emails),
            "subject": subject,
            "html": content_html,
            "attachments": list(attachments or []),
        })
        return {"success": True, "msg": "ok"}

    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = notes
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick(start_next_crawler=False)

        assert len(sent_batches) == 3
        by_rec = {b["receivers"][0]: b for b in sent_batches}
        assert "box2@126.com" not in by_rec  # 宠物险 0 命中应静默不发

        # 超级收件箱：收全量 3 条
        assert "汽车保险续保报价对比" in by_rec["super@126.com"]["html"]
        assert "重疾健康险怎么配置" in by_rec["super@126.com"]["html"]
        assert "百万医疗险理赔问题" in by_rec["super@126.com"]["html"]
        wb_super = openpyxl.load_workbook(by_rec["super@126.com"]["attachments"][0])
        assert wb_super.active.max_row == 4  # 1 表头 + 3 行数据

        # 收件箱1（健康险,医疗险）：只收 2 条，不收车险，且 Excel 也只有 2 条
        assert "重疾健康险怎么配置" in by_rec["box1@126.com"]["html"]
        assert "百万医疗险理赔问题" in by_rec["box1@126.com"]["html"]
        assert "汽车保险续保报价对比" not in by_rec["box1@126.com"]["html"]
        assert "2条线索" in by_rec["box1@126.com"]["subject"]
        wb_box1 = openpyxl.load_workbook(by_rec["box1@126.com"]["attachments"][0])
        assert wb_box1.active.max_row == 3  # 1 表头 + 2 行数据

        # 收件箱3（关键词留空）：收全量 3 条内容
        assert "汽车保险续保报价对比" in by_rec["box3@126.com"]["html"]
        assert "重疾健康险怎么配置" in by_rec["box3@126.com"]["html"]
        assert "百万医疗险理赔问题" in by_rec["box3@126.com"]["html"]
        wb_box3 = openpyxl.load_workbook(by_rec["box3@126.com"]["attachments"][0])
        assert wb_box3.active.max_row == 4

        assert monitor_service.total_emails_sent == 3
        assert monitor_service.total_notes_found == 3
    finally:
        for b in sent_batches:
            for p in b["attachments"]:
                Path(p).unlink(missing_ok=True)
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_alerts_and_operational_notices_only_sent_to_super_inbox():
    """验证登录失效告警与轮次运维状态提醒只发送给超级收件箱，即使分类收件箱关键词留空也不发送告警。"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "keywords": "车险,健康险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "super1@126.com, super2@126.com",
        "receiver_rules": [
            {"name": "收件箱1", "email": "box1@126.com", "keywords": "健康险"},
            {"name": "收件箱2", "email": "box_all@126.com", "keywords": ""},
        ],
    }

    sent_calls = []

    def fake_send(self_sender, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
        sent_calls.append((list(receiver_emails), subject))
        return {"success": True, "msg": "ok"}

    try:
        with patch("api.services.monitor_service.EmailSender.send", new=fake_send), \
             patch("api.services.monitor_service.crawler_manager") as mock_cm:
            mock_cm.add_system_log = AsyncMock()

            ok_alert = await monitor_service._send_pause_alert_email(
                subject="【紧急提醒】小红书登录态已失效",
                content_text="请重新扫码",
                check_time="2026-12-07 15:25:00",
            )
            ok_notice = await monitor_service._send_status_notice_email(
                subject="【状态提醒】第 1 轮任务已提前结束",
                status_title="任务已提前结束",
                status_summary="本轮已完成",
                suggestion_text="可缩短时间间隔",
            )
            assert ok_alert is True
            assert ok_notice is True
            assert len(sent_calls) == 2
            assert sent_calls[0][0] == ["super1@126.com", "super2@126.com"]
            assert sent_calls[1][0] == ["super1@126.com", "super2@126.com"]

            # 若未配置超级收件箱，只配分类收件箱：告警与运维通知不应发往分类收件箱
            sent_calls.clear()
            monitor_service.current_config["receiver_emails"] = ""
            ok_alert_empty = await monitor_service._send_pause_alert_email(
                subject="【紧急提醒】",
                content_text="请重新扫码",
                check_time="2026-12-07 15:26:00",
            )
            ok_notice_empty = await monitor_service._send_status_notice_email(
                subject="【状态提醒】",
                status_title="提前结束",
                status_summary="已完成",
                suggestion_text="无",
            )
            assert ok_alert_empty is False
            assert ok_notice_empty is False
            assert sent_calls == []
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}









@pytest.mark.asyncio
async def test_receiver_config_persistence_and_webui(tmp_path, monkeypatch):
    """验证收件箱与关键词映射配置接口保存/读取、断点续跑恢复与 WebUI 控件渲染。"""
    from sqlalchemy import select
    from database.db_session import get_session
    from database.models import MonitorTask

    cfg_file = tmp_path / "receiver_config.json"
    monkeypatch.setenv("MONITOR_RECEIVER_CONFIG_PATH", str(cfg_file))

    save_res = client.post("/api/monitor/receiver_config", json={
        "super_receiver_emails": "boss@126.com, boss2@qq.com",
        "classified_exclude_keywords": "平安, 人保",
        "receiver_rules": [
            {"email": "health@126.com", "keywords": "健康险，医疗险", "exclude_keywords": "太平洋,大童"},
            {"email": "allcontent@126.com", "keywords": ""},
            {"email": "", "keywords": "忽略空邮箱"},
        ],
    })
    assert save_res.status_code == 200
    s_data = save_res.json()
    assert s_data["success"] is True
    assert s_data["super_receiver_emails"] == "boss@126.com, boss2@qq.com"
    assert s_data["classified_exclude_keywords"] == "平安,人保"
    assert len(s_data["receiver_rules"]) == 2
    assert s_data["receiver_rules"][0]["keywords"] == "健康险,医疗险"
    assert s_data["receiver_rules"][0]["exclude_keywords"] == "太平洋,大童"
    assert s_data["receiver_rules"][1]["keywords"] == ""
    assert s_data["receiver_rules"][1]["exclude_keywords"] == ""

    get_res = client.get("/api/monitor/receiver_config")
    assert get_res.status_code == 200
    g_data = get_res.json()
    assert g_data["source"] == "file"
    assert g_data["super_receiver_emails"] == "boss@126.com, boss2@qq.com"
    assert g_data["classified_exclude_keywords"] == "平安,人保"
    assert g_data["receiver_rules"][0]["email"] == "health@126.com"
    assert g_data["receiver_rules"][0]["exclude_keywords"] == "太平洋,大童"

    # 验证 WebUI 存在分类收件箱控件与保存接口引用
    html_res = client.get("/")
    assert html_res.status_code == 200
    assert 'id="monitor-receiver-rules-card"' in html_res.text
    assert 'id="monitor_classified_exclude_keywords"' in html_res.text
    assert 'id="btn-add-receiver-row"' in html_res.text
    assert 'id="btn-save-receiver-config"' in html_res.text
    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    assert "/api/monitor/receiver_config" in js_res.text
    assert "receiver-rule-exclude-input" in js_res.text

    # 验证启动监控 -> 重启恢复保留 receiver_rules 与 classified_exclude_keywords（包括超级收件箱留空场景）
    try:
        with patch.object(monitor_service, "_timer_dispatch_loop", new_callable=AsyncMock), \
             patch.object(monitor_service, "_crawler_scheduler_loop", new_callable=AsyncMock):
            st = await monitor_service.start_monitor({
                "keywords": "健康险,车险",
                "interval_minutes": 60,
                "sender_email": "pagetmore@126.com",
                "auth_code": "code",
                "receiver_emails": "",
                "classified_exclude_keywords": "平安",
                "receiver_rules": [{"name": "收件箱1", "email": "health@126.com", "keywords": "健康险", "exclude_keywords": "太平洋"}],
            })
        assert st["success"] is True
        task_id = st["task_id"]

        with patch("api.services.monitor_service.crawler_manager") as mock_cm:
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_cm.stop_monitor_log = MagicMock()
            await monitor_service.prepare_for_server_shutdown()

        monitor_service.active_task_id = None
        monitor_service.current_config = {}
        with patch.object(monitor_service, "_timer_dispatch_loop", new_callable=AsyncMock), \
             patch.object(monitor_service, "_crawler_scheduler_loop", new_callable=AsyncMock), \
             patch("api.services.monitor_service.crawler_manager") as mock_cm2:
            mock_cm2.add_system_log = AsyncMock()
            mock_cm2.start_monitor_log = MagicMock()
            resumed = await monitor_service.resume_interrupted_task_on_startup(allow_auto_start=True)

        assert resumed is not None and resumed["task_id"] == task_id
        assert monitor_service.current_config["receiver_emails"] == ""
        assert monitor_service.current_config["classified_exclude_keywords"] == "平安"
        assert monitor_service.current_config["receiver_rules"] == [
            {"name": "收件箱1", "email": "health@126.com", "keywords": "健康险", "exclude_keywords": "太平洋"}
        ]
    finally:
        with patch("api.services.monitor_service.crawler_manager") as mock_cm3:
            mock_cm3.process = None
            mock_cm3.add_system_log = AsyncMock()
            mock_cm3.stop_monitor_log = MagicMock()
            if monitor_service.is_running:
                await monitor_service.stop_monitor()
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.active_task_id = None
        monitor_service.current_config = {}
        monitor_service._timer_task = None
        monitor_service._crawler_task = None


@pytest.mark.asyncio
async def test_classified_inbox_exclude_keywords_global_content_and_super_exempt():
    """验证分类收件箱全局/单箱排除关键词按内容(标题/正文/标签/昵称/评论)精准剔除，超级收件箱不排除。"""
    from pathlib import Path
    import openpyxl
    from database.db_session import get_session
    from database.models import XhsNoteComment

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.total_notes_found = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "车险,健康险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "super@126.com",
        "classified_exclude_keywords": "全局屏蔽词",
        "receiver_rules": [
            # 订阅车险，排除 平安,人保 -> 命中标题/评论均排除
            {"name": "收件箱1", "email": "car_clean@126.com", "keywords": "车险", "exclude_keywords": "平安,人保"},
            # 订阅全部内容，单箱排除 太平洋 -> 验证标签/昵称/评论区匹配以及某收件箱全部被排除时静默跳过
            {"name": "收件箱2", "email": "only_taipingyang_excluded@126.com", "keywords": "", "exclude_keywords": "续保"},
            # 验证 AI 内部字段含排除词不会误伤，且英文逗号分隔保留词内空格
            {"name": "收件箱3", "email": "health_clean@126.com", "keywords": "健康险", "exclude_keywords": "平安 健康"},
        ],
        "interval_minutes": 60,
        "email_first_delay_minutes": 60,
        "email_interval_minutes": 60,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }

    # 往隔离测试库插入一条仅存在于 xhs_note_comment 表的评论，验证评论区全局排除生效
    async with get_session() as session:
        session.add(XhsNoteComment(
            comment_id="comm_excl_1",
            note_id="excl_note_comment",
            user_id="u_c1",
            nickname="路人甲",
            content="我刚买了人保车险感觉还行",
            ip_location="浙江",
        ))
        await session.commit()

    notes = [
        XhsNote(
            id=89001,
            note_id="excl_note_global",
            source_keyword="车险",
            title="新能源车险第一年续保多少钱",
            desc="含全局屏蔽词测试，看看哪个会中",
            tag_list="车险",
            nickname="普通车主",
            is_pushed=0,
            add_ts=1700000001000,
        ),
        XhsNote(
            id=89002,
            note_id="excl_note_comment",
            source_keyword="车险",
            title="今年车险续保报价好高",
            desc="正文中没有提保险公司名字",
            tag_list="车险,续保",
            nickname="问价车主",
            comments="",
            is_pushed=0,
            add_ts=1700000002000,
        ),
        XhsNote(
            id=89003,
            note_id="excl_note_clean_car",
            source_keyword="车险",
            title="家用SUV怎么买车险划算",
            desc="第三者300万够用吗",
            tag_list="车险攻略",
            nickname="买车小白",
            ai_tag_reason="非平安销售人员，真实车主咨询",  # AI内部理由提到"平安"不应误伤
            is_pushed=0,
            add_ts=1700000003000,
        ),
        XhsNote(
            id=89004,
            note_id="excl_note_health_ok",
            source_keyword="健康险",
            title="30岁重疾险和百万医疗险推荐",
            desc="家庭年保费预算5000，非平安",
            tag_list="健康险",
            nickname="健康咨询用户",
            ai_tag_reason="未发现平安 健康推销行为",  # 内部字段提到不应误伤
            is_pushed=0,
            add_ts=1700000004000,
        ),
    ]
    # 模拟 note 89003 被收件箱2排除词"续保"放行，但我们让 note 89003 不含"续保"；note 89004 不含"续保" -> wait: 为测全排除静默跳过，新增第4个只订阅"车险"且全被排除的规则！
    monitor_service.current_config["receiver_rules"].append(
        {"name": "收件箱4", "email": "all_filtered_out@126.com", "keywords": "车险", "exclude_keywords": "新能源,车险"}
    )

    sent_batches = []

    def fake_send(self_sender, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
        sent_batches.append({
            "receivers": list(receiver_emails),
            "subject": subject,
            "html": content_html,
            "attachments": list(attachments or []),
        })
        return {"success": True, "msg": "ok"}

    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = notes
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick(start_next_crawler=False)

        by_rec = {b["receivers"][0]: b for b in sent_batches}
        assert "all_filtered_out@126.com" not in by_rec  # 全被排除 -> 静默跳过不发空邮件

        # 1. 超级收件箱不受全局排除词与单箱排除词影响，收全部 4 条
        assert "新能源车险第一年续保多少钱" in by_rec["super@126.com"]["html"]
        assert "今年车险续保报价好高" in by_rec["super@126.com"]["html"]
        assert "家用SUV怎么买车险划算" in by_rec["super@126.com"]["html"]
        assert "30岁重疾险和百万医疗险推荐" in by_rec["super@126.com"]["html"]
        wb_super = openpyxl.load_workbook(by_rec["super@126.com"]["attachments"][0])
        assert wb_super.active.max_row == 5

        # 2. 收件箱1（车险，排除平安/人保 + 全局屏蔽词）：排除 89001（全局词）和 89002（DB评论含"人保"），仅保留 89003
        car_html = by_rec["car_clean@126.com"]["html"]
        assert "家用SUV怎么买车险划算" in car_html
        assert "新能源车险第一年续保多少钱" not in car_html
        assert "今年车险续保报价好高" not in car_html
        assert "30岁重疾险和百万医疗险推荐" not in car_html
        wb_car = openpyxl.load_workbook(by_rec["car_clean@126.com"]["attachments"][0])
        assert wb_car.active.max_row == 2  # 1 表头 + 1 行

        # 3. 收件箱2（全部关键词，排除"续保"+全局词）：排除 89001（全局词）与 89002（正文+tag含续保），保留 89003、89004
        box2_html = by_rec["only_taipingyang_excluded@126.com"]["html"]
        assert "家用SUV怎么买车险划算" in box2_html
        assert "30岁重疾险和百万医疗险推荐" in box2_html
        assert "新能源车险第一年续保多少钱" not in box2_html
        assert "今年车险续保报价好高" not in box2_html

        # 4. 收件箱3（健康险，排除"平安 健康"）：89004 ai_tag_reason 虽含该短语但不应误伤
        assert "30岁重疾险和百万医疗险推荐" in by_rec["health_clean@126.com"]["html"]
    finally:
        for b in sent_batches:
            for p in b["attachments"]:
                Path(p).unlink(missing_ok=True)
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_crawler_manager_extract_collected_count_and_timeout_log():
    """验证 CrawlerManager 兼容 XHS [PROGRESS] / [FINAL] 计数，到时截断不再错报已采 0 条。"""
    from api.services.crawler_manager import CrawlerManager

    cm = CrawlerManager()
    cm._push_log = AsyncMock()

    # 1. XHS 实时进度日志（带 ANSI 转义与 round total）
    await cm._process_log_line(
        "2026-12-07 17:26:32 MediaCrawler INFO [IP: 1.2.3.4] (core.py:427) - "
        "[PROGRESS] Xiaohongshu [求推荐保险] item \x1b[32m8/200\x1b[0m (round total: 28) collected: 测试笔记..."
    )
    assert cm.total_collected == 28

    # 2. XHS 多词完成 [FINAL]（含 across N keyword(s)）
    await cm._process_log_line(
        "2026-12-07 17:28:00 MediaCrawler INFO (core.py:467) - "
        "[FINAL] Total items collected across 7 keyword(s): 35"
    )
    assert cm.total_collected == 35

    # 3. 其他平台单词 [PROGRESS] 与 [FINAL]
    cm2 = CrawlerManager()
    cm2._push_log = AsyncMock()
    await cm2._process_log_line("[PROGRESS] Douyin item \x1b[32m12/200\x1b[0m collected: 某视频...")
    assert cm2.total_collected == 12
    await cm2._process_log_line("[FINAL] Total items collected: 15")
    assert cm2.total_collected == 15

    # 4. 超时截断调度日志不再误打“已提前结束”
    note = XhsNote(
        id=91001,
        note_id="timeout_note_1",
        source_keyword="意外险",
        title="超时批次采集到的新帖",
        desc="求推荐高性价比意外险",
        is_pushed=0,
        add_ts=1700000005000,
    )
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_round = 1
    monitor_service.is_crawling = True
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "意外险",
        "receiver_emails": "super@126.com",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "interval_minutes": 60,
        "email_first_delay_minutes": 60,
        "email_interval_minutes": 60,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
    }
    sys_logs = []

    async def cap_log(msg, level="info"):
        sys_logs.append((level, msg))

    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", return_value={"success": True, "msg": "ok"}):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock(side_effect=cap_log)
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = [note]
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            monitor_service._completion_dispatch_is_timeout = True
            try:
                await monitor_service._dispatch_tick(start_next_crawler=False, triggered_by_completion=True)
            finally:
                monitor_service._completion_dispatch_is_timeout = False

        assert any("到时收尾·立即发信" in m for _, m in sys_logs)
        assert not any("已提前结束" in m for _, m in sys_logs)
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.is_crawling = False
        monitor_service.recent_notes = []
        monitor_service.seen_note_ids.clear()
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_crawler_manager_tracks_done_and_pending_keyword_names():
    """CrawlerManager 应从日志增量累积本轮全部关键词，并给出「已爬完 / 未爬完」名单。"""
    from api.services.crawler_manager import CrawlerManager

    cm = CrawlerManager()
    cm._push_log = AsyncMock()
    await cm._process_log_line("[XiaoHongShuCrawler.search] Current search keyword (1/3): 宠物险 (quota: 20)")
    await cm._process_log_line(
        "[PROGRESS] Xiaohongshu [宠物险] item 5/20 (round total: 5) collected: x | note=1 q=tag kw=1/3"
    )
    # 第 1 个词跑完
    await cm._process_log_line("[XiaoHongShuCrawler.search] 关键词「宠物险」本轮完成: 采集 20/20 条")
    await cm._process_log_line("[XiaoHongShuCrawler.search] Current search keyword (2/3): 旅游险 (quota: 20)")
    await cm._process_log_line(
        "[PROGRESS] Xiaohongshu [旅游险] item 8/20 (round total: 28) collected: y | note=2 q=tag kw=2/3"
    )

    snap = cm.get_keyword_progress()
    assert snap["total"] == 3
    assert snap["current_index"] == 2
    assert snap["current_name"] == "旅游险"
    assert snap["done_names"] == ["宠物险"]
    assert snap["done_count"] == 1
    # 当前正在爬的词计入「没爬完」
    assert snap["pending_names"] == ["旅游险"]
    assert snap["remaining_count"] == 2
    assert snap["collected_map"] == {"宠物险": 5, "旅游险": 8}
    assert snap["collected_total"] == 28


def test_recent_notes_cross_batch_sorting_and_json_tag_exclude():
    """验证 recent_notes 跨批合并后仍保持真实声音优先+新旧倒序，且 JSON 转义 tag_list 能命中排除词。"""
    from api.services.monitor_service import build_content_dispatch_targets

    monitor_service.recent_notes = [
        {
            "note_id": "batch1_real_new",
            "title": "求推荐意外险",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "create_time": 1796620000000,
        },
        {
            "note_id": "batch1_mkt",
            "title": "保险科普广告",
            "has_real_user_voice": 0,
            "creator_is_insurance_sales": 1,
            "create_time": 1796625000000,
        },
    ]
    batch2 = [
        {
            "note_id": "batch2_normal_newest",
            "title": "普通科普内容",
            "has_real_user_voice": 0,
            "creator_is_insurance_sales": 0,
            "create_time": 1796635000000,
        },
        {
            "note_id": "batch2_real_older",
            "title": "较早的真实买家",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "create_time": 1796610000000,
        },
    ]
    monitor_service._merge_recent_notes(batch2)
    assert [n["note_id"] for n in monitor_service.recent_notes] == [
        "batch1_real_new",
        "batch2_real_older",
        "batch2_normal_newest",
        "batch1_mkt",
    ]
    monitor_service.recent_notes = []

    # 即使标题与正文未出现“车险”，JSON 转义的 tag_list="\\u8f66\\u9669,\\u4fdd\\u9669" 也应命中排除词“车险”
    escaped_car_note = {
        "note_id": "escaped_tag_car",
        "source_keyword": "求推荐保险",
        "title": "大家续保买的哪家？",
        "desc": "想问下有没有划算的渠道",
        "tag_list": '"\\u8f66\\u9669,\\u4fdd\\u9669"',
        "nickname": "普通车主",
    }
    targets = build_content_dispatch_targets(
        notes=[escaped_car_note],
        super_receiver_emails="super@126.com",
        receiver_rules=[
            {"name": "收件箱2", "email": "121515731@qq.com", "keywords": "求推荐保险", "exclude_keywords": "车险"},
        ],
    )
    assert [t["key"] for t in targets] == ["super"]


@pytest.mark.asyncio
async def test_default_receiver_config_includes_box2_car_exclude_and_webui_today_dates(tmp_path, monkeypatch):
    """验证无配置文件和历史库时，默认收件箱自动包含 121515731 排除车险，且前端默认自动填入当天日期与真实声音开关。"""
    monkeypatch.setenv("MONITOR_RECEIVER_CONFIG_PATH", str(tmp_path / "missing_receiver_cfg.json"))
    orig_cfg = monitor_service.current_config
    monitor_service.current_config = {}
    try:
        with patch("api.services.monitor_service.get_session") as mock_session_ctx:
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalar_one_or_none.return_value = None
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            res = client.get("/api/monitor/receiver_config")
            assert res.status_code == 200
            data = res.json()
            assert data["source"] == "default"
            assert data["super_receiver_emails"] == "pagetmore2@126.com"
            assert len(data["receiver_rules"]) == 2
            assert data["receiver_rules"][0]["email"] == "837718453@qq.com"
            assert "无锡车险" in data["receiver_rules"][0]["keywords"]
            assert data["receiver_rules"][1]["email"] == "121515731@qq.com"
            assert data["receiver_rules"][1]["exclude_keywords"] == "车险"
    finally:
        monitor_service.current_config = orig_cfg

    js_text = client.get("/static/app.js").text
    assert "monitorStartDateInput.value = _todayStr" in js_text
    assert "monitorEndDateInput.value = _todayStr" in js_text
    assert "only_send_real_user_voice: onlySendRealUserVoice" in js_text
    assert "cfg.source === 'default'" in js_text


@pytest.mark.asyncio
async def test_only_send_real_user_voice_switch_filtering_and_all_empty_skip():
    """验证‘只发含有真实声音的帖子’开关：混发时仅推真实声音并标已处理，全无真实声音时静默跳过，关闭时全发。"""
    from pathlib import Path
    import openpyxl

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.batch_count = 0
    monitor_service.total_notes_found = 0
    monitor_service.total_emails_sent = 0
    monitor_service.recent_notes = []
    monitor_service.seen_note_ids.clear()
    monitor_service.current_config = {
        "keywords": "意外险,健康险",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "super@126.com",
        "interval_minutes": 60,
        "email_first_delay_minutes": 10,
        "email_interval_minutes": 60,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
        "only_send_real_user_voice": True,
    }

    mixed_notes = [
        XhsNote(
            id=92001,
            note_id="only_rv_real",
            source_keyword="意外险",
            title="个人求推荐意外险",
            desc="想给自己配一份意外险",
            quality_tag="real_user",
            ai_is_marketing=0,
            has_real_user_voice=1,
            real_user_voice_location="帖子",
            is_pushed=0,
            add_ts=1700000001000,
        ),
        XhsNote(
            id=92002,
            note_id="only_rv_normal",
            source_keyword="健康险",
            title="个税专项附加扣除科普",
            desc="普通知识分享",
            quality_tag="normal",
            ai_is_marketing=0,
            has_real_user_voice=0,
            real_user_voice_location="无",
            is_pushed=0,
            add_ts=1700000002000,
        ),
        XhsNote(
            id=92003,
            note_id="only_rv_mkt",
            source_keyword="意外险",
            title="1元领取意外险",
            desc="点击领取",
            quality_tag="peer_marketing",
            ai_is_marketing=1,
            has_real_user_voice=0,
            real_user_voice_location="无",
            creator_is_insurance_sales=1,
            is_pushed=0,
            add_ts=1700000003000,
        ),
    ]

    sent_batches = []

    def fake_send(self_sender, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
        sent_batches.append({
            "subject": subject,
            "html": content_html,
            "attachments": list(attachments or []),
        })
        return {"success": True, "msg": "ok"}

    try:
        # 1. 混合批次：仅发 1 条真实声音，其余 2 条标记已处理不重推
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = mixed_notes
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick(start_next_crawler=False)

        assert len(sent_batches) == 1
        assert "个人求推荐意外险" in sent_batches[0]["html"]
        assert "个税专项附加扣除科普" not in sent_batches[0]["html"]
        assert "1元领取意外险" not in sent_batches[0]["html"]
        wb = openpyxl.load_workbook(sent_batches[0]["attachments"][0])
        assert wb.active.max_row == 2  # 1 header + 1 real voice row
        assert monitor_service.total_notes_found == 1
        assert {"only_rv_real", "only_rv_normal", "only_rv_mkt"}.issubset(monitor_service.seen_note_ids)

        # 2. 全批均无真实声音：静默跳过不发信，同时标记已处理
        sent_batches.clear()
        sys_logs = []

        async def cap_log(msg, level="info"):
            sys_logs.append((level, msg))

        no_voice_only = [
            XhsNote(
                id=92004,
                note_id="only_rv_all_empty_1",
                source_keyword="健康险",
                title="纯营销推广帖",
                desc="私信报价",
                quality_tag="peer_marketing",
                ai_is_marketing=1,
                has_real_user_voice=0,
                real_user_voice_location="无",
                is_pushed=0,
                add_ts=1700000004000,
            )
        ]
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock(side_effect=cap_log)
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = no_voice_only
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick(start_next_crawler=False)

        assert len(sent_batches) == 0
        assert "only_rv_all_empty_1" in monitor_service.seen_note_ids
        assert any("仅发真实声音" in msg and "跳过发信" in msg for _, msg in sys_logs)

        # 3. 关闭开关时：普通帖也照常发送
        monitor_service.current_config["only_send_real_user_voice"] = False
        norm_pass = [
            XhsNote(
                id=92005,
                note_id="only_rv_off_pass",
                source_keyword="健康险",
                title="关闭开关后的普通帖",
                desc="普通内容",
                quality_tag="normal",
                ai_is_marketing=0,
                has_real_user_voice=0,
                real_user_voice_location="无",
                is_pushed=0,
                add_ts=1700000005000,
            )
        ]
        with patch("api.services.monitor_service.get_session") as mock_session_ctx, \
             patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = norm_pass
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session

            await monitor_service._dispatch_tick(start_next_crawler=False)

        assert len(sent_batches) == 1
        assert "关闭开关后的普通帖" in sent_batches[0]["html"]
    finally:
        for b in sent_batches:
            for p in b["attachments"]:
                Path(p).unlink(missing_ok=True)
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.recent_notes = []
        monitor_service.seen_note_ids.clear()
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_timer_dispatch_loop_does_not_busy_spin_when_paused():
    """暂停状态下(_timer_dispatch_loop)不得因为 _sleep_interruptible 立即返回而空转写库飙高 CPU"""
    monitor_service.is_running = True
    monitor_service.status = "auth_expired"
    monitor_service.current_config = {"interval_minutes": 60, "email_interval_minutes": 60}

    sleep_calls = []

    async def fake_sleep(sec):
        sleep_calls.append(sec)
        # 仅允许进入两轮暂停休眠检查即停止，模拟真实挂起而不空转
        if len(sleep_calls) >= 2:
            monitor_service.is_running = False

    try:
        with patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock) as mock_update_db, \
             patch.object(monitor_service, "_dispatch_tick", new_callable=AsyncMock) as mock_dispatch, \
             patch("api.services.monitor_service.asyncio.sleep", side_effect=fake_sleep):
            await monitor_service._timer_dispatch_loop()

        assert len(sleep_calls) == 2
        assert all(s >= 1 for s in sleep_calls)
        assert mock_update_db.call_count == 0
        assert mock_dispatch.call_count == 0
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_dispatch_tick_filters_by_source_keyword_in_real_db():
    """真实 SQLite 查询下，_dispatch_tick 必须按当前监控关键词隔离，严禁把其他关键词笔记混发"""
    from pathlib import Path
    from sqlalchemy import delete, select
    from database.db_session import get_session
    from database.models import XhsNote

    now_ms = int(__import__("time").time() * 1000)
    nid_ty = "kw_iso_taiyuan_001"
    nid_cat = "kw_iso_cat_002"
    sent_batches = []

    def fake_send(*args, **kwargs):
        sent_batches.append(kwargs)
        return {"success": True, "msg": "ok"}

    async with get_session() as session:
        await session.execute(delete(XhsNote).where(XhsNote.note_id.in_([nid_ty, nid_cat])))
        session.add_all([
            XhsNote(
                note_id=nid_ty,
                source_keyword="太原二手房",
                user_id="u_ty",
                nickname="太原房东",
                title="太原尖草坪二手房直售",
                desc="自家住房诚心出售",
                quality_tag="real_user",
                has_real_user_voice=1,
                real_user_voice_location="帖子",
                is_pushed=0,
                add_ts=now_ms,
                time=now_ms,
                last_modify_ts=now_ms,
            ),
            XhsNote(
                note_id=nid_cat,
                source_keyword="上海 上门喂猫",
                user_id="u_cat",
                nickname="铲屎官",
                title="上海徐汇寻上门喂猫",
                desc="春节求喂猫",
                quality_tag="real_user",
                has_real_user_voice=1,
                real_user_voice_location="帖子",
                is_pushed=0,
                add_ts=now_ms,
                time=now_ms,
                last_modify_ts=now_ms,
            ),
        ])
        await session.commit()

    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.is_crawling = False
    monitor_service.monitor_start_ts = now_ms - 10_000
    monitor_service.batch_count = 0
    monitor_service.total_emails_sent = 0
    monitor_service.seen_note_ids.clear()
    monitor_service.recent_notes = []
    monitor_service.current_config = {
        "keywords": "太原二手房",
        "sender_email": "pagetmore@126.com",
        "auth_code": "GQZhDcvnAWhE7mAz",
        "receiver_emails": "pagetmore2@126.com",
        "interval_minutes": 60,
        "enable_ai_tag": False,
        "enable_insurance_sales_check": False,
        "only_send_real_user_voice": True,
        "enable_comments": False,
    }

    try:
        with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch("api.services.monitor_service.EmailSender.send", new=fake_send):
            mock_cm.process = None
            mock_cm.add_system_log = AsyncMock()
            await monitor_service._dispatch_tick(start_next_crawler=False)

        assert len(sent_batches) == 1
        html_body = sent_batches[0]["content_html"]
        assert "太原尖草坪二手房直售" in html_body
        assert "上海徐汇寻上门喂猫" not in html_body

        async with get_session() as session:
            rows = (
                await session.execute(select(XhsNote).where(XhsNote.note_id.in_([nid_ty, nid_cat])))
            ).scalars().all()
            by_id = {r.note_id: r for r in rows}
            assert by_id[nid_ty].is_pushed == 1
            assert by_id[nid_cat].is_pushed == 0
    finally:
        for b in sent_batches:
            for p in b.get("attachments") or []:
                Path(p).unlink(missing_ok=True)
        async with get_session() as session:
            await session.execute(delete(XhsNote).where(XhsNote.note_id.in_([nid_ty, nid_cat])))
            await session.commit()
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.seen_note_ids.clear()
        monitor_service.recent_notes = []
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_xhs_monitor_depth_200_stops_early_on_consecutive_duplicates():
    """监控模式深度为 200 且按 latest 排序时，第2页起连续跳过 25 条已推送/重复帖即应安全早停，避免白刷后续旧帖详情"""
    import config
    from media_platform.xhs.core import XiaoHongShuCrawler

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = MagicMock()

    page1_items = [{"id": "fresh_1", "xsec_source": "pc_search", "xsec_token": "t_fresh"}] + [
        {"id": f"dup_p1_{i}", "xsec_source": "pc_search", "xsec_token": f"t1_{i}"} for i in range(19)
    ]
    page2_items = [{"id": f"dup_p2_{i}", "xsec_source": "pc_search", "xsec_token": f"t2_{i}"} for i in range(20)]
    page3_items = [{"id": f"dup_p3_{i}", "xsec_source": "pc_search", "xsec_token": f"t3_{i}"} for i in range(10)] + [
        {"id": f"old_p3_{i}", "xsec_source": "pc_search", "xsec_token": f"to_{i}"} for i in range(10)
    ]
    page4_items = [{"id": f"old_p4_{i}", "xsec_source": "pc_search", "xsec_token": f"to4_{i}"} for i in range(20)]

    pages_requested = []

    async def fake_search(keyword, search_id, page, sort):
        pages_requested.append(page)
        return {"items": {1: page1_items, 2: page2_items, 3: page3_items, 4: page4_items}.get(page, [])}

    crawler.xhs_client.get_note_by_keyword = AsyncMock(side_effect=fake_search)
    crawler.get_note_detail_async_task = AsyncMock(return_value={
        "note_id": "fresh_1",
        "title": "太原全新房源",
        "desc": "业主急售",
        "time": 1796635461000,
        "interact_info": {"comment_count": "0"},
        "user": {"user_id": "u_fresh", "nickname": "房东"},
    })
    crawler.get_notice_media = AsyncMock()
    crawler.batch_get_note_comments = AsyncMock()

    async def fake_state(nid):
        if nid.startswith("dup_"):
            return {"exists": True, "is_pushed": True, "title": "已推送历史帖"}
        return {"exists": False, "is_pushed": False, "title": ""}

    orig_mode = getattr(config, "MONITOR_MODE", False)
    orig_kw = config.KEYWORDS
    orig_max = config.CRAWLER_MAX_NOTES_COUNT
    orig_sort = config.SEARCH_SORT_TYPE
    orig_start = config.START_DATE
    orig_end = config.END_DATE
    try:
        config.MONITOR_MODE = True
        config.KEYWORDS = "太原二手房"
        config.CRAWLER_MAX_NOTES_COUNT = 200
        config.SEARCH_SORT_TYPE = "latest"
        config.START_DATE = "2026-12-01"
        config.END_DATE = "2026-12-08"

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_state), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", new_callable=AsyncMock), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected = await crawler.search()

        assert collected == 1
        assert pages_requested == [1, 2, 3]
        assert crawler.get_note_detail_async_task.call_count == 1
        assert crawler.get_note_detail_async_task.call_args.kwargs["note_id"] == "fresh_1"
    finally:
        config.MONITOR_MODE = orig_mode
        config.KEYWORDS = orig_kw
        config.CRAWLER_MAX_NOTES_COUNT = orig_max
        config.SEARCH_SORT_TYPE = orig_sort
        config.START_DATE = orig_start
        config.END_DATE = orig_end


@pytest.mark.asyncio
async def test_resolve_monitor_end_date_and_worker_rollover():
    """跨零点监控应自动延展当日结束日期，而明确设定的历史区间不受影响"""
    from datetime import datetime, timedelta
    from api.services.monitor_service import resolve_monitor_end_date

    assert resolve_monitor_end_date({"end_date": "", "started_local_date": "2026-12-07"}, today_str="2026-12-08") == ("", False)
    assert resolve_monitor_end_date(
        {"end_date": "2026-12-07", "started_local_date": "2026-12-07", "auto_roll_end_date": True},
        today_str="2026-12-08",
    ) == ("2026-12-08", True)
    assert resolve_monitor_end_date(
        {"end_date": "2026-12-05", "started_local_date": "2026-12-07"},
        today_str="2026-12-08",
    ) == ("2026-12-05", False)

    today_str = datetime.now().strftime("%Y-%m-%d")
    yesterday_str = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {
        "keywords": "太原二手房",
        "start_date": yesterday_str,
        "end_date": yesterday_str,
        "started_local_date": yesterday_str,
        "auto_roll_end_date": True,
        "max_notes_count": 200,
        "search_sort_type": "latest",
        "interval_minutes": 60,
    }
    try:
        with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
             patch.object(monitor_service, "_update_task_db", new_callable=AsyncMock):
            mock_cm.process = MagicMock()
            mock_cm.process.poll.return_value = 0
            mock_cm.start = AsyncMock(return_value=True)
            mock_cm.status = "idle"
            mock_cm.risk_controlled = False
            mock_cm.auth_expired = False
            mock_cm.has_error = False
            mock_cm.add_system_log = AsyncMock()
            mock_cm.total_collected = 0
            mock_cm.new_count = 0

            await monitor_service._run_crawler_worker()

            req = mock_cm.start.call_args[0][0]
            assert req.end_date == today_str
            assert monitor_service.current_config["end_date"] == today_str
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}


@pytest.mark.asyncio
async def test_crawler_manager_uses_fresh_timestamped_task_log_file(tmp_path):
    """CrawlerManager.start 应生成独立时间戳日志文件，禁止追加到历史同名残留文件"""
    from pathlib import Path
    from sqlalchemy import delete
    from api.services.crawler_manager import CrawlerManager
    from api.schemas.crawler import CrawlerStartRequest, PlatformEnum, CrawlerTypeEnum
    from database.db_session import get_session
    from database.models import CollectionLog

    cm = CrawlerManager()
    cm._project_root = tmp_path
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    # 预先放一个同名旧残留文件模拟数据库重置后的残留日志
    stale = tmp_path / "logs" / "task_1.log"
    stale.write_text("OLD STALE 2026-05-15 LOG\n", encoding="utf-8")

    created_task_id = None
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 0
    fake_proc.stdout = None
    fake_proc.returncode = 0

    try:
        with patch("api.services.crawler_manager.subprocess.Popen", return_value=fake_proc), \
             patch.object(cm, "_read_output", new_callable=AsyncMock):
            ok = await cm.start(
                CrawlerStartRequest(
                    platform=PlatformEnum.XHS,
                    crawler_type=CrawlerTypeEnum.SEARCH,
                    keywords="太原二手房",
                )
            )
        assert ok is True
        created_task_id = cm._current_task_id
        assert cm._current_log_file is not None
        assert cm._current_log_file.name != f"task_{created_task_id}.log"
        assert cm._current_log_file.name.startswith(f"task_{created_task_id}_")
        assert cm._current_log_file.exists()
        assert "OLD STALE" not in cm._current_log_file.read_text(encoding="utf-8")
    finally:
        if created_task_id:
            async with get_session() as session:
                await session.execute(delete(CollectionLog).where(CollectionLog.id == created_task_id))
                await session.commit()


@pytest.mark.asyncio
async def test_xhs_note_date_cache_skips_older_notes_across_rounds():
    """第1轮详情判为早于 start_date 的旧帖应写入轻量化时间缓存表，第2轮0网络请求跳过并可按需回溯放行，同时支持25条早停"""
    import config
    from datetime import datetime
    from sqlalchemy import delete, select
    from database.db_session import get_session
    from database.models import XhsNoteMetaCache
    from media_platform.xhs.core import XiaoHongShuCrawler

    old_ts_ms = int(datetime(2026, 12, 6, 15, 0, 0).timestamp() * 1000)
    fresh_ts_ms = int(datetime(2026, 12, 8, 9, 30, 0).timestamp() * 1000)
    in_xhs_note_ids = set()
    test_prefix = "date_cache_t_"
    cached_ids = [f"{test_prefix}old_1", f"{test_prefix}fresh_1", f"{test_prefix}fresh_2"] + [
        f"{test_prefix}bulk_{i}" for i in range(25)
    ]

    async def fake_state(nid):
        if nid in in_xhs_note_ids:
            return {"exists": True, "is_pushed": True, "title": "已推送"}
        return {"exists": False, "is_pushed": False, "title": ""}

    async def fake_update(detail):
        in_xhs_note_ids.add(detail["note_id"])

    orig_mode = getattr(config, "MONITOR_MODE", False)
    orig_kw = config.KEYWORDS
    orig_max = config.CRAWLER_MAX_NOTES_COUNT
    orig_sort = config.SEARCH_SORT_TYPE
    orig_start = config.START_DATE
    orig_end = config.END_DATE
    orig_save = config.SAVE_DATA_OPTION
    try:
        config.SAVE_DATA_OPTION = "sqlite"
        config.MONITOR_MODE = True
        config.KEYWORDS = "求推荐保险"
        config.CRAWLER_MAX_NOTES_COUNT = 200
        config.SEARCH_SORT_TYPE = "latest"
        config.START_DATE = "2026-12-08"
        config.END_DATE = "2026-12-08"

        # 清理可能存在的测试残留
        async with get_session() as session:
            await session.execute(delete(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id.in_(cached_ids)))
            await session.commit()

        # 第 1 轮：old_1 与 fresh_1 都未缓存，都会拉一次详情；old_1 因早于 2026-12-08 跳过但落缓存
        crawler1 = XiaoHongShuCrawler()
        crawler1.xhs_client = MagicMock()
        crawler1.xhs_client.get_note_by_keyword = AsyncMock(side_effect=[
            {
                "items": [
                    {"id": f"{test_prefix}old_1", "xsec_source": "pc_search", "xsec_token": "to1"},
                    {"id": f"{test_prefix}fresh_1", "xsec_source": "pc_search", "xsec_token": "tf1"},
                ]
            },
            {"items": []},
        ])
        detail_map_r1 = {
            f"{test_prefix}old_1": {
                "note_id": f"{test_prefix}old_1",
                "title": "前天的老帖",
                "desc": "老内容",
                "time": old_ts_ms,
                "interact_info": {"comment_count": "0"},
                "user": {"user_id": "u_old", "nickname": "老用户"},
            },
            f"{test_prefix}fresh_1": {
                "note_id": f"{test_prefix}fresh_1",
                "title": "今天的新帖1",
                "desc": "新内容1",
                "time": fresh_ts_ms,
                "interact_info": {"comment_count": "0"},
                "user": {"user_id": "u_f1", "nickname": "新用户1"},
            },
        }
        crawler1.get_note_detail_async_task = AsyncMock(
            side_effect=lambda note_id, **kw: detail_map_r1[note_id]
        )
        crawler1.get_notice_media = AsyncMock()
        crawler1.batch_get_note_comments = AsyncMock()

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_state), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", side_effect=fake_update), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected1 = await crawler1.search()

        assert collected1 == 1
        assert [c.kwargs["note_id"] for c in crawler1.get_note_detail_async_task.call_args_list] == [
            f"{test_prefix}old_1",
            f"{test_prefix}fresh_1",
        ]
        assert f"{test_prefix}old_1" not in in_xhs_note_ids

        async with get_session() as session:
            row = (
                await session.execute(
                    select(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id == f"{test_prefix}old_1")
                )
            ).scalar_one_or_none()
            assert row is not None
            assert row.post_date == "2026-12-06"
            assert row.post_time_ms == old_ts_ms

        # 第 2 轮（全新爬虫实例，模拟下一小时新进程）：old_1 应命中数据库缓存并 0 请求跳过，只抓 fresh_2
        crawler2 = XiaoHongShuCrawler()
        crawler2.xhs_client = MagicMock()
        crawler2.xhs_client.get_note_by_keyword = AsyncMock(side_effect=[
            {
                "items": [
                    {"id": f"{test_prefix}fresh_1", "xsec_source": "pc_search", "xsec_token": "tf1"},
                    {"id": f"{test_prefix}old_1", "xsec_source": "pc_search", "xsec_token": "to1"},
                    {"id": f"{test_prefix}fresh_2", "xsec_source": "pc_search", "xsec_token": "tf2"},
                ]
            },
            {"items": []},
        ])
        crawler2.get_note_detail_async_task = AsyncMock(return_value={
            "note_id": f"{test_prefix}fresh_2",
            "title": "今天的新帖2",
            "desc": "新内容2",
            "time": fresh_ts_ms,
            "interact_info": {"comment_count": "0"},
            "user": {"user_id": "u_f2", "nickname": "新用户2"},
        })
        crawler2.get_notice_media = AsyncMock()
        crawler2.batch_get_note_comments = AsyncMock()

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_state), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", side_effect=fake_update), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected2 = await crawler2.search()

        assert collected2 == 1
        assert crawler2.get_note_detail_async_task.call_count == 1
        assert crawler2.get_note_detail_async_task.call_args.kwargs["note_id"] == f"{test_prefix}fresh_2"

        # 第 3 轮（将 start_date 回调至 2026-12-05）：缓存中的 2026-12-06 应自动放行补抓
        config.START_DATE = "2026-12-05"
        crawler3 = XiaoHongShuCrawler()
        crawler3.xhs_client = MagicMock()
        crawler3.xhs_client.get_note_by_keyword = AsyncMock(side_effect=[
            {"items": [{"id": f"{test_prefix}old_1", "xsec_source": "pc_search", "xsec_token": "to1"}]},
            {"items": []},
        ])
        crawler3.get_note_detail_async_task = AsyncMock(return_value=detail_map_r1[f"{test_prefix}old_1"])
        crawler3.get_notice_media = AsyncMock()
        crawler3.batch_get_note_comments = AsyncMock()

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_state), \
             patch("media_platform.xhs.core.xhs_store.update_xhs_note", side_effect=fake_update), \
             patch("tools.data_filter.should_skip_item", return_value=(False, "")), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected3 = await crawler3.search()

        assert collected3 == 1
        assert crawler3.get_note_detail_async_task.call_count == 1
        assert crawler3.get_note_detail_async_task.call_args.kwargs["note_id"] == f"{test_prefix}old_1"

        # 批量验证：25 条缓存旧帖连续跳过应以 0 次详情请求直接触发 25/25 早停（不再翻第3页）
        config.START_DATE = "2026-12-08"
        from store.xhs import save_note_date_cache
        for idx in range(25):
            await save_note_date_cache(f"{test_prefix}bulk_{idx}", old_ts_ms, "求推荐保险")

        pages_seen = []

        async def fake_bulk_search(keyword, search_id, page, sort):
            pages_seen.append(page)
            if page == 1:
                return {"items": [{"id": f"{test_prefix}bulk_{i}", "xsec_source": "pc_search", "xsec_token": "t"} for i in range(20)]}
            if page == 2:
                return {"items": [{"id": f"{test_prefix}bulk_{i}", "xsec_source": "pc_search", "xsec_token": "t"} for i in range(20, 25)]}
            return {"items": [{"id": f"{test_prefix}should_not_reach", "xsec_source": "pc_search", "xsec_token": "t"}]}

        crawler4 = XiaoHongShuCrawler()
        crawler4.xhs_client = MagicMock()
        crawler4.xhs_client.get_note_by_keyword = AsyncMock(side_effect=fake_bulk_search)
        crawler4.get_note_detail_async_task = AsyncMock()
        crawler4.batch_get_note_comments = AsyncMock()

        with patch("media_platform.xhs.core.xhs_store.check_note_state", side_effect=fake_state), \
             patch("asyncio.sleep", new_callable=AsyncMock):
            collected4 = await crawler4.search()

        assert collected4 == 0
        assert pages_seen == [1, 2]
        assert crawler4.get_note_detail_async_task.call_count == 0
    finally:
        config.MONITOR_MODE = orig_mode
        config.KEYWORDS = orig_kw
        config.CRAWLER_MAX_NOTES_COUNT = orig_max
        config.SEARCH_SORT_TYPE = orig_sort
        config.START_DATE = orig_start
        config.END_DATE = orig_end
        config.SAVE_DATA_OPTION = orig_save
        async with get_session() as session:
            await session.execute(delete(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id.in_(cached_ids)))
            await session.commit()


@pytest.mark.asyncio
async def test_xhs_mid_crawl_code_minus_104_auth_expired_vs_single_note_error():
    """抓取中途遇到 code=-104：若 selfinfo 复核确认掉登录则不重试直接抛 AuthExpiredError；若仍在线仅抛 DataFetchError"""
    from media_platform.xhs.client import XiaoHongShuClient
    from media_platform.xhs.exception import AuthExpiredError, DataFetchError

    client_obj = XiaoHongShuClient(
        headers={"Cookie": "web_session=0300abcd; a1=1a21xyz"},
        playwright_page=MagicMock(),
        cookie_dict={"web_session": "0300abcd", "a1": "1a21xyz"},
    )

    resp_104 = MagicMock()
    resp_104.status_code = 200
    resp_104.json.return_value = {"success": False, "code": -104, "msg": "您当前登录的账号没有权限访问"}

    mock_http_client = MagicMock()
    mock_http_client.__aenter__ = AsyncMock(return_value=mock_http_client)
    mock_http_client.__aexit__ = AsyncMock(return_value=False)
    mock_http_client.request = AsyncMock(return_value=resp_104)

    # 1. selfinfo 也确认已失效 -> 必须立刻抛 AuthExpiredError 且不重试
    with patch("media_platform.xhs.client.make_async_client", return_value=mock_http_client), \
         patch.object(client_obj, "query_self", new_callable=AsyncMock, return_value={"code": -104, "data": {"result": {}}}) as mock_self:
        with pytest.raises(AuthExpiredError):
            await client_obj.request("POST", "https://edith.xiaohongshu.com/api/sns/web/v1/feed", data="{}")
        assert mock_http_client.request.call_count == 1
        assert mock_self.call_count == 1

    # 2. selfinfo 仍在线 -> 仅是单篇受限帖，按 DataFetchError 重试后抛出 RetryError（绝不误判为掉登录熔断）
    from tenacity import RetryError
    mock_http_client.request.reset_mock()
    with patch("media_platform.xhs.client.make_async_client", return_value=mock_http_client), \
         patch.object(client_obj, "query_self", new_callable=AsyncMock, return_value={"code": 0, "data": {"result": {"success": True}}}), \
         patch("asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(RetryError) as exc_info:
            await client_obj.request("POST", "https://edith.xiaohongshu.com/api/sns/web/v1/feed", data="{}")
        assert isinstance(exc_info.value.last_attempt.exception(), DataFetchError)


@pytest.mark.asyncio
async def test_xhs_login_missing_qr_and_captcha_boundary_detection():
    """登录降级时找不到登录按钮/二维码需标记 auth_expired；若跳到验证码页则触发 RiskControlError"""
    from api.services.crawler_manager import CrawlerManager
    from media_platform.xhs.login import XiaoHongShuLogin
    from media_platform.xhs.exception import RiskControlError

    cm = CrawlerManager()
    cm.auth_expired = False
    await cm._process_log_line("[XiaoHongShuLogin.login_by_qrcode] 点击登录按钮失败: Timeout", is_remaining=False)
    assert cm.auth_expired is True

    cm2 = CrawlerManager()
    cm2.auth_expired = False
    await cm2._process_log_line("[XiaoHongShuLogin.login_by_qrcode] 点击登录按钮后仍未找到二维码，退出登录流程。", is_remaining=False)
    assert cm2.auth_expired is True

    cm3 = CrawlerManager()
    cm3.auth_expired = False
    await cm3._process_log_line("[XiaoHongShuClient.request] 抓取中途检测到登录态已失效 (code=-104), 请重新扫码登录！", is_remaining=False)
    assert cm3.auth_expired is True

    page = MagicMock()
    page.url = "https://www.xiaohongshu.com/website-login/captcha?redirectPath=https://www.xiaohongshu.com"
    login_obj = XiaoHongShuLogin(login_type="qrcode", browser_context=MagicMock(), context_page=page)
    with patch("media_platform.xhs.login.utils.find_login_qrcode", new_callable=AsyncMock, return_value=""):
        with pytest.raises(RiskControlError):
            await login_obj.login_by_qrcode()



@pytest.mark.asyncio
async def test_batch_theme_called_once_per_signature():
    """同一批线索只调用一次模型归纳主题；相同签名命中缓存，不同批次各自一次。"""
    from api.services.monitor_service import monitor_service as svc

    svc._batch_theme_cache.clear()
    notes_a = [
        {"note_id": "t1", "title": "猫看病贵", "has_real_user_voice": 1,
         "real_user_voice_location": "主帖", "quality_tag": "real_user"},
        {"note_id": "t2", "title": "狗子手术费", "has_real_user_voice": 1,
         "real_user_voice_location": "评论区", "quality_tag": "real_user"},
    ]
    notes_b = [{"note_id": "u1", "title": "二手车车险怎么买", "has_real_user_voice": 1,
                "real_user_voice_location": "主帖", "quality_tag": "real_user"}]

    with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme",
               new=AsyncMock(side_effect=["宠物险", "车险"])) as mock_theme:
        mock_cm.add_system_log = AsyncMock()

        first = await svc._resolve_batch_theme(notes_a, "猫看病贵")
        second = await svc._resolve_batch_theme(list(reversed(notes_a)), "猫看病贵")
        # 同一批线索挂到另一个关键词目标下，主题必须一致且不再调用模型
        third = await svc._resolve_batch_theme(list(reversed(notes_a)), "狗子手术费")
        fourth = await svc._resolve_batch_theme(notes_b, "二手车车险")

    assert (first, second, third, fourth) == ("宠物险", "宠物险", "宠物险", "车险")
    assert mock_theme.await_count == 2  # 同批只算一次，与关键词无关


@pytest.mark.asyncio
async def test_batch_theme_ignores_non_real_notes():
    """主题归纳只看真实发声线索，被归档/未判真的笔记不能参与。"""
    from api.services.monitor_service import monitor_service as svc

    svc._batch_theme_cache.clear()
    real_note = {"note_id": "r1", "title": "猫看病花了八千",
                 "has_real_user_voice": 1, "real_user_voice_location": "主帖",
                 "quality_tag": "real_user"}
    archived = {"note_id": "a1", "title": "年终节税应该选哪种（销售引流）",
                "has_real_user_voice": 0, "real_user_voice_location": "",
                "quality_tag": "normal"}

    with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme",
               new=AsyncMock(return_value="")) as mock_theme:
        mock_cm.add_system_log = AsyncMock()
        await svc._resolve_batch_theme([archived, real_note], "家财险")

    sent_titles = mock_theme.await_args.kwargs["new_notes"] if mock_theme.await_args.kwargs else \
        mock_theme.await_args.args[0]
    assert [n["note_id"] for n in sent_titles] == ["r1"]


@pytest.mark.asyncio
async def test_batch_theme_empty_when_no_real_voice():
    """整批没有真实线索时不调用模型、主题返回空，标题回退关键词。"""
    from api.services.monitor_service import monitor_service as svc

    svc._batch_theme_cache.clear()
    junk = [{"note_id": "j1", "title": "保险推销软文", "has_real_user_voice": 0,
             "real_user_voice_location": "", "quality_tag": "normal"}]

    with patch("api.services.monitor_service.crawler_manager") as mock_cm, \
         patch("api.services.monitor_service.infer_batch_theme",
               new=AsyncMock(return_value="财产险")) as mock_theme:
        mock_cm.add_system_log = AsyncMock()
        theme = await svc._resolve_batch_theme(junk, "家财险")

    assert theme == ""
    assert mock_theme.await_count == 0



@pytest.mark.asyncio
async def test_early_finish_empty_round_uses_backoff_cooldown():
    """提前结束但本轮 0 新增：不立刻连跑，按退避冷却（默认 300 秒）后再开下一轮。"""
    monitor_service.is_running = True
    monitor_service.status = "running"
    monitor_service.current_config = {"interval_minutes": 60}
    monitor_service._consecutive_empty_rounds = 0
    sleep_calls = []

    async def capture_sleep_and_stop(sec):
        sleep_calls.append(sec)
        monitor_service.is_running = False

    fake_res = {
        "outcome": "early_finished",
        "round_num": 1,
        "collected_cnt": 0,
        "elapsed_sec": 30.0,
        "remaining_sec": 3570.0,
        "crawl_interval": 60,
        "max_notes": 20,
        "round_start_ts": time.time(),
    }
    try:
        with patch.object(monitor_service, "_run_crawler_worker", AsyncMock(return_value=fake_res)), \
             patch.object(monitor_service, "_handle_crawler_round_outcome", AsyncMock()), \
             patch.object(monitor_service, "_backfill_creator_verdicts", AsyncMock()), \
             patch.object(monitor_service, "_update_task_db", AsyncMock()), \
             patch.object(monitor_service, "_sleep_interruptible", side_effect=capture_sleep_and_stop):
            await monitor_service._crawler_scheduler_loop(max_rounds=2)
    finally:
        monitor_service.is_running = False
        monitor_service.status = "stopped"
        monitor_service.current_config = {}
        monitor_service._consecutive_empty_rounds = 0

    assert len(sleep_calls) == 1 and 280 <= sleep_calls[0] <= 320
