# -*- coding: utf-8 -*-
import sqlite3
import pytest
from fastapi.testclient import TestClient
from api.main import app
from api.routers.data import get_sqlite_db_path
import openpyxl

client = TestClient(app)


def test_export_data_handles_illegal_characters_and_columns(tmp_path):
    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # Ensure tables exist
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS xhs_note (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id VARCHAR(255),
            user_id VARCHAR(255),
            nickname TEXT,
            title TEXT,
            desc TEXT,
            time BIGINT,
            last_modify_ts BIGINT,
            add_ts BIGINT,
            liked_count TEXT,
            comment_count TEXT,
            share_count TEXT,
            note_url TEXT,
            comments TEXT,
            source_keyword TEXT
        )
    """)

    # Clean up test note
    cursor.execute("DELETE FROM xhs_note WHERE note_id = 'test_illegal_char_note'")

    # Insert note with control characters (like \x0b, \x0c, \x00, \x08)
    illegal_desc = "第一段\x0b第二段\x0c第三段\x08带控制字符\x1f的内容"
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, last_modify_ts, add_ts, comments, source_keyword)
        VALUES ('test_illegal_char_note', 'u100', '测试博主', '测试标题', ?, 1787641200000, 1787650000000, 1787650000000, '用户评论测试', '平安保险')
    """, (illegal_desc,))
    conn.commit()
    conn.close()

    # Export the note
    payload = {
        "items": [
            {
                "platform_type": "xhs",
                "note_id": "test_illegal_char_note",
                "user_id": "u100",
                "nickname": "测试博主",
                "title": "测试标题",
                "desc": illegal_desc,
                "content": "",
                "comments": "用户评论测试",
                "create_time": 1787641200000,
                "last_modify_ts": 1787650000000,
                "source_keyword": "平安保险",
                "note_url": "https://example.com/note/1"
            }
        ]
    }

    resp = client.post("/api/data/export_data", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "filename" in data

    # Verify that the generated excel file can be opened and contains right columns
    from pathlib import Path
    file_path = Path("api/webui/exports") / data["filename"]
    assert file_path.exists()

    wb = openpyxl.load_workbook(str(file_path))
    ws = wb.active
    header_row = [cell.value for cell in ws[1]]

    # 1. Verify "评论内容" is immediately after "正文"
    assert "正文" in header_row
    assert "评论内容" in header_row
    idx_content = header_row.index("正文")
    idx_comments = header_row.index("评论内容")
    assert idx_comments == idx_content + 1

    # 2. Verify "任务执行时间" column exists
    assert "任务执行时间" in header_row

    # 3. Verify row data
    data_row = [cell.value for cell in ws[2]]
    # Illegal characters should have been stripped safely
    assert "\x0b" not in str(data_row[idx_content - 1]) # desc/简述
    assert "带控制字符的内容" in str(data_row[idx_content - 1])
    assert data_row[idx_comments] == "用户评论测试"

    # Clean up test note
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    cursor.execute("DELETE FROM xhs_note WHERE note_id = 'test_illegal_char_note'")
    conn.commit()
    conn.close()
