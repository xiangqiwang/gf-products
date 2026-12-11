# -*- coding: utf-8 -*-
"""消费潜力（消费能力评分）：保守评分策略、字段迁移、查询透出、落库。"""

import asyncio
import sqlite3
import time

from fastapi.testclient import TestClient

from api.main import app
from api.routers.data import get_sqlite_db_path
from tools.local_ai_tagger import apply_affluence_policy

client = TestClient(app)

AFF_UID = "u_affluence_test"
AFF_KEYWORD = "消费潜力测试"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(str(get_sqlite_db_path()))


def _cleanup() -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM xhs_note WHERE user_id = ?", (AFF_UID,))
        conn.execute("DELETE FROM xhs_note_comment WHERE note_id LIKE 'aff_note_%'")
        conn.execute("DELETE FROM xhs_creator WHERE user_id = ?", (AFF_UID,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- 评分策略

def test_policy_returns_none_without_evidence():
    assert apply_affluence_policy(None) == (None, "")
    assert apply_affluence_policy(-1, ["主页有别墅"])[0] is None
    assert apply_affluence_policy(80, [])[0] is None


def test_policy_snaps_to_anchor_floor():
    """73 分这种伪精度要向下归到锚点，避免小模型的虚假精确。"""
    assert apply_affluence_policy(73, ["多次出境游记录", "晒出提车单据"])[0] == 60
    assert apply_affluence_policy(99, ["多次出境游记录", "别墅装修记录"])[0] == 80


def test_policy_high_score_needs_two_evidences():
    """与提示词档位锚点一致：60/80 都需要至少 2 条独立证据，只有 1 条最高 40。"""
    score, note = apply_affluence_policy(80, ["主页有别墅装修记录"])
    assert score == 40
    assert "仅 1 条证据" in note

    score60, note60 = apply_affluence_policy(60, ["自称家里刚换新车"])
    assert score60 == 40
    assert "仅 1 条证据" in note60


def test_policy_reverse_signal_caps_to_20():
    score, note = apply_affluence_policy(80, ["主页有别墅装修记录", "常去马尔代夫度假", "求拼团省钱"])
    assert score == 20
    assert "反向消费信号" in note
    assert "拼团" in note  # 理由必须点名命中的反向词，不能只说"如拼团/二手"


def test_policy_ip_only_is_not_evidence():
    assert apply_affluence_policy(60, ["北京"])[0] is None
    assert apply_affluence_policy(60, ["IP:上海"])[0] is None


def test_policy_comment_cap_without_homepage():
    score, note = apply_affluence_policy(
        80, ["自称家里别墅刚装完", "开保时捷通勤"], has_homepage=False, is_comment=True
    )
    assert score == 40
    assert "封顶" in note
    # 有主页素材时不封顶
    assert apply_affluence_policy(
        80, ["自称家里别墅刚装完", "开保时捷通勤"], has_homepage=True, is_comment=True
    )[0] == 80


# ---------------------------------------------------------------- 迁移/查询

def test_migration_adds_affluence_columns(tmp_path):
    from api.routers.data import _ensure_sqlite_query_schema

    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    cur.execute("CREATE TABLE xhs_note (id INTEGER PRIMARY KEY, note_id TEXT)")
    cur.execute("CREATE TABLE xhs_note_comment (id INTEGER PRIMARY KEY, note_id TEXT)")
    cur.execute("CREATE TABLE xhs_creator (id INTEGER PRIMARY KEY, user_id TEXT)")
    conn.commit()

    _ensure_sqlite_query_schema(conn, cur, f"legacy::{db_file}")

    note_cols = {r[1] for r in cur.execute("PRAGMA table_info(xhs_note)")}
    comment_cols = {r[1] for r in cur.execute("PRAGMA table_info(xhs_note_comment)")}
    creator_cols = {r[1] for r in cur.execute("PRAGMA table_info(xhs_creator)")}
    conn.close()

    assert {"affluence_score", "affluence_reason"} <= note_cols
    assert {"affluence_score", "affluence_reason"} <= comment_cols
    assert {"affluence_score", "affluence_reason", "affluence_source", "affluence_checked_ts"} <= creator_cols


def test_query_exposes_author_and_comment_affluence():
    _cleanup()
    now_ms = int(time.time() * 1000)
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
            "last_modify_ts, source_keyword, quality_tag, has_real_user_voice, "
            "creator_is_insurance_sales, affluence_score, affluence_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("aff_note_1", AFF_UID, "潜在大客户", "求推荐百万医疗险", "家里想配一份",
             now_ms, now_ms, now_ms, AFF_KEYWORD, "real_user", 1, 0, 80,
             "主页有多套房产与频繁出境记录"),
        )
        conn.execute(
            "INSERT INTO xhs_note_comment (note_id, user_id, nickname, content, create_time, "
            "ip_location, affluence_score, affluence_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("aff_note_1", "u_buyer_1", "小王", "我也想买，预算充足", now_ms // 1000,
             "北京", 40, "仅依据评论，未采集主页"),
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get(f"/api/data/sqlite_query?platform=xhs&keyword={AFF_KEYWORD}&order_by=affluence_desc")
    assert resp.status_code == 200
    rows = resp.json()["data"]
    assert len(rows) == 1
    row = rows[0]
    assert row["affluence_score"] == 80
    assert "多套房产" in row["affluence_reason"]
    assert isinstance(row.get("comments_detail"), list) and row["comments_detail"]
    comment = row["comments_detail"][0]
    assert comment["affluence_score"] == 40
    assert comment["nickname"] == "小王"

    _cleanup()


def test_persist_writes_comment_affluence():
    """打标结果落库时，评论者分数要写到 xhs_note_comment（按 note_id + user_id 定位）。"""
    from api.services.monitor_service import MonitorService

    _cleanup()
    now_ms = int(time.time() * 1000)
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO xhs_note (note_id, user_id, nickname, title, desc, time, add_ts, "
            "last_modify_ts, source_keyword, quality_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("aff_note_2", AFF_UID, "潜在大客户", "求推荐车险", "新手司机",
             now_ms, now_ms, now_ms, AFF_KEYWORD, "real_user"),
        )
        conn.execute(
            "INSERT INTO xhs_note_comment (note_id, user_id, nickname, content, create_time) "
            "VALUES (?, ?, ?, ?, ?)",
            ("aff_note_2", "u_buyer_2", "小李", "我也想买", now_ms // 1000),
        )
        conn.commit()
    finally:
        conn.close()

    service = MonitorService()
    note_payload = {
        "note_id": "aff_note_2",
        "user_id": AFF_UID,
        "nickname": "潜在大客户",
        "ai_tagged_ts": now_ms,
        "ai_is_marketing": 0,
        "has_real_user_voice": 1,
        "quality_tag": "real_user",
        "affluence_score": 60,
        "affluence_reason": "主页有出境游与品牌家电",
        "affluence_source": "ai_homepage",
        "comment_affluence": [
            {"user_id": "u_buyer_2", "nickname": "小李", "score": 40, "reason": "评论提到预算充足"}
        ],
    }
    asyncio.run(service._persist_ai_tags_to_db([note_payload]))

    conn = _connect()
    try:
        note_row = conn.execute(
            "SELECT affluence_score, affluence_reason FROM xhs_note WHERE note_id = 'aff_note_2'"
        ).fetchone()
        comment_row = conn.execute(
            "SELECT affluence_score, affluence_reason FROM xhs_note_comment "
            "WHERE note_id = 'aff_note_2' AND user_id = 'u_buyer_2'"
        ).fetchone()
        creator_row = conn.execute(
            "SELECT affluence_score, affluence_source FROM xhs_creator WHERE user_id = ?",
            (AFF_UID,),
        ).fetchone()
    finally:
        conn.close()

    assert note_row[0] == 60
    assert "出境游" in note_row[1]
    assert comment_row[0] == 40
    assert "预算充足" in comment_row[1]
    assert creator_row is not None
    assert creator_row[0] == 60

    _cleanup()


def test_policy_evidence_must_be_verbatim_from_source():
    """证据必须是原文逐字片段：转述/推论一律作废，全部作废则不评分。"""
    src = "我在二环有两套房，孩子读国际学校，去年换了保时捷。"
    # 逐字命中 → 正常评分
    score, _ = apply_affluence_policy(80, ["我在二环有两套房", "孩子读国际学校"], source_texts=[src])
    assert score == 80
    # 引号/括号差异可容忍
    score2, _ = apply_affluence_policy(80, ["「我在二环有两套房」", "（孩子读国际学校）"], source_texts=[src])
    assert score2 == 80
    # 推论式"证据"不是原文 → 作废，无有效证据不评分
    score3, note3 = apply_affluence_policy(
        60, ["博主已持有个人养老金账户，具备一定消费潜力"],
        source_texts=["个人养老金已存，求推荐，30岁男性"],
    )
    assert score3 is None
    assert "逐字" in note3


def test_policy_pension_product_is_not_consumption_evidence():
    """政策性普惠产品+人口属性不构成消费力证据（提示词层约束，这里验证校验逻辑）。"""
    score, _ = apply_affluence_policy(
        60, ["标题提到“个人养老金”且正文说明“已存”"],
        source_texts=["个人养老金已存，求推荐，30岁男性"],
    )
    # 该条是"标题提到…且正文说明…"的转述，无法逐字对应 → 不评分
    assert score is None
