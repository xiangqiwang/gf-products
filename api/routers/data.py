# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/api/routers/data.py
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

import asyncio
import os
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any

from fastapi import APIRouter, HTTPException, Body, Query
from fastapi.responses import FileResponse

router = APIRouter(prefix="/data", tags=["data"])

# Data directory
DATA_DIR = Path(__file__).parent.parent.parent / "data"
_MIGRATED_SQLITE_PATHS: set[str] = set()
# 「清除数据」时永久保留的增量表：
# - xhs_creator         作者画像（是否保险销售 + 消费潜力），避免重复判定
# - xhs_note_meta_cache 帖子发帖时间缓存，避免重复回源取时间
PRESERVED_TABLES: set[str] = {"xhs_creator", "xhs_note_meta_cache"}


def get_sqlite_db_path() -> Path:
    from config.db_config import sqlite_db_config
    configured = sqlite_db_config.get("db_path")
    if configured:
        return Path(configured)
    return DATA_DIR.parent / "database" / "sqlite_tables.db"


def _open_sqlite(db_path: Path, row_factory: bool = True) -> sqlite3.Connection:
    """Open SQLite connection with busy_timeout and WAL journal mode."""
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    if row_factory:
        conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    return conn


def _prune_export_dir(export_dir: Path, keep_latest: int = 100) -> None:
    """Best-effort retention cleanup for generated .xlsx exports."""
    try:
        files = sorted(export_dir.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[keep_latest:]:
            stale.unlink(missing_ok=True)
    except Exception:
        pass


def get_file_info(file_path: Path) -> dict:
    """Get file information"""
    stat = file_path.stat()
    record_count = None

    # Try to get record count
    try:
        if file_path.suffix == ".json":
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    record_count = len(data)
        elif file_path.suffix == ".csv":
            with open(file_path, "r", encoding="utf-8") as f:
                record_count = sum(1 for _ in f) - 1  # Subtract header row
    except Exception:
        pass

    return {
        "name": file_path.name,
        "path": str(file_path.relative_to(DATA_DIR)),
        "size": stat.st_size,
        "modified_at": stat.st_mtime,
        "record_count": record_count,
        "type": file_path.suffix[1:] if file_path.suffix else "unknown"
    }


@router.get("/files")
async def list_data_files(platform: Optional[str] = None, file_type: Optional[str] = None):
    """Get data file list"""
    def _scan() -> Dict[str, Any]:
        if not DATA_DIR.exists():
            return {"files": []}

        files = []
        supported_extensions = {".json", ".csv", ".xlsx", ".xls"}

        for root, _dirs, filenames in os.walk(DATA_DIR):
            root_path = Path(root)
            for filename in filenames:
                file_path = root_path / filename
                if file_path.suffix.lower() not in supported_extensions:
                    continue
                if platform:
                    rel_path = str(file_path.relative_to(DATA_DIR))
                    if platform.lower() not in rel_path.lower():
                        continue
                if file_type and file_path.suffix[1:].lower() != file_type.lower():
                    continue
                try:
                    files.append(get_file_info(file_path))
                except Exception:
                    continue

        files.sort(key=lambda x: x["modified_at"], reverse=True)
        return {"files": files}

    return await asyncio.to_thread(_scan)


@router.get("/files/{file_path:path}")
async def get_file_content(file_path: str, preview: bool = True, limit: int = 100):
    """Get file content or preview"""
    full_path = DATA_DIR / file_path

    if not full_path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    if not full_path.is_file():
        raise HTTPException(status_code=400, detail="Not a file")

    # Security check: ensure within DATA_DIR
    try:
        full_path.resolve().relative_to(DATA_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="Access denied")

    if preview:
        def _read_preview() -> Dict[str, Any]:
            if full_path.suffix == ".json":
                with open(full_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return {"data": data[:limit], "total": len(data)}
                    return {"data": data, "total": 1}
            elif full_path.suffix == ".csv":
                import csv
                with open(full_path, "r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    rows = []
                    total = 0
                    for row in reader:
                        if total < limit:
                            rows.append(row)
                        total += 1
                    return {"data": rows, "total": total}
            elif full_path.suffix.lower() in (".xlsx", ".xls"):
                import pandas as pd
                df = pd.read_excel(full_path, nrows=limit)
                rows = df.where(pd.notnull(df), None).to_dict(orient='records')
                total = len(rows)
                if len(rows) >= limit and full_path.suffix.lower() == ".xlsx":
                    try:
                        import openpyxl
                        wb_ro = openpyxl.load_workbook(full_path, read_only=True)
                        total = max(total, (wb_ro.active.max_row or 1) - 1)
                        wb_ro.close()
                    except Exception:
                        pass
                return {
                    "data": rows,
                    "total": total,
                    "columns": list(df.columns)
                }
            raise ValueError("Unsupported file type for preview")

        try:
            return await asyncio.to_thread(_read_preview)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON file")
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        return FileResponse(
            path=full_path,
            filename=full_path.name,
            media_type="application/octet-stream"
        )


@router.get("/download/{file_path:path}")
async def download_file(file_path: str):
    """Download file"""
    full_path = DATA_DIR / file_path

    if not full_path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    if not full_path.is_file():
        raise HTTPException(status_code=400, detail="Not a file")

    # Security check
    try:
        full_path.resolve().relative_to(DATA_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="Access denied")

    return FileResponse(
        path=full_path,
        filename=full_path.name,
        media_type="application/octet-stream"
    )


@router.get("/stats")
async def get_data_stats():
    """Get data statistics"""
    def _scan_stats() -> Dict[str, Any]:
        if not DATA_DIR.exists():
            return {"total_files": 0, "total_size": 0, "by_platform": {}, "by_type": {}}

        stats = {
            "total_files": 0,
            "total_size": 0,
            "by_platform": {},
            "by_type": {}
        }
        supported_extensions = {".json", ".csv", ".xlsx", ".xls"}

        for root, _dirs, filenames in os.walk(DATA_DIR):
            root_path = Path(root)
            for filename in filenames:
                file_path = root_path / filename
                if file_path.suffix.lower() not in supported_extensions:
                    continue
                try:
                    stat = file_path.stat()
                    stats["total_files"] += 1
                    stats["total_size"] += stat.st_size
                    file_type = file_path.suffix[1:].lower()
                    stats["by_type"][file_type] = stats["by_type"].get(file_type, 0) + 1
                    rel_path = str(file_path.relative_to(DATA_DIR))
                    for platform in ["xhs", "dy", "ks", "bili", "wb", "tieba", "zhihu"]:
                        if platform in rel_path.lower():
                            stats["by_platform"][platform] = stats["by_platform"].get(platform, 0) + 1
                            break
                except Exception:
                    continue

        return stats

    return await asyncio.to_thread(_scan_stats)


def _ensure_sqlite_query_schema(conn: sqlite3.Connection, cursor: sqlite3.Cursor, db_key: str) -> None:
    """Run export_history DDL and xhs_note migrations once per DB path rather than every GET."""
    if db_key in _MIGRATED_SQLITE_PATHS:
        return
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS export_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        note_id TEXT NOT NULL,
        export_time TEXT NOT NULL,
        UNIQUE(platform, note_id)
    )
    """)
    conn.commit()

    cursor.execute("PRAGMA table_info(xhs_note)")
    columns = [row[1] for row in cursor.fetchall()]
    if columns:
        for col_name, col_def in (
            ("comments", "TEXT DEFAULT ''"),
            ("quality_tag", "VARCHAR(32) DEFAULT 'normal'"),
            ("quality_reason", "TEXT DEFAULT ''"),
            ("ai_is_marketing", "INTEGER DEFAULT -1"),
            ("has_real_user_voice", "INTEGER DEFAULT -1"),
            ("real_user_voice_location", "VARCHAR(32) DEFAULT ''"),
            ("real_user_voice_times", "TEXT DEFAULT ''"),
            ("real_user_voice_comments", "TEXT DEFAULT ''"),
            ("ai_tag_reason", "TEXT DEFAULT ''"),
            ("ai_model", "VARCHAR(64) DEFAULT ''"),
            ("ai_tagged_ts", "BIGINT DEFAULT 0"),
            ("creator_is_insurance_sales", "INTEGER DEFAULT -1"),
            ("creator_insurance_reason", "TEXT DEFAULT ''"),
            ("insurance_type", "VARCHAR(64) DEFAULT ''"),
            ("affluence_score", "INTEGER DEFAULT -1"),
            ("affluence_reason", "TEXT DEFAULT ''"),
            ("collect_source", "VARCHAR(16) DEFAULT ''"),
        ):
            if col_name not in columns:
                try:
                    cursor.execute(f"ALTER TABLE xhs_note ADD COLUMN {col_name} {col_def}")
                    conn.commit()
                except Exception as ex:
                    print(f"Error migrating {col_name}: {ex}")

    # xhs_note_comment / xhs_creator 也需要同步扩列（消费潜力）
    for table_name, extra_cols in (
        (
            "xhs_note_comment",
            (
                ("affluence_score", "INTEGER DEFAULT -1"),
                ("affluence_reason", "TEXT DEFAULT ''"),
            ),
        ),
        (
            "xhs_creator",
            (
                ("affluence_score", "INTEGER DEFAULT -1"),
                ("affluence_reason", "TEXT DEFAULT ''"),
                ("affluence_source", "VARCHAR(32) DEFAULT ''"),
                ("affluence_checked_ts", "BIGINT DEFAULT 0"),
            ),
        ),
    ):
        try:
            cursor.execute(f"PRAGMA table_info({table_name})")
            existing = [row[1] for row in cursor.fetchall()]
        except Exception:
            continue
        if not existing:
            continue
        for col_name, col_def in extra_cols:
            if col_name not in existing:
                try:
                    cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")
                    conn.commit()
                except Exception as ex:
                    print(f"Error migrating {table_name}.{col_name}: {ex}")
    _MIGRATED_SQLITE_PATHS.add(db_key)


@router.get("/sqlite_query")
async def sqlite_query(
    platform: str = "all", 
    keyword: str = None, 
    quality_tag: str = "all",
    start_time: int = None, 
    end_time: int = None, 
    limit: int = 50, 
    page: int = 1,
    order_by: str = "last_modify_ts",
    order_direction: str = "desc"
):
    """Query data from SQLite with standardized columns, dynamic sorting, pagination, and quality filtering"""
    safe_page = max(1, int(page or 1))
    safe_limit = min(max(1, int(limit or 50)), 5000)

    def _run_query() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            db_path.parent.mkdir(parents=True, exist_ok=True)
            schema_path = db_path.parent / "schema.sql"
            init_conn: Optional[sqlite3.Connection] = None
            try:
                init_conn = _open_sqlite(db_path, row_factory=False)
                if schema_path.exists():
                    with open(schema_path, "r", encoding="utf-8") as f:
                        init_conn.executescript(f.read())
            finally:
                if init_conn is not None:
                    init_conn.close()

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            _ensure_sqlite_query_schema(conn, cursor, str(db_path.resolve()))

            # Only auto-tag genuinely untagged notes (never re-scan 'normal' on every GET)
            try:
                cursor.execute("SELECT id, note_id, title, desc, nickname, user_id FROM xhs_note WHERE quality_tag IS NULL OR quality_tag = '' LIMIT 200")
                untagged = cursor.fetchall()
                if untagged:
                    from tools.data_filter import classify_note_quality
                    for u in untagged:
                        row_id, nid, t, d, nick, uid = u[0], u[1], u[2], u[3], u[4], u[5]
                        q_t, q_r = classify_note_quality(
                            {"title": t or "", "desc": d or "", "content": "", "note_id": nid},
                            user_info={"nickname": nick or "", "user_id": uid or ""},
                            platform="xhs"
                        )
                        cursor.execute("UPDATE xhs_note SET quality_tag = ?, quality_reason = ? WHERE id = ?", (q_t, q_r, row_id))
                    conn.commit()
            except Exception:
                pass

            from datetime import timedelta
            q_start_time = start_time
            q_end_time = end_time
            if q_start_time is None:
                q_start_time = int((datetime.now() - timedelta(days=365)).timestamp() * 1000)
            if q_end_time is None:
                q_end_time = int(datetime.now().timestamp() * 1000)

            offset = (safe_page - 1) * safe_limit

            # 1. Identify valid platforms
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            existing_tables = [row[0] for row in cursor.fetchall()]

            full_platform_map = {
                "xhs": ("xhs_note", "time", ["title", "desc", "source_keyword"], "xhs_creator", "user_id", "user_id", {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                "dy": ("douyin_aweme", "create_time", ["title", "desc", "source_keyword"], "dy_creator", "user_id", "user_id", {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                "ks": ("kuaishou_video", "create_time", ["title", "desc", "source_keyword"], None, None, None, {}),
                "bili": ("bilibili_video", "create_time", ["title", "desc", "source_keyword"], "bilibili_up_info", "user_id", "user_id", {"gender":"sex", "fans":"total_fans", "ip":None}),
                "wb": ("weibo_note", "create_time", ["content", "source_keyword"], "weibo_creator", "user_id", "user_id", {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                "tieba": ("tieba_note", "publish_time", ["title", "desc", "source_keyword"], "tieba_creator", "user_nickname", "nickname", {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                "zhihu": ("zhihu_content", "created_time", ["title", "desc", "source_keyword"], "zhihu_creator", "user_id", "user_id", {"gender":"gender", "fans":"fans", "ip":"ip_location"})
            }

            requested_platforms = platform.split(",")
            if "all" in requested_platforms or "mixed" in requested_platforms:
                all_p = ["xhs", "dy", "ks", "bili", "wb", "tieba", "zhihu"]
                platforms_to_query = [p for p in all_p if full_platform_map[p][0] in existing_tables]
            else:
                platforms_to_query = [p for p in requested_platforms if p in full_platform_map and full_platform_map[p][0] in existing_tables]

            if not platforms_to_query:
                return {"data": [], "total": 0}

            all_queries = []
            all_params = []

            for p in platforms_to_query:
                table_info = full_platform_map[p]
                table_name, time_field, search_fields, creator_table, main_key, creator_key, field_map = table_info

                s_start, s_end = q_start_time, q_end_time
                if s_start and s_start > 1000000000000 and p != "xhs": s_start = int(s_start / 1000)
                if s_end and s_end > 1000000000000 and p != "xhs": s_end = int(s_end / 1000)

                conditions = " WHERE 1=1"
                sub_params = []
                if keyword:
                    like_clauses = " OR ".join([f"m.{f} LIKE ?" for f in search_fields])
                    conditions += f" AND ({like_clauses})"
                    sub_params.extend([f"%{keyword}%" for _ in search_fields])
                if s_start:
                    conditions += f" AND m.{time_field} >= ?"
                    sub_params.append(s_start)
                if s_end:
                    actual_end = s_end + 86400 if p == "wb" else s_end
                    conditions += f" AND m.{time_field} <= ?"
                    sub_params.append(actual_end)

                if p == "wb":
                    g_col, f_col, i_col = "m.gender", "m.user_fans_count", "m.ip_location"
                    creator_join = ""
                elif creator_table:
                    g_col = f"c.{field_map['gender']}" if field_map.get('gender') else "NULL"
                    f_col = f"c.{field_map['fans']}" if field_map.get('fans') else "NULL"
                    i_col = f"c.{field_map['ip']}" if field_map.get('ip') else "NULL"
                    creator_join = f"LEFT JOIN {creator_table} c ON m.{main_key} = c.{creator_key}"
                else:
                    g_col, f_col, i_col = "NULL", "NULL", "NULL"
                    creator_join = ""

                ai_fallback_cols = "-1 as ai_is_marketing, -1 as has_real_user_voice, '' as real_user_voice_location, '' as real_user_voice_times, '' as real_user_voice_comments, '' as ai_tag_reason, '' as ai_model, 0 as ai_tagged_ts, -1 as creator_is_insurance_sales, '' as creator_insurance_reason, '' as insurance_type, -1 as affluence_score, '' as affluence_reason"
                if p == "xhs":
                    std = "CAST(m.note_id AS TEXT) as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.time as create_time, m.liked_count, m.comment_count as comments_count, m.share_count as shared_count, m.note_url, m.ip_location, m.comments as comments, m.source_keyword as source_keyword, COALESCE(m.quality_tag, 'normal') as quality_tag, COALESCE(m.quality_reason, '') as quality_reason, COALESCE(m.ai_is_marketing, -1) as ai_is_marketing, COALESCE(m.has_real_user_voice, -1) as has_real_user_voice, COALESCE(m.real_user_voice_location, '') as real_user_voice_location, COALESCE(m.real_user_voice_times, '') as real_user_voice_times, COALESCE(m.real_user_voice_comments, '') as real_user_voice_comments, COALESCE(m.ai_tag_reason, '') as ai_tag_reason, COALESCE(m.ai_model, '') as ai_model, COALESCE(m.ai_tagged_ts, 0) as ai_tagged_ts, COALESCE(m.creator_is_insurance_sales, -1) as creator_is_insurance_sales, COALESCE(m.creator_insurance_reason, '') as creator_insurance_reason, COALESCE(m.insurance_type, '') as insurance_type, COALESCE(m.affluence_score, -1) as affluence_score, COALESCE(m.affluence_reason, '') as affluence_reason"
                elif p == "wb":
                    std = f"CAST(m.note_id AS TEXT) as note_id, m.user_id, m.nickname, m.avatar, '' as title, '' as desc, m.content, m.create_time * 1000 as create_time, m.liked_count, m.comments_count, m.shared_count, m.note_url, m.ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"
                elif p == "dy":
                    std = f"CAST(m.aweme_id AS TEXT) as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time * 1000 as create_time, m.liked_count, m.comment_count as comments_count, m.share_count as shared_count, m.aweme_url as note_url, m.ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"
                elif p == "bili":
                    std = f"CAST(m.video_id AS TEXT) as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time * 1000 as create_time, m.liked_count, m.video_comment as comments_count, m.video_share_count as shared_count, m.video_url as note_url, '' as ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"
                elif p == "tieba":
                    std = f"CAST(m.id AS TEXT) as note_id, '' as user_id, m.user_nickname as nickname, '' as avatar, m.title, m.desc, '' as content, m.publish_time as create_time, '0' as liked_count, m.total_replay_num as comments_count, '0' as shared_count, m.note_url, m.ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"
                elif p == "zhihu":
                    std = f"CAST(m.id AS TEXT) as note_id, m.user_id, m.user_nickname as nickname, m.user_avatar as avatar, m.title, m.desc, m.content_text as content, m.created_time as create_time, m.voteup_count as liked_count, m.comment_count as comments_count, '0' as shared_count, m.content_url as note_url, '' as ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"
                else:
                    std = f"CAST(m.id AS TEXT) as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time * 1000 as create_time, m.liked_count, '0' as comments_count, '0' as shared_count, m.video_url as note_url, '' as ip_location, '' as comments, m.source_keyword as source_keyword, 'normal' as quality_tag, '' as quality_reason, {ai_fallback_cols}"

                sub_q = f"SELECT {std}, '{p}' as platform_type, m.last_modify_ts, {g_col} as c_gender, {f_col} as c_fans, {i_col} as c_ip FROM {table_name} m {creator_join} {conditions}"
                all_queries.append(sub_q)
                all_params.extend(sub_params)

            # 3. Dynamic sorting configuration
            order_by_clean = (order_by or "last_modify_ts").lower()
            order_dir_clean = (order_direction or "desc").upper()

            if "_" in order_by_clean:
                parts = order_by_clean.rsplit("_", 1)
                if parts[1] in ("asc", "desc"):
                    order_by_clean = parts[0]
                    order_dir_clean = parts[1].upper()

            is_real_voice_sort = order_by_clean in ("real_voice", "real_user_voice", "voice")
            if is_real_voice_sort:
                sql_order_col = "COALESCE(combined.create_time, 0)"
            elif order_by_clean in ("task_time", "last_modify_ts", "add_ts", "task_execution_time"):
                sql_order_col = "COALESCE(combined.last_modify_ts, 0)"
            elif order_by_clean in ("create_time", "publish_time", "time"):
                sql_order_col = "COALESCE(combined.create_time, 0)"
            elif order_by_clean in ("liked_count", "like"):
                sql_order_col = "CAST(COALESCE(combined.liked_count, '0') AS INTEGER)"
            elif order_by_clean in ("affluence", "affluence_score", "consumption"):
                sql_order_col = "COALESCE(combined.affluence_score, -1)"
            else:
                sql_order_col = "COALESCE(combined.last_modify_ts, 0)"

            if order_dir_clean not in ("ASC", "DESC"):
                order_dir_clean = "DESC"

            outer_where = ""
            outer_params = []
            if quality_tag and quality_tag != "all":
                outer_where = " WHERE combined.quality_tag = ?"
                outer_params.append(quality_tag)

            base_select = f"SELECT combined.*, eh.export_time as last_export_time FROM ({' UNION ALL '.join(all_queries)}) AS combined LEFT JOIN export_history eh ON eh.platform = combined.platform_type AND eh.note_id = combined.note_id {outer_where} ORDER BY {sql_order_col} {order_dir_clean}, combined.create_time DESC"
            final_query = base_select if is_real_voice_sort else f"{base_select} LIMIT ? OFFSET ?"
            count_query = f"SELECT COUNT(*) FROM ({' UNION ALL '.join(all_queries)}) AS combined {outer_where}"

            cursor.execute(count_query, all_params + outer_params)
            total_count = cursor.fetchone()[0]

            from tools.local_ai_tagger import (
                format_real_user_voice_label,
                format_insurance_sales_label,
                resolve_note_voice_times_display,
                resolve_note_voice_comments_list,
                sort_notes_by_real_user_voice,
            )

            if is_real_voice_sort:
                cursor.execute(final_query, all_params + outer_params)
                all_dicts = [dict(r) for r in cursor.fetchall()]
                for d in all_dicts:
                    if d.get("has_real_user_voice", -1) == 1 and not (d.get("real_user_voice_times") or "").strip():
                        d["real_user_voice_times"] = resolve_note_voice_times_display(d)
                sorted_dicts = sort_notes_by_real_user_voice(
                    all_dicts,
                    ascending=(order_dir_clean == "ASC"),
                )
                rows = sorted_dicts[offset:offset + safe_limit]
            else:
                cursor.execute(final_query, all_params + outer_params + [safe_limit, offset])
                rows = [dict(r) for r in cursor.fetchall()]

            all_results = []
            # 评论区明细（含每位真买家的消费潜力）：一次批量查询，避免逐行查询
            comments_map: Dict[str, list] = {}
            xhs_note_ids = [
                str(r.get("note_id") or "")
                for r in rows
                if str(r.get("platform_type") or "") == "xhs" and r.get("note_id")
            ]
            if xhs_note_ids:
                try:
                    ph = ",".join(["?"] * len(xhs_note_ids))
                    cursor.execute(
                        f"SELECT note_id, user_id, nickname, content, create_time, ip_location, "
                        f"affluence_score, affluence_reason FROM xhs_note_comment "
                        f"WHERE note_id IN ({ph}) "
                        f"ORDER BY COALESCE(create_time, 0) DESC, id DESC",
                        xhs_note_ids,
                    )
                    for cr in cursor.fetchall():
                        nid = str(cr[0] or "")
                        c_score = cr[6]
                        comments_map.setdefault(nid, []).append({
                            "user_id": str(cr[1] or ""),
                            "nickname": cr[2] or "匿名用户",
                            "content": cr[3] or "",
                            "create_time": cr[4],
                            "ip_location": cr[5] or "",
                            "affluence_score": -1 if c_score is None else int(c_score),
                            "affluence_reason": cr[7] or "",
                        })
                except sqlite3.OperationalError as cm_err:
                    print(f"[sqlite_query] comments detail skipped: {cm_err}")
                    comments_map = {}

            for item in rows:
                gender = str(item.get('c_gender') or '0')
                if gender in ('1', 'm'):
                    item['display_gender'] = '男'
                elif gender in ('2', 'f'):
                    item['display_gender'] = '女'
                else:
                    item['display_gender'] = '-'

                item['display_fans'] = item.get('c_fans') or '-'
                item['display_ip'] = item.get('c_ip') or item.get('ip_location') or '-'
                item['display_export_time'] = item.get('last_export_time') or '-'
                item['real_user_voice_label'] = format_real_user_voice_label(
                    item.get('has_real_user_voice', -1),
                    item.get('real_user_voice_location', ''),
                )
                item['insurance_sales_label'] = format_insurance_sales_label(
                    item.get('creator_is_insurance_sales', -1),
                )
                if item.get('has_real_user_voice', -1) != 1:
                    item['insurance_type'] = ''
                if not (item.get('real_user_voice_times') or '').strip():
                    item['real_user_voice_times'] = resolve_note_voice_times_display(item)
                resolved_vc = resolve_note_voice_comments_list(item, db_path=db_path)
                item['real_user_voice_comments'] = resolved_vc
                item['comments_detail'] = comments_map.get(str(item.get('note_id') or ''), [])

                task_ts = item.get('last_modify_ts') or item.get('add_ts')
                task_time_str = '-'
                if task_ts:
                    try:
                        ts_val = int(task_ts)
                        if ts_val > 100000000000:
                            ts_val = ts_val / 1000
                        task_time_str = datetime.fromtimestamp(ts_val).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        task_time_str = str(task_ts)
                item['display_task_time'] = task_time_str

                all_results.append(item)

            return {
                "data": all_results,
                "total": total_count,
                "page": safe_page,
                "limit": safe_limit
            }
        except Exception as e:
            import traceback
            return {"data": [], "total": 0, "error": str(e), "trace": traceback.format_exc()}
        finally:
            if conn is not None:
                conn.close()

    return await asyncio.to_thread(_run_query)


def _clear_sqlite_data(keep_tables: set[str]) -> Dict[str, Any]:
    """DELETE 所有非保留表的数据并重置自增序列；keep_tables 为空表示清空全部表。"""
    db_path = get_sqlite_db_path()
    if not db_path.exists():
        return {"deleted": {}, "kept": {}}
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sqlite(db_path)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
        tables = [row[0] for row in cursor.fetchall()]
        deleted: Dict[str, int] = {}
        kept: Dict[str, int] = {}
        for table in tables:
            if table in keep_tables:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                kept[table] = int(cursor.fetchone()[0] or 0)
                continue
            cursor.execute(f"DELETE FROM {table}")
            if cursor.rowcount and cursor.rowcount > 0:
                deleted[table] = int(cursor.rowcount)
            try:
                cursor.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
            except sqlite3.OperationalError:
                pass
        conn.commit()
        try:
            cursor.execute("VACUUM")
        except sqlite3.OperationalError:
            pass
        return {"deleted": deleted, "kept": kept}
    finally:
        if conn is not None:
            conn.close()


@router.post("/clear_database")
async def clear_database():
    """清空已采集的数据，但永久保留作者画像表（xhs_creator）

    - 不删库文件、不删表结构，只 DELETE 数据，避免误操作导致作者判定结果丢失；
    - xhs_creator（作者是否保险销售 + 消费潜力缓存）永久保留；
    - 同时重置自增序列，保证清理后 ID 从 1 开始。
    """
    from database.db_session import create_tables
    from ..services.crawler_manager import crawler_manager

    try:
        await crawler_manager.add_system_log(
            "Clearing collected data (xhs_creator + xhs_note_meta_cache are preserved)...", "warning"
        )
        result = await asyncio.to_thread(_clear_sqlite_data, PRESERVED_TABLES)
        _MIGRATED_SQLITE_PATHS.clear()
        await create_tables()

        deleted_tables = result.get("deleted") or {}
        deleted_total = sum(deleted_tables.values())
        kept_map = result.get("kept") or {}
        kept_creators = int(kept_map.get("xhs_creator", 0))
        kept_note_meta = int(kept_map.get("xhs_note_meta_cache", 0))
        msg = (
            f"已清空 {len(deleted_tables)} 张表共 {deleted_total} 条数据，"
            f"作者画像（{kept_creators} 条）与发帖时间缓存（{kept_note_meta} 条）已保留"
        )
        await crawler_manager.add_system_log(msg, "success")
        return {
            "message": msg,
            "deleted_total": deleted_total,
            "deleted_tables": deleted_tables,
            "kept_creators": kept_creators,
            "kept_note_meta": kept_note_meta,
        }
    except Exception as e:
        import traceback
        err_msg = f"Failed to clear database: {str(e)}"
        await crawler_manager.add_system_log(err_msg, "error")
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=err_msg)


@router.post("/clear_all_database")
async def clear_all_database():
    """真清除：清空数据库中所有表的数据（含作者画像、发帖时间缓存等增量缓存）。

    - 不删库文件、不删表结构，只 DELETE 全部表数据并重置自增序列；
    - 与 clear_database 的区别：不再保留 PRESERVED_TABLES（xhs_creator / xhs_note_meta_cache）。
    """
    from database.db_session import create_tables
    from ..services.crawler_manager import crawler_manager

    try:
        await crawler_manager.add_system_log(
            "Hard clearing ALL database tables (including xhs_creator + xhs_note_meta_cache)...",
            "warning",
        )
        result = await asyncio.to_thread(_clear_sqlite_data, set())
        _MIGRATED_SQLITE_PATHS.clear()
        await create_tables()

        deleted_tables = result.get("deleted") or {}
        deleted_total = sum(deleted_tables.values())
        deleted_creators = int(deleted_tables.get("xhs_creator", 0))
        deleted_note_meta = int(deleted_tables.get("xhs_note_meta_cache", 0))
        msg = (
            f"已彻底清空所有数据库表：{len(deleted_tables)} 张表共 {deleted_total} 条数据"
            f"（含作者画像 {deleted_creators} 条、发帖时间缓存 {deleted_note_meta} 条）"
        )
        await crawler_manager.add_system_log(msg, "success")
        return {
            "message": msg,
            "deleted_total": deleted_total,
            "deleted_tables": deleted_tables,
            "deleted_creators": deleted_creators,
            "deleted_note_meta": deleted_note_meta,
        }
    except Exception as e:
        import traceback
        err_msg = f"Failed to hard clear all database tables: {str(e)}"
        await crawler_manager.add_system_log(err_msg, "error")
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=err_msg)


@router.get("/collection_history")
async def get_collection_history(limit: int = 20):
    """Get collection task history from SQLite"""
    def _fetch() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            return {"data": []}
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='collection_log'")
            if not cursor.fetchone():
                return {"data": []}
            cursor.execute("SELECT * FROM collection_log ORDER BY id DESC LIMIT ?", (limit,))
            return {"data": [dict(row) for row in cursor.fetchall()]}
        except Exception as e:
            return {"data": [], "error": str(e)}
        finally:
            if conn is not None:
                conn.close()

    return await asyncio.to_thread(_fetch)


@router.delete("/collection_history/{task_id}")
async def delete_collection_history_task(task_id: int):
    """Delete a single collection history task and its associated crawled items, filter records, and log file"""
    def _delete() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            raise HTTPException(status_code=404, detail="数据库文件不存在")

        import time
        import pathlib

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            cursor.execute("SELECT id, platform, start_time, end_time, log_file_path FROM collection_log WHERE id = ?", (task_id,))
            task = cursor.fetchone()
            if not task:
                raise HTTPException(status_code=404, detail=f"未找到 ID 为 {task_id} 的采集记录")

            platform = task['platform']
            start_time_str = task['start_time']
            end_time_str = task['end_time'] or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            deleted_notes_count = 0
            deleted_comments_count = 0

            def _delete_chunked(table_name: str, col_name: str, ids: list) -> int:
                removed = 0
                for chunk in _iter_chunks(ids, 400):
                    placeholders = ",".join(["?"] * len(chunk))
                    cursor.execute(f"DELETE FROM {table_name} WHERE {col_name} IN ({placeholders})", chunk)
                    removed += cursor.rowcount
                return removed

            if start_time_str:
                try:
                    start_ts = int(time.mktime(time.strptime(start_time_str, "%Y-%m-%d %H:%M:%S"))) * 1000 - 2000
                    end_ts = int(time.mktime(time.strptime(end_time_str, "%Y-%m-%d %H:%M:%S"))) * 1000 + 5000

                    if platform == "xhs":
                        cursor.execute("SELECT note_id FROM xhs_note WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        note_ids = [r[0] for r in cursor.fetchall() if r[0]]
                        if note_ids:
                            deleted_comments_count += _delete_chunked("xhs_note_comment", "note_id", note_ids)
                            deleted_notes_count += _delete_chunked("xhs_note", "note_id", note_ids)
                    elif platform == "wb":
                        cursor.execute("SELECT note_id FROM weibo_note WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        note_ids = [r[0] for r in cursor.fetchall() if r[0]]
                        if note_ids:
                            deleted_comments_count += _delete_chunked("weibo_note_comment", "note_id", note_ids)
                            deleted_notes_count += _delete_chunked("weibo_note", "note_id", note_ids)
                    elif platform == "dy":
                        cursor.execute("SELECT aweme_id FROM douyin_aweme WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        aweme_ids = [r[0] for r in cursor.fetchall() if r[0]]
                        if aweme_ids:
                            deleted_comments_count += _delete_chunked("douyin_aweme_comment", "aweme_id", aweme_ids)
                            deleted_notes_count += _delete_chunked("douyin_aweme", "aweme_id", aweme_ids)
                    elif platform == "bili":
                        cursor.execute("SELECT video_id FROM bilibili_video WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        video_ids = [r[0] for r in cursor.fetchall() if r[0]]
                        if video_ids:
                            deleted_comments_count += _delete_chunked("bilibili_video_comment", "video_id", video_ids)
                            deleted_notes_count += _delete_chunked("bilibili_video", "video_id", video_ids)
                    elif platform == "ks":
                        cursor.execute("SELECT video_id FROM kuaishou_video WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        video_ids = [r[0] for r in cursor.fetchall() if r[0]]
                        if video_ids:
                            deleted_comments_count += _delete_chunked("kuaishou_video_comment", "video_id", video_ids)
                            deleted_notes_count += _delete_chunked("kuaishou_video", "video_id", video_ids)
                    elif platform == "tieba":
                        cursor.execute("SELECT id FROM tieba_note WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        tieba_ids = [str(r[0]) for r in cursor.fetchall() if r[0]]
                        if tieba_ids:
                            deleted_comments_count += _delete_chunked("tieba_comment", "note_id", tieba_ids)
                            deleted_notes_count += _delete_chunked("tieba_note", "id", tieba_ids)
                    elif platform == "zhihu":
                        cursor.execute("SELECT content_id, id FROM zhihu_content WHERE last_modify_ts >= ? AND last_modify_ts <= ?", (start_ts, end_ts))
                        zhihu_rows = cursor.fetchall()
                        content_ids = [str(r[0]) for r in zhihu_rows if r[0]]
                        db_ids = [r[1] for r in zhihu_rows if r[1]]
                        if content_ids:
                            deleted_comments_count += _delete_chunked("zhihu_comment", "content_id", content_ids)
                        if db_ids:
                            deleted_notes_count += _delete_chunked("zhihu_content", "id", db_ids)
                except Exception as e:
                    print(f"[delete_collection_history_task] Warning cleaning platform items: {e}")

            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='filter_record'")
            if cursor.fetchone():
                cursor.execute("DELETE FROM filter_record WHERE task_id = ?", (task_id,))

            cursor.execute("DELETE FROM collection_log WHERE id = ?", (task_id,))
            conn.commit()
        finally:
            if conn is not None:
                conn.close()

        log_file_path = task['log_file_path'] if 'log_file_path' in task.keys() else None
        if not log_file_path:
            potential_path = DATA_DIR.parent / "logs" / f"task_{task_id}.log"
            if potential_path.exists():
                try:
                    potential_path.unlink()
                except Exception:
                    pass
        elif log_file_path:
            p = pathlib.Path(log_file_path)
            if not p.is_absolute():
                p = DATA_DIR.parent / p
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass

        return {
            "success": True,
            "message": f"成功删除任务 #{task_id} 的采集记录及相关数据",
            "deleted_task_id": task_id,
            "deleted_notes_count": deleted_notes_count,
            "deleted_comments_count": deleted_comments_count
        }

    try:
        return await asyncio.to_thread(_delete)
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"删除采集记录失败: {str(e)}")


@router.get("/task_results/{task_id}")
async def get_task_results(task_id: int):
    """Get collected items for a specific task by matching time range and platform"""
    def _fetch() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            return {"data": []}

        import time
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            cursor.execute("SELECT platform, start_time, end_time FROM collection_log WHERE id = ?", (task_id,))
            task = cursor.fetchone()
            if not task:
                return {"data": [], "error": "Task not found"}

            platform = task['platform']
            start_time_str = task['start_time']
            if not start_time_str:
                return {"data": []}
            start_ts = int(time.mktime(time.strptime(start_time_str, "%Y-%m-%d %H:%M:%S"))) * 1000 - 2000
            end_time_str = task['end_time'] or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            end_ts = int(time.mktime(time.strptime(end_time_str, "%Y-%m-%d %H:%M:%S"))) * 1000 + 5000

            table_map = {
                'xhs': ('xhs_note', 'xhs_creator', 'user_id', 'user_id', {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                'dy': ('douyin_aweme', 'dy_creator', 'user_id', 'user_id', {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                'bili': ('bilibili_video', 'bilibili_up_info', 'user_id', 'user_id', {"gender":"sex", "fans":"total_fans", "ip":None}),
                'wb': ('weibo_note', 'weibo_creator', 'user_id', 'user_id', {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                'ks': ('kuaishou_video', None, None, None, {}),
                'zhihu': ('zhihu_content', 'zhihu_creator', 'user_id', 'user_id', {"gender":"gender", "fans":"fans", "ip":"ip_location"}),
                'tieba': ('tieba_note', 'tieba_creator', 'user_nickname', 'nickname', {"gender":"gender", "fans":"fans", "ip":"ip_location"})
            }

            mapping = table_map.get(platform)
            if not mapping:
                return {"data": [], "error": f"Platform {platform} results mapping not supported"}

            main_table, creator_table, main_key, creator_key, field_map = mapping

            if platform == "xhs":
                std_cols = "m.note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.time as create_time, m.liked_count, m.comment_count as comments_count, m.share_count as shared_count, m.note_url, m.ip_location, m.last_modify_ts, m.comments as comments, m.source_keyword"
            elif platform == "wb":
                std_cols = "m.note_id, m.user_id, m.nickname, m.avatar, '' as title, '' as desc, m.content, m.create_time, m.liked_count, m.comments_count, m.shared_count, m.note_url, m.ip_location, m.last_modify_ts, '' as comments, m.source_keyword"
            elif platform == "dy":
                std_cols = "m.aweme_id as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time, m.liked_count, m.comment_count as comments_count, m.share_count as shared_count, m.aweme_url as note_url, m.ip_location, m.last_modify_ts, '' as comments, m.source_keyword"
            elif platform == "bili":
                std_cols = "m.video_id as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time, m.liked_count, '0' as comments_count, m.video_share_count as shared_count, m.video_url as note_url, '' as ip_location, m.last_modify_ts, '' as comments, m.source_keyword"
            elif platform == "tieba":
                std_cols = "m.id as note_id, '' as user_id, m.user_nickname as nickname, '' as avatar, m.title, m.desc, '' as content, m.publish_time as create_time, '0' as liked_count, '0' as comments_count, '0' as shared_count, m.note_url, '' as ip_location, m.last_modify_ts, '' as comments, m.source_keyword"
            elif platform == "zhihu":
                std_cols = "m.id as note_id, m.user_id, m.user_nickname as nickname, m.user_avatar as avatar, m.title, m.desc, m.content_text as content, m.created_time as create_time, m.voteup_count as liked_count, m.comment_count as comments_count, '0' as shared_count, m.content_url as note_url, '' as ip_location, m.last_modify_ts, '' as comments, m.source_keyword"
            else:
                std_cols = "m.id as note_id, m.user_id, m.nickname, m.avatar, m.title, m.desc, '' as content, m.create_time, m.liked_count, '0' as comments_count, '0' as shared_count, '' as note_url, '' as ip_location, m.last_modify_ts, '' as comments, m.source_keyword"

            if creator_table and main_key and creator_key:
                g_col = f"c.{field_map['gender']}" if field_map.get('gender') else "NULL"
                f_col = f"c.{field_map['fans']}" if field_map.get('fans') else "NULL"
                i_col = f"c.{field_map['ip']}" if field_map.get('ip') else "NULL"
                query = f"""
                    SELECT {std_cols},
                           {g_col} as c_gender,
                           {f_col} as c_fans,
                           {i_col} as c_ip
                    FROM {main_table} m
                    LEFT JOIN {creator_table} c ON m.{main_key} = c.{creator_key}
                    WHERE m.last_modify_ts >= ? AND m.last_modify_ts <= ?
                    ORDER BY m.last_modify_ts DESC
                """
            else:
                query = f"SELECT {std_cols}, NULL as c_gender, NULL as c_fans, NULL as c_ip FROM {main_table} m WHERE m.last_modify_ts >= ? AND m.last_modify_ts <= ? ORDER BY m.last_modify_ts DESC"

            cursor.execute(query, (start_ts, end_ts))
            rows = cursor.fetchall()

            results = []
            for i, row in enumerate(rows):
                row_dict = dict(row)
                content = row_dict.get('title') or row_dict.get('desc') or row_dict.get('content') or row_dict.get('content_text') or '-'
                if len(content) > 50: content = content[:50] + '...'
                nickname = row_dict.get('nickname') or row_dict.get('user_nickname') or row_dict.get('user_name') or '-'
                likes = row_dict.get('liked_count') or row_dict.get('voteup_count') or '0'
                comments = row_dict.get('comment_count') or row_dict.get('comments_count') or row_dict.get('video_comment') or '0'

                gender = row_dict.get('gender') or row_dict.get('c_gender') or '-'
                if gender == '1': gender = '男'
                elif gender == '2': gender = '女'
                elif not gender or gender == '0': gender = '-'

                fans = row_dict.get('user_fans_count') or row_dict.get('c_fans') or row_dict.get('fans') or '-'
                ip = row_dict.get('ip_location') or row_dict.get('c_ip') or '-'

                c_time = row_dict.get('create_time')
                c_time_str = "-"
                if c_time:
                    try:
                        ts = int(c_time)
                        if ts > 100000000000:
                            ts = ts / 1000
                        c_time_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        c_time_str = str(c_time)

                link = row_dict.get('note_url') or row_dict.get('aweme_url') or row_dict.get('video_url') or row_dict.get('content_url') or '#'
                results.append({
                    "index": i + 1,
                    "content": content,
                    "nickname": nickname,
                    "gender": gender,
                    "fans": fans,
                    "ip": ip,
                    "create_time": c_time_str,
                    "stats": f"👍{likes} 💬{comments}",
                    "link": link,
                    "comments": row_dict.get("comments") or "-",
                    "source_keyword": row_dict.get("source_keyword") or "-"
                })

            return {"data": results}
        except Exception as e:
            return {"data": [], "error": str(e)}
        finally:
            if conn is not None:
                conn.close()

    return await asyncio.to_thread(_fetch)


@router.get("/task_logs/{task_id}")
async def get_task_full_logs(task_id: int):
    """Get full log file content for a specific task"""
    def _read_log() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            raise HTTPException(status_code=404, detail="Database not found")

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()
            cursor.execute("SELECT log_file_path FROM collection_log WHERE id = ?", (task_id,))
            row = cursor.fetchone()
        finally:
            if conn is not None:
                conn.close()

        if not row or not row['log_file_path']:
            raise HTTPException(status_code=404, detail="Log file path not found for this task")

        log_path = DATA_DIR.parent / row['log_file_path']
        if not log_path.exists():
            if os.path.isabs(row['log_file_path']) and os.path.exists(row['log_file_path']):
                log_path = Path(row['log_file_path'])
            else:
                raise HTTPException(status_code=404, detail=f"Log file not found at {log_path}")

        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()

        return {"content": content}

    try:
        return await asyncio.to_thread(_read_log)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/export_data")
async def export_data(payload: Dict[str, Any] = Body(...)):
    """
    Export checked items to an Excel file and update their last exported time in DB.
    """
    import random
    import string
    from tools.excel_exporter import build_notes_excel
    from tools.local_ai_tagger import sort_notes_by_real_user_voice

    items = payload.get("items", [])
    if not items:
        raise HTTPException(status_code=400, detail="No items to export")

    def _export() -> Dict[str, Any]:
        export_items = sort_notes_by_real_user_voice(items) if payload.get("sort_by_real_voice", True) else items
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            raise HTTPException(status_code=404, detail="Database not found")

        now_str = datetime.now().strftime("%Y%m%d%H%M%S")
        rand_code = ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))
        filename = f"{now_str}_{rand_code}.xlsx"

        export_dir = Path("api/webui/exports")
        export_dir.mkdir(parents=True, exist_ok=True)
        file_path = export_dir / filename

        build_notes_excel(
            items=export_items,
            file_path=file_path,
            db_path=db_path,
            update_export_history=True,
        )
        _prune_export_dir(export_dir, keep_latest=100)
        return {
            "success": True,
            "filename": filename,
            "url": f"/static/exports/{filename}"
        }

    try:
        return await asyncio.to_thread(_export)
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Export failed: {str(e)}")


def _iter_chunks(seq: list, size: int = 400):
    """Yield fixed-size chunks to stay safely below SQLite bound parameter limits."""
    for idx in range(0, len(seq), size):
        yield seq[idx:idx + size]


@router.post("/delete_items")
async def delete_selected_items(payload: Dict[str, Any] = Body(...)):
    """Delete specified checked items (and their associated comments / export history) from SQLite."""
    items = payload.get("items", [])
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="请先勾选需要删除的数据记录")

    grouped_ids: Dict[str, list] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        p = str(entry.get("platform_type") or entry.get("platform") or "").strip().lower()
        nid = str(entry.get("note_id") or entry.get("aweme_id") or entry.get("video_id") or entry.get("id") or "").strip()
        if not p or not nid:
            continue
        bucket = grouped_ids.setdefault(p, [])
        if nid not in bucket:
            bucket.append(nid)

    if not grouped_ids:
        raise HTTPException(status_code=400, detail="未找到有效的可删除记录标识")

    db_path = get_sqlite_db_path()
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Database not found")

    # (main_table, main_id_col, comment_table, comment_fk_col, main_id_is_int_pk, alt_comment_fk_source_col)
    delete_map = {
        "xhs": ("xhs_note", "note_id", "xhs_note_comment", "note_id", False, None),
        "wb": ("weibo_note", "note_id", "weibo_note_comment", "note_id", False, None),
        "dy": ("douyin_aweme", "aweme_id", "douyin_aweme_comment", "aweme_id", False, None),
        "bili": ("bilibili_video", "video_id", "bilibili_video_comment", "video_id", False, None),
        "tieba": ("tieba_note", "id", "tieba_comment", "note_id", True, "note_id"),
        "zhihu": ("zhihu_content", "id", "zhihu_comment", "content_id", True, "content_id"),
        "ks": ("kuaishou_video", "id", "kuaishou_video_comment", "video_id", True, "video_id"),
    }

    deleted_notes_count = 0
    deleted_comments_count = 0

    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing_tables = {row[0] for row in cursor.fetchall()}

        for p, raw_ids in grouped_ids.items():
            cfg = delete_map.get(p)
            if not cfg:
                continue
            main_table, main_col, comm_table, comm_col, id_is_int, alt_fk_col = cfg
            if main_table not in existing_tables:
                continue

            if id_is_int:
                target_ids = []
                for rid in raw_ids:
                    try:
                        target_ids.append(int(rid))
                    except (TypeError, ValueError):
                        continue
            else:
                target_ids = list(raw_ids)

            if not target_ids:
                continue

            for chunk in _iter_chunks(target_ids):
                placeholders = ",".join(["?"] * len(chunk))
                if comm_table in existing_tables and alt_fk_col:
                    cursor.execute(
                        f"SELECT {alt_fk_col} FROM {main_table} WHERE {main_col} IN ({placeholders})",
                        chunk,
                    )
                    comm_keys = [str(r[0]) for r in cursor.fetchall() if r[0]]
                else:
                    comm_keys = [str(v) for v in chunk]

                if comm_table in existing_tables and comm_keys:
                    fk_ph = ",".join(["?"] * len(comm_keys))
                    cursor.execute(f"DELETE FROM {comm_table} WHERE {comm_col} IN ({fk_ph})", comm_keys)
                    deleted_comments_count += max(0, int(cursor.rowcount or 0))

                cursor.execute(f"DELETE FROM {main_table} WHERE {main_col} IN ({placeholders})", chunk)
                deleted_notes_count += max(0, int(cursor.rowcount or 0))

                if "export_history" in existing_tables:
                    str_chunk = [str(v) for v in chunk]
                    ex_ph = ",".join(["?"] * len(str_chunk))
                    cursor.execute(
                        f"DELETE FROM export_history WHERE platform = ? AND note_id IN ({ex_ph})",
                        [p] + str_chunk,
                    )

        conn.commit()
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"删除选中数据失败: {str(e)}")
    finally:
        conn.close()

    return {
        "success": True,
        "deleted_notes_count": deleted_notes_count,
        "deleted_comments_count": deleted_comments_count,
        "message": f"成功删除 {deleted_notes_count} 条记录（含 {deleted_comments_count} 条关联评论）",
    }


@router.get("/filter_records")
async def get_filter_records(
    task_id: Optional[int] = Query(None, description="任务ID / 任务次数"),
    platform: Optional[str] = Query(None, description="平台"),
    filter_type: Optional[str] = Query(None, description="过滤原因类型"),
    keyword: Optional[str] = Query(None, description="关键词模糊检索"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=200, description="每页条数")
):
    """
    Query filtered post records (大V认证、字数限制、排除词、必含词) with task_id and filter options.
    """
    def _fetch() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            return {"items": [], "total": 0, "page": page, "page_size": page_size, "stats": {}}

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='filter_record'")
            if not cursor.fetchone():
                return {"items": [], "total": 0, "page": page, "page_size": page_size, "stats": {}}

            conditions = []
            params = []

            if task_id is not None and task_id > 0:
                conditions.append("task_id = ?")
                params.append(task_id)

            if platform and platform != "all":
                conditions.append("platform = ?")
                params.append(platform)

            if filter_type and filter_type != "all":
                conditions.append("filter_type = ?")
                params.append(filter_type)

            if keyword:
                kw_pat = f"%{keyword.strip()}%"
                conditions.append("(title LIKE ? OR content LIKE ? OR nickname LIKE ? OR filter_reason LIKE ?)")
                params.extend([kw_pat, kw_pat, kw_pat, kw_pat])

            where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""

            cursor.execute(f"SELECT COUNT(*) FROM filter_record{where_clause}", params)
            total = cursor.fetchone()[0]

            cursor.execute(f"SELECT filter_type, COUNT(*) as count FROM filter_record{where_clause} GROUP BY filter_type", params)
            stats = {row["filter_type"]: row["count"] for row in cursor.fetchall()}

            offset = (page - 1) * page_size
            query_sql = f"""
                SELECT id, task_id, platform, note_id, title, content, nickname, user_id,
                       filter_type, filter_reason, note_url, create_time, filter_time, add_ts
                FROM filter_record
                {where_clause}
                ORDER BY id DESC
                LIMIT ? OFFSET ?
            """
            cursor.execute(query_sql, params + [page_size, offset])
            items = [dict(row) for row in cursor.fetchall()]

            return {
                "items": items,
                "total": total,
                "page": page,
                "page_size": page_size,
                "stats": stats
            }
        finally:
            if conn is not None:
                conn.close()

    try:
        return await asyncio.to_thread(_fetch)
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Failed to fetch filter records: {str(e)}")


@router.get("/filter_tasks")
async def get_filter_tasks():
    """
    Get task list with filter records count for dropdown selector.
    """
    def _fetch() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            return {"tasks": []}

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='filter_record'")
            if not cursor.fetchone():
                return {"tasks": []}

            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='collection_log'")
            has_collection_log = bool(cursor.fetchone())

            if has_collection_log:
                sql = """
                    SELECT f.task_id, COUNT(f.id) as filter_count,
                           c.platform, c.crawler_type, c.keyword, c.start_time, c.status
                    FROM filter_record f
                    LEFT JOIN collection_log c ON f.task_id = c.id
                    GROUP BY f.task_id
                    ORDER BY f.task_id DESC
                """
            else:
                sql = """
                    SELECT task_id, COUNT(id) as filter_count,
                           platform, '' as crawler_type, '' as keyword, filter_time as start_time, '' as status
                    FROM filter_record
                    GROUP BY task_id
                    ORDER BY task_id DESC
                """

            cursor.execute(sql)
            return {"tasks": [dict(row) for row in cursor.fetchall()]}
        finally:
            if conn is not None:
                conn.close()

    try:
        return await asyncio.to_thread(_fetch)
    except Exception as e:
        import traceback
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Failed to fetch filter tasks: {str(e)}")


@router.post("/filter_records/clear")
async def clear_filter_records(task_id: Optional[int] = Query(None)):
    """
    Clear filter records (all or for a specific task).
    """
    def _clear() -> Dict[str, Any]:
        db_path = get_sqlite_db_path()
        if not db_path.exists():
            return {"success": True, "deleted_count": 0}

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=False)
            cursor = conn.cursor()

            if task_id is not None and task_id > 0:
                cursor.execute("DELETE FROM filter_record WHERE task_id = ?", (task_id,))
            else:
                cursor.execute("DELETE FROM filter_record")

            deleted_count = cursor.rowcount
            conn.commit()
            return {"success": True, "deleted_count": deleted_count}
        finally:
            if conn is not None:
                conn.close()

    try:
        return await asyncio.to_thread(_clear)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear filter records: {str(e)}")




@router.post("/mark_creator_sales")
async def mark_creator_sales(payload: Dict[str, Any] = Body(...)):
    """人工标记 / 撤销「作者是保险销售」，用于对自动判定结果做后期修补（目前支持小红书）。

    - action=mark：写 xhs_creator 人工结论，并把该作者名下所有笔记的「博主是否保险销售」置为是，
      笔记数据属性同步归为「同行营销」，避免人工修补后仍被当成真实客户发声。
    - action=unmark：置为否，并把因「人工标记 / 保险销售识别」被改成同行营销的笔记还原为普通内容。
    """
    platform = str(payload.get("platform") or "xhs").strip().lower()
    user_id = str(payload.get("user_id") or "").strip()
    nickname = str(payload.get("nickname") or "").strip()
    action = str(payload.get("action") or "mark").strip().lower()

    if action not in ("mark", "unmark"):
        raise HTTPException(status_code=400, detail="action 仅支持 mark 或 unmark")
    if not user_id:
        raise HTTPException(status_code=400, detail="缺少作者 user_id，无法标记")
    if platform != "xhs":
        raise HTTPException(status_code=400, detail="目前仅支持对小红书作者进行人工标记")

    def _apply() -> Dict[str, Any]:
        import time

        db_path = get_sqlite_db_path()
        if not db_path.exists():
            raise HTTPException(status_code=404, detail="数据库文件不存在")

        now_ms = int(time.time() * 1000)
        flag = 1 if action == "mark" else 0
        reason = (
            "人工标记：运营确认为保险销售（后期修补）"
            if flag == 1
            else "人工标记：运营确认为非保险销售（撤销自动判定）"
        )

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = _open_sqlite(db_path, row_factory=True)
            cursor = conn.cursor()

            cursor.execute(
                "SELECT id, nickname FROM xhs_creator WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,),
            )
            existing = cursor.fetchone()
            if existing:
                cursor.execute(
                    "UPDATE xhs_creator SET "
                    "nickname = COALESCE(NULLIF(?, ''), nickname), "
                    "is_insurance_sales = ?, insurance_sales_reason = ?, "
                    "insurance_sales_source = 'manual', insurance_checked_ts = ?, last_modify_ts = ? "
                    "WHERE id = ?",
                    (nickname, flag, reason, now_ms, now_ms, existing["id"]),
                )
            else:
                cursor.execute(
                    "INSERT INTO xhs_creator "
                    "(user_id, nickname, add_ts, last_modify_ts, is_insurance_sales, "
                    "insurance_sales_reason, insurance_sales_source, insurance_checked_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'manual', ?)",
                    (user_id, nickname, now_ms, now_ms, flag, reason, now_ms),
                )

            if flag == 1:
                cursor.execute(
                    "UPDATE xhs_note SET creator_is_insurance_sales = 1, "
                    "creator_insurance_reason = ?, quality_tag = 'peer_marketing', "
                    "quality_reason = ?, last_modify_ts = ? WHERE user_id = ?",
                    (reason, f"[人工标记] {reason}", now_ms, user_id),
                )
                updated_notes = cursor.rowcount
            else:
                cursor.execute(
                    "UPDATE xhs_note SET creator_is_insurance_sales = 0, "
                    "creator_insurance_reason = ?, last_modify_ts = ? WHERE user_id = ?",
                    (reason, now_ms, user_id),
                )
                updated_notes = cursor.rowcount
                cursor.execute(
                    "UPDATE xhs_note SET quality_tag = 'normal', quality_reason = '' "
                    "WHERE user_id = ? AND quality_tag = 'peer_marketing' "
                    "AND (quality_reason LIKE '[人工标记]%' OR quality_reason LIKE '[保险销售识别]%')",
                    (user_id,),
                )

            conn.commit()

            cursor.execute("SELECT COUNT(*) AS cnt FROM xhs_note WHERE user_id = ?", (user_id,))
            affected = int(cursor.fetchone()["cnt"] or 0)
            return {
                "success": True,
                "action": action,
                "user_id": user_id,
                "nickname": nickname or (existing["nickname"] if existing else ""),
                "affected_notes": affected,
                "updated_notes": updated_notes,
                "msg": ("已标记该博主为保险销售" if flag == 1 else "已撤销该博主的保险销售标记")
                       + f"（该作者名下共 {affected} 条笔记）",
            }
        except sqlite3.Error as e:
            raise HTTPException(status_code=500, detail=f"标记失败: {e}")
        finally:
            if conn is not None:
                conn.close()

    return await asyncio.to_thread(_apply)
