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


def test_sanitize_ai_derivation_filters_and_caps():
    raw = {
        "宠物险": ["宠物保险", "", "宠物险", "宠物保险", "宠物医疗保险超长超长超长超长", "宠物医保", "宠物医疗险", "宠物意外险"],
        "旅游险": "not a list",
        "无关词": ["xxx"],
    }
    out = kd._sanitize_ai_derivation(raw, ["宠物险", "旅游险"])
    assert "无关词" not in out
    assert "宠物险" not in out["宠物险"]  # 主词本身被剔除
    assert len(out["宠物险"]) == len(set(out["宠物险"]))  # 去重
    assert len(out["宠物险"]) <= kd._load_config()["max_derived_per_keyword"]
    assert out["旅游险"] == []  # 非数组输入被忽略
    assert all(len(t) <= 12 for t in out["宠物险"])


@pytest.mark.asyncio
async def test_generate_derivation_map_uses_ai_when_available(monkeypatch):
    captured = {}

    class FakeTagger:
        def __init__(self, **kwargs):
            self.base_url = "https://integrate.api.nvidia.com/v1"
            self.timeout_seconds = 30.0
            self.remote_timeout_seconds = 30.0

        async def _chat_json(self, client, system_prompt, user_prompt, schema, max_predict, call_label):
            captured["max_predict"] = max_predict
            captured["call_label"] = call_label
            return {"宠物险": ["宠物保险", "宠物医保"], "旅游险": ["旅行保险"]}

    monkeypatch.setattr("tools.local_ai_tagger.LocalOllamaTagger", FakeTagger, raising=False)
    monkeypatch.setattr("tools.local_ai_tagger._attach_default_fallbacks", _fake_attach, raising=False)
    dmap, source = await kd.generate_derivation_map_async("宠物险,旅游险")
    assert source == "ai"
    assert dmap["宠物险"] == ["宠物保险", "宠物医保"]
    assert dmap["旅游险"] == ["旅行保险"]
    assert captured["max_predict"] >= 1024  # 派生任务 token 预算足够
    assert captured["call_label"] == "关键词派生"


async def _fake_attach(tagger):
    return 0, 0


@pytest.mark.asyncio
async def test_generate_derivation_map_falls_back_to_config(monkeypatch):
    class FailingTagger:
        def __init__(self, **kwargs):
            self.base_url = "https://integrate.api.nvidia.com/v1"
            self.timeout_seconds = 30.0
            self.remote_timeout_seconds = 30.0

        async def _chat_json(self, *a, **k):
            raise RuntimeError("all models failed")

    monkeypatch.setattr("tools.local_ai_tagger.LocalOllamaTagger", FailingTagger, raising=False)
    monkeypatch.setattr("tools.local_ai_tagger._attach_default_fallbacks", _fake_attach, raising=False)
    dmap, source = await kd.generate_derivation_map_async("宠物险")
    assert source == "config"
    assert "宠物保险" in dmap["宠物险"]  # config 静态词表兜底


@pytest.mark.asyncio
async def test_generate_derivation_map_disabled_returns_empty():
    dmap, source = await kd.generate_derivation_map_async("宠物险", enabled=False)
    assert source == "config"
    assert dmap == {"宠物险": []}


def test_effective_keywords_uses_active_map():
    from api.services.monitor_service import MonitorService
    svc = MonitorService()
    svc.current_config = {"keywords": "宠物险"}
    svc._active_derivation_map = {"宠物险": ["宠物保险", "宠物医保"]}
    eff = svc._effective_keywords()
    assert eff == ["宠物险", "宠物保险", "宠物医保"]
    # 过滤等价集与搜索注入拿到的词完全一致
    assert kd.expand_from_map("宠物险", svc._active_derivation_map) == eff


def test_derivation_map_for_display_tracks_active():
    from api.services.monitor_service import MonitorService
    svc = MonitorService()
    svc.current_config = {"keywords": "宠物险,旅游险"}
    svc._active_derivation_map = {"宠物险": ["宠物保险"], "旅游险": []}
    svc._active_derivation_source = "ai"
    display = svc._derivation_map_for_display()
    assert display["宠物险"] == ["宠物保险"]
    assert display["旅游险"] == []


def test_derivation_source_initially_unset():
    """初次登录、一轮未跑时，派生来源应为空（不误报模型不可用）。"""
    from api.services.monitor_service import MonitorService
    svc = MonitorService()
    assert svc._active_derivation_source == ""
    assert svc._active_derivation_map == {}


@pytest.mark.asyncio
async def test_generate_derivation_captures_reasoning(monkeypatch):
    """派生任务开启思考，并把模型原始推理链回填到 reasoning_out。"""
    captured = {}

    class ReasoningTagger:
        def __init__(self, **kwargs):
            self.base_url = "https://integrate.api.nvidia.com/v1"
            self.timeout_seconds = 30.0
            self.remote_timeout_seconds = 30.0
            self.model = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
            self.reasoning_effort_override = None
            self.last_reasoning = ""

        async def _chat_json(self, client, system_prompt, user_prompt, schema, max_predict, call_label):
            captured["effort"] = getattr(self, "reasoning_effort_override", None)
            captured["last_reset"] = self.last_reasoning
            self.last_reasoning = "用户在问宠物险的同义词，我给出宠物保险与宠物医保两个常见搜索表达。"
            return {"宠物险": ["宠物保险", "宠物医保"]}

    monkeypatch.setattr("tools.local_ai_tagger.LocalOllamaTagger", ReasoningTagger, raising=False)
    monkeypatch.setattr("tools.local_ai_tagger._attach_default_fallbacks", _fake_attach, raising=False)
    reasoning_out = {}
    dmap, source = await kd.generate_derivation_map_async("宠物险", reasoning_out=reasoning_out)
    assert source == "ai"
    assert captured["effort"] == "low"  # 派生任务开启思考
    assert captured["last_reset"] == ""  # 调用前先清空
    assert "宠物险" in reasoning_out["text"]
    assert "nemotron" in reasoning_out["model"]


def test_note_matches_dynamic_ai_derived_keyword():
    """A 派生出 B（本轮 AI 实时生成，非静态词表）时，配置发 A 的邮箱等价匹配 source_keyword=B。"""
    # 选一个静态词表不会派生出的词，确保只有动态 map 才能让它匹配
    dmap = {"宠物险": ["宠物医疗险报销攻略"]}
    note_b = {"source_keyword": "宠物医疗险报销攻略"}
    assert note_matches_keywords(note_b, ["宠物险"]) is False  # 静态词表不含该词
    assert note_matches_keywords(note_b, ["宠物险"], derivation_map=dmap) is True
    # 大小写/空白不敏感
    assert note_matches_keywords({"source_keyword": "  宠物医疗险报销攻略 "}, ["宠物险"], derivation_map=dmap) is True
    # 不放松到无关词
    assert note_matches_keywords({"source_keyword": "太原二手房"}, ["宠物险"], derivation_map=dmap) is False


def test_classified_inbox_receives_dynamic_derived_notes():
    """分类收件箱配置发 A 关键词，必须收到本轮 AI 派生词 B 抓到的笔记。"""
    from api.services.monitor_service import build_content_dispatch_targets

    dmap = {"宠物险": ["宠物医疗险报销攻略"]}
    notes = [
        {"note_id": "n_b", "source_keyword": "宠物医疗险报销攻略", "title": "宠物看病怎么报销"},
        {"note_id": "n_other", "source_keyword": "太原二手房", "title": " unrelated"},
    ]
    targets = build_content_dispatch_targets(
        notes=notes,
        super_receiver_emails="",
        receiver_rules=[{"name": "宠物险组", "email": "pet@example.com", "keywords": "宠物险"}],
        derivation_map=dmap,
    )
    assert len(targets) == 1
    assert [n["note_id"] for n in targets[0]["notes"]] == ["n_b"]
