# -*- coding: utf-8 -*-
import pytest
import config
from tools.data_filter import (
    parse_exclude_keywords,
    get_item_nickname,
    get_item_title_and_content,
    check_exclude_keywords,
    should_skip_item,
)


def test_parse_exclude_keywords():
    assert parse_exclude_keywords("") == []
    assert parse_exclude_keywords("   ") == []
    assert parse_exclude_keywords("广告, 招募, 拼团") == ["广告", "招募", "拼团"]
    assert parse_exclude_keywords("广告，招募；拼团;代购|抽奖\n兼职") == ["广告", "招募", "拼团", "代购", "抽奖", "兼职"]


def test_get_item_nickname_across_platforms():
    # 1. Xiaohongshu
    xhs_item = {"note_id": "1", "title": "标题", "user": {"nickname": "小红书博主A"}}
    assert get_item_nickname(xhs_item, platform="xhs") == "小红书博主A"

    # 2. Weibo
    weibo_item = {"id": "1", "mblog": {"text": "微博内容", "user": {"screen_name": "微博大V"}}}
    assert get_item_nickname(weibo_item, platform="weibo") == "微博大V"

    # 3. Douyin
    dy_item = {"aweme_id": "1", "desc": "抖音视频", "author": {"nickname": "抖音达人"}}
    assert get_item_nickname(dy_item, platform="douyin") == "抖音达人"

    # 4. Kuaishou
    ks_item = {"photo": {"caption": "快手视频"}, "author": {"name": "老铁666"}}
    assert get_item_nickname(ks_item, platform="kuaishou") == "老铁666"

    # 5. Bilibili
    bili_item = {"View": {"title": "B站视频", "owner": {"name": "UP主小明"}}}
    assert get_item_nickname(bili_item, platform="bilibili") == "UP主小明"

    # 6. Tieba
    tieba_item = {"title": "贴吧帖子", "user_nickname": "吧友小张"}
    assert get_item_nickname(tieba_item, platform="tieba") == "吧友小张"

    # 7. Zhihu
    zhihu_item = {"title": "知乎回答", "author": {"name": "知乎答主"}}
    assert get_item_nickname(zhihu_item, platform="zhihu") == "知乎答主"


def test_check_exclude_keywords_hit_title():
    config.EXCLUDE_KEYWORDS = "广告, 招募"
    config.EXCLUDE_KEYWORD = "广告, 招募"

    # XHS item with keyword in title
    xhs_item = {
        "title": "全国代理招募中",
        "desc": "欢迎加入我们团队",
        "user": {"nickname": "正常用户"}
    }
    excluded, reason = check_exclude_keywords(xhs_item, platform="xhs")
    assert excluded is True
    assert "招募" in reason
    assert "title" in reason


def test_check_exclude_keywords_hit_content():
    config.EXCLUDE_KEYWORDS = "优惠券, 拼团"
    config.EXCLUDE_KEYWORD = "优惠券, 拼团"

    # Douyin item with keyword in content
    dy_item = {
        "title": "今天天气真好",
        "desc": "点击评论区领取专属优惠券哦！",
        "author": {"nickname": "生活记录者"}
    }
    excluded, reason = check_exclude_keywords(dy_item, platform="douyin")
    assert excluded is True
    assert "优惠券" in reason
    assert "content" in reason


def test_check_exclude_keywords_hit_nickname():
    config.EXCLUDE_KEYWORDS = "中介, 黄牛, 官方旗舰店"
    config.EXCLUDE_KEYWORD = "中介, 黄牛, 官方旗舰店"

    # Weibo item with keyword in nickname
    weibo_item = {
        "mblog": {
            "title": "今日最新资讯",
            "text": "分享最新的二手房成交动态",
            "user": {"screen_name": "上海房产中介小王"}
        }
    }
    excluded, reason = check_exclude_keywords(weibo_item, platform="weibo")
    assert excluded is True
    assert "中介" in reason
    assert "nickname" in reason


def test_check_exclude_keywords_case_insensitive():
    config.EXCLUDE_KEYWORDS = "vip, scam"
    config.EXCLUDE_KEYWORD = "vip, scam"

    item = {
        "title": "Super VIP member special discount",
        "desc": "join now",
        "nickname": "user123"
    }
    excluded, reason = check_exclude_keywords(item, platform="xhs")
    assert excluded is True
    assert "vip" in reason.lower()


def test_check_exclude_keywords_no_hit():
    config.EXCLUDE_KEYWORDS = "广告, 招募, 刷单"
    config.EXCLUDE_KEYWORD = "广告, 招募, 刷单"

    item = {
        "title": "向平安索赔400的交通补贴",
        "desc": "车停在楼下，对方代驾开车把我的车刮了，对方全责...",
        "user": {"nickname": "在雁门关打篮球的车前草"}
    }
    excluded, reason = check_exclude_keywords(item, platform="xhs")
    assert excluded is False
    assert reason == ""


def test_should_skip_item_integration():
    config.EXCLUDE_KEYWORDS = "违规词, 黑产"
    config.EXCLUDE_KEYWORD = "违规词, 黑产"
    config.MAX_TEXT_LENGTH = 0
    config.MAIN_MANDATORY_KEYWORD = ""
    config.WEIBO_EXCLUDE_VERIFIED_USERS = False

    # 1. Normal item -> should NOT skip
    normal_item = {
        "title": "正常帖子标题",
        "desc": "正常内容描述",
        "user": {"nickname": "正常作者"}
    }
    skip, reason = should_skip_item(normal_item, platform="xhs")
    assert skip is False

    # 2. Excluded item in nickname -> should skip
    bad_nickname_item = {
        "title": "正常帖子标题",
        "desc": "正常内容描述",
        "user": {"nickname": "黑产引流小号"}
    }
    skip, reason = should_skip_item(bad_nickname_item, platform="xhs")
    assert skip is True
    assert "黑产" in reason

    # 3. Excluded item in title -> should skip
    bad_title_item = {
        "title": "包含违规词的标题",
        "desc": "正常描述",
        "user": {"nickname": "正常作者"}
    }
    skip, reason = should_skip_item(bad_title_item, platform="xhs")
    assert skip is True
    assert "违规词" in reason
