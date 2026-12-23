"""发信关键日志：真实发信时间点文案 + 终端上下空行/分割线/高亮横幅。"""
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tools import utils


def test_is_dispatch_log_line_only_matches_real_dispatch():
    """只有真正触发发信的日志才识别为关键日志，静默/巡检日志不刷屏。"""
    assert utils.is_dispatch_log_line("SYSTEM: ⏰ [到达 10:22:04 发信时间点] 爬虫仍在执行中，准时提前推送第 1 批捕获的 1 条笔记")
    assert utils.is_dispatch_log_line("SYSTEM: 🎉 [到达 10:22:04 发信时间点] 汇总发送 3 条未推/待补发增量笔记")
    assert utils.is_dispatch_log_line("SYSTEM: 🎯 [到达 10:22:04 发信时间点 · 满5条真实信息立即发信] 立即发出 5 条增量笔记！")
    assert utils.is_dispatch_log_line("SYSTEM: ⏰ [到达 10:22:04 发信时间点 · 最长等待15分钟到期兜底发信] 强制汇总发出")
    assert utils.is_dispatch_log_line("SYSTEM: ❌ [发信失败] 邮件发送失败")
    assert utils.is_dispatch_log_line("SYSTEM: ⚠️ [部分分类发信失败] 以下收件箱发送失败")

    # 静默 / 巡检 / 普通日志不匹配
    assert not utils.is_dispatch_log_line("SYSTEM: ⏳ [到达 10:22:04 巡检点] 爬虫正在后台抓取中，暂无本批新增入库笔记，保持静默")
    assert not utils.is_dispatch_log_line("SYSTEM: 💤 [到达 10:22:04 巡检点] 暂无新帖或待补发笔记，保持静默")
    assert not utils.is_dispatch_log_line("SYSTEM: 💬 [防漏评保护] 有 3 条新帖尚在补抓评论中，暂留待下个发信窗口合并校验推送")
    assert not utils.is_dispatch_log_line("CRAWLER: 10:22:04 INF crawler [XiaoHongShuCrawler.search] Note date is earlier than start_date")


def test_format_dispatch_banner_has_blank_lines_divider_and_highlight(monkeypatch):
    """发信关键日志终端展示：上下空行 + 分割线 + 整行高亮；非 TTY 原样返回。"""
    msg = "SYSTEM: ⏰ [到达 10:22:04 发信时间点] 准时提前推送第 1 批捕获的 1 条笔记"
    monkeypatch.setattr(utils, "_USE_COLOR", False)
    assert utils.format_dispatch_banner(msg) == msg

    monkeypatch.setattr(utils, "_USE_COLOR", True)
    out = utils.format_dispatch_banner(msg, level="warning")
    assert out.startswith("\n") and out.endswith("\n")  # 上下空行
    lines = [utils._ANSI_RE.sub("", line) for line in out.strip("\n").split("\n")]
    assert len(lines) == 3
    assert set(lines[0]) == {"━"} and set(lines[2]) == {"━"}  # 分割线
    assert lines[1] == msg
    assert "\033[1;33m" in out  # 高亮
    assert utils._RESET in out

    err_out = utils.format_dispatch_banner("SYSTEM: ❌ [发信失败] 发送失败", level="error")
    assert "\033[1;31m" in err_out  # 失败整行标红


@pytest.mark.asyncio
async def test_add_system_log_uses_banner_for_dispatch_only(monkeypatch, capsys):
    """add_system_log 对发信日志走横幅，对普通日志走普通着色，文件日志仍为纯文本单行。"""
    from api.services.crawler_manager import CrawlerManager

    monkeypatch.setattr(utils, "_USE_COLOR", True)
    cm = CrawlerManager()
    cm._push_log = AsyncMock()
    cm._current_log_file = None
    cm._monitor_log_file = None

    await cm.add_system_log("⏰ [到达 10:22:04 发信时间点] 准时提前推送第 1 批捕获的 1 条笔记", "warning")
    out = capsys.readouterr().out
    assert "━" * 68 in out
    assert "\033[1;33m" in out
    assert out.startswith("\n") and out.endswith("\n")

    await cm.add_system_log("💤 [到达 10:22:04 巡检点] 暂无新帖，保持静默", "info")
    out2 = capsys.readouterr().out
    assert "━" * 68 not in out2


@pytest.mark.asyncio
async def test_send_and_record_batch_logs_real_dispatch_time(monkeypatch):
    """发信时日志显示真实发信时间点 HH:MM:SS，不再写「到达 X 分钟发信窗口」。"""
    import api.services.monitor_service as ms

    now = MagicMock()
    now.strftime.return_value = "10:22:04"
    monkeypatch.setattr(ms, "datetime", MagicMock(now=MagicMock(return_value=now)))

    captured = []

    async def cap_log(msg, level="info"):
        captured.append(msg)

    svc = ms.monitor_service
    svc.batch_count = 0
    svc.total_emails_sent = 0
    svc.current_config = {}
    with patch.object(ms, "crawler_manager") as mock_cm, \
         patch.object(svc, "_get_or_build_sender_pool") as mock_pool, \
         patch.object(ms, "build_content_dispatch_targets", return_value=[]):
        mock_cm.add_system_log = AsyncMock(side_effect=cap_log)
        mock_cm.process = None
        with patch("api.services.monitor_service.get_session") as mock_session_ctx:
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalars.return_value.all.return_value = []
            mock_session.execute.return_value = mock_res
            mock_session_ctx.return_value.__aenter__.return_value = mock_session
            await svc._send_and_record_batch(
                notes_to_push=[{"note_id": "n1", "title": "t1"}],
                crawler_is_busy=True,
                active_email_window=10,
                triggered_by_completion=False,
                enable_ai_tag=False,
                enable_insurance_check=False,
                db_path_obj=None,
                keywords="意外险",
                email_interval=10,
            )
    assert captured
    assert "到达 10:22:04 发信时间点" in captured[0]
    assert "分钟发信窗口" not in captured[0]
