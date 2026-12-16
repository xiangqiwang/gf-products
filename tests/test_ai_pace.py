# -*- coding: utf-8 -*-
"""④ 内存与节奏优化回归：同批幂等去重 / 作者画像进程内缓存 / 单轮条数预算钳制。"""

from __future__ import annotations

import json as json_lib
from unittest.mock import MagicMock, patch

import pytest

import tools.local_ai_tagger as tagger_mod
from api.services.monitor_service import monitor_service
from tools.local_ai_tagger import tag_notes_batch_serially

_RESOURCE_SNAP = {
    "total_ram_mb": 8192.0, "free_ram_mb": 500.0, "available_ram_mb": 2400.0,
    "wired_mb": 2100.0, "compressed_mb": 400.0, "swap_total_mb": 8192.0,
    "swap_used_mb": 300.0, "swap_free_mb": 7892.0, "swap_ins": 0, "swap_outs": 10,
    "ollama_rss_mb": 1900.0, "python_rss_mb": 110.0, "pressure_level": "elevated",
}


def _fake_post_factory(call_counter, post_payload=None):
    async def fake_post(self, url, json=None, *args, **kwargs):
        call_counter["n"] = call_counter.get("n", 0) + 1
        body = json or {}
        messages = body.get("messages") or []
        system = str(messages[0].get("content") if messages else "")
        if "保险销售" in system and "主页" in system:
            resp_obj = {"is_insurance_sales": False, "profile_summary": "普通生活博主"}
        elif "author_goal" in str(body.get("format") or ""):
            resp_obj = post_payload or {
                "author_goal": "博主求推荐百万医疗险", "intent": "明确求购",
                "category": "消费者求服务或提问", "insurance_type": "医疗险",
                "affluence_score": -1, "affluence_evidence": [], "affluence_reason": "未发现消费力证据",
            }
        else:
            resp_obj = {"comment_has_real_voice": False, "reason": "无真实客户"}
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "message": {"content": json_lib.dumps(resp_obj, ensure_ascii=False)}
        }
        return mock_resp

    return fake_post


async def _quiet_log(_msg, _level="info"):
    return None


@pytest.mark.asyncio
async def test_duplicate_note_ids_are_deduped_before_model_calls():
    tagger_mod._CREATOR_VERDICT_CACHE.clear()
    counter = {}
    notes = [
        {"note_id": "dup-1", "user_id": "", "nickname": "甲", "title": "求推荐百万医疗险", "desc": "想给父母买"},
        {"note_id": "dup-1", "user_id": "", "nickname": "甲", "title": "求推荐百万医疗险", "desc": "想给父母买"},
        {"note_id": "uniq-2", "user_id": "", "nickname": "乙", "title": "另一条", "desc": "求推荐意外险"},
    ]
    with patch("httpx.AsyncClient.post", new=_fake_post_factory(counter)), \
         patch.object(tagger_mod, "get_system_resource_snapshot", return_value=dict(_RESOURCE_SNAP)):
        summary = await tag_notes_batch_serially(
            notes, enable_post_tag=True, enable_insurance_sales_check=False, log_fn=_quiet_log
        )
    assert summary["total"] == 2
    assert summary["failed_count"] == 0
    # 只有两条唯一帖子各一次主帖调用
    assert counter.get("n") == 2
    assert notes[0]["has_real_user_voice"] == 1
    # 险种会与关键词推导结果合并，这里只校验包含模型给出的主险种
    assert "医疗险" in str(notes[2].get("insurance_type") or "")


@pytest.mark.asyncio
async def test_creator_verdict_reused_across_batches_without_db():
    tagger_mod._CREATOR_VERDICT_CACHE.clear()
    counter = {}

    def _note(note_id: str, title: str):
        return {
            "note_id": note_id,
            "user_id": "u-cache-1",
            "nickname": "阿评测",
            "_creator_desc": "记录生活与读书笔记",
            "_creator_recent_titles": json_lib.dumps(["一篇保险测评", "周末逛街"], ensure_ascii=False),
            "title": title,
            "desc": "求推荐百万医疗险",
        }

    with patch("httpx.AsyncClient.post", new=_fake_post_factory(counter)), \
         patch.object(tagger_mod, "get_system_resource_snapshot", return_value=dict(_RESOURCE_SNAP)):
        first = await tag_notes_batch_serially(
            [_note("c-1", "第一条")],
            enable_post_tag=False, enable_insurance_sales_check=True, log_fn=_quiet_log,
        )
        second = await tag_notes_batch_serially(
            [_note("c-2", "第二条")],
            enable_post_tag=False, enable_insurance_sales_check=True, log_fn=_quiet_log,
        )

    assert first["creator_results"]["u-cache-1"]["source"] == "ai_homepage"
    # 同一作者相同主页素材：第二批次命中进程内缓存，零新增模型调用
    assert counter.get("n", 0) == 1
    assert second["creator_results"]["u-cache-1"]["is_insurance_sales"] == 0

    # 素材变化后指纹不同，必须重新判定
    changed = _note("c-3", "第三条")
    changed["_creator_desc"] = "明亚保险经纪人 | MDRT"
    with patch("httpx.AsyncClient.post", new=_fake_post_factory(counter)), \
         patch.object(tagger_mod, "get_system_resource_snapshot", return_value=dict(_RESOURCE_SNAP)):
        third = await tag_notes_batch_serially(
            [changed], enable_post_tag=False, enable_insurance_sales_check=True, log_fn=_quiet_log
        )
    # 简介变成硬特征词后走零 token 直判，不再消耗模型调用
    assert counter.get("n", 0) == 1
    assert third["creator_results"]["u-cache-1"]["source"] == "rule_profile"
    assert third["creator_results"]["u-cache-1"]["is_insurance_sales"] == 1

    tagger_mod._CREATOR_VERDICT_CACHE.clear()


def test_ai_batch_limit_clamped_from_config():
    cases = [
        ({}, 12),
        ({"ai_tag_batch_limit": 0}, 1),
        ({"ai_tag_batch_limit": -5}, 1),
        ({"ai_tag_batch_limit": 500}, 100),
        ({"ai_tag_batch_limit": "abc"}, 12),
        ({"ai_tag_batch_limit": 7}, 7),
    ]
    original = dict(monitor_service.current_config or {})
    try:
        for cfg, expected in cases:
            monitor_service.current_config = dict(cfg)
            assert monitor_service._ai_batch_limit() == expected, cfg
    finally:
        monitor_service.current_config = original
