# -*- coding: utf-8 -*-
import pytest
import sqlite3
import pathlib
import config
from fastapi.testclient import TestClient
from api.main import app
from api.routers.data import get_sqlite_db_path
from tools.data_filter import (
    record_filter_item,
    should_skip_item,
    extract_item_metadata,
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_filter_table():
    db_path = get_sqlite_db_path()
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            cursor = conn.cursor()
            cursor.execute("CREATE TABLE IF NOT EXISTS filter_record (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER DEFAULT 0, platform VARCHAR(32), note_id VARCHAR(255) DEFAULT '', title TEXT DEFAULT '', content TEXT DEFAULT '', nickname VARCHAR(255) DEFAULT '', user_id VARCHAR(255) DEFAULT '', filter_type VARCHAR(64), filter_reason TEXT DEFAULT '', note_url TEXT DEFAULT '', create_time VARCHAR(64) DEFAULT '', filter_time VARCHAR(64), add_ts BIGINT)")
            cursor.execute("DELETE FROM filter_record WHERE task_id IN (888, 901, 902, 99999)")
            conn.commit()
    yield
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM filter_record WHERE task_id IN (888, 901, 902, 99999)")
            conn.commit()


def test_extract_item_metadata():
    # Test Weibo
    weibo_item = {
        "mblog": {
            "id": "123456",
            "text": "微博正文内容",
            "url": "https://weibo.com/u/123",
            "created_at": "2026-08-25 10:00:00",
            "user": {"id": "user_wb_1", "screen_name": "微博作者A"}
        }
    }
    meta_wb = extract_item_metadata(weibo_item, platform="weibo")
    assert meta_wb["note_id"] == "123456"
    assert meta_wb["nickname"] == "微博作者A"
    assert "微博正文内容" in meta_wb["content"]

    # Test XHS
    xhs_item = {
        "note_id": "note_xhs_1",
        "title": "小红书笔记标题",
        "desc": "小红书笔记正文",
        "user": {"user_id": "uid_1", "nickname": "小红书博主B"}
    }
    meta_xhs = extract_item_metadata(xhs_item, platform="xhs")
    assert meta_xhs["note_id"] == "note_xhs_1"
    assert meta_xhs["title"] == "小红书笔记标题"
    assert meta_xhs["nickname"] == "小红书博主B"


def test_record_filter_item_and_should_skip():
    config.CURRENT_TASK_ID = 888
    config.TASK_ID = 888
    config.WEIBO_EXCLUDE_VERIFIED_USERS = False
    config.MAX_TEXT_LENGTH = 0
    config.EXCLUDE_KEYWORDS = "违规词"
    config.MAIN_MANDATORY_KEYWORD = ""

    # 1. Test Exclude Keyword Filter Record
    item_bad_kw = {
        "note_id": "test_kw_1",
        "title": "包含违规词",
        "desc": "内容很好",
        "user": {"nickname": "正常用户"}
    }
    skip, reason = should_skip_item(item_bad_kw, platform="xhs", record=True)
    assert skip is True
    assert "违规词" in reason

    # 2. Test Text Length Filter Record
    config.EXCLUDE_KEYWORDS = ""
    config.MAX_TEXT_LENGTH = 5
    item_long = {
        "note_id": "test_len_1",
        "title": "非常长的文章标题",
        "desc": "超长描述",
        "user": {"nickname": "长文博主"}
    }
    skip, reason = should_skip_item(item_long, platform="xhs", record=True)
    assert skip is True
    assert "text length" in reason

    # 3. Test Missing Mandatory Keyword Filter Record (Single)
    config.MAX_TEXT_LENGTH = 0
    config.MAIN_MANDATORY_KEYWORD = "必须有此词"
    item_no_main = {
        "note_id": "test_main_1",
        "title": "短标题",
        "desc": "短内容",
        "user": {"nickname": "普通博主"}
    }
    skip, reason = should_skip_item(item_no_main, platform="xhs", record=True)
    assert skip is True
    assert "missing main mandatory keyword" in reason

    # 4. Test Multiple Mandatory Keywords (OR logic)
    config.MAIN_MANDATORY_KEYWORD = "创展, 展会，设计; 科技"
    
    # Case A: Matches first keyword "创展"
    item_hit_1 = {
        "note_id": "test_or_1",
        "title": "今日创展发布会",
        "desc": "其他内容",
        "user": {"nickname": "博主"}
    }
    skip1, _ = should_skip_item(item_hit_1, platform="xhs", record=False)
    assert skip1 is False, "Should NOT skip when first keyword matches (OR logic)"

    # Case B: Matches third keyword "设计"
    item_hit_2 = {
        "note_id": "test_or_2",
        "title": "普通标题",
        "desc": "优秀的舞台设计与灯光",
        "user": {"nickname": "博主"}
    }
    skip2, _ = should_skip_item(item_hit_2, platform="xhs", record=False)
    assert skip2 is False, "Should NOT skip when any keyword matches (OR logic)"

    # Case C: Matches none of the keywords
    item_miss_all = {
        "note_id": "test_or_3",
        "title": "今天天气真好",
        "desc": "没有任何相关词汇的内容",
        "user": {"nickname": "博主"}
    }
    skip3, reason3 = should_skip_item(item_miss_all, platform="xhs", record=False)
    assert skip3 is True, "Should skip when none of the keywords match"
    assert "missing any of main mandatory keywords" in reason3


def test_api_filter_records_and_tasks():
    # Insert mock records
    config.CURRENT_TASK_ID = 901
    config.TASK_ID = 901
    item1 = {"note_id": "xhs_101", "title": "小红书广告贴", "desc": "正文", "user": {"nickname": "推广A"}}
    record_filter_item(item1, platform="xhs", filter_type="exclude_keyword", reason="命中排除词: 广告")

    config.CURRENT_TASK_ID = 902
    config.TASK_ID = 902
    item2 = {"note_id": "wb_202", "title": "微博认证大V帖子", "desc": "正文", "user": {"nickname": "大V机构", "verified": True}}
    record_filter_item(item2, platform="wb", filter_type="verified_user", reason="大V认证账户")

    # 1. Query filter tasks
    resp_tasks = client.get("/api/data/filter_tasks")
    assert resp_tasks.status_code == 200
    data_tasks = resp_tasks.json()
    assert "tasks" in data_tasks
    task_ids = [t["task_id"] for t in data_tasks["tasks"]]
    assert 901 in task_ids
    assert 902 in task_ids

    # 2. Query filter records by task_id
    resp_t901 = client.get("/api/data/filter_records?task_id=901")
    assert resp_t901.status_code == 200
    data_t901 = resp_t901.json()
    assert data_t901["total"] == 1
    assert data_t901["items"][0]["note_id"] == "xhs_101"

    resp_t902 = client.get("/api/data/filter_records?task_id=902")
    assert resp_t902.status_code == 200
    data_t902 = resp_t902.json()
    assert data_t902["total"] == 1
    assert data_t902["items"][0]["note_id"] == "wb_202"

    # 3. Query by filter_type for task_id 902
    resp_type = client.get("/api/data/filter_records?task_id=902&filter_type=verified_user")
    assert resp_type.status_code == 200
    data_type = resp_type.json()
    assert data_type["total"] == 1
    assert data_type["items"][0]["filter_type"] == "verified_user"

    # 4. Clear filter records for task 901
    resp_clear = client.post("/api/data/filter_records/clear?task_id=901")
    assert resp_clear.status_code == 200
    assert resp_clear.json()["deleted_count"] == 1

    resp_after = client.get("/api/data/filter_records?task_id=901")
    assert resp_after.json()["total"] == 0
