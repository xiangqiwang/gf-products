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
    assert "推测依据" in html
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


def test_detail_card_expands_continuation_not_repeat():
    """展开后应“接力”续写剩余正文，而不是从头再放一遍全文。"""
    head = "老爹今年56了，还有几年退休，需要换车，想买个长期主义的高性价比车，预算二十万内。"
    # 正文超过 10 行才会折叠；补足中间段落，让结尾落入展开区
    middle = "\n".join(
        f"{i}. 这款车配置与价格都对比过了，空间够用油耗也低，值得继续关注。"
        for i in range(1, 9)
    )
    tail = "想听听开过五年的老车主真实意见，另外保险怎么搭配比较省钱，谢谢大家。"
    note = dict(NOTE)
    note["desc"] = head + "\n" + middle + "\n" + tail
    html = render_monitor_new_notes_html(
        keyword="车险", platform_name="小红书", new_notes=[note],
        check_time="2026-12-11 12:40", show_affluence_col=True,
    )
    assert "<details" in html and "展开全文" in html
    preview_part, detail_part = html.split("<details", 1)
    assert head[:20] in preview_part
    # 接力：展开区接着往下写，结尾内容落在展开区
    assert "谢谢大家" in detail_part
    # 展开区不得重复开头段落
    assert head not in detail_part


def test_detail_card_body_collapsed_to_ten_lines():
    """正文默认只露 10 行，其余放进可展开的 <details>。"""
    lines = [f"第{i}行短文本" for i in range(1, 16)]
    note = dict(NOTE)
    note["desc"] = "\n".join(lines)
    html_out = render_monitor_new_notes_html(
        keyword="车险", platform_name="小红书", new_notes=[note],
        check_time="2026-12-11 12:40", show_affluence_col=True,
    )
    assert "<details" in html_out and "<summary" in html_out
    assert "展开全文" in html_out
    # 全文仍在邮件里（在 details 内部）
    assert "第15行" in html_out
    # 预览区不含后半段（第 10 行之后的内容应只在 details 里）
    preview_part = html_out.split("<details", 1)[0]
    assert "第3行" in preview_part
    assert "第12行" not in preview_part


def test_short_body_not_collapsed():
    note = dict(NOTE)
    note["desc"] = "短正文，两行以内。"
    html_out = render_monitor_new_notes_html(
        keyword="车险", platform_name="小红书", new_notes=[note],
        check_time="2026-12-11 12:40", show_affluence_col=True,
    )
    assert "短正文，两行以内。" in html_out
    assert "展开全文" not in html_out
