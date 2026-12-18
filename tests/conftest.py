# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/tests/conftest.py
# GitHub: https://github.com/NanmiCoder
# Licensed under NON-COMMERCIAL LEARNING LICENSE 1.1
#
# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：
# 1. 不得用于任何商业用途。
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。
# 3. 不得进行大规模爬取或对平台造成运营干扰。
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
# 5. 不得用于任何非法或不当的用途。
#
# 详细许可条款请参阅项目根目录下的LICENSE文件。
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。

"""
Pytest configuration and shared fixtures
"""

import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
import pytest

# Add project root to Python path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# Isolate all pytest SQLite operations away from production `database/sqlite_tables.db`
_PYTEST_DB_DIR = tempfile.mkdtemp(prefix="mc_pytest_db_")
_PYTEST_DB_PATH = os.path.join(_PYTEST_DB_DIR, "sqlite_tables.db")
os.environ["SQLITE_DB_PATH"] = _PYTEST_DB_PATH

# 测试环境不启动 caffeinate 防休眠进程
os.environ["DISABLE_SLEEP_GUARD"] = "1"

# Pin AI backend to local Ollama so tests stay hermetic and never pick up the
# developer's .env or the committed config/ai_api_config.json.
os.environ["AI_API_CONFIG_FILE"] = ""
os.environ["AI_PROVIDER"] = "ollama"
os.environ["AI_BASE_URL"] = "http://127.0.0.1:11434"
os.environ["AI_API_KEY"] = ""
os.environ["AI_API_KEYS"] = ""
os.environ["AI_MODEL"] = "qwen3.5:2b-q4_K_M"
os.environ["AI_REASONING_EFFORT"] = ""

from config import db_config as _db_config  # noqa: E402

_db_config.SQLITE_DB_PATH = _PYTEST_DB_PATH
_db_config.sqlite_db_config["db_path"] = _PYTEST_DB_PATH

_schema_file = project_root / "database" / "schema.sql"
if _schema_file.exists():
    with sqlite3.connect(_PYTEST_DB_PATH) as _init_conn:
        _init_conn.executescript(_schema_file.read_text(encoding="utf-8"))

atexit.register(lambda: shutil.rmtree(_PYTEST_DB_DIR, ignore_errors=True))


@pytest.fixture(scope="session", autouse=True)
def _init_isolated_pytest_db():
    """Ensure all ORM tables exist in the isolated pytest SQLite DB and dispose engines at teardown."""
    import asyncio
    from database.db_session import create_tables, dispose_all_engines

    asyncio.run(dispose_all_engines())
    asyncio.run(create_tables("sqlite"))
    yield
    asyncio.run(dispose_all_engines())


@pytest.fixture(autouse=True)
def _reset_ai_model_health_between_tests():
    """Keep process-wide AI model timeout/cooldown state isolated between test cases."""
    from tools.local_ai_tagger import reset_model_health_state

    reset_model_health_state()
    yield
    reset_model_health_state()


@pytest.fixture(scope="session")
def project_root_path():
    """Return project root path"""
    return project_root


@pytest.fixture
def sample_xhs_note():
    """Sample Xiaohongshu note data for testing"""
    return {
        "note_id": "test_note_123",
        "type": "normal",
        "title": "Test Title",
        "desc": "This is a test description",
        "video_url": "",
        "time": 1700000000,
        "last_update_time": 1700000000,
        "user_id": "user_123",
        "nickname": "Test User",
        "avatar": "https://example.com/avatar.jpg",
        "liked_count": 100,
        "collected_count": 50,
        "comment_count": 25,
        "share_count": 10,
        "ip_location": "Shanghai",
        "image_list": "https://example.com/img1.jpg,https://example.com/img2.jpg",
        "tag_list": "test,programming,Python",
        "note_url": "https://www.xiaohongshu.com/explore/test_note_123",
        "source_keyword": "test keyword",
        "xsec_token": "test_token_123"
    }


@pytest.fixture
def sample_xhs_comment():
    """Sample Xiaohongshu comment data for testing"""
    return {
        "comment_id": "comment_123",
        "create_time": 1700000000,
        "ip_location": "Beijing",
        "note_id": "test_note_123",
        "content": "This is a test comment",
        "user_id": "user_456",
        "nickname": "Comment User",
        "avatar": "https://example.com/avatar2.jpg",
        "sub_comment_count": 5,
        "pictures": "",
        "parent_comment_id": 0,
        "like_count": 15
    }


@pytest.fixture
def sample_xhs_creator():
    """Sample Xiaohongshu creator data for testing"""
    return {
        "user_id": "creator_123",
        "nickname": "Creator Name",
        "gender": "Female",
        "avatar": "https://example.com/creator_avatar.jpg",
        "desc": "This is the creator bio",
        "ip_location": "Guangzhou",
        "follows": 500,
        "fans": 10000,
        "interaction": 50000,
        "tag_list": '{"profession": "Designer", "interest": "Photography"}'
    }
