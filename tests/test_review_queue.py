# -*- coding: utf-8 -*-
"""门控误伤复核池：检测入池 + 人工复核动作。"""

import json
import sqlite3
import time
from unittest.mock import AsyncMock, patch

import pytest

from tools.local_ai_tagger import (
    _match_strong_buyer_signal,
    _record_review_candidate,
    tag_notes_batch_serially,
)


def _make_db(tmp_path) -> str:
    db_file = tmp_path / "review_test.db"
    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE xhs_creator (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id VARCHAR(255),
            nickname TEXT,
            desc TEXT,
            add_ts BIGINT,
            last_modify_ts BIGINT,
            is_insurance_sales INTEGER DEFAULT -1,
            insurance_sales_reason TEXT DEFAULT '',
            insurance_sales_source VARCHAR(32) DEFAULT '',
            insurance_checked_ts BIGINT DEFAULT 0,
            recent_note_titles TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, "
        "is_insurance_sales, insurance_sales_reason, insurance_sales_source, "
        "insurance_checked_ts, recent_note_titles) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("u1", "兜兜兜兜兜～", "普通用户", now_ms, now_ms, 1,
         "昵称含疑似从业特征「规划师」", "ai_homepage", now_ms,
         json.dumps(["家常菜谱"], ensure_ascii=False)),
    )
    conn.commit()
    conn.close()
    return str(db_file)


def test_buyer_signal_matching():
    assert _match_strong_buyer_signal("百万医疗求推荐", "") == "求推荐"
    assert _match_strong_buyer_signal("", "想给爸妈买，怎么选") == "想给"
    assert _match_strong_buyer_signal("有宠物险真好", "理赔很顺利") == ""


def test_record_review_candidate_idempotent(tmp_path):
    db = _make_db(tmp_path)
    note = {"note_id": "n1", "user_id": "u1", "nickname": "兜兜兜兜兜～",
            "title": "百万医疗求推荐", "desc": "", "source_keyword": "健康险"}
    _record_review_candidate(db, note, "疑似销售", "求推荐")
    _record_review_candidate(db, note, "疑似销售", "求推荐")
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT note_id, buyer_signal, status FROM monitor_review_note").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][1] == "求推荐" and rows[0][2] == "pending"


@pytest.mark.asyncio
async def test_gated_buyer_note_enters_review_queue(tmp_path):
    """作者判销售但标题含强求购信号 → 入复核池（默认仍不算线索）。"""
    db = _make_db(tmp_path)
    notes = [{
        "note_id": "n_gated",
        "user_id": "u1",
        "nickname": "兜兜兜兜兜～",
        "title": "百万医疗求推荐",
        "desc": "有三高，求推荐一款",
        "quality_tag": "normal",
        "comments": "",
        "creator_is_insurance_sales": 1,
        "creator_insurance_reason": "昵称含疑似从业特征「规划师」",
    }]

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post") as mock_post:
        await tag_notes_batch_serially(
            notes=notes, model="qwen3.5:0.8b-q8_0", db_path=db,
            enable_post_tag=True, enable_insurance_sales_check=True,
        )

    # 门控生效：主帖仍不算真实线索
    assert notes[0]["has_real_user_voice"] == 0
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT buyer_signal, author_reason, status FROM monitor_review_note WHERE note_id='n_gated'"
    ).fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][0] == "求推荐" and rows[0][2] == "pending"


@pytest.mark.asyncio
async def test_review_approve_restores_author_and_retags(tmp_path):
    """复核通过：作者恢复非销售、重打该帖、状态置 approved。"""
    import config
    from database.db_session import get_session
    from database.models import MonitorReviewNote, XhsCreator, XhsNote
    from sqlalchemy import delete, select
    from api.services.monitor_service import monitor_service as svc

    old_opt = config.SAVE_DATA_OPTION
    config.SAVE_DATA_OPTION = "sqlite"
    note_id = "review_approve_case_001"
    uid = "u_review_case"
    now_ms = int(time.time() * 1000)
    try:
        async with get_session() as sess:
            await sess.execute(delete(MonitorReviewNote).where(MonitorReviewNote.note_id == note_id))
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == note_id))
            await sess.execute(delete(XhsCreator).where(XhsCreator.user_id == uid))
            sess.add(MonitorReviewNote(
                note_id=note_id, user_id=uid, nickname="兜兜兜兜兜～",
                title="百万医疗求推荐", desc="有三高求推荐", source_keyword="健康险",
                buyer_signal="求推荐", author_reason="疑似销售", status="pending",
                detected_ts=now_ms,
            ))
            sess.add(XhsCreator(user_id=uid, nickname="兜兜兜兜兜～", add_ts=now_ms,
                                last_modify_ts=now_ms, is_insurance_sales=1,
                                insurance_sales_reason="疑似销售", insurance_sales_source="ai_homepage"))
            sess.add(XhsNote(note_id=note_id, user_id=uid, nickname="兜兜兜兜兜～",
                             title="百万医疗求推荐", desc="有三高求推荐", time=now_ms,
                             last_update_time=now_ms, source_keyword="健康险",
                             quality_tag="peer_marketing", creator_is_insurance_sales=1,
                             ai_tagged_ts=now_ms))
            await sess.commit()

        with patch.object(svc, "_apply_ai_tagging_and_sort", new=AsyncMock(return_value=[])) as mock_tag:
            res = await svc.review_note_action(note_id, "approved", "确认是真实买家")

        assert res["success"] is True
        assert mock_tag.await_count == 1
        async with get_session() as sess:
            row = (await sess.execute(
                select(MonitorReviewNote).where(MonitorReviewNote.note_id == note_id))).scalar_one()
            creator = (await sess.execute(
                select(XhsCreator).where(XhsCreator.user_id == uid))).scalar_one()
            assert row.status == "approved" and row.reviewed_ts > 0
            assert creator.is_insurance_sales == 0
            assert creator.insurance_sales_source == "manual_review"
    finally:
        async with get_session() as sess:
            await sess.execute(delete(MonitorReviewNote).where(MonitorReviewNote.note_id == note_id))
            await sess.execute(delete(XhsNote).where(XhsNote.note_id == note_id))
            await sess.execute(delete(XhsCreator).where(XhsCreator.user_id == uid))
            await sess.commit()
        config.SAVE_DATA_OPTION = old_opt


@pytest.mark.asyncio
async def test_tagging_input_not_filtered_by_previous_voice_result():
    """回归：打标输入不得按旧的真实发声结果过滤，否则非真实帖永远不会被重新判定。"""
    from api.services.monitor_service import monitor_service as svc

    svc.current_config = {"enable_ai_tag": True, "ai_model": "m", "ai_keep_alive": "90s"}
    notes = [
        {"note_id": "a", "title": "旧真实帖", "has_real_user_voice": 1, "quality_tag": "real_user"},
        {"note_id": "b", "title": "旧营销帖", "has_real_user_voice": 0, "quality_tag": "peer_marketing"},
        {"note_id": "c", "title": "未打标帖", "has_real_user_voice": -1, "quality_tag": "normal"},
    ]
    captured = {}

    async def fake_tag(*args, **kwargs):
        payload = kwargs.get("notes")
        if payload is None and args:
            payload = args[0]
        captured["notes"] = list(payload or [])
        return {"creator_results": {}, "notes": payload or []}

    mock_cm = AsyncMock()
    with patch("api.services.monitor_service.tag_notes_batch_serially", side_effect=fake_tag), \
         patch("api.services.monitor_service.crawler_manager", mock_cm):
        await svc._apply_ai_tagging_and_sort(notes, crawler_is_busy=False)

    assert {n["note_id"] for n in captured["notes"]} == {"a", "b", "c"}
