# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/store/xhs/__init__.py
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

# -*- coding: utf-8 -*-
# @Author  : relakkes@gmail.com
# @Time    : 2024/1/14 17:34
# @Desc    :
import asyncio
import json
from typing import List, Dict, Optional, Any, Tuple
from datetime import datetime
import weakref

import config
from tools import utils
from var import source_keyword_var

from .xhs_store_media import *
from ._store_impl import *


class XhsStoreFactory:
    STORES = {
        "csv": XhsCsvStoreImplement,
        "db": XhsDbStoreImplement,
        "postgres": XhsDbStoreImplement,
        "json": XhsJsonStoreImplement,
        "jsonl": XhsJsonlStoreImplement,
        "sqlite": XhsSqliteStoreImplement,
        "mongodb": XhsMongoStoreImplement,
        "excel": XhsExcelStoreImplement,
    }

    @staticmethod
    def create_store() -> AbstractStore:
        store_class = XhsStoreFactory.STORES.get(config.SAVE_DATA_OPTION)
        if not store_class:
            raise ValueError("[XhsStoreFactory.create_store] Invalid save option only supported csv or db or json or sqlite or mongodb or excel ...")
        return store_class()


def get_video_url_arr(note_item: Dict) -> List:
    """
    Get video url array
    Args:
        note_item:

    Returns:

    """
    if note_item.get('type') != 'video':
        return []

    video_dict = note_item.get('video')
    if not video_dict:
        return []

    videoArr = []
    consumer = video_dict.get('consumer', {})
    originVideoKey = consumer.get('origin_video_key', '')
    if originVideoKey == '':
        originVideoKey = consumer.get('originVideoKey', '')
    # Fallback with watermark
    if originVideoKey == '':
        media = video_dict.get('media', {})
        stream = media.get('stream', {})
        videos = stream.get('h264')
        if type(videos).__name__ == 'list':
            videoArr = [v.get('master_url') for v in videos]
    else:
        videoArr = [f"http://sns-video-bd.xhscdn.com/{originVideoKey}"]
    return videoArr

async def check_note_exists(note_id: str) -> bool:
    try:
        from database.db_session import get_session
        store = XhsStoreFactory.create_store()
        if hasattr(store, "content_is_exist"):
            async with get_session() as session:
                if session:
                    return await store.content_is_exist(session, note_id)
    except Exception as e:
        utils.logger.warning(f"[store.xhs.check_note_exists] Query failed for {note_id}: {e}")
    return False


async def check_note_is_pushed(note_id: str) -> bool:
    state = await check_note_state(note_id)
    return state["is_pushed"]


async def check_note_state(note_id: str) -> Dict[str, Any]:
    """Return existing note state in DB (exists, is_pushed, title) in a single query."""
    try:
        from database.db_session import get_session
        from database.models import XhsNote
        from sqlalchemy import select
        async with get_session() as session:
            if session:
                stmt = (
                    select(XhsNote.is_pushed, XhsNote.title)
                    .where(XhsNote.note_id == note_id)
                    .order_by(XhsNote.is_pushed.desc(), XhsNote.id.asc())
                    .limit(1)
                )
                res = await session.execute(stmt)
                row = res.first()
                if row is not None:
                    return {
                        "exists": True,
                        "is_pushed": row[0] == 1,
                        "title": row[1] or "",
                    }
    except Exception as e:
        utils.logger.warning(f"[store.xhs.check_note_state] Query failed for {note_id}: {e}")
    return {"exists": False, "is_pushed": False, "title": ""}


_META_CACHE_ENSURED_BINDS: "weakref.WeakSet[Any]" = weakref.WeakSet()
_META_CACHE_DDL_LOCKS: "weakref.WeakKeyDictionary[Any, asyncio.Lock]" = weakref.WeakKeyDictionary()


def normalize_note_post_time(raw_time: Any) -> Tuple[int, str]:
    """Normalize XHS note timestamp (sec or ms) into (ts_ms, 'YYYY-MM-DD')."""
    if raw_time is None or raw_time == "":
        return 0, ""
    try:
        ts_val = float(raw_time)
    except (TypeError, ValueError):
        return 0, ""
    if ts_val <= 0:
        return 0, ""
    ts_ms = int(ts_val * 1000) if ts_val < 10_000_000_000 else int(ts_val)
    try:
        post_date = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return 0, ""
    return ts_ms, post_date


async def _ensure_meta_cache_table(session: Any) -> None:
    """Create xhs_note_meta_cache on first access per DB bind (safe across hot/CLI/concurrent runs)."""
    if not session:
        return
    from database.models import XhsNoteMetaCache

    bind = session.get_bind() if hasattr(session, "get_bind") else getattr(session, "bind", None)
    if bind is not None and bind in _META_CACHE_ENSURED_BINDS:
        return
    loop = asyncio.get_running_loop()
    lock = _META_CACHE_DDL_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _META_CACHE_DDL_LOCKS[loop] = lock
    async with lock:
        if bind is not None and bind in _META_CACHE_ENSURED_BINDS:
            return
        try:
            conn = await session.connection()
            await conn.run_sync(lambda sync_conn: XhsNoteMetaCache.__table__.create(sync_conn, checkfirst=True))
        except Exception as e:
            if "already exists" not in str(e).lower():
                raise
        if bind is not None:
            _META_CACHE_ENSURED_BINDS.add(bind)


async def get_note_date_cache_batch(note_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Batch-lookup cached post timestamps & dates for candidate note IDs in a single DB query."""
    clean_ids = list(dict.fromkeys(str(nid).strip() for nid in (note_ids or []) if nid and str(nid).strip()))
    if not clean_ids:
        return {}
    try:
        from database.db_session import get_session
        from database.models import XhsNoteMetaCache
        from sqlalchemy import select

        result: Dict[str, Dict[str, Any]] = {}
        async with get_session() as session:
            if not session:
                return result
            await _ensure_meta_cache_table(session)
            for idx in range(0, len(clean_ids), 400):
                chunk = clean_ids[idx : idx + 400]
                stmt = select(
                    XhsNoteMetaCache.note_id,
                    XhsNoteMetaCache.post_time_ms,
                    XhsNoteMetaCache.post_date,
                ).where(XhsNoteMetaCache.note_id.in_(chunk))
                rows = (await session.execute(stmt)).all()
                for nid, post_time_ms, post_date in rows:
                    if nid and post_date:
                        result[str(nid)] = {
                            "post_time_ms": int(post_time_ms or 0),
                            "post_date": str(post_date),
                        }
        return result
    except Exception as e:
        utils.logger.warning(f"[store.xhs.get_note_date_cache_batch] Query skipped: {e}")
        return {}


async def save_note_date_cache(
    note_id: str,
    raw_time: Any,
    source_keyword: str = "",
) -> str:
    """Persist note_id -> (post_time_ms, post_date) into lightweight cache table for fast pre-check skips."""
    clean_id = str(note_id or "").strip()
    ts_ms, post_date = normalize_note_post_time(raw_time)
    if not clean_id or not post_date:
        return ""
    try:
        from database.db_session import get_session
        from database.models import XhsNoteMetaCache
        from sqlalchemy import select, update
        from sqlalchemy.exc import IntegrityError

        now_ms = int(utils.get_current_timestamp())
        kw_text = str(source_keyword or "")
        async with get_session() as session:
            if not session:
                return post_date
            await _ensure_meta_cache_table(session)
            existing = (
                await session.execute(
                    select(XhsNoteMetaCache).where(XhsNoteMetaCache.note_id == clean_id).limit(1)
                )
            ).scalar_one_or_none()
            if existing:
                existing.post_time_ms = ts_ms
                existing.post_date = post_date
                if kw_text and not existing.source_keyword:
                    existing.source_keyword = kw_text
                existing.updated_ts = now_ms
            else:
                session.add(
                    XhsNoteMetaCache(
                        note_id=clean_id,
                        post_time_ms=ts_ms,
                        post_date=post_date,
                        source_keyword=kw_text,
                        updated_ts=now_ms,
                    )
                )
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
                update_vals: Dict[str, Any] = {
                    "post_time_ms": ts_ms,
                    "post_date": post_date,
                    "updated_ts": now_ms,
                }
                if kw_text:
                    update_vals["source_keyword"] = kw_text
                await session.execute(
                    update(XhsNoteMetaCache)
                    .where(XhsNoteMetaCache.note_id == clean_id)
                    .values(**update_vals)
                )
        return post_date
    except Exception as e:
        utils.logger.warning(f"[store.xhs.save_note_date_cache] Upsert skipped for {clean_id}: {e}")
        return post_date


async def update_xhs_note(note_item: Dict):
    """
    Update Xiaohongshu note
    Args:
        note_item:

    Returns:

    """
    note_id = note_item.get("note_id")
    user_info = note_item.get("user", {})
    interact_info = note_item.get("interact_info", {})

    from tools.data_filter import should_skip_item
    skip, reason = should_skip_item(note_item, user_info=user_info, platform="xhs")
    if skip:
        utils.logger.info(f"[store.xhs.update_xhs_note] Skipping note {note_id}: {reason}")
        return

    image_list: List[Dict] = note_item.get("image_list") or []
    tag_list: List[Dict] = note_item.get("tag_list") or []

    for img in image_list:
        if img.get('url_default') != '':
            img.update({'url': img.get('url_default')})

    video_url = ','.join(get_video_url_arr(note_item))

    local_db_item = {
        "note_id": note_item.get("note_id"),  # Note ID
        "type": note_item.get("type"),  # Note type
        "title": note_item.get("title") or note_item.get("desc", "")[:255],  # Note title
        "desc": note_item.get("desc", ""),  # Note description
        "video_url": video_url,  # Note video url
        "time": note_item.get("time"),  # Note publish time
        "last_update_time": note_item.get("last_update_time", 0),  # Note last update time
        "user_id": user_info.get("user_id"),  # User ID
        "nickname": user_info.get("nickname"),  # User nickname
        "avatar": user_info.get("avatar"),  # User avatar
        "liked_count": interact_info.get("liked_count"),  # Like count
        "collected_count": interact_info.get("collected_count"),  # Collection count
        "comment_count": interact_info.get("comment_count"),  # Comment count
        "share_count": interact_info.get("share_count"),  # Share count
        "ip_location": note_item.get("ip_location", ""),  # IP location
        "image_list": ','.join([img.get('url', '') for img in image_list]),  # Image URLs
        "tag_list": ','.join([tag.get('name', '') for tag in tag_list if tag.get('type') == 'topic']),  # Tags
        "last_modify_ts": utils.get_current_timestamp(),  # Last modification timestamp (Generated by MediaCrawler, mainly used to record the latest update time of a record in DB storage)
        "note_url": f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token={note_item.get('xsec_token')}&xsec_source=pc_search",  # Note URL
        "source_keyword": source_keyword_var.get(),  # Search keyword
        "user_fans_count": str(user_info.get("fans_count", "0")),  # User fans count
        "xsec_token": note_item.get("xsec_token"),  # xsec_token
        "comments": note_item.get("comments", ""),  # Comments list text
        "quality_tag": "normal",
        "quality_reason": "",
        "real_user_voice_times": str(note_item.get("real_user_voice_times", "") or ""),
        "real_user_voice_comments": str(note_item.get("real_user_voice_comments", "") or ""),
        "creator_is_insurance_sales": int(note_item.get("creator_is_insurance_sales", -1) if note_item.get("creator_is_insurance_sales") is not None else -1),
        "creator_insurance_reason": str(note_item.get("creator_insurance_reason", "") or ""),
        "insurance_type": str(note_item.get("insurance_type", "") or ""),
        "collect_source": str(getattr(config, "COLLECT_SOURCE", "") or ""),
    }
    if getattr(config, "ENABLE_PEER_FILTER", True):
        try:
            from tools.data_filter import classify_note_quality
            q_tag, q_reason = classify_note_quality(note_item, user_info=user_info, platform="xhs")
            local_db_item["quality_tag"] = q_tag
            local_db_item["quality_reason"] = q_reason
        except Exception as e:
            utils.logger.warning(f"[store.xhs.update_xhs_note] classify_note_quality failed for {note_id}: {e}")
    if local_db_item["creator_is_insurance_sales"] == 1:
        local_db_item["quality_tag"] = "peer_marketing"
        ins_r = local_db_item["creator_insurance_reason"] or "识别为保险销售人员"
        local_db_item["quality_reason"] = f"[保险销售识别] {ins_r}"
    utils.logger.info(f"[store.xhs.update_xhs_note] xhs note: {local_db_item}")
    await XhsStoreFactory.create_store().store_content(local_db_item)


def _build_comment_db_item(note_id: str, comment_item: Dict) -> Dict:
    """Convert raw XHS comment dict to flat DB/storage dict."""
    user_info = comment_item.get("user_info", {}) or {}
    comment_id = comment_item.get("id")
    comment_pictures = [item.get("url_default", "") for item in (comment_item.get("pictures") or [])]
    target_comment = comment_item.get("target_comment", {}) or {}
    return {
        "comment_id": comment_id,
        "create_time": comment_item.get("create_time"),
        "ip_location": (
            comment_item.get("ip_location")
            or user_info.get("ipLocation")
            or user_info.get("ip_location")
            or ""
        ),
        "note_id": note_id,
        "content": comment_item.get("content"),
        "user_id": user_info.get("user_id"),
        "nickname": user_info.get("nickname"),
        "avatar": user_info.get("image"),
        "sub_comment_count": comment_item.get("sub_comment_count", 0),
        "pictures": ",".join(comment_pictures),
        "parent_comment_id": target_comment.get("id", 0),
        "last_modify_ts": utils.get_current_timestamp(),
        "like_count": comment_item.get("like_count", 0),
    }


async def batch_update_xhs_note_comments(note_id: str, comments: List[Dict], is_sub_comment: bool = False):
    """
    Batch update Xiaohongshu note comments
    Args:
        note_id: Note ID
        comments: Comment list
        is_sub_comment: Whether this batch is sub-comments
    Returns:

    """
    if not comments or not note_id:
        return

    store = XhsStoreFactory.create_store()
    db_items = [_build_comment_db_item(note_id, comment_item) for comment_item in comments if comment_item]
    for item in db_items:
        utils.logger.info(f"[store.xhs.update_xhs_note_comment] xhs note comment:{item}")
    if isinstance(store, XhsDbStoreImplement):
        await store.store_comments_batch(db_items)
    else:
        for item in db_items:
            await store.store_comment(item)

    # Only aggregate top root comments to comments field in xhs_note table
    if not is_sub_comment:
        comment_lines = []
        for idx, c in enumerate(comments[:20], 1):
            u_info = c.get("user_info", {}) or {}
            nickname = u_info.get("nickname") or "未知用户"
            content = c.get("content") or ""
            c_ip = (c.get("ip_location") or u_info.get("ipLocation") or u_info.get("ip_location") or "").strip()
            c_time = c.get("create_time")
            time_str = ""
            if c_time:
                try:
                    ts = int(c_time)
                    if ts > 100000000000:
                        ts = ts / 1000
                    time_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
                except Exception:
                    time_str = str(c_time)
            meta_parts = []
            if time_str:
                meta_parts.append(time_str)
            if c_ip:
                meta_parts.append(f"IP:{c_ip}")
            if meta_parts:
                comment_lines.append(f"{idx}. [{' | '.join(meta_parts)}] {nickname}: {content}")
            else:
                comment_lines.append(f"{idx}. {nickname}: {content}")
        if comment_lines:
            comments_text = "\n".join(comment_lines)
            await store.update_note_comments_only(note_id, comments_text)


async def update_xhs_note_comment(note_id: str, comment_item: Dict):
    """
    Update Xiaohongshu note comment
    Args:
        note_id:
        comment_item:

    Returns:

    """
    local_db_item = _build_comment_db_item(note_id, comment_item)
    utils.logger.info(f"[store.xhs.update_xhs_note_comment] xhs note comment:{local_db_item}")
    await XhsStoreFactory.create_store().store_comment(local_db_item)


async def save_creator(user_id: str, creator: Dict):
    """
    Save Xiaohongshu creator
    Args:
        user_id:
        creator:

    Returns:

    """
    user_info = creator.get('basicInfo', {})

    follows = 0
    fans = 0
    interaction = 0
    for i in (creator.get('interactions') or []):
        if i.get('type') == 'follows':
            follows = i.get('count')
        elif i.get('type') == 'fans':
            fans = i.get('count')
        elif i.get('type') == 'interaction':
            interaction = i.get('count')

    def get_gender(gender):
        if gender == 1:
            return 'Female'
        elif gender == 0:
            return 'Male'
        else:
            return None

    local_db_item = {
        'user_id': user_id,  # User ID
        'nickname': user_info.get('nickname'),  # Nickname
        'gender': get_gender(user_info.get('gender')),  # Gender
        'avatar': user_info.get('images'),  # Avatar
        'desc': user_info.get('desc'),  # Personal description
        'ip_location': user_info.get('ipLocation'),  # IP location
        'follows': follows,  # Following count
        'fans': fans,  # Fans count
        'interaction': interaction,  # Interaction count
        'tag_list': json.dumps({tag.get('tagType'): tag.get('name')
                                for tag in (creator.get('tags') or [])}, ensure_ascii=False),  # Tags
        "last_modify_ts": utils.get_current_timestamp(),  # Last modification timestamp (Generated by MediaCrawler, mainly used to record the latest update time of a record in DB storage)
    }
    utils.logger.info(f"[store.xhs.save_creator] creator:{local_db_item}")
    await XhsStoreFactory.create_store().store_creator(local_db_item)


async def get_cached_creator_insurance_profile(user_id: str) -> Optional[Dict[str, Any]]:
    """Fetch cached creator insurance-sales record & homepage recent titles from SQLite."""
    if not user_id:
        return None
    try:
        from database.db_session import get_session
        from database.models import XhsCreator
        from sqlalchemy import select
        async with get_session() as session:
            if session:
                res = await session.execute(
                    select(
                        XhsCreator.nickname,
                        XhsCreator.desc,
                        XhsCreator.is_insurance_sales,
                        XhsCreator.insurance_sales_reason,
                        XhsCreator.insurance_sales_source,
                        XhsCreator.insurance_checked_ts,
                        XhsCreator.recent_note_titles,
                    ).where(XhsCreator.user_id == str(user_id)).limit(1)
                )
                row = res.first()
                if row is not None:
                    return {
                        "user_id": str(user_id),
                        "nickname": row[0] or "",
                        "desc": row[1] or "",
                        "is_insurance_sales": -1 if row[2] is None else int(row[2]),
                        "insurance_sales_reason": row[3] or "",
                        "insurance_sales_source": row[4] or "",
                        "insurance_checked_ts": int(row[5] or 0),
                        "recent_note_titles": row[6] or "",
                    }
    except Exception as e:
        utils.logger.warning(f"[store.xhs.get_cached_creator_insurance_profile] Query failed for {user_id}: {e}")
    return None


async def save_creator_insurance_profile(
    user_id: str,
    nickname: str = "",
    bio_desc: str = "",
    recent_titles: Optional[List[str]] = None,
    is_insurance_sales: int = -1,
    reason: str = "",
    source: str = "",
    checked_ts: Optional[int] = None,
) -> None:
    """Upsert creator homepage metadata and insurance-sales verdict into xhs_creator."""
    if not user_id:
        return
    try:
        from database.db_session import get_session
        from database.models import XhsCreator
        from sqlalchemy import select
        now_ms = int(checked_ts or utils.get_current_timestamp())
        titles_json = json.dumps(recent_titles or [], ensure_ascii=False)
        async with get_session() as session:
            if not session:
                return
            res = await session.execute(
                select(XhsCreator).where(XhsCreator.user_id == str(user_id)).limit(1)
            )
            existing = res.scalar_one_or_none()
            if existing:
                if nickname:
                    existing.nickname = nickname
                if bio_desc:
                    existing.desc = bio_desc
                if recent_titles is not None:
                    existing.recent_note_titles = titles_json
                if is_insurance_sales in (0, 1) or existing.is_insurance_sales is None:
                    existing.is_insurance_sales = int(is_insurance_sales)
                if reason:
                    existing.insurance_sales_reason = reason
                if source:
                    existing.insurance_sales_source = source
                if is_insurance_sales in (0, 1) or existing.is_insurance_sales not in (0, 1):
                    existing.insurance_checked_ts = now_ms
                existing.last_modify_ts = now_ms
            else:
                session.add(XhsCreator(
                    user_id=str(user_id),
                    nickname=nickname or "",
                    desc=bio_desc or "",
                    add_ts=now_ms,
                    last_modify_ts=now_ms,
                    is_insurance_sales=int(is_insurance_sales),
                    insurance_sales_reason=reason or "",
                    insurance_sales_source=source or "",
                    insurance_checked_ts=now_ms,
                    recent_note_titles=titles_json,
                ))
            await session.commit()
    except Exception as e:
        utils.logger.warning(f"[store.xhs.save_creator_insurance_profile] Failed for {user_id}: {e}")


async def update_xhs_note_image(note_id, pic_content, extension_file_name):
    """
    Update Xiaohongshu note image
    Args:
        note_id:
        pic_content:
        extension_file_name:

    Returns:

    """

    await XiaoHongShuImage().store_image({"notice_id": note_id, "pic_content": pic_content, "extension_file_name": extension_file_name})


async def update_xhs_note_video(note_id, video_content, extension_file_name):
    """
    Update Xiaohongshu note video
    Args:
        note_id:
        video_content:
        extension_file_name:

    Returns:

    """

    await XiaoHongShuVideo().store_video({"notice_id": note_id, "video_content": video_content, "extension_file_name": extension_file_name})
