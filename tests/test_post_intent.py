# -*- coding: utf-8 -*-
"""主帖 intent 口径：只有「明确求购/比较咨询」才算真实线索；已购分享/推广不算。"""

import json
import sqlite3
import time
from unittest.mock import MagicMock, patch

import pytest

from tools.local_ai_tagger import tag_notes_batch_serially

_json_mod = json


def _make_db(tmp_path) -> str:
    db_file = tmp_path / "intent_test.db"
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
    for uid, nick in (("u_share", "普通用户A"), ("u_buy", "普通用户B"),
                      ("u_rec", "张张鱼"), ("u_legacy", "普通用户C")):
        conn.execute(
            "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, "
            "is_insurance_sales, insurance_sales_reason, insurance_sales_source, "
            "insurance_checked_ts, recent_note_titles) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uid, nick, "普通上班族", now_ms, now_ms, -1, "", "homepage_fetched", now_ms,
             json.dumps(["周末遛娃", "家常菜谱"], ensure_ascii=False)),
        )
    conn.commit()
    conn.close()
    return str(db_file)


def _notes():
    return [
        {
            "note_id": "n_share",
            "user_id": "u_share",
            "nickname": "普通用户A",
            "title": "有宠物险真好",
            "desc": "去年猫胆囊炎手术花了小一万，幸好买了众安宠物险，报销了七千多，理赔其实没那么麻烦。",
            "quality_tag": "normal",
            "comments": "",
        },
        {
            "note_id": "n_buy",
            "user_id": "u_buy",
            "nickname": "普通用户B",
            "title": "求推荐百万医疗险，父母有三高",
            "desc": "想给爸妈买，有三高，有没有专业人士推荐一下？",
            "quality_tag": "normal",
            "comments": "",
        },
        {
            "note_id": "n_recommend",
            "user_id": "u_rec",
            "nickname": "张张鱼",
            "title": "两次平安意外险踩坑记录",
            "desc": "第一次摔跤门诊走了快1年半还没结束，好难，推荐大家可以买一个。",
            "quality_tag": "normal",
            "comments": "",
        },
        {
            "note_id": "n_legacy",
            "user_id": "u_legacy",
            "nickname": "普通用户C",
            "title": "车险续保求推荐",
            "desc": "保险 #车险",
            "quality_tag": "normal",
            "comments": "",
        },
    ]


@pytest.mark.asyncio
async def test_intent_decides_real_voice(tmp_path):
    db_file = _make_db(tmp_path)
    notes = _notes()

    async def fake_post(url, json=None, **kwargs):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        user_txt = json["messages"][-1]["content"]
        if "近期作品标题(" in user_txt:
            payload = {"profile_summary": "主页以日常生活为主，未见保险从业特征", "is_insurance_sales": False}
        elif "评论内容：" in user_txt:
            payload = {"summary": "无评论", "has_ad_or_sitter_or_job_spam": False,
                       "has_real_customer_inquiry": False, "real_customer_indices": [],
                       "insurance_type": "未明确", "real_customer_affluence": []}
        elif "有宠物险真好" in user_txt:
            # 已购分享：提到产品和公司，但没有任何提问
            payload = {"author_goal": "分享自己已买宠物险的理赔经历和正面感受",
                       "intent": "已购分享", "category": "纯观点讨论", "insurance_type": "宠物险"}
        elif "求推荐百万医疗险" in user_txt:
            payload = {"author_goal": "为患三高的父母求推荐百万医疗险",
                       "intent": "明确求购", "category": "消费者求服务或提问", "insurance_type": "医疗险"}
        elif "两次平安意外险踩坑记录" in user_txt:
            # 已购分享但主动向他人推荐 -> 经验推荐，算真实线索
            payload = {"author_goal": "分享理赔经历并推荐大家买意外险",
                       "intent": "经验推荐", "category": "消费者求服务或提问", "insurance_type": "意外险"}
        else:
            # 兼容旧响应：模型没返回 intent
            payload = {"author_goal": "车险续保求推荐",
                       "category": "消费者求服务或提问", "insurance_type": "车险"}
        mock_resp.json.return_value = {"message": {"content": _json_mod.dumps(payload, ensure_ascii=False)}}
        return mock_resp

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        await tag_notes_batch_serially(
            notes=notes,
            model="qwen3.5:0.8b-q8_0",
            db_path=db_file,
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )

    by_id = {n["note_id"]: n for n in notes}
    # 已购分享 → 不是线索
    assert by_id["n_share"]["has_real_user_voice"] == 0
    assert by_id["n_share"]["real_user_voice_location"] == "无"
    # 明确求购 → 是线索
    assert by_id["n_buy"]["has_real_user_voice"] == 1
    assert by_id["n_buy"]["real_user_voice_location"] == "帖子"
    # 经验推荐（已购+主动推荐）→ 是线索
    assert by_id["n_recommend"]["has_real_user_voice"] == 1
    assert by_id["n_recommend"]["real_user_voice_location"] == "帖子"
    # 旧格式（无 intent）回退 category 口径，行为不变
    assert by_id["n_legacy"]["has_real_user_voice"] == 1


@pytest.mark.asyncio
async def test_non_insurance_ask_is_not_lead_even_with_question(tmp_path):
    """非保险内容的求助帖，即使有提问也不算保险线索。"""
    db_file = _make_db(tmp_path)
    notes = [
        {
            "note_id": "n_feedcat",
            "user_id": "u_share",
            "nickname": "普通用户A",
            "title": "求闵行上门喂猫",
            "desc": "要回老家，需要有人一周两次看猫铲屎，我自带猫粮猫砂。",
            "quality_tag": "normal",
            "comments": "",
        }
    ]

    async def fake_post(url, json=None, **kwargs):
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        user_txt = json["messages"][-1]["content"]
        if "近期作品标题(" in user_txt:
            payload = {"profile_summary": "日常生活主页", "is_insurance_sales": False}
        elif "评论内容：" in user_txt:
            payload = {"summary": "无", "has_ad_or_sitter_or_job_spam": False,
                       "has_real_customer_inquiry": False, "real_customer_indices": [],
                       "insurance_type": "非保险", "real_customer_affluence": []}
        else:
            payload = {"author_goal": "花钱请人帮忙喂猫",
                       "intent": "无关", "category": "消费者求服务或提问", "insurance_type": "非保险"}
        mock_resp.json.return_value = {"message": {"content": _json_mod.dumps(payload, ensure_ascii=False)}}
        return mock_resp

    with patch("tools.local_ai_tagger.httpx.AsyncClient.post", side_effect=fake_post):
        await tag_notes_batch_serially(
            notes=notes, model="qwen3.5:0.8b-q8_0", db_path=db_file,
            enable_post_tag=True, enable_insurance_sales_check=True,
        )

    assert notes[0]["has_real_user_voice"] == 0
