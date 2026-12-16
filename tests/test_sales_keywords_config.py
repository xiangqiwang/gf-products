# -*- coding: utf-8 -*-
import pytest
"""保险销售识别词表：可编辑配置 + 接口读写 + 热加载。"""

import json

from fastapi.testclient import TestClient

from api.main import app
from tools import local_ai_tagger

client = TestClient(app)


def _reset_keyword_cache():
    local_ai_tagger._sales_keyword_config_cache["mtime_ns"] = None


def test_get_sales_keywords_config():
    resp = client.get("/api/monitor/sales_keywords_config")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["hard_keywords"], list) and body["hard_keywords"]
    assert isinstance(body["weak_keywords"], list)
    # 硬特征里应包含机构词，弱特征里不应出现硬词
    assert "明亚" in body["hard_keywords"]
    assert not (set(body["hard_keywords"]) & set(body["weak_keywords"]))


def test_save_sales_keywords_config_writes_file_and_hot_reloads(tmp_path, monkeypatch):
    cfg_file = tmp_path / "keywords.json"
    monkeypatch.setenv("XQE_SALES_KEYWORDS_PATH", str(cfg_file))
    _reset_keyword_cache()

    resp = client.post(
        "/api/monitor/sales_keywords_config",
        json={"hard_keywords": ["测试机构", "测试机构", ""], "weak_keywords": ["测试疑似"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["hard_keywords"] == ["测试机构"]
    assert body["weak_keywords"] == ["测试疑似"]

    # 文件已落盘，tagger 侧无需重启即可读到
    on_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert on_disk["hard_keywords"] == ["测试机构"]
    assert local_ai_tagger.classify_sales_keyword_hit(nickname="测试机构专员") == ("hard", "测试机构")

    # 同一词同时给两级时以 hard 为准
    resp2 = client.post(
        "/api/monitor/sales_keywords_config",
        json={"hard_keywords": ["重叠词"], "weak_keywords": ["重叠词"]},
    )
    assert resp2.status_code == 200
    assert resp2.json()["weak_keywords"] == []

    # 空词表拒绝
    resp3 = client.post(
        "/api/monitor/sales_keywords_config",
        json={"hard_keywords": [], "weak_keywords": []},
    )
    assert resp3.status_code == 400

    _reset_keyword_cache()
    monkeypatch.delenv("XQE_SALES_KEYWORDS_PATH")


def test_upgraded_keywords_go_directly_to_hard_verdict():
    """原弱特征词已全部升级为硬特征：命中即零 token 直判销售。"""
    level, kw = local_ai_tagger.classify_sales_keyword_hit(nickname="风险管理师阿May")
    assert (level, kw) == ("hard", "风险管理师")
    hit, _ = local_ai_tagger.match_obvious_insurance_sales_profile(nickname="风险管理师阿May")
    assert hit is True

    hard_level, hard_kw = local_ai_tagger.classify_sales_keyword_hit(nickname="婷婷饮茶讲保险")
    assert (hard_level, hard_kw) == ("hard", "讲保险")

    for word in ("规划师", "保险知识", "保险科普", "投保攻略", "复星保德信"):
        assert local_ai_tagger.classify_sales_keyword_hit(nickname=f"测试{word}") == ("hard", word)


@pytest.mark.asyncio
async def test_weak_hint_injected_into_creator_prompt(monkeypatch):
    """弱特征命中时，疑似信号必须作为补充线索进入作者模型 prompt（含反证要求）。"""
    from tools.local_ai_tagger import LocalOllamaTagger

    tagger = LocalOllamaTagger()
    captured = {}

    async def fake_chat_json(client, system_prompt, user_prompt, schema, few_shot_messages=None, max_predict=256, **kwargs):
        captured["user_prompt"] = user_prompt
        return {"is_insurance_sales": False, "profile_summary": "主页以遛娃日常为主，非保险销售"}

    monkeypatch.setattr(tagger, "_chat_json", fake_chat_json)
    res = await tagger.classify_creator_insurance_sales(
        client=None,
        nickname="深圳二胎宝妈理财规划师",
        bio_desc="",
        recent_titles=["遛娃日常", "周末野餐"],
        extra_hint="昵称/主页简介含疑似保险从业特征词「规划师」",
    )
    assert res["is_insurance_sales"] == 0
    assert "疑似保险从业特征词「规划师」" in captured["user_prompt"]
    assert "反证" in captured["user_prompt"]

    # 无弱信号时不注入补充线索
    await tagger.classify_creator_insurance_sales(
        client=None, nickname="普通用户", bio_desc="", recent_titles=["遛娃日常"], extra_hint=""
    )
    assert "补充线索" not in captured["user_prompt"]
