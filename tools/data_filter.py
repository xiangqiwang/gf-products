# -*- coding: utf-8 -*-
import re
import os
import pathlib
import datetime
import sqlite3
from typing import Dict, Any, Tuple
import config


def is_verified_user(user_info: Dict[str, Any], platform: str = "") -> bool:
    """
    Check if a user is a verified account (Blue V, Red V, Gold V, Official Badge, Organization, Enterprise, etc.)
    across social media platforms.
    """
    if not isinstance(user_info, dict):
        return False

    # 1. Weibo
    if user_info.get("verified", False):
        return True
    vtype_wb = user_info.get("verified_type", -1)
    if vtype_wb not in (None, -1, "", False):
        # Weibo normal users may carry verified_type = -1 or None; 0 is yellow V, >0 is org/gold V
        if platform in ("weibo", "wb", "") or vtype_wb != 0:
            return True
    if (user_info.get("verified_type_ext") or 0) > 0:
        return True

    # 2. Xiaohongshu (XHS)
    if user_info.get("red_official_verify_type") not in (None, 0, ""):
        return True
    if user_info.get("official_verify_name") or user_info.get("official_verify_type") not in (None, 0, -1, ""):
        return True
    if user_info.get("red_official_verify_show_icon") is True:
        return True
    if user_info.get("official_verified") is True:
        return True

    # 3. Douyin
    if user_info.get("custom_verify") or user_info.get("enterprise_verify_reason"):
        return True
    if user_info.get("verification_type") not in (None, -1, 0, ""):
        return True

    # 4. Kuaishou
    if user_info.get("is_verified") is True or user_info.get("verified_detail"):
        return True
    if user_info.get("vtype") not in (None, 0, -1, ""):
        return True

    # 5. Bilibili
    official = user_info.get("official") or {}
    if isinstance(official, dict):
        if (official.get("role") or 0) > 0 or official.get("type", -1) in (0, 1) or official.get("title"):
            return True
    if user_info.get("official_verify"):
        return True

    # 6. Tieba
    if user_info.get("is_official") in (1, True) or user_info.get("verify"):
        return True

    # 7. Zhihu
    if user_info.get("is_org") is True or user_info.get("user_type") == "organization":
        return True
    if user_info.get("badge") or user_info.get("badge_v2") or user_info.get("is_advertiser"):
        return True

    return False


def clean_text_string(text: str) -> str:
    """
    Remove HTML tags (<...>), HTML entities (&nbsp;, &gt;, etc.), and redundant whitespaces.
    """
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)
    # Remove HTML tags
    text = re.sub(r"<.*?>", "", text)
    # Remove HTML entities
    text = re.sub(r"&[a-zA-Z0-9#]+;", " ", text)
    # Normalize whitespaces
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def get_item_title_and_content(item: Any, platform: str = "") -> Tuple[str, str]:
    """
    Extract individual cleaned (title, content) for any note/post/video item.
    """
    if item is None:
        return "", ""

    if hasattr(item, "model_dump"):
        item_dict = item.model_dump()
    elif isinstance(item, dict):
        item_dict = item
    else:
        return "", ""

    title = ""
    content = ""

    # Platform specific field extraction
    if platform in ("weibo", "wb"):
        mblog = item_dict.get("mblog", item_dict)
        long_text = mblog.get("longText")
        if isinstance(long_text, dict) and long_text.get("longTextContent"):
            content = long_text.get("longTextContent")
        else:
            content = mblog.get("text_raw") or mblog.get("raw_text") or mblog.get("text") or item_dict.get("content") or ""
        title = mblog.get("title") or item_dict.get("title") or ""

    elif platform in ("xhs", "xiaohongshu"):
        title = item_dict.get("title") or item_dict.get("display_title") or ""
        content = item_dict.get("desc") or item_dict.get("content") or ""

    elif platform in ("douyin", "dy"):
        title = item_dict.get("title") or ""
        content = item_dict.get("desc") or item_dict.get("content") or ""

    elif platform in ("kuaishou", "ks"):
        photo = item_dict.get("photo", item_dict)
        title = photo.get("caption") or photo.get("title") or item_dict.get("title") or ""
        content = photo.get("work_description") or photo.get("desc") or item_dict.get("desc") or item_dict.get("content") or ""

    elif platform in ("bilibili", "bili"):
        view = item_dict.get("View", item_dict)
        title = view.get("title") or item_dict.get("title") or ""
        content = view.get("desc") or view.get("description") or item_dict.get("desc") or item_dict.get("content") or ""

    elif platform == "tieba":
        title = item_dict.get("title") or ""
        content = item_dict.get("content") or item_dict.get("abstract") or item_dict.get("desc") or ""

    elif platform == "zhihu":
        question = item_dict.get("question") or {}
        if isinstance(question, dict):
            title = question.get("title") or ""
        if not title:
            title = item_dict.get("title") or ""
        content = item_dict.get("content") or item_dict.get("excerpt") or item_dict.get("content_text") or item_dict.get("desc") or ""

    else:
        # Generic fallback
        title = item_dict.get("title") or ""
        content = item_dict.get("desc") or item_dict.get("content") or item_dict.get("text") or item_dict.get("caption") or ""

    return clean_text_string(title), clean_text_string(content)


def get_item_nickname(item: Any, user_info: Dict[str, Any] = None, platform: str = "") -> str:
    """
    Extract author nickname from user_info and/or item dictionary across all platforms.
    """
    if hasattr(item, "model_dump"):
        item_dict = item.model_dump()
    elif isinstance(item, dict):
        item_dict = item
    else:
        item_dict = {}

    if not isinstance(user_info, dict):
        user_info = {}

    nickname = ""

    # 1. Platform specific user_info lookups
    if platform in ("weibo", "wb"):
        mblog_user = item_dict.get("mblog", {}).get("user", {}) if isinstance(item_dict.get("mblog"), dict) else {}
        nickname = (
            user_info.get("screen_name")
            or user_info.get("name")
            or user_info.get("nickname")
            or mblog_user.get("screen_name")
            or mblog_user.get("name")
            or item_dict.get("nickname")
            or item_dict.get("user_name")
            or ""
        )
    elif platform in ("xhs", "xiaohongshu"):
        user_obj = item_dict.get("user") or item_dict.get("author") or {}
        if not isinstance(user_obj, dict):
            user_obj = {}
        nickname = (
            user_info.get("nickname")
            or user_info.get("name")
            or user_obj.get("nickname")
            or user_obj.get("name")
            or item_dict.get("nickname")
            or item_dict.get("user_name")
            or ""
        )
    elif platform in ("douyin", "dy"):
        author_obj = item_dict.get("author") or item_dict.get("user") or {}
        if not isinstance(author_obj, dict):
            author_obj = {}
        nickname = (
            user_info.get("nickname")
            or user_info.get("user_name")
            or author_obj.get("nickname")
            or author_obj.get("user_name")
            or item_dict.get("nickname")
            or item_dict.get("user_name")
            or ""
        )
    elif platform in ("kuaishou", "ks"):
        author_obj = item_dict.get("author") or item_dict.get("user") or {}
        if not isinstance(author_obj, dict):
            author_obj = {}
        nickname = (
            user_info.get("name")
            or user_info.get("user_name")
            or user_info.get("nickname")
            or author_obj.get("name")
            or author_obj.get("user_name")
            or item_dict.get("nickname")
            or ""
        )
    elif platform in ("bilibili", "bili"):
        owner_obj = item_dict.get("View", {}).get("owner", {}) if isinstance(item_dict.get("View"), dict) else {}
        nickname = (
            user_info.get("name")
            or user_info.get("uname")
            or user_info.get("nickname")
            or owner_obj.get("name")
            or item_dict.get("nickname")
            or ""
        )
    elif platform == "tieba":
        nickname = (
            user_info.get("nickname")
            or user_info.get("user_nickname")
            or user_info.get("name")
            or item_dict.get("user_nickname")
            or item_dict.get("nickname")
            or ""
        )
    elif platform == "zhihu":
        author_obj = item_dict.get("author") or {}
        if not isinstance(author_obj, dict):
            author_obj = {}
        nickname = (
            user_info.get("name")
            or user_info.get("user_nickname")
            or user_info.get("user_name")
            or author_obj.get("name")
            or author_obj.get("user_nickname")
            or item_dict.get("user_nickname")
            or item_dict.get("nickname")
            or ""
        )
    else:
        # Generic lookup
        user_obj = item_dict.get("user") or item_dict.get("author") or item_dict.get("owner") or {}
        if not isinstance(user_obj, dict):
            user_obj = {}
        nickname = (
            user_info.get("nickname")
            or user_info.get("screen_name")
            or user_info.get("name")
            or user_info.get("user_name")
            or user_info.get("uname")
            or user_obj.get("nickname")
            or user_obj.get("screen_name")
            or user_obj.get("name")
            or user_obj.get("uname")
            or item_dict.get("nickname")
            or item_dict.get("user_nickname")
            or item_dict.get("user_name")
            or ""
        )

    return clean_text_string(str(nickname))


def parse_exclude_keywords(raw_keywords: str) -> list:
    """
    Parse exclude keywords string into a list of cleaned, non-empty keywords.
    Supports separators: comma (,, ，), semicolon (;,, ；), pipe (|), newline (\n), space.
    """
    if not raw_keywords or not isinstance(raw_keywords, str):
        return []
    tokens = re.split(r"[,，;；\|\n\r]+", raw_keywords)
    keywords = []
    for token in tokens:
        cleaned = token.strip()
        if cleaned:
            keywords.append(cleaned)
    return keywords


def check_exclude_keywords(
    item: Any, user_info: Dict[str, Any] = None, platform: str = "", extra_comments: Any = None
) -> Tuple[bool, str]:
    """
    Check if item contains any prohibited keyword in Title, Content, Author Nickname, Tags, or Comments.
    Returns:
        (is_excluded: bool, match_reason: str)
    """
    raw_exclude = getattr(config, "EXCLUDE_KEYWORDS", "") or getattr(config, "EXCLUDE_KEYWORD", "")
    if not raw_exclude:
        return False, ""

    exclude_list = parse_exclude_keywords(raw_exclude)
    if not exclude_list:
        return False, ""

    title, content = get_item_title_and_content(item, platform)
    nickname = get_item_nickname(item, user_info, platform)

    item_dict = item.model_dump() if hasattr(item, "model_dump") else (item if isinstance(item, dict) else {})
    tag_list = item_dict.get("tag_list") or item_dict.get("tags") or []
    tag_parts = []
    if isinstance(tag_list, list):
        for tag in tag_list:
            if isinstance(tag, dict):
                tag_parts.append(str(tag.get("name") or tag.get("tag_name") or ""))
            elif isinstance(tag, str):
                tag_parts.append(tag)
    elif isinstance(tag_list, str):
        tag_parts.append(tag_list)
    tags_lower = " ".join(tag_parts).lower()

    comments_data = item_dict.get("comments") or extra_comments or []
    comment_parts = []
    if isinstance(comments_data, str):
        comment_parts.append(clean_text_string(comments_data))
    elif isinstance(comments_data, list):
        for c in comments_data:
            if isinstance(c, dict):
                comment_parts.append(clean_text_string(c.get("content") or c.get("text") or c.get("message") or ""))
            elif isinstance(c, str):
                comment_parts.append(clean_text_string(c))
    comments_lower = " ".join(comment_parts).lower()

    title_lower = title.lower()
    content_lower = content.lower()
    nickname_lower = nickname.lower()

    for kw in exclude_list:
        kw_lower = kw.lower()
        if not kw_lower:
            continue

        if kw_lower in title_lower:
            return True, f"Exclude item containing prohibited keyword '{kw}' in title: '{title[:30]}'"
        if kw_lower in content_lower:
            return True, f"Exclude item containing prohibited keyword '{kw}' in content: '{content[:30]}'"
        if kw_lower in nickname_lower:
            return True, f"Exclude item containing prohibited keyword '{kw}' in nickname: '{nickname}'"
        if tags_lower and kw_lower in tags_lower:
            return True, f"Exclude item containing prohibited keyword '{kw}' in tags"
        if comments_lower and kw_lower in comments_lower:
            return True, f"Exclude item containing prohibited keyword '{kw}' in comments"

    return False, ""


def get_combined_text(item: Any, platform: str = "") -> str:
    """
    Extract and clean combined text (Title + Content/Desc) for any note/post/video item.
    For platforms with separate Title and Content, combine Title and Content into one text string.
    """
    clean_title, clean_content = get_item_title_and_content(item, platform)

    # Combine Title and Content if both are present and title is not already a substring of content
    if clean_title and clean_content:
        if clean_title in clean_content:
            combined = clean_content
        else:
            combined = f"{clean_title} {clean_content}"
    else:
        combined = clean_title or clean_content

    return combined.strip()


def parse_mandatory_keywords(raw_keywords: str) -> list:
    """
    Parse mandatory keywords string into a list of cleaned, non-empty keywords.
    Supports separators: comma (,, ，), semicolon (;,, ；), pipe (|), newline (\n), space.
    """
    if not raw_keywords or not isinstance(raw_keywords, str):
        return []
    tokens = re.split(r"[,，;；\|\n\r]+", raw_keywords)
    keywords = []
    for token in tokens:
        cleaned = token.strip()
        if cleaned:
            keywords.append(cleaned)
    return keywords


def check_main_mandatory_keyword(item: Any, platform: str = "", extra_comments: Any = None) -> bool:
    """
    Check if item contains MAIN_MANDATORY_KEYWORD across all visible text fields:
    title, summary, desc/content, tags, comments.
    When multiple keywords are provided (separated by commas/semicolons/etc.),
    uses OR logic: matching ANY of the keywords is considered compliant.
    Returns True if at least one mandatory keyword is found (or if MAIN_MANDATORY_KEYWORD is empty).
    Returns False if item fails to contain ANY of the mandatory keywords.
    """
    raw_kw = getattr(config, "MAIN_MANDATORY_KEYWORD", "")
    if not raw_kw or not isinstance(raw_kw, str):
        return True

    mandatory_list = parse_mandatory_keywords(raw_kw)
    if not mandatory_list:
        return True

    if item is None:
        return False

    if hasattr(item, "model_dump"):
        item_dict = item.model_dump()
    elif isinstance(item, dict):
        item_dict = item
    else:
        item_dict = {}

    all_visible_text = []

    # 1. Title & Desc/Content via get_combined_text
    combined_text = get_combined_text(item_dict, platform)
    if combined_text:
        all_visible_text.append(combined_text)

    # 2. Additional summary/abstract fields if any
    for key in ("summary", "abstract", "excerpt", "description"):
        val = item_dict.get(key)
        if val and isinstance(val, str):
            all_visible_text.append(clean_text_string(val))

    # 3. Tags / Topics
    tag_list = item_dict.get("tag_list") or item_dict.get("tags") or []
    if isinstance(tag_list, list):
        for tag in tag_list:
            if isinstance(tag, dict):
                all_visible_text.append(tag.get("name") or tag.get("tag_name") or "")
            elif isinstance(tag, str):
                all_visible_text.append(tag)

    # 4. Comments
    comments_data = item_dict.get("comments") or extra_comments or []
    if isinstance(comments_data, str):
        all_visible_text.append(clean_text_string(comments_data))
    elif isinstance(comments_data, list):
        for c in comments_data:
            if isinstance(c, dict):
                all_visible_text.append(clean_text_string(c.get("content") or c.get("text") or c.get("message") or ""))
                user_info = c.get("user_info") or c.get("user") or c.get("member") or {}
                if isinstance(user_info, dict):
                    all_visible_text.append(user_info.get("nickname") or user_info.get("name") or user_info.get("uname") or "")
            elif isinstance(c, str):
                all_visible_text.append(clean_text_string(c))

    full_searchable_string = " ".join(all_visible_text).lower()

    # OR logic: if ANY keyword is found, it satisfies the mandatory check
    for kw in mandatory_list:
        if kw.lower() in full_searchable_string:
            return True

    return False


def get_current_task_id() -> int:
    """
    Get active task ID from config or environment variable.
    """
    task_id = getattr(config, "CURRENT_TASK_ID", 0) or getattr(config, "TASK_ID", 0)
    if not task_id:
        env_tid = os.environ.get("CRAWLER_TASK_ID", "0")
        try:
            task_id = int(env_tid)
        except Exception:
            task_id = 0
    return task_id or 0


def extract_item_metadata(item: Any, user_info: Dict[str, Any] = None, platform: str = "") -> Dict[str, Any]:
    """
    Extract uniform metadata for recording filtered items.
    """
    if hasattr(item, "model_dump"):
        item_dict = item.model_dump()
    elif isinstance(item, dict):
        item_dict = item
    else:
        item_dict = {}

    title, content = get_item_title_and_content(item, platform)
    nickname = get_item_nickname(item, user_info, platform)

    note_id = ""
    user_id = ""
    note_url = ""
    create_time_str = ""

    if platform in ("weibo", "wb"):
        mblog = item_dict.get("mblog", item_dict) if isinstance(item_dict.get("mblog"), dict) else item_dict
        note_id = str(mblog.get("id") or mblog.get("mid") or mblog.get("mblogid") or item_dict.get("note_id") or "")
        user_id = str(mblog.get("user", {}).get("id") or (user_info.get("id") if user_info else "") or item_dict.get("user_id") or "")
        note_url = mblog.get("url") or item_dict.get("note_url") or (f"https://weibo.com/{user_id}/{note_id}" if user_id and note_id else "")
        create_time_str = str(mblog.get("created_at") or item_dict.get("create_time") or "")

    elif platform in ("xhs", "xiaohongshu"):
        note_id = str(item_dict.get("note_id") or item_dict.get("id") or "")
        user_id = str(item_dict.get("user", {}).get("user_id") or (user_info.get("user_id") if user_info else "") or item_dict.get("user_id") or "")
        note_url = item_dict.get("note_url") or (f"https://www.xiaohongshu.com/explore/{note_id}" if note_id else "")
        t = item_dict.get("time") or item_dict.get("create_time")
        if t:
            try:
                t_int = int(t)
                if t_int > 100000000000:
                    t_int = t_int // 1000
                create_time_str = datetime.datetime.fromtimestamp(t_int).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                create_time_str = str(t)

    elif platform in ("douyin", "dy"):
        note_id = str(item_dict.get("aweme_id") or item_dict.get("id") or "")
        user_id = str(item_dict.get("author", {}).get("uid") or (user_info.get("uid") if user_info else "") or item_dict.get("user_id") or "")
        note_url = item_dict.get("aweme_url") or (f"https://www.douyin.com/video/{note_id}" if note_id else "")
        t = item_dict.get("create_time")
        if t:
            try:
                t_int = int(t)
                if t_int > 100000000000:
                    t_int = t_int // 1000
                create_time_str = datetime.datetime.fromtimestamp(t_int).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                create_time_str = str(t)

    elif platform in ("kuaishou", "ks"):
        photo = item_dict.get("photo", item_dict) if isinstance(item_dict.get("photo"), dict) else item_dict
        note_id = str(photo.get("id") or photo.get("photo_id") or item_dict.get("video_id") or "")
        user_id = str(item_dict.get("author", {}).get("id") or (user_info.get("id") if user_info else "") or item_dict.get("user_id") or "")
        note_url = item_dict.get("video_url") or (f"https://www.kuaishou.com/short-video/{note_id}" if note_id else "")
        t = photo.get("timestamp") or item_dict.get("create_time")
        if t:
            try:
                t_int = int(t)
                if t_int > 100000000000:
                    t_int = t_int // 1000
                create_time_str = datetime.datetime.fromtimestamp(t_int).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                create_time_str = str(t)

    elif platform in ("bilibili", "bili"):
        view = item_dict.get("View", item_dict) if isinstance(item_dict.get("View"), dict) else item_dict
        note_id = str(view.get("bvid") or view.get("aid") or item_dict.get("video_id") or "")
        user_id = str(view.get("owner", {}).get("mid") or (user_info.get("mid") if user_info else "") or item_dict.get("user_id") or "")
        note_url = item_dict.get("video_url") or (f"https://www.bilibili.com/video/{note_id}" if note_id else "")
        t = view.get("pubdate") or item_dict.get("create_time")
        if t:
            try:
                t_int = int(t)
                if t_int > 100000000000:
                    t_int = t_int // 1000
                create_time_str = datetime.datetime.fromtimestamp(t_int).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                create_time_str = str(t)

    elif platform == "tieba":
        note_id = str(item_dict.get("id") or item_dict.get("tid") or "")
        user_id = str(item_dict.get("user_id") or (user_info.get("user_id") if user_info else "") or "")
        note_url = item_dict.get("note_url") or (f"https://tieba.baidu.com/p/{note_id}" if note_id else "")
        create_time_str = str(item_dict.get("publish_time") or item_dict.get("create_time") or "")

    elif platform == "zhihu":
        note_id = str(item_dict.get("id") or item_dict.get("answer_id") or "")
        user_id = str(item_dict.get("author", {}).get("id") or (user_info.get("id") if user_info else "") or item_dict.get("user_id") or "")
        note_url = item_dict.get("content_url") or item_dict.get("url") or (f"https://www.zhihu.com/question/{note_id}" if note_id else "")
        create_time_str = str(item_dict.get("created_time") or item_dict.get("create_time") or "")

    else:
        note_id = str(item_dict.get("id") or item_dict.get("note_id") or item_dict.get("video_id") or "")
        user_id = str(item_dict.get("user_id") or (user_info.get("id") if user_info else "") or "")
        note_url = str(item_dict.get("note_url") or item_dict.get("video_url") or item_dict.get("url") or "")
        create_time_str = str(item_dict.get("create_time") or item_dict.get("time") or "")

    return {
        "title": title,
        "content": content,
        "nickname": nickname,
        "note_id": note_id,
        "user_id": user_id,
        "note_url": note_url,
        "create_time": create_time_str
    }


def record_filter_item(item: Any, user_info: Dict[str, Any] = None, platform: str = "", filter_type: str = "", reason: str = ""):
    """
    Persist filtered item into sqlite filter_record table.
    """
    try:
        task_id = get_current_task_id()
        meta = extract_item_metadata(item, user_info, platform)
        now_dt = datetime.datetime.now()
        filter_time_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        add_ts = int(now_dt.timestamp() * 1000)

        from config.db_config import sqlite_db_config
        raw_db = sqlite_db_config.get("db_path")
        db_path = pathlib.Path(raw_db) if raw_db else (pathlib.Path(__file__).parent.parent / "database" / "sqlite_tables.db")
        if not db_path.parent.exists():
            db_path.parent.mkdir(parents=True, exist_ok=True)

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=15.0)
            try:
                conn.execute("PRAGMA busy_timeout = 15000")
            except Exception:
                pass
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS filter_record (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER DEFAULT 0,
                    platform VARCHAR(32),
                    note_id VARCHAR(255) DEFAULT '',
                    title TEXT DEFAULT '',
                    content TEXT DEFAULT '',
                    nickname VARCHAR(255) DEFAULT '',
                    user_id VARCHAR(255) DEFAULT '',
                    filter_type VARCHAR(64),
                    filter_reason TEXT DEFAULT '',
                    note_url TEXT DEFAULT '',
                    create_time VARCHAR(64) DEFAULT '',
                    filter_time VARCHAR(64),
                    add_ts BIGINT
                )
            """)
            cursor.execute("""
                INSERT INTO filter_record (
                    task_id, platform, note_id, title, content, nickname, user_id,
                    filter_type, filter_reason, note_url, create_time, filter_time, add_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                task_id,
                platform or "unknown",
                meta["note_id"],
                meta["title"][:500] if meta["title"] else "",
                meta["content"][:2000] if meta["content"] else "",
                meta["nickname"][:255] if meta["nickname"] else "",
                meta["user_id"][:255] if meta["user_id"] else "",
                filter_type,
                reason,
                meta["note_url"][:500] if meta["note_url"] else "",
                meta["create_time"][:64] if meta["create_time"] else "",
                filter_time_str,
                add_ts
            ))
            conn.commit()
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    except Exception as e:
        try:
            from tools import utils
            utils.logger.warning(f"[data_filter.record_filter_item] Failed to record filter: {e}")
        except Exception:
            pass


def should_skip_item(item: Any, user_info: Dict[str, Any] = None, platform: str = "", comments: Any = None, record: bool = True) -> Tuple[bool, str]:
    """
    Check if an item should be skipped based on:
    1. Verified user filter (WEIBO_EXCLUDE_VERIFIED_USERS or EXCLUDE_VERIFIED_USERS)
    2. Combined text length limit (MAX_TEXT_LENGTH / WEIBO_MAX_TEXT_LENGTH)
    3. Exclude keywords filter on Title, Content, or Nickname (EXCLUDE_KEYWORDS / EXCLUDE_KEYWORD)
    4. Main mandatory keyword presence (MAIN_MANDATORY_KEYWORD)

    Returns:
        (should_skip: bool, reason: str)
    """
    if item is None:
        return False, ""

    if hasattr(item, "model_dump"):
        item_dict = item.model_dump()
    elif isinstance(item, dict):
        item_dict = item
    else:
        return False, ""

    # 1. Verified User Check
    if platform in ("weibo", "wb"):
        exclude_verified = getattr(config, "WEIBO_EXCLUDE_VERIFIED_USERS", None)
        if exclude_verified is None:
            exclude_verified = getattr(config, "EXCLUDE_VERIFIED_USERS", False)
    else:
        exclude_verified = getattr(config, "EXCLUDE_VERIFIED_USERS", False)
        if not exclude_verified:
            exclude_verified = getattr(config, "WEIBO_EXCLUDE_VERIFIED_USERS", False)
    exclude_verified = bool(exclude_verified)

    if exclude_verified:
        if not user_info:
            user_info = (
                item_dict.get("user")
                or item_dict.get("author")
                or item_dict.get("owner")
                or item_dict.get("user_info")
                or item_dict.get("member")
                or {}
            )
            if platform in ("weibo", "wb") and item_dict.get("mblog"):
                user_info = item_dict.get("mblog", {}).get("user", {})
            elif platform in ("bilibili", "bili") and item_dict.get("View"):
                user_info = item_dict.get("View", {}).get("owner", {})

        if is_verified_user(user_info, platform):
            nickname = user_info.get("screen_name") or user_info.get("nickname") or user_info.get("name") or user_info.get("uname") or "verified user"
            reason = f"Exclude verified user: '{nickname}'"
            if record:
                record_filter_item(item, user_info=user_info, platform=platform, filter_type="verified_user", reason=reason)
            return True, reason

    # 2. Text Length Check
    if platform in ("weibo", "wb"):
        max_text_len = getattr(config, "WEIBO_MAX_TEXT_LENGTH", 0) or getattr(config, "MAX_TEXT_LENGTH", 0)
    else:
        max_text_len = getattr(config, "MAX_TEXT_LENGTH", 0)
    max_text_len = int(max_text_len or 0)

    if max_text_len > 0:
        combined_text = get_combined_text(item, platform)
        text_len = len(combined_text)
        if text_len > max_text_len:
            reason = f"Exclude text length ({text_len}) > max limit ({max_text_len})"
            if record:
                record_filter_item(item, user_info=user_info, platform=platform, filter_type="text_length", reason=reason)
            return True, reason

    # 3. Exclude Keywords Check (Title, Content, Nickname, Tags, Comments)
    is_excluded, exclude_reason = check_exclude_keywords(
        item, user_info=user_info, platform=platform, extra_comments=comments
    )
    if is_excluded:
        if record:
            record_filter_item(item, user_info=user_info, platform=platform, filter_type="exclude_keyword", reason=exclude_reason)
        return True, exclude_reason

    # 4. Main Mandatory Keyword Check (OR logic for multiple keywords)
    raw_main_kw = getattr(config, "MAIN_MANDATORY_KEYWORD", "").strip()
    if raw_main_kw:
        if not check_main_mandatory_keyword(item, platform, comments):
            mandatory_list = parse_mandatory_keywords(raw_main_kw)
            if len(mandatory_list) > 1:
                reason = f"Exclude item missing any of main mandatory keywords: {mandatory_list}"
            else:
                reason = f"Exclude item missing main mandatory keyword '{raw_main_kw}'"
            if record:
                record_filter_item(item, user_info=user_info, platform=platform, filter_type="mandatory_keyword", reason=reason)
            return True, reason

    # 5. Smart Transparent Peer Marketing Filter (Pure Rules / Zero Token)
    enable_peer_filter = getattr(config, "ENABLE_PEER_FILTER", True)
    if enable_peer_filter:
        q_tag, q_reason = classify_note_quality(item, user_info=user_info, platform=platform, extra_comments=comments)
        filter_action = getattr(config, "PEER_FILTER_ACTION", "tag")
        if filter_action == "drop" and q_tag == "peer_marketing":
            if record:
                record_filter_item(item, user_info=user_info, platform=platform, filter_type="peer_marketing", reason=q_reason)
            return True, q_reason

    return False, ""


def parse_rule_tokens(raw_tokens: str) -> list:
    """
    Parse comma/semicolon/newline separated string of rule keywords/patterns into list.
    """
    if not raw_tokens or not isinstance(raw_tokens, str):
        return []
    tokens = re.split(r"[,，;；\|\n\r]+", raw_tokens)
    res = []
    for t in tokens:
        cleaned = t.strip()
        if cleaned:
            res.append(cleaned)
    return res


def match_token_in_text(token: str, text: str) -> bool:
    """
    Safely match a keyword or regex pattern in text (case-insensitive).
    Short pure-ASCII alphanumeric tokens (e.g. 'PA') require ASCII boundaries so they
    do not falsely match inside ordinary English words like 'Mrpanda'.
    """
    if not token or not text:
        return False
    cleaned = token.strip()
    if len(cleaned) <= 3 and re.fullmatch(r"[A-Za-z0-9]+", cleaned):
        return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(cleaned)}(?![A-Za-z0-9])", text, re.IGNORECASE))
    # Try regex first
    try:
        if re.search(token, text, re.IGNORECASE):
            return True
    except re.error:
        # Fallback to plain substring match
        if token.lower() in text.lower():
            return True
    return False


def classify_note_quality(
    item: Any,
    user_info: Dict[str, Any] = None,
    platform: str = "",
    extra_comments: Any = None,
    custom_rules: Dict[str, Any] = None
) -> Tuple[str, str]:
    """
    Transparent Rule-based Classifier (No AI / Zero Token).
    Accurately classifies note into:
      - 'real_user': Real user authentic voice/inquiry/experience
      - 'peer_marketing': Competitor, broker, agent, or promotional content
      - 'normal': Regular post with no strong intent signal
    Returns:
      (quality_tag: str, quality_reason: str)
      Note: quality_reason ALWAYS explicitly mentions the matched keyword/pattern for zero-blackbox audit.
    """
    if item is None:
        return "normal", "无数据内容"

    rules = custom_rules or {}

    raw_real = rules.get("real_user_keywords") or getattr(config, "REAL_USER_KEYWORDS", "")
    raw_author = rules.get("peer_author_keywords") or getattr(config, "PEER_AUTHOR_KEYWORDS", "")
    raw_title = rules.get("peer_title_keywords") or getattr(config, "PEER_TITLE_KEYWORDS", "")
    raw_text = rules.get("peer_text_keywords") or getattr(config, "PEER_TEXT_KEYWORDS", "")
    raw_emoji_thresh = rules.get("peer_emoji_threshold")
    if raw_emoji_thresh is None:
        raw_emoji_thresh = getattr(config, "PEER_EMOJI_THRESHOLD", 3)
    emoji_threshold = raw_emoji_thresh
    raw_emojis = rules.get("peer_marketing_emojis") or getattr(config, "PEER_MARKETING_EMOJIS", "🏡,🏥,🔟,👨‍👩‍👧‍👦,👑,👶,🫄,💡,💰,🔸,☀️,🤔,☂️,🛡️,💊")

    real_tokens = parse_rule_tokens(raw_real)
    author_tokens = parse_rule_tokens(raw_author)
    title_tokens = parse_rule_tokens(raw_title)
    text_tokens = parse_rule_tokens(raw_text)
    marketing_emojis = parse_rule_tokens(raw_emojis)

    title, content = get_item_title_and_content(item, platform)
    nickname = get_item_nickname(item, user_info, platform)
    combined = f"{title} {content}"

    # Extract tags if any
    item_dict = item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else {})
    tag_list = item_dict.get("tag_list") or []
    tag_str = ""
    if isinstance(tag_list, list):
        tag_names = [t.get("name") if isinstance(t, dict) else str(t) for t in tag_list]
        tag_str = " ".join(tag_names)
    elif isinstance(tag_list, str):
        tag_str = tag_list

    searchable_text = f"{combined} {tag_str}"

    # --- Phase 1: Real User Positive Protection Rules (Priority Whitelist) ---
    has_peer_author = any(match_token_in_text(token, nickname) for token in author_tokens)
    for token in real_tokens:
        if match_token_in_text(token, searchable_text):
            # Verify nickname/copy does not contain peer-author markers, overt sales contact, or insurer disclaimer
            has_overt_sales_contact = (
                has_peer_author
                or bool(re.search(r"(\d{11}|℡|微信号|卖平安|产险|众安尊享|私信我|发行驶证给我|免费给你核算报价)", searchable_text, re.I))
                or ("股份有限公司承保" in searchable_text)
            )
            if not has_overt_sales_contact:
                return "real_user", f"真实用户: 命中保护词 [{token}]"

    # --- Phase 2: Author Nickname Prohibited Rules ---
    for token in author_tokens:
        if match_token_in_text(token, nickname):
            return "peer_marketing", f"同行营销: 命中作者排除词 [{token}] (作者: '{nickname}')"

    # --- Phase 3: Title Pattern Prohibited Rules ---
    for token in title_tokens:
        if match_token_in_text(token, title):
            return "peer_marketing", f"同行营销: 命中标题套路词 [{token}] (标题: '{title[:30]}')"

    # --- Phase 4: Sales & Conversion Text Prohibited Rules ---
    for token in text_tokens:
        if match_token_in_text(token, searchable_text):
            return "peer_marketing", f"同行营销: 命中营销话术词 [{token}]"

    # --- Phase 5: Poster-style Marketing Copy (Emoji Density Check) ---
    try:
        thresh = int(emoji_threshold)
    except Exception:
        thresh = 3

    if thresh > 0 and marketing_emojis:
        emoji_count = sum(content.count(e) for e in marketing_emojis)
        if emoji_count >= thresh:
            return "peer_marketing", f"同行营销: 密集海报Emoji排版 (检测到 {emoji_count} 个展业图标, 阈值 {thresh})"

    # --- Phase 6: Normal post ---
    return "normal", "普通内容: 未命中明显营销或真实特征"
