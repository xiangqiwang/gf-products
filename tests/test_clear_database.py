# -*- coding: utf-8 -*-
"""「清除数据」必须保留作者画像表（xhs_creator），只清业务数据。"""

import sqlite3

from fastapi.testclient import TestClient

from api.main import app
from api.services.crawler_manager import crawler_manager as cm
from api.routers.data import get_sqlite_db_path

client = TestClient(app)

KEEP_UID = "u_keep_creator_test"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(str(get_sqlite_db_path()))


def _seed() -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id = ?", (KEEP_UID,))
        conn.execute("DELETE FROM xhs_creator WHERE user_id = ?", (KEEP_UID,))
        conn.execute(
            "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
            "last_modify_ts, source_keyword, quality_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("keep_note_1", KEEP_UID, "作者的号", "标题", "正文", 1, 1, 1, "kw", "normal"),
        )
        conn.execute(
            "INSERT INTO xhs_note_comment (note_id, user_id, nickname, content) "
            "VALUES (?, ?, ?, ?)",
            ("keep_note_1", "u_commenter", "评论者", "内容"),
        )
        conn.execute("DELETE FROM xhs_note_meta_cache WHERE note_id = ?", ("keep_note_1",))
        conn.execute(
            "INSERT INTO xhs_note_meta_cache (note_id, post_time_ms, post_date, source_keyword, updated_ts) "
            "VALUES (?, ?, ?, ?, ?)",
            ("keep_note_1", 1765000000000, "2026-12-10", "kw", 1),
        )
        conn.execute(
            "INSERT INTO xhs_creator (user_id, nickname, add_ts, last_modify_ts, "
            "is_insurance_sales, insurance_sales_reason, insurance_sales_source, "
            "insurance_checked_ts, affluence_score, affluence_reason) "
            "VALUES (?, ?, ?, ?, 1, '主页全是保险内容', 'ai_homepage', ?, 60, '出境游+别墅装修')",
            (KEEP_UID, "作者的号", 1, 1, 1),
        )
        conn.commit()
    finally:
        conn.close()


def test_clear_database_keeps_creator_table(monkeypatch):
    _seed()

    async def _noop_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cm, "add_system_log", _noop_log, raising=False)

    resp = client.post("/api/data/clear_database")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kept_creators"] >= 1
    assert body["kept_note_meta"] >= 1

    conn = _connect()
    try:
        note_cnt = conn.execute("SELECT COUNT(*) FROM xhs_note").fetchone()[0]
        comment_cnt = conn.execute("SELECT COUNT(*) FROM xhs_note_comment").fetchone()[0]
        creator = conn.execute(
            "SELECT is_insurance_sales, affluence_score, recent_note_titles "
            "FROM xhs_creator WHERE user_id = ?",
            (KEEP_UID,),
        ).fetchone()
        meta_cnt = conn.execute("SELECT COUNT(*) FROM xhs_note_meta_cache").fetchone()[0]
    finally:
        conn.close()

    # 业务数据清空
    assert note_cnt == 0
    assert comment_cnt == 0
    # 作者画像完整保留（判定结果 + 消费潜力）
    assert creator is not None
    assert creator[0] == 1
    assert creator[1] == 60
    # 发帖时间缓存也必须保留
    assert meta_cnt >= 1


def test_clear_database_is_idempotent(monkeypatch):
    """重复清理不应报错，也不应把作者表清掉。"""
    _seed()

    async def _noop_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cm, "add_system_log", _noop_log, raising=False)

    for _ in range(2):
        resp = client.post("/api/data/clear_database")
        assert resp.status_code == 200, resp.text

    conn = _connect()
    try:
        creator = conn.execute(
            "SELECT COUNT(*) FROM xhs_creator WHERE user_id = ?", (KEEP_UID,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert creator == 1
    # 清理测试数据
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_creator WHERE user_id = ?", (KEEP_UID,))
        conn.commit()
    finally:
        conn.close()


def test_clear_all_database_removes_every_table_including_caches(monkeypatch):
    """真清除：作者画像与发帖时间缓存也必须清空，且表结构保留可继续写入。"""
    _seed()

    async def _noop_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cm, "add_system_log", _noop_log, raising=False)

    resp = client.post("/api/data/clear_all_database")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted_creators"] >= 1
    assert body["deleted_note_meta"] >= 1
    assert "彻底清空所有数据库表" in body["message"]

    conn = _connect()
    try:
        for table in ("xhs_note", "xhs_note_comment", "xhs_creator", "xhs_note_meta_cache"):
            cnt = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert cnt == 0, f"{table} 应被清空，实际 {cnt}"
        # 表结构仍存在：可以继续插入新数据
        conn.execute(
            "INSERT INTO xhs_note_meta_cache (note_id, post_time_ms, post_date, source_keyword, updated_ts) "
            "VALUES (?, ?, ?, ?, ?)",
            ("after_hard_clear", 1, "2026-12-15", "kw", 1),
        )
        conn.execute("DELETE FROM xhs_note_meta_cache WHERE note_id = ?", ("after_hard_clear",))
        conn.commit()
    finally:
        conn.close()

    # 幂等：再次调用不报错
    resp2 = client.post("/api/data/clear_all_database")
    assert resp2.status_code == 200, resp2.text
