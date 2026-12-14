# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/database/db_session.py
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

import os
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from contextlib import asynccontextmanager
from .models import Base
import config
from config.db_config import mysql_db_config, sqlite_db_config, postgres_db_config

# Keep a cache of engines
_engines = {}
_engine_urls = {}


async def create_database_if_not_exists(db_type: str):
    if db_type == "mysql" or db_type == "db":
        # Connect to the server without a database
        server_url = f"mysql+asyncmy://{mysql_db_config['user']}:{mysql_db_config['password']}@{mysql_db_config['host']}:{mysql_db_config['port']}"
        engine = create_async_engine(server_url, echo=False)
        try:
            async with engine.connect() as conn:
                await conn.execute(text(f"CREATE DATABASE IF NOT EXISTS {mysql_db_config['db_name']}"))
        finally:
            await engine.dispose()
    elif db_type == "postgres":
        # Connect to the default 'postgres' database
        server_url = f"postgresql+asyncpg://{postgres_db_config['user']}:{postgres_db_config['password']}@{postgres_db_config['host']}:{postgres_db_config['port']}/postgres"
        print(f"[init_db] Connecting to Postgres: host={postgres_db_config['host']}, port={postgres_db_config['port']}, user={postgres_db_config['user']}, dbname=postgres")
        # Isolation level AUTOCOMMIT is required for CREATE DATABASE
        engine = create_async_engine(server_url, echo=False, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                # Check if database exists
                result = await conn.execute(text(f"SELECT 1 FROM pg_database WHERE datname = '{postgres_db_config['db_name']}'"))
                if not result.scalar():
                    await conn.execute(text(f"CREATE DATABASE {postgres_db_config['db_name']}"))
        finally:
            await engine.dispose()


def _configure_sqlite_engine(engine) -> None:
    """Enable WAL journal mode and generous busy_timeout on every SQLite connection."""
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            pass
        finally:
            cursor.close()


def get_async_engine(db_type: str = None):
    if db_type is None:
        db_type = config.SAVE_DATA_OPTION

    if db_type in ["json", "jsonl", "csv", "excel", "mongodb"]:
        return None

    if db_type == "sqlite":
        db_path = sqlite_db_config['db_path']
        parent_dir = os.path.dirname(db_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        db_url = f"sqlite+aiosqlite:///{db_path}"
        connect_args = {"timeout": 30.0}
    elif db_type == "mysql" or db_type == "db":
        db_url = f"mysql+asyncmy://{mysql_db_config['user']}:{mysql_db_config['password']}@{mysql_db_config['host']}:{mysql_db_config['port']}/{mysql_db_config['db_name']}"
        connect_args = {}
    elif db_type == "postgres":
        db_url = f"postgresql+asyncpg://{postgres_db_config['user']}:{postgres_db_config['password']}@{postgres_db_config['host']}:{postgres_db_config['port']}/{postgres_db_config['db_name']}"
        connect_args = {}
    else:
        raise ValueError(f"Unsupported database type: {db_type}")

    if db_type in _engines:
        if _engine_urls.get(db_type) == db_url:
            return _engines[db_type]
        # Path/config changed cleanly: drop stale cached entry (disposal handled via delete_all_tables/dispose_all_engines)
        _engines.pop(db_type, None)

    engine = create_async_engine(db_url, echo=False, connect_args=connect_args)
    if db_type == "sqlite":
        _configure_sqlite_engine(engine)
    _engines[db_type] = engine
    _engine_urls[db_type] = db_url
    return engine


async def create_tables(db_type: str = None):
    if db_type is None:
        db_type = config.SAVE_DATA_OPTION
    await create_database_if_not_exists(db_type)
    engine = get_async_engine(db_type)
    if engine:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            
            for _col_ddl in (
                "ALTER TABLE topic_task ADD COLUMN start_date VARCHAR(32) DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN end_date VARCHAR(32) DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN max_notes_count INTEGER DEFAULT 20",
                "ALTER TABLE topic_task ADD COLUMN weibo_exclude_verified_users INTEGER DEFAULT 1",
                "ALTER TABLE topic_task ADD COLUMN max_text_length INTEGER DEFAULT 0",
                "ALTER TABLE topic_task ADD COLUMN main_mandatory_keyword VARCHAR(255) DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN exclude_keywords VARCHAR(255) DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN search_sort_type VARCHAR(32) DEFAULT 'latest'",
                "ALTER TABLE topic_task ADD COLUMN enable_comments INTEGER DEFAULT 1",
                "ALTER TABLE topic_task ADD COLUMN enable_sub_comments INTEGER DEFAULT 0",
                "ALTER TABLE topic_task ADD COLUMN enable_peer_filter INTEGER DEFAULT 1",
                "ALTER TABLE topic_task ADD COLUMN peer_filter_action VARCHAR(32) DEFAULT 'tag'",
                "ALTER TABLE topic_task ADD COLUMN real_user_keywords TEXT DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN peer_author_keywords TEXT DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN peer_title_keywords TEXT DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN peer_text_keywords TEXT DEFAULT ''",
                "ALTER TABLE topic_task ADD COLUMN peer_emoji_threshold INTEGER DEFAULT 3",
                "ALTER TABLE topic_sub_task ADD COLUMN search_sort_type VARCHAR(32) DEFAULT 'latest'",
                "ALTER TABLE xhs_note ADD COLUMN quality_tag VARCHAR(32) DEFAULT 'normal'",
                "ALTER TABLE xhs_note ADD COLUMN quality_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN is_pushed INTEGER DEFAULT 0",
                "ALTER TABLE xhs_note ADD COLUMN ai_is_marketing INTEGER DEFAULT -1",
                "ALTER TABLE xhs_note ADD COLUMN has_real_user_voice INTEGER DEFAULT -1",
                "ALTER TABLE xhs_note ADD COLUMN real_user_voice_location VARCHAR(32) DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN real_user_voice_times TEXT DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN real_user_voice_comments TEXT DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN ai_tag_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN ai_model VARCHAR(64) DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN ai_tagged_ts BIGINT DEFAULT 0",
                "ALTER TABLE xhs_note ADD COLUMN creator_is_insurance_sales INTEGER DEFAULT -1",
                "ALTER TABLE xhs_note ADD COLUMN creator_insurance_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN insurance_type VARCHAR(64) DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN collect_source VARCHAR(16) DEFAULT ''",
                "ALTER TABLE xhs_note ADD COLUMN affluence_score INTEGER DEFAULT -1",
                "ALTER TABLE xhs_note ADD COLUMN affluence_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_note_comment ADD COLUMN affluence_score INTEGER DEFAULT -1",
                "ALTER TABLE xhs_note_comment ADD COLUMN affluence_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_creator ADD COLUMN affluence_score INTEGER DEFAULT -1",
                "ALTER TABLE xhs_creator ADD COLUMN affluence_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_creator ADD COLUMN affluence_source VARCHAR(32) DEFAULT ''",
                "ALTER TABLE xhs_creator ADD COLUMN affluence_checked_ts BIGINT DEFAULT 0",
                "ALTER TABLE xhs_creator ADD COLUMN is_insurance_sales INTEGER DEFAULT -1",
                "ALTER TABLE xhs_creator ADD COLUMN insurance_sales_reason TEXT DEFAULT ''",
                "ALTER TABLE xhs_creator ADD COLUMN insurance_sales_source VARCHAR(32) DEFAULT ''",
                "ALTER TABLE xhs_creator ADD COLUMN insurance_checked_ts BIGINT DEFAULT 0",
                "ALTER TABLE xhs_creator ADD COLUMN recent_note_titles TEXT DEFAULT ''",
                "ALTER TABLE monitor_task ADD COLUMN batch_count INTEGER DEFAULT 0",
                "ALTER TABLE monitor_task ADD COLUMN is_crawling INTEGER DEFAULT 0",
                "ALTER TABLE monitor_record ADD COLUMN batch_type VARCHAR(32) DEFAULT 'chunk_ongoing'",
                "ALTER TABLE monitor_task ADD COLUMN extra_config TEXT DEFAULT ''",
            ):
                try:
                    async with conn.begin_nested():
                        await conn.execute(text(_col_ddl))
                except Exception:
                    pass


@asynccontextmanager
async def get_session() -> AsyncSession:
    engine = get_async_engine(config.SAVE_DATA_OPTION)
    if not engine:
        yield None
        return
    AsyncSessionFactory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    session = AsyncSessionFactory()
    try:
        yield session
        await session.commit()
    except Exception as e:
        await session.rollback()
        raise e
    finally:
        await session.close()


async def dispose_all_engines():
    """Close and dispose all cached engines"""
    for engine in list(_engines.values()):
        await engine.dispose()
    _engines.clear()
    _engine_urls.clear()
    print("🔌 All database engines disposed.")


async def delete_all_tables(db_type: str = None):
    """Drop all tables from the database by disposing engines and deleting file"""
    if db_type is None:
        db_type = config.SAVE_DATA_OPTION

    # 1. First dispose all connections to release file locks
    await dispose_all_engines()

    # 2. If it's sqlite, safely delete the main DB file and any WAL/SHM/journal sidecars
    if db_type == "sqlite":
        db_path = sqlite_db_config['db_path']
        for target_path in (db_path, f"{db_path}-wal", f"{db_path}-shm", f"{db_path}-journal"):
            if os.path.exists(target_path):
                try:
                    os.remove(target_path)
                    if target_path == db_path:
                        print(f"🔥 SQLite database file deleted: {db_path}")
                except Exception as e:
                    print(f"⚠️ Failed to delete file {target_path}: {e}")
    
    # 3. Fallback/Other DBs: Try drop_all
    engine = get_async_engine(db_type)
    if engine:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        print(f"🗑️ All tables dropped for {db_type}")
