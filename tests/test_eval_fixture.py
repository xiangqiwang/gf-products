"""金标集结构校验：保证 tools/eval_tagger.py 的输入不因手改而失效。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "golden_posts.json"
INTENTS = {"明确求购", "比较咨询", "经验推荐", "已购分享", "推广营销", "无关"}
LEAD_INTENTS = {"明确求购", "比较咨询", "经验推荐"}
AFFLUENCE_BANDS = {-1, 0, 20, 40, 60, 80, 100}


def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_fixture_exists_and_not_empty():
    payload = _load()
    items = payload.get("items")
    assert isinstance(items, list) and len(items) >= 20, "金标集样本量不应少于 20"


def test_item_fields_and_enum():
    payload = _load()
    ids = set()
    lead_count = 0
    unknown_type_count = 0
    for item in payload["items"]:
        for key in (
            "note_id", "user_id", "nickname", "title", "desc",
            "creator_desc", "creator_recent_titles", "gold",
        ):
            assert key in item, f"{item.get('note_id')} 缺字段 {key}"
        assert item["note_id"] not in ids, f"重复 note_id: {item['note_id']}"
        ids.add(item["note_id"])
        assert isinstance(item["creator_recent_titles"], list)

        gold = item["gold"]
        assert isinstance(gold["is_insurance_sales"], bool)
        assert isinstance(gold["is_marketing"], bool)
        assert isinstance(gold["is_lead"], bool)
        if gold["intent"] is not None:
            assert gold["intent"] in INTENTS, f"非法 intent: {gold['intent']}"
            # is_lead 必须与 intent 口径一致（险种非保险时由评测侧按 is_lead 直接取标注）
            assert gold["is_lead"] == (gold["intent"] in LEAD_INTENTS), (
                f"{item['note_id']} is_lead 与 intent 不一致"
            )
        assert gold["is_marketing"] == (gold["intent"] == "推广营销"), (
            f"{item['note_id']} is_marketing 与 intent 不一致"
        )
        if gold["affluence_score"] is not None:
            assert gold["affluence_score"] in AFFLUENCE_BANDS, (
                f"非法 affluence_score: {gold['affluence_score']}"
            )
        if gold["is_lead"]:
            lead_count += 1
            if not gold["insurance_type"]:
                unknown_type_count += 1

    assert lead_count >= 8, "真实线索样本太少，评测没有区分度"
    assert unknown_type_count <= 2, "过多真实线索样本缺险种标注"


@pytest.mark.parametrize("origin", ["db", "probe"])
def test_origin_values(origin):
    payload = _load()
    assert any(it.get("origin") == origin for it in payload["items"]), f"缺少 {origin} 来源样本"
