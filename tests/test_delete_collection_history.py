# -*- coding: utf-8 -*-
import sqlite3
import pytest
from fastapi.testclient import TestClient
from api.main import app
from api.routers.data import get_sqlite_db_path

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_teardown_db():
    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # Create tables if not exist
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS collection_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform VARCHAR(20),
            crawler_type VARCHAR(20),
            keyword VARCHAR(255),
            start_time VARCHAR(50),
            end_time VARCHAR(50),
            status VARCHAR(20),
            total_count INTEGER DEFAULT 0,
            log_file_path VARCHAR(255),
            logs TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS xhs_note (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id VARCHAR(255),
            user_id VARCHAR(255),
            title TEXT,
            desc TEXT,
            last_modify_ts BIGINT,
            add_ts BIGINT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS xhs_note_comment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id VARCHAR(255),
            content TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS filter_record (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            platform VARCHAR(20),
            note_id VARCHAR(255),
            filter_type VARCHAR(50),
            filter_reason TEXT
        )
    """)

    # Clean up test rows
    cursor.execute("DELETE FROM collection_log WHERE id IN (888, 889)")
    cursor.execute("DELETE FROM xhs_note WHERE note_id IN ('xhs_del_1', 'xhs_del_2', 'xhs_keep_1')")
    cursor.execute("DELETE FROM xhs_note_comment WHERE note_id IN ('xhs_del_1', 'xhs_del_2', 'xhs_keep_1')")
    cursor.execute("DELETE FROM filter_record WHERE task_id IN (888, 889)")
    conn.commit()
    conn.close()

    yield

    # Teardown
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    cursor.execute("DELETE FROM collection_log WHERE id IN (888, 889)")
    cursor.execute("DELETE FROM xhs_note WHERE note_id IN ('xhs_del_1', 'xhs_del_2', 'xhs_keep_1')")
    cursor.execute("DELETE FROM xhs_note_comment WHERE note_id IN ('xhs_del_1', 'xhs_del_2', 'xhs_keep_1')")
    cursor.execute("DELETE FROM filter_record WHERE task_id IN (888, 889)")
    conn.commit()
    conn.close()


def test_delete_collection_history_task_success():
    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # Insert Task 888 (2026-08-25 15:00:00 to 2026-08-25 15:05:00)
    start_ts_888 = 1787641200000
    cursor.execute("""
        INSERT INTO collection_log (id, platform, crawler_type, keyword, start_time, end_time, status, total_count)
        VALUES (888, 'xhs', 'search', '测试删除', '2026-08-25 15:00:00', '2026-08-25 15:05:00', 'completed', 2)
    """)

    # Insert notes for Task 888
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, title, desc, last_modify_ts, add_ts)
        VALUES ('xhs_del_1', 'u1', '待删除笔记1', 'desc1', ?, ?)
    """, (start_ts_888 + 1000, start_ts_888 + 1000))
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, title, desc, last_modify_ts, add_ts)
        VALUES ('xhs_del_2', 'u2', '待删除笔记2', 'desc2', ?, ?)
    """, (start_ts_888 + 2000, start_ts_888 + 2000))

    # Insert comments for Task 888 notes
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_del_1', '评论1')")
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_del_2', '评论2')")

    # Insert filter records for Task 888
    cursor.execute("""
        INSERT INTO filter_record (task_id, platform, note_id, filter_type, filter_reason)
        VALUES (888, 'xhs', 'xhs_skip_1', 'exclude_keyword', '包含排除词')
    """)

    # Insert Task 889 (Unrelated task, MUST BE PRESERVED)
    start_ts_889 = 1787648400000 # 17:00:00
    cursor.execute("""
        INSERT INTO collection_log (id, platform, crawler_type, keyword, start_time, end_time, status, total_count)
        VALUES (889, 'xhs', 'search', '保留任务', '2026-08-25 17:00:00', '2026-08-25 17:05:00', 'completed', 1)
    """)
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, title, desc, last_modify_ts, add_ts)
        VALUES ('xhs_keep_1', 'u3', '保留笔记', 'desc3', ?, ?)
    """, (start_ts_889 + 1000, start_ts_889 + 1000))
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_keep_1', '保留评论')")
    cursor.execute("""
        INSERT INTO filter_record (task_id, platform, note_id, filter_type, filter_reason)
        VALUES (889, 'xhs', 'xhs_keep_filter', 'exclude_keyword', '保留拦截')
    """)

    conn.commit()
    conn.close()

    # Call DELETE /api/data/collection_history/888
    resp = client.delete("/api/data/collection_history/888")
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["deleted_task_id"] == 888
    assert data["deleted_notes_count"] == 2
    assert data["deleted_comments_count"] == 2

    # Verify database state
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # Task 888 should be completely gone
    cursor.execute("SELECT COUNT(*) FROM collection_log WHERE id = 888")
    assert cursor.fetchone()[0] == 0

    cursor.execute("SELECT COUNT(*) FROM xhs_note WHERE note_id IN ('xhs_del_1', 'xhs_del_2')")
    assert cursor.fetchone()[0] == 0

    cursor.execute("SELECT COUNT(*) FROM xhs_note_comment WHERE note_id IN ('xhs_del_1', 'xhs_del_2')")
    assert cursor.fetchone()[0] == 0

    cursor.execute("SELECT COUNT(*) FROM filter_record WHERE task_id = 888")
    assert cursor.fetchone()[0] == 0

    # Task 889 and its data MUST BE PRESERVED
    cursor.execute("SELECT COUNT(*) FROM collection_log WHERE id = 889")
    assert cursor.fetchone()[0] == 1

    cursor.execute("SELECT COUNT(*) FROM xhs_note WHERE note_id = 'xhs_keep_1'")
    assert cursor.fetchone()[0] == 1

    cursor.execute("SELECT COUNT(*) FROM xhs_note_comment WHERE note_id = 'xhs_keep_1'")
    assert cursor.fetchone()[0] == 1

    cursor.execute("SELECT COUNT(*) FROM filter_record WHERE task_id = 889")
    assert cursor.fetchone()[0] == 1

    conn.close()


def test_delete_non_existent_task():
    resp = client.delete("/api/data/collection_history/999999")
    assert resp.status_code == 404


def test_delete_selected_items_xhs_preserves_unselected():
    from api.routers.data import get_sqlite_db_path

    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS export_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            note_id TEXT NOT NULL,
            export_time TEXT NOT NULL,
            UNIQUE(platform, note_id)
        )
    """)

    now_ms = 1787650000000
    cursor.execute(
        """
        INSERT INTO xhs_note (note_id, user_id, title, desc, last_modify_ts, add_ts)
        VALUES ('xhs_sel_del_1', 'u10', '选中删除', 'desc1', ?, ?)
        """,
        (now_ms, now_ms),
    )
    cursor.execute(
        """
        INSERT INTO xhs_note (note_id, user_id, title, desc, last_modify_ts, add_ts)
        VALUES ('xhs_sel_keep_1', 'u11', '未选中保留', 'desc2', ?, ?)
        """,
        (now_ms, now_ms),
    )
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_sel_del_1', '待删评论A')")
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_sel_del_1', '待删评论B')")
    cursor.execute("INSERT INTO xhs_note_comment (note_id, content) VALUES ('xhs_sel_keep_1', '保留评论C')")
    cursor.execute(
        "INSERT OR REPLACE INTO export_history (platform, note_id, export_time) VALUES ('xhs', 'xhs_sel_del_1', '2026-12-07 10:00:00')"
    )
    cursor.execute(
        "INSERT OR REPLACE INTO export_history (platform, note_id, export_time) VALUES ('xhs', 'xhs_sel_keep_1', '2026-12-07 10:00:00')"
    )
    conn.commit()
    conn.close()

    resp = client.post(
        "/api/data/delete_items",
        json={"items": [{"platform_type": "xhs", "note_id": "xhs_sel_del_1"}]},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["success"] is True
    assert payload["deleted_notes_count"] == 1
    assert payload["deleted_comments_count"] == 2

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM xhs_note WHERE note_id = 'xhs_sel_del_1'")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT COUNT(*) FROM xhs_note_comment WHERE note_id = 'xhs_sel_del_1'")
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT COUNT(*) FROM export_history WHERE platform = 'xhs' AND note_id = 'xhs_sel_del_1'")
        assert cursor.fetchone()[0] == 0

        cursor.execute("SELECT COUNT(*) FROM xhs_note WHERE note_id = 'xhs_sel_keep_1'")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT COUNT(*) FROM xhs_note_comment WHERE note_id = 'xhs_sel_keep_1'")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT COUNT(*) FROM export_history WHERE platform = 'xhs' AND note_id = 'xhs_sel_keep_1'")
        assert cursor.fetchone()[0] == 1
    finally:
        cursor.execute("DELETE FROM xhs_note WHERE note_id = 'xhs_sel_keep_1'")
        cursor.execute("DELETE FROM xhs_note_comment WHERE note_id = 'xhs_sel_keep_1'")
        cursor.execute("DELETE FROM export_history WHERE platform = 'xhs' AND note_id = 'xhs_sel_keep_1'")
        conn.commit()
        conn.close()


def test_delete_selected_items_multi_platform():
    from api.routers.data import get_sqlite_db_path

    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    now_ms = 1787651000000
    dy_aweme_id = 7700112233
    cursor.execute(
        """
        INSERT INTO douyin_aweme (aweme_id, user_id, nickname, title, desc, create_time, add_ts, last_modify_ts)
        VALUES (?, 'dy_u1', '抖音用户', '抖音待删标题', 'desc', 1787651000, ?, ?)
        """,
        (dy_aweme_id, now_ms, now_ms),
    )
    cursor.execute(
        "INSERT INTO douyin_aweme_comment (comment_id, aweme_id, content) VALUES (9001, ?, '抖音待删评论')",
        (dy_aweme_id,),
    )

    cursor.execute(
        """
        INSERT INTO tieba_note (note_id, title, desc, note_url, publish_time, tieba_name, tieba_link, add_ts, last_modify_ts)
        VALUES ('tb_ext_888', '贴吧待删', 'desc', 'https://tieba.baidu.com/p/tb_ext_888', '2026-12-07 10:00', '保险吧', '', ?, ?)
        """,
        (now_ms, now_ms),
    )
    tb_pk = cursor.lastrowid
    cursor.execute(
        """
        INSERT INTO tieba_comment (comment_id, content, tieba_name, tieba_link, publish_time, note_id, note_url, add_ts, last_modify_ts)
        VALUES ('tbc_1', '贴吧待删评论', '保险吧', '', '2026-12-07 10:05', 'tb_ext_888', '', ?, ?)
        """,
        (now_ms, now_ms),
    )

    cursor.execute(
        """
        INSERT INTO zhihu_content (content_id, content_type, title, desc, created_time, add_ts, last_modify_ts)
        VALUES ('zh_ext_999', 'answer', '知乎待删', 'desc', '1787651000', ?, ?)
        """,
        (now_ms, now_ms),
    )
    zh_del_pk = cursor.lastrowid
    cursor.execute(
        "INSERT INTO zhihu_comment (comment_id, content_id, content, publish_time, add_ts, last_modify_ts) VALUES ('zhc_1', 'zh_ext_999', '知乎待删评论', '1787651010', ?, ?)",
        (now_ms, now_ms),
    )

    cursor.execute(
        """
        INSERT INTO zhihu_content (content_id, content_type, title, desc, created_time, add_ts, last_modify_ts)
        VALUES ('zh_ext_keep', 'answer', '知乎保留', 'desc', '1787651000', ?, ?)
        """,
        (now_ms, now_ms),
    )
    zh_keep_pk = cursor.lastrowid
    cursor.execute(
        "INSERT INTO zhihu_comment (comment_id, content_id, content, publish_time, add_ts, last_modify_ts) VALUES ('zhc_2', 'zh_ext_keep', '知乎保留评论', '1787651010', ?, ?)",
        (now_ms, now_ms),
    )

    conn.commit()
    conn.close()

    resp = client.post(
        "/api/data/delete_items",
        json={
            "items": [
                {"platform_type": "dy", "note_id": str(dy_aweme_id)},
                {"platform_type": "tieba", "note_id": str(tb_pk)},
                {"platform_type": "zhihu", "note_id": str(zh_del_pk)},
            ]
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["success"] is True
    assert payload["deleted_notes_count"] == 3
    assert payload["deleted_comments_count"] == 3

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM douyin_aweme WHERE aweme_id = ?", (dy_aweme_id,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT COUNT(*) FROM douyin_aweme_comment WHERE aweme_id = ?", (dy_aweme_id,))
        assert cursor.fetchone()[0] == 0

        cursor.execute("SELECT COUNT(*) FROM tieba_note WHERE id = ?", (tb_pk,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT COUNT(*) FROM tieba_comment WHERE note_id = 'tb_ext_888'")
        assert cursor.fetchone()[0] == 0

        cursor.execute("SELECT COUNT(*) FROM zhihu_content WHERE id = ?", (zh_del_pk,))
        assert cursor.fetchone()[0] == 0
        cursor.execute("SELECT COUNT(*) FROM zhihu_comment WHERE content_id = 'zh_ext_999'")
        assert cursor.fetchone()[0] == 0

        cursor.execute("SELECT COUNT(*) FROM zhihu_content WHERE id = ?", (zh_keep_pk,))
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT COUNT(*) FROM zhihu_comment WHERE content_id = 'zh_ext_keep'")
        assert cursor.fetchone()[0] == 1
    finally:
        cursor.execute("DELETE FROM zhihu_content WHERE id = ?", (zh_keep_pk,))
        cursor.execute("DELETE FROM zhihu_comment WHERE content_id = 'zh_ext_keep'")
        conn.commit()
        conn.close()


def test_delete_selected_items_validation():
    resp_empty = client.post("/api/data/delete_items", json={"items": []})
    assert resp_empty.status_code == 400

    resp_invalid = client.post(
        "/api/data/delete_items",
        json={"items": [{"platform_type": "", "note_id": ""}]},
    )
    assert resp_invalid.status_code == 400


def test_webui_delete_selected_elements():
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert 'id="btn-delete-selected"' in html_resp.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "btn-delete-selected" in js_resp.text
    assert "btnDeleteSelected" in js_resp.text
    assert "/api/data/delete_items" in js_resp.text
