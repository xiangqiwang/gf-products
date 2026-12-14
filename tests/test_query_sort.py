# -*- coding: utf-8 -*-
import sqlite3
import pytest
from fastapi.testclient import TestClient
from api.main import app
from api.routers.data import get_sqlite_db_path

client = TestClient(app)


def test_sqlite_query_sorting_by_task_time():
    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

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

    # Clean up test records
    cursor.execute("DELETE FROM xhs_note WHERE note_id IN ('test_sort_1', 'test_sort_2')")

    from datetime import datetime
    now_ms = int(datetime.now().timestamp() * 1000)

    # Insert two notes:
    # note 1: older create_time, newer task execution time
    # note 2: newer create_time, older task execution time
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, last_modify_ts, add_ts, source_keyword)
        VALUES ('test_sort_1', 'u1', '博主1', '任务执行时间晚', 'desc1', ?, ?, ?, '排序测试')
    """, (now_ms - 20000, now_ms + 5000, now_ms + 5000))
    cursor.execute("""
        INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, last_modify_ts, add_ts, source_keyword)
        VALUES ('test_sort_2', 'u2', '博主2', '任务执行时间早', 'desc2', ?, ?, ?, '排序测试')
    """, (now_ms - 10000, now_ms - 3000, now_ms - 3000))
    conn.commit()
    conn.close()

    # 1. Query sorted by task execution time descending (default)
    resp_desc = client.get("/api/data/sqlite_query?platform=xhs&keyword=排序测试&order_by=last_modify_ts_desc")
    assert resp_desc.status_code == 200
    data_desc = resp_desc.json()["data"]
    assert len(data_desc) == 2
    assert data_desc[0]["note_id"] == "test_sort_1"
    assert data_desc[1]["note_id"] == "test_sort_2"

    # 2. Query sorted by task execution time ascending
    resp_asc = client.get("/api/data/sqlite_query?platform=xhs&keyword=排序测试&order_by=last_modify_ts_asc")
    assert resp_asc.status_code == 200
    data_asc = resp_asc.json()["data"]
    assert len(data_asc) == 2
    assert data_asc[0]["note_id"] == "test_sort_2"
    assert data_asc[1]["note_id"] == "test_sort_1"

    # 3. Query sorted by post create_time descending
    resp_create = client.get("/api/data/sqlite_query?platform=xhs&keyword=排序测试&order_by=create_time_desc")
    assert resp_create.status_code == 200
    data_create = resp_create.json()["data"]
    assert len(data_create) == 2
    assert data_create[0]["note_id"] == "test_sort_2"
    assert data_create[1]["note_id"] == "test_sort_1"

    # Clean up
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    cursor.execute("DELETE FROM xhs_note WHERE note_id IN ('test_sort_1', 'test_sort_2')")
    conn.commit()
    conn.close()


def test_sqlite_query_and_export_real_voice_first_sorting(tmp_path):
    """验证 /api/data/sqlite_query?order_by=real_voice_desc 及 /export_data 均按真实声音优先+内部新旧排序。"""
    import openpyxl
    from pathlib import Path
    from datetime import datetime

    db_path = get_sqlite_db_path()
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    test_ids = ("rv_sort_mkt", "rv_sort_real_old", "rv_sort_real_new", "rv_sort_norm")
    cursor.execute("DELETE FROM xhs_note WHERE note_id IN ('rv_sort_mkt', 'rv_sort_real_old', 'rv_sort_real_new', 'rv_sort_norm')")

    now_ms = int(datetime.now().timestamp() * 1000)
    rows = [
        # 最新但属于同行营销
        ("rv_sort_mkt", "u1", "销售A", "营销最新", "desc", now_ms - 1000, now_ms - 1000, now_ms - 1000, "真实声音排序测试", "peer_marketing", 1, 0, "无", "", "", 1),
        # 普通无声音
        ("rv_sort_norm", "u2", "路人B", "普通内容", "desc", now_ms - 2000, now_ms - 2000, now_ms - 2000, "真实声音排序测试", "normal", 0, 0, "无", "", "", 0),
        # 真实声音较旧
        ("rv_sort_real_old", "u3", "车主C", "真实声音较旧", "desc", now_ms - 10000, now_ms - 10000, now_ms - 10000, "真实声音排序测试", "real_user", 0, 1, "帖子", "", "", 0),
        # 真实声音较新
        ("rv_sort_real_new", "u4", "车主D", "真实声音较新", "desc", now_ms - 5000, now_ms - 5000, now_ms - 5000, "真实声音排序测试", "real_user", 0, 1, "帖子", "", "", 0),
    ]
    for r in rows:
        cursor.execute(
            """
            INSERT INTO xhs_note (
                note_id, user_id, nickname, title, desc, time, last_modify_ts, add_ts,
                source_keyword, quality_tag, ai_is_marketing, has_real_user_voice,
                real_user_voice_location, real_user_voice_times, real_user_voice_comments,
                creator_is_insurance_sales
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            r,
        )
    conn.commit()
    conn.close()

    exported_file = None
    try:
        resp_desc = client.get("/api/data/sqlite_query?platform=xhs&keyword=真实声音排序测试&order_by=real_voice_desc")
        assert resp_desc.status_code == 200
        ids_desc = [item["note_id"] for item in resp_desc.json()["data"]]
        assert ids_desc == ["rv_sort_real_new", "rv_sort_real_old", "rv_sort_norm", "rv_sort_mkt"]

        resp_asc = client.get("/api/data/sqlite_query?platform=xhs&keyword=真实声音排序测试&order_by=real_voice_asc")
        assert resp_asc.status_code == 200
        ids_asc = [item["note_id"] for item in resp_asc.json()["data"]]
        assert ids_asc == ["rv_sort_real_old", "rv_sort_real_new", "rv_sort_norm", "rv_sort_mkt"]

        # 打乱顺序传给 export_data，导出 Excel 也应自动按真实声音优先+新旧排序
        raw_items = list(reversed(resp_desc.json()["data"]))
        exp_resp = client.post("/api/data/export_data", json={"items": raw_items})
        assert exp_resp.status_code == 200
        exported_file = Path("api/webui/exports") / exp_resp.json()["filename"]
        wb = openpyxl.load_workbook(str(exported_file))
        ws = wb.active
        hdr = [c.value for c in ws[1]]
        nid_col = hdr.index("内容ID") + 1
        exported_ids = [ws.cell(row=r_idx, column=nid_col).value for r_idx in range(2, ws.max_row + 1)]
        assert exported_ids == ["rv_sort_real_new", "rv_sort_real_old", "rv_sort_norm", "rv_sort_mkt"]
    finally:
        if exported_file and exported_file.exists():
            exported_file.unlink(missing_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.execute(f"DELETE FROM xhs_note WHERE note_id IN ({','.join('?' for _ in test_ids)})", test_ids)
        conn.commit()
        conn.close()

