# -*- coding: utf-8 -*-
"""融合搜索：关键词命中 + 昵称命中的作者作品一并采集。"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import config
from api.schemas import CrawlerStartRequest, CrawlerTypeEnum, LoginTypeEnum, PlatformEnum
from api.services.crawler_manager import CrawlerManager
from media_platform.xhs.author_search import (
    filter_authors_by_keyword,
    parse_user_card,
)
from media_platform.xhs.core import XiaoHongShuCrawler

SAMPLE_CARDS = [
    (
        "/user/profile/5f8fb61f000000000100a703?xsec_token=ABSn4MSUOP68JnVfVzKenFKPEtVFDbxwVaCsZ9caB-_mI%3D&xsec_source=pc_search",
        "一汽红旗 | 15小时前更新 | 小红书号：27769056046 | 汽车厂商 | 粉丝・6.2万 | 笔记・1986 | 关注",
    ),
    (
        "/user/profile/5c5c6a66000000001003492a?xsec_token=ABk7HCNUu31L_4P2gPeu1z1qhfi5R_MmNWIhJ1kDSYiFQ%3D&xsec_source=pc_search",
        "红旗 | 小红书号：229971726 | 粉丝・21 | 笔记・5 | 关注",
    ),
    (
        "/user/profile/64faff380000000004025756?xsec_token=ABC&xsec_source=pc_search",
        "郑州腾发二手车（祥子） | 1小时前更新 | 小红书号：9302268679 | 粉丝・1.1万 | 笔记・172 | 关注",
    ),
]


def test_parse_user_card_fields():
    author = parse_user_card(SAMPLE_CARDS[0][0], SAMPLE_CARDS[0][1])
    assert author is not None
    assert author["user_id"] == "5f8fb61f000000000100a703"
    assert author["nickname"] == "一汽红旗"
    assert author["xhs_id"] == "27769056046"
    assert author["fans"] == "6.2万"
    assert author["note_count"] == "1986"
    assert author["category"] == "汽车厂商"
    assert author["xsec_token"].startswith("ABSn4MSU")


def test_parse_user_card_without_category():
    author = parse_user_card(SAMPLE_CARDS[1][0], SAMPLE_CARDS[1][1])
    assert author["nickname"] == "红旗"
    assert author["fans"] == "21"
    assert author["note_count"] == "5"
    assert author["category"] == ""


def test_filter_authors_by_keyword():
    authors = [parse_user_card(href, text) for href, text in SAMPLE_CARDS]
    matched = filter_authors_by_keyword(authors, "红旗")
    names = [a["nickname"] for a in matched]
    assert "一汽红旗" in names
    assert "红旗" in names
    # 昵称不含关键词的作者必须被剔除（只是内容匹配）
    assert "郑州腾发二手车（祥子）" not in names


def test_filter_ignores_spaces_and_case():
    authors = [{"nickname": "红 旗 车 友"}, {"nickname": "红旗"}]
    assert len(filter_authors_by_keyword(authors, "红旗")) == 2
    assert filter_authors_by_keyword(authors, "") == []


def test_build_command_passes_author_fusion_flag():
    manager = CrawlerManager()
    req = CrawlerStartRequest(
        platform=PlatformEnum.XHS,
        login_type=LoginTypeEnum.QRCODE,
        crawler_type=CrawlerTypeEnum.SEARCH,
        keywords="红旗",
        enable_author_fusion=True,
    )
    cmd = manager._build_command(req)
    assert "--enable_author_fusion" in cmd
    assert cmd[cmd.index("--enable_author_fusion") + 1] == "true"

    req2 = CrawlerStartRequest(
        platform=PlatformEnum.XHS,
        login_type=LoginTypeEnum.QRCODE,
        crawler_type=CrawlerTypeEnum.SEARCH,
        keywords="红旗",
    )
    assert "--enable_author_fusion" not in manager._build_command(req2)


def test_fuse_author_notes_collects_matched_author_notes(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_AUTHOR_FUSION", True, raising=False)
    monkeypatch.setattr(config, "AUTHOR_FUSION_MAX_CREATORS", 2, raising=False)
    monkeypatch.setattr(config, "AUTHOR_FUSION_NOTES_PER_CREATOR", 3, raising=False)
    monkeypatch.setattr(config, "ENABLE_GET_COMMENTS", False, raising=False)

    crawler = XiaoHongShuCrawler()
    crawler.context_page = MagicMock()
    crawler.xhs_client = MagicMock()
    now_ms = int(time.time() * 1000)
    crawler.xhs_client.get_notes_by_creator = AsyncMock(return_value={
        "notes": [
            {"note_id": "fuse_note_1", "time": now_ms, "xsec_token": "t1", "xsec_source": "pc_search"},
            {"note_id": "fuse_note_2", "time": now_ms, "xsec_token": "t2", "xsec_source": "pc_search"},
        ]
    })

    authors = [parse_user_card(href, text) for href, text in SAMPLE_CARDS]
    stored = []

    async def fake_resolve(page, keyword, limit=5, settle_seconds=2.5):
        return authors

    async def fake_detail(note_id=None, xsec_source="", xsec_token="", semaphore=None):
        return {
            "note_id": note_id,
            "title": f"标题{note_id}",
            "desc": "正文",
            "user": {"user_id": "u1", "nickname": "红旗"},
            "xsec_token": xsec_token,
        }

    async def fake_store(note):
        stored.append(note["note_id"])

    async def fake_state(note_id):
        return {"exists": False, "is_pushed": 0, "title": ""}

    async def noop(*_args, **_kwargs):
        return None

    with patch("media_platform.xhs.author_search.resolve_authors_by_keyword", fake_resolve), \
         patch("media_platform.xhs.core.xhs_store.check_note_state", fake_state), \
         patch("media_platform.xhs.core.xhs_store.update_xhs_note", fake_store), \
         patch.object(crawler, "get_note_detail_async_task", fake_detail), \
         patch.object(crawler, "get_notice_media", noop), \
         patch.object(crawler, "_enrich_note_creator_insurance_profile", noop), \
         patch.object(crawler, "_calc_human_delay", lambda stage: 0):
        fused = asyncio.run(crawler._fuse_author_notes_for_keyword("红旗", "", ""))

    # 两位作者（一汽红旗 / 红旗）各补采 2 篇
    assert fused == 4
    assert stored == ["fuse_note_1", "fuse_note_2", "fuse_note_1", "fuse_note_2"]
    # 作者搜索用的 token 被正确透传
    first_call = crawler.xhs_client.get_notes_by_creator.await_args_list[0].kwargs
    assert first_call["creator"] == "5f8fb61f000000000100a703"
    assert first_call["xsec_source"] == "pc_search"


def test_fuse_skips_when_disabled(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_AUTHOR_FUSION", False, raising=False)
    crawler = XiaoHongShuCrawler()
    crawler.context_page = MagicMock()
    crawler.xhs_client = MagicMock()
    crawler.xhs_client.get_notes_by_creator = AsyncMock()
    # 关闭时由调用方判断，这里验证参数为 0 时不发请求
    monkeypatch.setattr(config, "AUTHOR_FUSION_MAX_CREATORS", 0, raising=False)
    assert asyncio.run(crawler._fuse_author_notes_for_keyword("红旗", "", "")) == 0
    assert not crawler.xhs_client.get_notes_by_creator.called
