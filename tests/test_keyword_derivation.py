# -*- coding: utf-8 -*-
"""关键词派生功能测试：派生词生成、等价归因、开关、搜索词注入。"""

import json

import pytest

from tools import keyword_derivation as kd
from api.services.monitor_service import note_matches_keywords


def test_derive_terms_includes_synonyms_and_is_capped():
    # 宠物险派生出同义/场景词，且不超过上限、去重、不含主词
    terms = kd.derive_terms("宠物险")
    assert terms, "应派生出搜索词"
    assert "宠物保险" in terms
    assert "宠物险" not in terms
    assert len(terms) == len(set(t.lower() for t in terms))
    assert len(terms) <= kd.MAX_DERIVED_PER_KEYWORD


def test_derive_terms_no_match_uses_suffix_only():
    # 无关词也应能通过后缀模板派生（保证通用性）
    terms = kd.derive_terms("太原二手房")
    assert any("怎么买" in t or "求推荐" in t for t in terms)


def test_expand_keywords_keeps_primary_first():
    result = kd.expand_keywords("宠物险,旅游险", enabled=True)
    assert result[0] == "宠物险"
    assert result[1] == "旅游险"
    assert "宠物保险" in result  # 派生词
    assert len(result) > 2
    # 去重
    assert len(result) == len(set(k.lower() for k in result))


def test_expand_keywords_disabled_returns_primary_only():
    result = kd.expand_keywords("宠物险,旅游险", enabled=False)
    assert result == ["宠物险", "旅游险"]


def test_expand_keywords_env_switch(monkeypatch):
    monkeypatch.delenv("MONITOR_KEYWORD_DERIVATION_ENABLED", raising=False)
    assert len(kd.expand_keywords("宠物险")) > 1  # 默认开
    monkeypatch.setenv("MONITOR_KEYWORD_DERIVATION_ENABLED", "false")
    assert kd.expand_keywords("宠物险") == ["宠物险"]


def test_note_matches_derived_keyword_as_primary():
    # 派生词「宠物保险」抓到的笔记，应以主关键词「宠物险」等价匹配，避免漏发
    note = {"source_keyword": "宠物保险"}
    assert note_matches_keywords(note, ["宠物险"]) is True


def test_note_matches_still_isolates_unrelated_keywords():
    # 派生不得放宽到无关词：太原二手房 ≠ 上门喂猫
    note = {"source_keyword": "上海 上门喂猫"}
    assert note_matches_keywords(note, ["太原二手房"]) is False


def test_derive_uses_editable_config(monkeypatch, tmp_path):
    # 配置文件热加载：自定义映射应覆盖内置默认
    cfg = tmp_path / "kw.json"
    cfg.write_text(json.dumps({
        "synonym_map": {"机器人": ["机器狗", "机械臂"]},
        "suffix_templates": [],
        "max_derived_per_keyword": 5,
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("XQE_KEYWORD_DERIVATION_PATH", str(cfg))
    kd._config_cache.update({"mtime_ns": None, "data": None})
    assert kd.derive_terms("扫地机器人") == ["机器狗", "机械臂"]
    monkeypatch.delenv("XQE_KEYWORD_DERIVATION_PATH")
    kd._config_cache.update({"mtime_ns": None, "data": None})


def test_build_derivation_map_groups_by_primary():
    dmap = kd.build_derivation_map("宠物险,旅游险")
    assert "宠物险" in dmap and "旅游险" in dmap
    assert "宠物保险" in dmap["宠物险"]
    assert "宠物险" not in dmap["宠物险"]  # 主词不作为自己的派生词
    assert all("宠物" in t for t in dmap["宠物险"])


def test_build_derivation_map_disabled_is_empty():
    dmap = kd.build_derivation_map("宠物险", enabled=False)
    assert dmap == {"宠物险": []}


def test_attribute_keyword_primary_hit():
    r = kd.attribute_keyword("宠物险", "宠物险,旅游险")
    assert r["is_derived"] is False
    assert r["primary_kw"] == "宠物险"
    assert "主词" in r["label"]


def test_attribute_keyword_derived_hit():
    r = kd.attribute_keyword("宠物保险", "宠物险,旅游险")
    assert r["is_derived"] is True
    assert r["primary_kw"] == "宠物险"
    assert "派生词" in r["label"] and "宠物险" in r["label"]


def test_attribute_keyword_unrelated_hit():
    r = kd.attribute_keyword("太原二手房", "宠物险")
    assert r["primary_kw"] == ""
    assert r["is_derived"] is False
