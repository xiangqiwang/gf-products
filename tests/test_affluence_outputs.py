# -*- coding: utf-8 -*-
"""消费潜力必须能出现在外发邮件（正文表格 + 卡片 + Excel 附件）里。"""

import openpyxl

from tools.email_sender import render_monitor_new_notes_html
from tools.excel_exporter import build_notes_excel

NOTE = {
    "note_id": "aff_email_1",
    "platform_type": "xhs",
    "user_id": "u_aff_email",
    "nickname": "潜在大客户",
    "title": "求推荐百万医疗险",
    "desc": "给爸妈配一份医疗险，预算充足",
    "comments": "",
    "quality_tag": "real_user",
    "has_real_user_voice": 1,
    "real_user_voice_location": "帖子",
    "creator_is_insurance_sales": 0,
    "insurance_type": "医疗险",
    "affluence_score": 60,
    "affluence_reason": "主页有出境游与第二套房装修记录",
    "note_url": "https://www.xiaohongshu.com/explore/aff_email_1",
    "time": 1765000000000,
}


def test_email_html_contains_affluence():
    html = render_monitor_new_notes_html(
        keyword="医疗险",
        platform_name="xhs",
        new_notes=[NOTE],
        check_time="2026-12-10 22:00",
        show_affluence_col=True,
    )
    assert "经济条件推测：" in html and ">A<" in html
    assert "经济条件推测原因" in html
    assert "第二套房装修记录" in html


def test_email_html_hides_affluence_when_absent():
    note = dict(NOTE)
    note.pop("affluence_score")
    note.pop("affluence_reason")
    html = render_monitor_new_notes_html(
        keyword="医疗险",
        platform_name="xhs",
        new_notes=[note],
        check_time="2026-12-10 22:00",
    )
    # AI 打标开启时始终展示该行，没有证据就显示 —，避免用户以为漏字段
    assert "经济条件推测：" in html and "—" in html


def test_excel_attachment_contains_affluence(tmp_path):
    out = tmp_path / "aff.xlsx"
    build_notes_excel([NOTE], out, db_path=None, update_export_history=False)

    wb = openpyxl.load_workbook(str(out))
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert "消费潜力" in headers
    assert "消费潜力判断依据" in headers

    score_col = headers.index("消费潜力") + 1
    reason_col = headers.index("消费潜力判断依据") + 1
    assert ws.cell(row=2, column=score_col).value == 60
    assert "第二套房装修记录" in str(ws.cell(row=2, column=reason_col).value)
