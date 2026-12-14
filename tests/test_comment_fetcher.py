# -*- coding: utf-8 -*-
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import config
from media_platform.xhs.client import XiaoHongShuClient
from media_platform.douyin.client import DouYinClient
from store.xhs import batch_update_xhs_note_comments
from store.douyin import update_dy_aweme_comment
from var import request_keyword_var


@pytest.fixture
def mock_xhs_client():
    return XiaoHongShuClient(
        headers={"User-Agent": "test"},
        playwright_page=MagicMock(),
        cookie_dict={},
    )


@pytest.fixture
def mock_douyin_client():
    return DouYinClient(
        headers={"User-Agent": "test"},
        playwright_page=MagicMock(),
        cookie_dict={},
    )


@pytest.mark.asyncio
async def test_xhs_get_note_all_comments_sub_comments_pagination(mock_xhs_client):
    """Test XHS get_note_all_comments accurately limits root comments and passes note_id to sub comments."""
    client = mock_xhs_client
    note_id = "test_note_666"
    xsec_token = "test_token"

    # 1st page: 2 root comments
    page1 = {
        "has_more": True,
        "cursor": "cursor_page2",
        "comments": [
            {
                "id": "c1",
                "content": "root 1",
                "sub_comments": [{"id": "sub1_1", "content": "sub 1-1"}],
                "sub_comment_has_more": False,
            },
            {
                "id": "c2",
                "content": "root 2",
                "sub_comments": [],
                "sub_comment_has_more": True,
                "sub_comment_cursor": "sub_cur_1",
            },
        ],
    }

    # 2nd page: 2 root comments
    page2 = {
        "has_more": False,
        "cursor": "",
        "comments": [
            {"id": "c3", "content": "root 3", "sub_comment_has_more": False},
            {"id": "c4", "content": "root 4", "sub_comment_has_more": False},
        ],
    }

    # Sub-comment response for c2
    sub_page_c2 = {
        "has_more": False,
        "cursor": "",
        "comments": [{"id": "sub2_1", "content": "sub 2-1"}],
    }

    client.get_note_comments = AsyncMock(side_effect=[page1, page2])
    client.get_note_sub_comments = AsyncMock(return_value=sub_page_c2)

    callback_records = []

    async def mock_callback(n_id, comments, is_sub_comment=False):
        callback_records.append((n_id, [c["id"] for c in comments], is_sub_comment))

    with patch.object(config, "ENABLE_GET_SUB_COMMENTS", True):
        result = await client.get_note_all_comments(
            note_id=note_id,
            xsec_token=xsec_token,
            crawl_interval=0.01,
            callback=mock_callback,
            max_count=3,
        )

    # Root comments requested: max_count=3, so c1, c2, c3 should be retrieved
    root_ids = [c["id"] for c in result if not c["id"].startswith("sub")]
    assert len(root_ids) == 3
    assert root_ids == ["c1", "c2", "c3"]

    # Check note_id was passed to sub_comments call
    assert client.get_note_sub_comments.called
    sub_call_kwargs = client.get_note_sub_comments.call_args[1]
    assert sub_call_kwargs["note_id"] == note_id
    assert sub_call_kwargs["root_comment_id"] == "c2"

    # Check callback records received valid note_id and is_sub_comment flags
    for recorded_note_id, _, _ in callback_records:
        assert recorded_note_id == note_id


@pytest.mark.asyncio
async def test_xhs_batch_update_note_comments_sub_comment_flag():
    """Test XHS batch update comments doesn't overwrite note summary text on sub comments."""
    mock_store = MagicMock()
    mock_store.update_note_comments_only = AsyncMock()
    mock_store.store_comment = AsyncMock()

    with patch("store.xhs.XhsStoreFactory.create_store", return_value=mock_store):
        sub_comments = [{"id": "sub1", "content": "sub reply", "user_info": {"nickname": "Alice"}}]
        await batch_update_xhs_note_comments("note_123", sub_comments, is_sub_comment=True)
        assert mock_store.update_note_comments_only.call_count == 0

        root_comments = [{"id": "c1", "content": "top root comment", "user_info": {"nickname": "Bob"}}]
        await batch_update_xhs_note_comments("note_123", root_comments, is_sub_comment=False)
        assert mock_store.update_note_comments_only.call_count == 1


@pytest.mark.asyncio
async def test_douyin_get_aweme_all_comments_pagination_and_deadlock_prevention(mock_douyin_client):
    """Test Douyin get_aweme_all_comments limits root comments and avoids dead loops on empty response."""
    client = mock_douyin_client
    aweme_id = "7123456789012345678"

    page1 = {
        "has_more": 1,
        "cursor": 2,
        "comments": [
            {"cid": "dy_c1", "text": "root 1", "reply_comment_total": 1},
            {"cid": "dy_c2", "text": "root 2", "reply_comment_total": 0},
        ],
    }

    sub_page = {
        "has_more": 0,
        "cursor": 0,
        "comments": [{"cid": "dy_sub1", "text": "sub 1-1"}],
    }

    # Page 2 returns empty comments list with has_more=1 (simulating edge case)
    page2_empty = {
        "has_more": 1,
        "cursor": 2,
        "comments": [],
    }

    client.get_aweme_comments = AsyncMock(side_effect=[page1, page2_empty])
    client.get_sub_comments = AsyncMock(return_value=sub_page)

    callback_calls = []

    async def mock_callback(a_id, comments):
        callback_calls.append((a_id, [c["cid"] for c in comments]))

    result = await client.get_aweme_all_comments(
        aweme_id=aweme_id,
        crawl_interval=0.01,
        is_fetch_sub_comments=True,
        callback=mock_callback,
        max_count=5,
    )

    # Verify root comments and sub comments are returned without entering infinite loop
    assert len(result) == 3  # dy_c1, dy_c2, dy_sub1
    assert callback_calls[0] == (aweme_id, ["dy_c1", "dy_c2"])
    assert callback_calls[1] == (aweme_id, ["dy_sub1"])


@pytest.mark.asyncio
async def test_douyin_referer_generation(mock_douyin_client):
    """Test Douyin referer header fallback when keyword is empty."""
    client = mock_douyin_client
    aweme_id = "7999888777"

    captured_headers = {}

    async def mock_get(uri, params, headers=None):
        captured_headers.update(headers or {})
        return {"has_more": 0, "comments": []}

    client.get = AsyncMock(side_effect=mock_get)

    # Test with empty keyword
    request_keyword_var.set("")
    await client.get_aweme_comments(aweme_id)
    assert captured_headers["Referer"] == f"https://www.douyin.com/video/{aweme_id}"

    # Test with search keyword
    request_keyword_var.set("测试关键词")
    await client.get_aweme_comments(aweme_id)
    assert "https://www.douyin.com/search/" in captured_headers["Referer"]


@pytest.mark.asyncio
async def test_douyin_store_comment_id_compatibility():
    """Test Douyin store comment works with str and int aweme_id and missing sub-comment aweme_id."""
    mock_store = MagicMock()
    mock_store.store_comment = AsyncMock()

    with patch("store.douyin.DouyinStoreFactory.create_store", return_value=mock_store):
        # 1. Matching int aweme_id
        c1 = {"cid": "c1", "aweme_id": 7123456789, "text": "hello", "user": {}}
        await update_dy_aweme_comment("7123456789", c1)
        assert mock_store.store_comment.call_count == 1

        # 2. Missing aweme_id in sub-comment
        c2 = {"cid": "c2", "text": "sub comment reply", "user": {}}
        await update_dy_aweme_comment("7123456789", c2)
        assert mock_store.store_comment.call_count == 2

        # 3. Mismatched aweme_id (should be skipped)
        c3 = {"cid": "c3", "aweme_id": "8888888888", "text": "wrong video", "user": {}}
        await update_dy_aweme_comment("7123456789", c3)
        assert mock_store.store_comment.call_count == 2
