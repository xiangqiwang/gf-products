# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/api/routers/crawler.py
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

from fastapi import APIRouter, HTTPException

from ..schemas import CrawlerStartRequest, CrawlerStatusResponse
from ..services import crawler_manager

router = APIRouter(prefix="/crawler", tags=["crawler"])


@router.post("/start")
async def start_crawler(request: CrawlerStartRequest):
    """Start crawler task"""
    success = await crawler_manager.start(request)
    if not success:
        # Handle concurrent/duplicate requests: if process is already running, return 400 instead of 500
        if crawler_manager.process and crawler_manager.process.poll() is None:
            raise HTTPException(status_code=400, detail="Crawler is already running")
        raise HTTPException(status_code=500, detail="Failed to start crawler")

    return {"status": "ok", "message": "Crawler started successfully"}


@router.post("/stop")
async def stop_crawler():
    """Stop crawler task"""
    success = await crawler_manager.stop()
    if not success:
        # Handle concurrent/duplicate requests: if process already exited/doesn't exist, return 400 instead of 500
        if not crawler_manager.process or crawler_manager.process.poll() is not None:
            raise HTTPException(status_code=400, detail="No crawler is running")
        raise HTTPException(status_code=500, detail="Failed to stop crawler")

    return {"status": "ok", "message": "Crawler stopped successfully"}


@router.get("/status", response_model=CrawlerStatusResponse)
async def get_crawler_status():
    """Get crawler status"""
    return crawler_manager.get_status()


@router.get("/logs")
async def get_logs(limit: int = 100):
    """Get recent logs"""
    logs = crawler_manager.logs[-limit:] if limit > 0 else crawler_manager.logs
    return {"logs": [log.model_dump() for log in logs]}


@router.post("/clear_login_state")
async def clear_login_state(platform: str = "xhs"):
    """Clear login state, cookies, and cached user data directory for specified platform (default xhs)"""
    import os
    import shutil
    from config import base_config as config
    from tools import utils

    if not platform:
        platform = "xhs"

    cleared_info = []

    # 1. If cdp_browser_manager has active browser_context, clear browser context cookies
    try:
        from tools.cdp_browser import cdp_browser_manager
        if cdp_browser_manager and cdp_browser_manager.browser_context:
            await cdp_browser_manager.browser_context.clear_cookies()
            cleared_info.append("Live CDP browser cookies cleared")
    except Exception as e:
        utils.logger.warning(f"[clear_login_state] Failed to clear CDP cookies: {e}")

    # 2. Delete user data directory cache files for the platform
    user_data_dir = config.USER_DATA_DIR % platform if "%s" in config.USER_DATA_DIR else f"{platform}_user_data_dir"
    dirs_to_check = [
        user_data_dir,
        f"{platform}_user_data_dir",
        f"browser_data/{platform}_user_data_dir"
    ]
    for ud_dir in dirs_to_check:
        if os.path.exists(ud_dir):
            try:
                shutil.rmtree(ud_dir, ignore_errors=True)
                cleared_info.append(f"Directory {ud_dir} deleted")
            except Exception as e:
                utils.logger.warning(f"[clear_login_state] Failed to delete user data dir {ud_dir}: {e}")

    # 3. Clear cookie files in data directory or workspace
    cookie_files = [
        f"data/{platform}_cookies.json",
        f"data/{platform}_cookies.txt",
        f"{platform}_cookies.json",
        f"{platform}_cookies.txt"
    ]
    for cf in cookie_files:
        if os.path.exists(cf):
            try:
                os.remove(cf)
                cleared_info.append(f"Cookie file {cf} removed")
            except Exception:
                pass

    # 4. Reset in-memory config cookies
    if hasattr(config, "COOKIES"):
        config.COOKIES = ""
        cleared_info.append("In-memory config.COOKIES reset")

    return {
        "status": "ok",
        "platform": platform,
        "message": f"小红书 (XHS) 登录态与 Cookie 缓存已成功重置！",
        "details": cleared_info
    }
