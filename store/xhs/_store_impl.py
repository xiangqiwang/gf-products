# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/store/xhs/_store_impl.py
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

# @Author  : persist1@126.com
# @Time    : 2025/9/5 19:34
# @Desc    : Xiaohongshu storage implementation class
import json
import os
import re
from datetime import datetime
from typing import List, Dict, Any

from sqlalchemy import select, update, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from base.base_crawler import AbstractStore
from database.db_session import get_session
from database.models import XhsNote, XhsNoteComment, XhsCreator

from tools.async_file_writer import AsyncFileWriter
from tools.time_util import get_current_timestamp
from var import crawler_type_var
from database.mongodb_store_base import MongoDBStoreBase
from tools import utils
from store.excel_store_base import ExcelStoreBase


def _safe_str(val: Any, default: str = "") -> str:
    return default if val is None else str(val)


def _serialize_json_or_str(val: Any) -> str:
    if val is None:
        return "[]"
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False)


def _merge_numbered_comment_lines(existing_text: str, new_text: str, max_lines: int = 50) -> str:
    """Merge numbered comment lines without duplicates, preserving order up to max_lines."""
    merged: List[str] = []
    seen = set()
    for block in (existing_text, new_text):
        for raw_line in str(block or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            body = re.sub(r"^\d+\.\s*", "", line).strip()
            if not body or body in seen:
                continue
            seen.add(body)
            merged.append(body)
            if len(merged) >= max_lines:
                break
        if len(merged) >= max_lines:
            break
    return "\n".join(f"{idx}. {body}" for idx, body in enumerate(merged, 1))

class XhsCsvStoreImplement(AbstractStore):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.writer = AsyncFileWriter(platform="xhs", crawler_type=crawler_type_var.get())

    async def store_content(self, content_item: Dict):
        """
        store content data to csv file
        :param content_item:
        :return:
        """
        await self.writer.write_to_csv(item_type="contents", item=content_item)

    async def store_comment(self, comment_item: Dict):
        """
        store comment data to csv file
        :param comment_item:
        :return:
        """
        await self.writer.write_to_csv(item_type="comments", item=comment_item)


    async def store_creator(self, creator_item: Dict):
        pass

    def flush(self):
        pass


class XhsJsonStoreImplement(AbstractStore):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.writer = AsyncFileWriter(platform="xhs", crawler_type=crawler_type_var.get())

    async def store_content(self, content_item: Dict):
        """
        store content data to json file
        :param content_item:
        :return:
        """
        await self.writer.write_single_item_to_json(item_type="contents", item=content_item)

    async def store_comment(self, comment_item: Dict):
        """
        store comment data to json file
        :param comment_item:
        :return:
        """
        await self.writer.write_single_item_to_json(item_type="comments", item=comment_item)

    async def store_creator(self, creator_item: Dict):
        pass

    def flush(self):
        """
        flush data to json file
        :return:
        """
        pass



class XhsJsonlStoreImplement(AbstractStore):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.writer = AsyncFileWriter(platform="xhs", crawler_type=crawler_type_var.get())

    async def store_content(self, content_item: Dict):
        await self.writer.write_to_jsonl(item_type="contents", item=content_item)

    async def store_comment(self, comment_item: Dict):
        await self.writer.write_to_jsonl(item_type="comments", item=comment_item)

    async def store_creator(self, creator_item: Dict):
        pass

    def flush(self):
        pass


class XhsDbStoreImplement(AbstractStore):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    async def store_content(self, content_item: Dict):
        note_id = content_item.get("note_id")
        if not note_id:
            return
        async with get_session() as session:
            if not session:
                return
            if await self.content_is_exist(session, note_id):
                await self.update_content(session, content_item)
            else:
                await self.add_content(session, content_item)

    async def add_content(self, session: AsyncSession, content_item: Dict):
        add_ts = int(get_current_timestamp())
        last_modify_ts = int(get_current_timestamp())
        note = XhsNote(
            user_id=content_item.get("user_id"),
            nickname=content_item.get("nickname"),
            avatar=content_item.get("avatar"),
            ip_location=content_item.get("ip_location"),
            add_ts=add_ts,
            last_modify_ts=last_modify_ts,
            note_id=content_item.get("note_id"),
            type=content_item.get("type"),
            title=content_item.get("title"),
            desc=content_item.get("desc"),
            video_url=content_item.get("video_url"),
            time=content_item.get("time"),
            last_update_time=content_item.get("last_update_time"),
            liked_count=_safe_str(content_item.get("liked_count")),
            collected_count=_safe_str(content_item.get("collected_count")),
            comment_count=_safe_str(content_item.get("comment_count")),
            share_count=_safe_str(content_item.get("share_count")),
            image_list=_serialize_json_or_str(content_item.get("image_list")),
            tag_list=_serialize_json_or_str(content_item.get("tag_list")),
            note_url=content_item.get("note_url"),
            source_keyword=content_item.get("source_keyword", ""),
            xsec_token=content_item.get("xsec_token", ""),
            user_fans_count=_safe_str(content_item.get("user_fans_count"), "0"),
            comments=content_item.get("comments", ""),
            quality_tag=content_item.get("quality_tag", "normal"),
            quality_reason=content_item.get("quality_reason", ""),
            real_user_voice_times=_safe_str(content_item.get("real_user_voice_times")),
            real_user_voice_comments=_safe_str(content_item.get("real_user_voice_comments")),
            creator_is_insurance_sales=int(content_item.get("creator_is_insurance_sales", -1) if content_item.get("creator_is_insurance_sales") is not None else -1),
            creator_insurance_reason=_safe_str(content_item.get("creator_insurance_reason")),
            insurance_type=_safe_str(content_item.get("insurance_type")),
            collect_source=_safe_str(content_item.get("collect_source")),
        )
        session.add(note)

    async def update_content(self, session: AsyncSession, content_item: Dict):
        note_id = content_item.get("note_id")
        last_modify_ts = int(get_current_timestamp())

        # Only prefix "[重复]" once a note has already been pushed (is_pushed == 1);
        # re-crawling an unpushed note must not prevent future push delivery.
        stmt_select = (
            select(XhsNote.title, XhsNote.is_pushed, XhsNote.collect_source)
            .where(XhsNote.note_id == note_id)
            .order_by(XhsNote.is_pushed.desc(), XhsNote.id.asc())
            .limit(1)
        )
        res = await session.execute(stmt_select)
        row = res.first()
        existing_title = (row[0] or "") if row else ""
        existing_is_pushed = row[1] if row else 0
        existing_source = (row[2] or "") if row else ""

        raw_title = content_item.get("title") or existing_title or ""
        if existing_is_pushed == 1:
            base_title = existing_title or raw_title
            title = base_title if base_title.startswith("[重复]") else f"[重复] {base_title}"
        else:
            title = raw_title if raw_title else existing_title

        update_data: Dict[str, Any] = {
            "title": title,
            "last_modify_ts": last_modify_ts,
            "liked_count": _safe_str(content_item.get("liked_count")),
            "collected_count": _safe_str(content_item.get("collected_count")),
            "comment_count": _safe_str(content_item.get("comment_count")),
            "share_count": _safe_str(content_item.get("share_count")),
            "last_update_time": content_item.get("last_update_time"),
        }
        if content_item.get("desc"):
            update_data["desc"] = content_item.get("desc")
        if content_item.get("quality_tag"):
            update_data["quality_tag"] = content_item.get("quality_tag")
        if content_item.get("quality_reason") is not None:
            update_data["quality_reason"] = _safe_str(content_item.get("quality_reason"))
        if content_item.get("creator_is_insurance_sales") in (0, 1):
            update_data["creator_is_insurance_sales"] = int(content_item["creator_is_insurance_sales"])
        if content_item.get("creator_insurance_reason"):
            update_data["creator_insurance_reason"] = _safe_str(content_item.get("creator_insurance_reason"))
        if content_item.get("insurance_type"):
            update_data["insurance_type"] = _safe_str(content_item.get("insurance_type"))
        if content_item.get("source_keyword"):
            update_data["source_keyword"] = content_item.get("source_keyword")
        if content_item.get("real_user_voice_times"):
            update_data["real_user_voice_times"] = _safe_str(content_item.get("real_user_voice_times"))
        if content_item.get("real_user_voice_comments"):
            update_data["real_user_voice_comments"] = _safe_str(content_item.get("real_user_voice_comments"))
        if content_item.get("collect_source") and not existing_source:
            # 首次来源锁定：采集中心先入库的帖子，后续被监控重新采到时仍是 collection，
            # 否则下一轮监控就会把它当成自己的新增数据发邮件，隔离等于没做。
            update_data["collect_source"] = _safe_str(content_item.get("collect_source"))

        stmt = update(XhsNote).where(XhsNote.note_id == note_id).values(**update_data)
        await session.execute(stmt)

    async def update_note_comments_only(self, note_id: str, comments_text: str):
        last_modify_ts = int(get_current_timestamp())
        async with get_session() as session:
            if not session:
                return
            existing_res = await session.execute(
                select(XhsNote.comments).where(XhsNote.note_id == note_id).limit(1)
            )
            existing_text = existing_res.scalar() or ""
            merged_text = _merge_numbered_comment_lines(existing_text, comments_text)
            stmt = update(XhsNote).where(XhsNote.note_id == note_id).values(
                comments=merged_text,
                last_modify_ts=last_modify_ts,
            )
            await session.execute(stmt)


    async def content_is_exist(self, session: AsyncSession, note_id: str) -> bool:
        stmt = select(XhsNote).where(XhsNote.note_id == note_id)
        result = await session.execute(stmt)
        return result.first() is not None

    async def store_comments_batch(self, comment_items: List[Dict]):
        if not comment_items:
            return
        deduped_items: List[Dict] = []
        seen_cids = set()
        for item in comment_items:
            cid = item.get("comment_id") if item else None
            if not cid or cid in seen_cids:
                continue
            seen_cids.add(cid)
            deduped_items.append(item)
        if not deduped_items:
            return
        async with get_session() as session:
            if not session:
                return
            cids = [item["comment_id"] for item in deduped_items]
            existing_cids = set()
            for idx in range(0, len(cids), 400):
                chunk = cids[idx : idx + 400]
                res = await session.execute(
                    select(XhsNoteComment.comment_id).where(XhsNoteComment.comment_id.in_(chunk))
                )
                existing_cids.update(r[0] for r in res.all() if r[0])
            for item in deduped_items:
                if item["comment_id"] in existing_cids:
                    await self.update_comment(session, item)
                else:
                    await self.add_comment(session, item)

    async def store_comment(self, comment_item: Dict):
        if not comment_item:
            return
        async with get_session() as session:
            if not session:
                return
            comment_id = comment_item.get("comment_id")
            if not comment_id:
                return
            if await self.comment_is_exist(session, comment_id):
                await self.update_comment(session, comment_item)
            else:
                await self.add_comment(session, comment_item)

    async def add_comment(self, session: AsyncSession, comment_item: Dict):
        add_ts = int(get_current_timestamp())
        last_modify_ts = int(get_current_timestamp())
        comment = XhsNoteComment(
            user_id=comment_item.get("user_id"),
            nickname=comment_item.get("nickname"),
            avatar=comment_item.get("avatar"),
            ip_location=comment_item.get("ip_location"),
            add_ts=add_ts,
            last_modify_ts=last_modify_ts,
            comment_id=comment_item.get("comment_id"),
            create_time=comment_item.get("create_time"),
            note_id=comment_item.get("note_id"),
            content=comment_item.get("content"),
            sub_comment_count=int(comment_item.get("sub_comment_count", 0) or 0),
            pictures=_serialize_json_or_str(comment_item.get("pictures")),
            parent_comment_id=_safe_str(comment_item.get("parent_comment_id")),
            like_count=_safe_str(comment_item.get("like_count"), "0"),
        )
        session.add(comment)

    async def update_comment(self, session: AsyncSession, comment_item: Dict):
        comment_id = comment_item.get("comment_id")
        last_modify_ts = int(get_current_timestamp())
        update_data = {
            "last_modify_ts": last_modify_ts,
            "like_count": _safe_str(comment_item.get("like_count"), "0"),
            "sub_comment_count": int(comment_item.get("sub_comment_count", 0) or 0),
        }
        stmt = update(XhsNoteComment).where(XhsNoteComment.comment_id == comment_id).values(**update_data)
        await session.execute(stmt)

    async def comment_is_exist(self, session: AsyncSession, comment_id: str) -> bool:
        stmt = select(XhsNoteComment).where(XhsNoteComment.comment_id == comment_id)
        result = await session.execute(stmt)
        return result.first() is not None

    async def store_creator(self, creator_item: Dict):
        user_id = creator_item.get("user_id")
        if not user_id:
            return
        async with get_session() as session:
            if not session:
                return
            if await self.creator_is_exist(session, user_id):
                await self.update_creator(session, creator_item)
            else:
                await self.add_creator(session, creator_item)

    async def add_creator(self, session: AsyncSession, creator_item: Dict):
        add_ts = int(get_current_timestamp())
        last_modify_ts = int(get_current_timestamp())
        creator = XhsCreator(
            user_id=creator_item.get("user_id"),
            nickname=creator_item.get("nickname"),
            avatar=creator_item.get("avatar"),
            ip_location=creator_item.get("ip_location"),
            add_ts=add_ts,
            last_modify_ts=last_modify_ts,
            desc=creator_item.get("desc"),
            gender=creator_item.get("gender"),
            follows=_safe_str(creator_item.get("follows")),
            fans=_safe_str(creator_item.get("fans")),
            interaction=_safe_str(creator_item.get("interaction")),
            tag_list=_serialize_json_or_str(creator_item.get("tag_list")),
            is_insurance_sales=int(creator_item.get("is_insurance_sales", -1) if creator_item.get("is_insurance_sales") is not None else -1),
            insurance_sales_reason=_safe_str(creator_item.get("insurance_sales_reason")),
            insurance_sales_source=_safe_str(creator_item.get("insurance_sales_source")),
            insurance_checked_ts=int(creator_item.get("insurance_checked_ts", 0) or 0),
            recent_note_titles=_safe_str(creator_item.get("recent_note_titles")),
        )
        session.add(creator)

    async def update_creator(self, session: AsyncSession, creator_item: Dict):
        user_id = creator_item.get("user_id")
        last_modify_ts = int(get_current_timestamp())
        update_data = {
            "last_modify_ts": last_modify_ts,
            "nickname": creator_item.get("nickname"),
            "avatar": creator_item.get("avatar"),
            "desc": creator_item.get("desc"),
            "follows": _safe_str(creator_item.get("follows")),
            "fans": _safe_str(creator_item.get("fans")),
            "interaction": _safe_str(creator_item.get("interaction")),
            "tag_list": _serialize_json_or_str(creator_item.get("tag_list")),
        }
        if "is_insurance_sales" in creator_item and creator_item["is_insurance_sales"] is not None:
            update_data["is_insurance_sales"] = int(creator_item["is_insurance_sales"])
        if "insurance_sales_reason" in creator_item:
            update_data["insurance_sales_reason"] = str(creator_item.get("insurance_sales_reason") or "")
        if "insurance_sales_source" in creator_item:
            update_data["insurance_sales_source"] = str(creator_item.get("insurance_sales_source") or "")
        if "insurance_checked_ts" in creator_item:
            update_data["insurance_checked_ts"] = int(creator_item.get("insurance_checked_ts") or 0)
        if "recent_note_titles" in creator_item:
            update_data["recent_note_titles"] = str(creator_item.get("recent_note_titles") or "")
        stmt = update(XhsCreator).where(XhsCreator.user_id == user_id).values(**update_data)
        await session.execute(stmt)

    async def creator_is_exist(self, session: AsyncSession, user_id: str) -> bool:
        stmt = select(XhsCreator).where(XhsCreator.user_id == user_id)
        result = await session.execute(stmt)
        return result.first() is not None

    async def get_all_content(self) -> List[Dict]:
        async with get_session() as session:
            if not session:
                return []
            stmt = select(XhsNote)
            result = await session.execute(stmt)
            return [item.__dict__ for item in result.scalars().all()]

    async def get_all_comments(self) -> List[Dict]:
        async with get_session() as session:
            if not session:
                return []
            stmt = select(XhsNoteComment)
            result = await session.execute(stmt)
            return [item.__dict__ for item in result.scalars().all()]


class XhsSqliteStoreImplement(XhsDbStoreImplement):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)


class XhsMongoStoreImplement(AbstractStore):
    """Xiaohongshu MongoDB storage implementation"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.mongo_store = MongoDBStoreBase(collection_prefix="xhs")

    async def store_content(self, content_item: Dict):
        """
        Store note content to MongoDB
        Args:
            content_item: Note content data
        """
        note_id = content_item.get("note_id")
        if not note_id:
            return

        await self.mongo_store.save_or_update(
            collection_suffix="contents",
            query={"note_id": note_id},
            data=content_item
        )
        utils.logger.info(f"[XhsMongoStoreImplement.store_content] Saved note {note_id} to MongoDB")

    async def store_comment(self, comment_item: Dict):
        """
        Store comment to MongoDB
        Args:
            comment_item: Comment data
        """
        comment_id = comment_item.get("comment_id")
        if not comment_id:
            return

        await self.mongo_store.save_or_update(
            collection_suffix="comments",
            query={"comment_id": comment_id},
            data=comment_item
        )
        utils.logger.info(f"[XhsMongoStoreImplement.store_comment] Saved comment {comment_id} to MongoDB")

    async def store_creator(self, creator_item: Dict):
        """
        Store creator information to MongoDB
        Args:
            creator_item: Creator data
        """
        user_id = creator_item.get("user_id")
        if not user_id:
            return

        await self.mongo_store.save_or_update(
            collection_suffix="creators",
            query={"user_id": user_id},
            data=creator_item
        )
        utils.logger.info(f"[XhsMongoStoreImplement.store_creator] Saved creator {user_id} to MongoDB")

    async def update_note_comments_only(self, note_id: str, comments_text: str):
        await self.mongo_store.save_or_update(
            collection_suffix="contents",
            query={"note_id": note_id},
            data={"comments": comments_text}
        )
        utils.logger.info(f"[XhsMongoStoreImplement.update_note_comments_only] Saved comments for note {note_id} to MongoDB")



class XhsExcelStoreImplement:
    """Xiaohongshu Excel storage implementation - Global singleton"""

    def __new__(cls, *args, **kwargs):
        from store.excel_store_base import ExcelStoreBase
        return ExcelStoreBase.get_instance(
            platform="xhs",
            crawler_type=crawler_type_var.get()
        )
