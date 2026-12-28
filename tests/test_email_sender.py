# -*- coding: utf-8 -*-
import os
import pytest
from unittest.mock import patch, MagicMock
from tools.email_sender import EmailSender, get_smtp_preset, render_task_report_html


def test_smtp_preset_resolution():
    qq = get_smtp_preset("test@qq.com")
    assert qq is not None
    assert qq["host"] == "smtp.qq.com"
    assert qq["port"] == 465
    assert qq["use_ssl"] is True

    n163 = get_smtp_preset("admin@163.com")
    assert n163 is not None
    assert n163["host"] == "smtp.163.com"

    n126 = get_smtp_preset("user@126.com")
    assert n126 is not None
    assert n126["host"] == "smtp.126.com"

    gmail = get_smtp_preset("hello@gmail.com")
    assert gmail is not None
    assert gmail["host"] == "smtp.gmail.com"
    assert gmail["port"] == 587
    assert gmail["use_ssl"] is False


def test_html_report_rendering():
    sample = [
        {"title": "上海上门喂猫日记", "nickname": "猫咪控", "liked_count": 99, "note_url": "https://xhs.com/1"}
    ]
    html = render_task_report_html(
        platform_name="XHS",
        keyword="上门喂猫",
        total_count=1,
        start_time="2026-11-24 10:00:00",
        end_time="2026-11-24 10:05:00",
        sample_notes=sample
    )
    assert "上海上门喂猫日记" in html
    assert "XHS" in html
    assert "上门喂猫" in html


def test_email_sender_mock_send(tmp_path):
    # Create dummy attachment
    dummy_file = tmp_path / "test_data.xlsx"
    dummy_file.write_text("dummy excel content")

    sender = EmailSender(
        sender_email="crawler_bot@qq.com",
        auth_code="abcdefghijklmnop"
    )

    with patch("smtplib.SMTP_SSL") as mock_smtp_ssl:
        mock_server = MagicMock()
        mock_smtp_ssl.return_value = mock_server

        res = sender.send(
            receiver_emails=["boss@qq.com"],
            subject="任务完成通知",
            content_html="<p>Test</p>",
            attachments=[str(dummy_file)]
        )

        assert res["success"] is True
        assert sender.sender_name == "XQEyes UGC商机嗅探"
        mock_server.login.assert_called_once_with("crawler_bot@qq.com", "abcdefghijklmnop")
        mock_server.sendmail.assert_called_once()
        raw_mime = mock_server.sendmail.call_args[0][2]
        from email import message_from_string
        from email.header import decode_header
        parsed = message_from_string(raw_mime)
        decoded_from = "".join(
            part.decode(enc or "utf-8") if isinstance(part, bytes) else str(part)
            for part, enc in decode_header(parsed["From"])
        )
        assert "XQEyes UGC商机嗅探" in decoded_from


def test_email_sender_verify_auth_decodes_550_gbk():
    import smtplib
    from tools.email_sender import render_monitor_new_notes_html

    sender = EmailSender(sender_email="pagetmore@126.com", auth_code="bad_auth")
    with patch("smtplib.SMTP_SSL") as mock_smtp_ssl:
        mock_server = MagicMock()
        mock_server.login.side_effect = smtplib.SMTPAuthenticationError(
            550, b"\xd3\xc3\xbb\xa7\xce\xde\xc8\xa8\xb5\xc7\xc2\xbd"
        )
        mock_smtp_ssl.return_value = mock_server

        res = sender.verify_auth()
        assert res["success"] is False
        assert res["code"] == 550
        assert "用户无权登陆" in res["msg"]

    html_out = render_monitor_new_notes_html(
        keyword="猫咪",
        platform_name="小红书",
        new_notes=[{"title": "小猫领养", "desc": "上海领养", "nickname": "铲屎官", "note_url": "https://xhs.com/1"}],
        check_time="2026-11-25 20:55:00",
        attachment_filename="monitor_20261125_test.xlsx",
    )
    # 新版邮件是移动端卡片，不再用宽表
    assert "线索详情" in html_out  # 详情卡回来了
    assert "线索位置：" in html_out
    assert "明细见附件" in html_out


def test_build_monitor_email_subject_and_preview_variants():
    from tools.email_sender import (
        _format_mmdd,
        build_monitor_email_subject_and_preview,
        render_monitor_new_notes_html,
    )

    # 标题日期标签：MMDD（发信当日），各种来源格式都能解析
    assert _format_mmdd("2026-12-28 10:30:31") == "1228"
    assert _format_mmdd("2026-1-5 08:00:00") == "0105"
    assert _format_mmdd("20261228_103031") == "1228"
    assert _format_mmdd("2026年12月28日") == "1228"
    assert _format_mmdd("") == ""
    assert _format_mmdd("本次巡检") == ""

    # 1. AI 校验存在多条真实声音 -> 精炼格式：{count}条UGC声音-{ordinal}-{keyword}
    notes_mixed = [
        {
            "title": "专业宠物上门喂猫团队欢迎咨询",
            "desc": "全上海可接单",
            "ai_is_marketing": 1,
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
            "quality_tag": "peer_marketing",
        },
        {
            "title": "闵行区求助贴：国庆求上门喂猫",
            "desc": "家里两只英短需要每天换水",
            "ai_is_marketing": 0,
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子和评论区",
            "quality_tag": "real_user",
        },
        {
            "title": "徐汇喂猫服务分享",
            "desc": "接单笔记",
            "ai_is_marketing": 1,
            "has_real_user_voice": 1,
            "real_user_voice_location": "评论区",
            "quality_tag": "peer_marketing",
        },
    ]
    meta_real = build_monitor_email_subject_and_preview(
        new_notes=notes_mixed,
        keyword="上海 上门喂猫",
        is_ongoing=False,
        batch_num=1,
        enable_ai_tag=True,
        check_time="2026-11-30 10:00:00",
        send_seq=1,
    )
    assert meta_real["subject"] == "3条线索-第1批-1130"
    assert "2 条真实发声" in meta_real["preheader"]
    assert "3 条线索" in meta_real["preheader"]
    assert "徐汇喂猫服务分享" in meta_real["content_text"]

    html_real = render_monitor_new_notes_html(
        keyword="上海 上门喂猫",
        platform_name="小红书",
        new_notes=notes_mixed,
        check_time="2026-11-30 10:00:00",
        show_ai_voice_col=True,
        preheader_text=meta_real["preheader"],
    )
    assert "display:none" in html_real
    assert "2 条真实发声" in html_real
    assert "线索位置：" in html_real

    # 2. AI 校验全为营销 / 无真实声音 -> 填 0：0条UGC声音-2nd-关键词
    notes_no_real = [
        {
            "title": "春节上门喂猫火热预订中",
            "desc": "专业宠托师持证上岗",
            "ai_is_marketing": 1,
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
        },
        {
            "title": "浦东猫咪寄养对比评测",
            "desc": "纯经验分享",
            "ai_is_marketing": 0,
            "has_real_user_voice": 0,
            "real_user_voice_location": "无",
        },
    ]
    meta_zero = build_monitor_email_subject_and_preview(
        new_notes=notes_no_real,
        keyword="上海 上门喂猫",
        is_ongoing=True,
        batch_num=2,
        enable_ai_tag=True,
        check_time="2026-11-30 10:05:00",
        send_seq=2,
    )
    assert meta_zero["subject"] == "2条线索-第2批-1130"
    assert "2 条线索" in meta_zero["preheader"]
    assert "暂未识别出真实客户发声" in meta_zero["content_text"]

    html_zero = render_monitor_new_notes_html(
        keyword="上海 上门喂猫",
        platform_name="小红书",
        new_notes=notes_no_real,
        check_time="2026-11-30 10:05:00",
        is_ongoing=True,
        batch_num=2,
        show_ai_voice_col=True,
    )
    assert "2 条线索" in html_zero
    assert "共 2 条" in html_zero

    # 3. 关闭 AI 校验：规则命中 real_user 计数 1；普通内容未抓到真实声音填 0
    meta_rule_real = build_monitor_email_subject_and_preview(
        new_notes=[{"title": "急寻浦东上门喂猫一周", "quality_tag": "real_user"}],
        keyword="上门喂猫",
        is_ongoing=False,
        enable_ai_tag=False,
        send_seq=3,
    )
    assert meta_rule_real["subject"] == "1条线索-第3批"

    meta_normal = build_monitor_email_subject_and_preview(
        new_notes=[{"title": "静安猫咪日常记录", "quality_tag": "normal"}],
        keyword="上门喂猫",
        is_ongoing=False,
        enable_ai_tag=False,
        send_seq=11,
    )
    assert meta_normal["subject"] == "1条线索-第11批"


def test_email_sender_pool_rotation_and_rate_limit_failover():
    import smtplib
    from tools.email_sender import EmailSenderPool, parse_sender_accounts

    accounts = parse_sender_accounts(
        sender_email="main@126.com",
        auth_code="auth_main",
        sender_pool="bak1@163.com,auth_bak1\nbak2@qq.com:auth_bak2\nmain@126.com,dup_ignored",
    )
    assert [a["sender_email"] for a in accounts] == ["main@126.com", "bak1@163.com", "bak2@qq.com"]
    assert accounts[1]["auth_code"] == "auth_bak1"
    assert accounts[2]["auth_code"] == "auth_bak2"

    # 1. 验证正常发送时的轮巡机制 (main -> bak1 -> bak2 -> main)
    clock = [1000.0]
    sent_order = []

    class FakeSender:
        def __init__(self, sender_email, auth_code, sender_name="", **kwargs):
            self.sender_email = sender_email
            self.auth_code = auth_code

        def send(self, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
            sent_order.append(self.sender_email)
            return {"success": True, "msg": "ok"}

    pool = EmailSenderPool(accounts=accounts, sender_cls=FakeSender, now_fn=lambda: clock[0])
    for _ in range(4):
        res = pool.send_with_failover("target@126.com", "subj", "<p>hi</p>")
        assert res["success"] is True
    assert sent_order == ["main@126.com", "bak1@163.com", "bak2@qq.com", "main@126.com"]

    # 2. 验证某发件箱触发 SMTP 限流(554/451)倒下后，当场切换下一个发件箱完成发送，并在冷却期跳过故障箱
    attempts = []

    class FailoverSender:
        def __init__(self, sender_email, auth_code, sender_name="", **kwargs):
            self.sender_email = sender_email

        def send(self, receiver_emails, subject, content_html, content_text=None, attachments=None, timeout=15):
            attempts.append(self.sender_email)
            if self.sender_email == "main@126.com" and clock[0] < 2500.0:
                return {"success": False, "smtp_code": 554, "error_type": "rate_limit", "msg": "554 DT:SPM frequency limit"}
            return {"success": True, "msg": "ok"}

    pool2 = EmailSenderPool(
        accounts=accounts,
        sender_cls=FailoverSender,
        cooldown_seconds_rate_limit=1800,
        now_fn=lambda: clock[0],
    )
    # 首次尝试 main@126.com 被限流，当场切至 bak1@163.com 发成功
    r1 = pool2.send_with_failover("target@126.com", "subj1", "<p>1</p>")
    assert r1["success"] is True
    assert r1["sender_email"] == "bak1@163.com"
    assert r1["failover_count"] == 1
    assert attempts == ["main@126.com", "bak1@163.com"]

    # 冷却期内的后续几次轮巡不再碰 main@126.com，只在 bak2 <-> bak1 之间轮巡
    attempts.clear()
    r2 = pool2.send_with_failover("target@126.com", "subj2", "<p>2</p>")
    r3 = pool2.send_with_failover("target@126.com", "subj3", "<p>3</p>")
    assert r2["sender_email"] == "bak2@qq.com"
    assert r3["sender_email"] == "bak1@163.com"
    assert "main@126.com" not in attempts

    # 超过 1800 秒冷却恢复后，main@126.com 重新回到轮巡队列
    clock[0] = 2900.0
    attempts.clear()
    r4 = pool2.send_with_failover("target@126.com", "subj4", "<p>4</p>")
    r5 = pool2.send_with_failover("target@126.com", "subj5", "<p>5</p>")
    assert {r4["sender_email"], r5["sender_email"]} & {"main@126.com"}

    # 3. 验证 EmailSender.send 真实捕获 SMTPResponseException(451/554) 识别 rate_limit
    real_sender = EmailSender(sender_email="main@126.com", auth_code="ok")
    with patch("smtplib.SMTP_SSL") as mock_ssl:
        mock_srv = MagicMock()
        mock_srv.sendmail.side_effect = smtplib.SMTPDataError(554, b"554 DT:SPM Too frequent requests")
        mock_ssl.return_value = mock_srv
        fail_res = real_sender.send("target@126.com", "s", "<p>h</p>")
        assert fail_res["success"] is False
        assert fail_res["error_type"] == "rate_limit"
        assert fail_res["smtp_code"] == 554


def test_render_monitor_email_includes_insurance_type_column():
    from tools.email_sender import render_monitor_new_notes_html

    notes = [
        {
            "title": "哪款快返年金性价比高",
            "desc": "想给娃存教育金",
            "nickname": "宝妈",
            "quality_tag": "real_user",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "insurance_type": "投资保险",
        },
        {
            "title": "高杠杆定寿怎么选",
            "desc": "家庭支柱",
            "nickname": "打工人的日常",
            "quality_tag": "real_user",
            "has_real_user_voice": 1,
            "real_user_voice_location": "帖子",
            "insurance_type": "寿险",
        },
    ]
    html_out = render_monitor_new_notes_html(
        keyword="求推荐保险",
        platform_name="小红书",
        new_notes=notes,
        check_time="2026-12-07 09:30:00",
        show_ai_voice_col=True,
    )
    assert "相关险种：" in html_out
    assert "投资保险" in html_out
    assert "寿险" in html_out



def test_subject_uses_batch_theme():
    """标题固定为「{N}条线索-第{发信序号}批-{MMDD}」：不再带主题/关键词后缀（已关闭不准确的打标）。"""
    from tools.email_sender import build_monitor_email_subject_and_preview

    notes = [
        {"note_id": str(i), "title": t, "has_real_user_voice": 1,
         "real_user_voice_location": "主帖", "quality_tag": "real_user"}
        for i, t in enumerate([
            "猫看病花了八千，求问有没有能报销的保险",
            "猫咪尿闭住院两天，账单快一万了",
            "狗子骨折手术费用大概多少",
        ], 1)
    ]
    meta = build_monitor_email_subject_and_preview(
        new_notes=notes, keyword="猫看病贵", is_ongoing=True, batch_num=1,
        enable_ai_tag=True, check_time="2026-12-12 15:00", send_seq=1,
        batch_theme="宠物险",
    )
    assert meta["subject"] == "3条线索-第1批-1212"

    # 即使传了主题/关键词也不进标题，标题只由条数 + 发信序号 + 日期构成
    meta_no_theme = build_monitor_email_subject_and_preview(
        new_notes=notes, keyword="猫看病贵", is_ongoing=True, batch_num=1,
        enable_ai_tag=True, check_time="2026-12-12 15:00", send_seq=1,
    )
    assert meta_no_theme["subject"] == "3条线索-第1批-1212"
    assert "宠物险" not in meta["subject"] and "猫看病贵" not in meta["subject"]

    # 「第 N 批」用发信序号（send_seq），优先于任务轮数 batch_num
    meta_seq = build_monitor_email_subject_and_preview(
        new_notes=notes, keyword="猫看病贵", is_ongoing=True, batch_num=3,
        enable_ai_tag=True, check_time="2026-12-28 10:30:31", send_seq=7,
    )
    assert meta_seq["subject"] == "3条线索-第7批-1228"
