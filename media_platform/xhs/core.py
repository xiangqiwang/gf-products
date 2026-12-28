# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/xhs/core.py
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
import random
import math
import time
from asyncio import Task
from typing import Dict, List, Optional

from playwright.async_api import (
    BrowserContext,
    BrowserType,
    Page,
    Playwright,
    async_playwright,
)
from tenacity import RetryError

import config
from base.base_crawler import AbstractCrawler
from model.m_xiaohongshu import NoteUrlInfo, CreatorUrlInfo
from proxy.proxy_ip_pool import IpInfoModel, create_ip_pool
from store import xhs as xhs_store
from tools import utils
from tools.cdp_browser import CDPBrowserManager
from var import crawler_type_var, source_keyword_var

import re
import datetime
from .client import XiaoHongShuClient
from .exception import DataFetchError, FATAL_CRAWL_ERRORS, IPBlockError, NoteNotFoundError, RiskControlError
from .field import SearchSortType
from .help import (
    get_search_id,
    inspect_xhs_cookie_context,
    is_xhs_verify_or_captcha_page,
    parse_creator_info_from_url,
    parse_note_info_from_note_url,
)
from .login import XiaoHongShuLogin


class XiaoHongShuCrawler(AbstractCrawler):
    context_page: Page
    xhs_client: XiaoHongShuClient
    browser_context: BrowserContext
    cdp_manager: Optional[CDPBrowserManager]

    def __init__(self) -> None:
        self.index_url = "https://www.rednote.com" if config.XHS_INTERNATIONAL else "https://www.xiaohongshu.com"
        self.cookie_urls = [self.index_url]
        # self.user_agent = utils.get_user_agent()
        self.user_agent = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        self.cdp_manager = None
        self.browser = None
        self.browser_context = None
        self.ip_proxy_pool = None  # Proxy IP pool for automatic proxy refresh
        self._note_date_cache: Dict[str, str] = {}
        # 本轮剩余可补抓的「规则已判营销」笔记作者主页预算（0 表示本轮不再补抓）
        self._creator_backfill_remaining = int(
            getattr(config, "CREATOR_BACKFILL_MAX_PER_ROUND", 30) or 0
        )

    async def start(self) -> None:
        playwright_proxy_format, httpx_proxy_format = None, None
        if config.ENABLE_IP_PROXY:
            self.ip_proxy_pool = await create_ip_pool(config.IP_PROXY_POOL_COUNT, enable_validate_ip=True)
            ip_proxy_info: IpInfoModel = await self.ip_proxy_pool.get_proxy()
            playwright_proxy_format, httpx_proxy_format = utils.format_proxy_info(ip_proxy_info)

        async with async_playwright() as playwright:
            try:
                # Choose launch mode based on configuration
                if config.ENABLE_CDP_MODE:
                    utils.logger.info("[XiaoHongShuCrawler] Launching browser using CDP mode")
                    self.browser_context = await self.launch_browser_with_cdp(
                        playwright,
                        playwright_proxy_format,
                        self.user_agent,
                        headless=config.CDP_HEADLESS,
                    )
                else:
                    utils.logger.info("[XiaoHongShuCrawler] Launching browser using standard mode")
                    # Launch a browser context.
                    chromium = playwright.chromium
                    self.browser_context = await self.launch_browser(
                        chromium,
                        playwright_proxy_format,
                        self.user_agent,
                        headless=config.HEADLESS,
                    )
                    # stealth.min.js is a js script to prevent the website from detecting the crawler.
                    await self.browser_context.add_init_script(path="libs/stealth.min.js")

                self.context_page = await self.get_or_create_page(self.browser_context)
                explore_url = f"{self.index_url}/explore"
                max_retries = 3
                for attempt in range(1, max_retries + 1):
                    try:
                        await self.context_page.goto(explore_url, timeout=30000, wait_until="domcontentloaded")
                        break
                    except Exception as e:
                        if attempt == max_retries:
                            utils.logger.error(f"[XiaoHongShuCrawler] Failed to navigate to {explore_url} after {max_retries} attempts: {e}")
                            raise
                        utils.logger.warning(f"[XiaoHongShuCrawler] Error navigating to {explore_url} (attempt {attempt}/{max_retries}): {e}. Retrying in 2s...")
                        await asyncio.sleep(2)

                await asyncio.sleep(1.2)
                try:
                    is_slider, reason_detail = await self._check_browser_slider_captcha(self.context_page)
                    if is_slider:
                        msg = f"[小红书风控提醒] 启动时检测到浏览器滑块/安全验证 (Verifytype=slider, {reason_detail})"
                        utils.logger.warning(msg)
                        raise RiskControlError(msg, status_code=461, verify_type="slider")
                except RiskControlError:
                    raise
                except Exception:
                    pass

                # Create a client to interact with the Xiaohongshu website.
                self.xhs_client = await self.create_xhs_client(httpx_proxy_format)

                # Check if Cookie context (e.g., xsecappid) was overwritten by another page (fe-login, captcha, etc.)
                ctx_check = inspect_xhs_cookie_context(self.xhs_client.cookie_dict, getattr(self.context_page, "url", ""))
                if ctx_check.get("polluted_xsecappid"):
                    utils.logger.warning(
                        f"[XiaoHongShuCrawler] {ctx_check['reason']}，尝试重新访问 {explore_url} 刷新 PC Web 上下文..."
                    )
                    try:
                        await self.context_page.goto(explore_url, timeout=30000, wait_until="domcontentloaded")
                        await asyncio.sleep(2.0)
                        recheck_url = self.context_page.url or ""
                        is_slider, reason_detail = await self._check_browser_slider_captcha(self.context_page)
                        if is_slider:
                            msg = f"[小红书风控提醒] 刷新首页时检测到浏览器滑块/安全验证 (Verifytype=slider, {reason_detail})"
                            utils.logger.warning(msg)
                            raise RiskControlError(msg, status_code=461, verify_type="slider")
                        await self.xhs_client.update_cookies(browser_context=self.browser_context, urls=self.cookie_urls)
                        browser_env = await self._extract_browser_env()
                        self.xhs_client._sign_ctx.update_browser_env(
                            user_agent=browser_env.get("ua", ""),
                            platform_hint=browser_env.get("platform", ""),
                            browser_b1=browser_env.get("b1", ""),
                        )
                        ctx_check = inspect_xhs_cookie_context(self.xhs_client.cookie_dict, recheck_url)
                    except RiskControlError:
                        raise
                    except Exception as refresh_err:
                        utils.logger.warning(f"[XiaoHongShuCrawler] 刷新首页恢复 Cookie 上下文异常: {refresh_err}")

                    if ctx_check.get("polluted_xsecappid"):
                        msg = (
                            f"[小红书风控提醒] {ctx_check['reason']} (Verifytype=cookie_context)。"
                            "为防止异常 Cookie 触发 461 封控，已中止本轮抓取"
                        )
                        utils.logger.error(msg)
                        raise RiskControlError(msg, status_code=461, verify_type="cookie_context")

                try:
                    is_logged_in = await self.xhs_client.pong()
                except RiskControlError as rc_err:
                    utils.logger.warning(
                        f"[XiaoHongShuCrawler.start] 启动登录自检遇到风控限制 ({rc_err})，"
                        "不弹窗扫码，交由调度器立即暂停告警"
                    )
                    raise

                if not is_logged_in:
                    login_obj = XiaoHongShuLogin(
                        login_type=config.LOGIN_TYPE,
                        login_phone="",  # input your phone number
                        browser_context=self.browser_context,
                        context_page=self.context_page,
                        cookie_str=config.COOKIES,
                    )
                    await login_obj.begin()
                    await self.xhs_client.update_cookies(
                        browser_context=self.browser_context,
                        urls=self.cookie_urls,
                    )
                    post_login_env = await self._extract_browser_env()
                    self.xhs_client._sign_ctx.update_browser_env(
                        user_agent=post_login_env.get("ua", ""),
                        platform_hint=post_login_env.get("platform", ""),
                        browser_b1=post_login_env.get("b1", ""),
                    )

                count = 0
                crawler_type_var.set(config.CRAWLER_TYPE)
                if config.CRAWLER_TYPE == "search":
                    count = await self.search()
                elif config.CRAWLER_TYPE == "detail":
                    count = await self.get_specified_notes()
                elif config.CRAWLER_TYPE == "creator":
                    count = await self.get_creators_and_notes()

                utils.logger.info("[XiaoHongShuCrawler.start] Xhs Crawler finished ...")
                return count
            finally:
                try:
                    await self.close()
                except Exception as close_err:
                    utils.logger.debug(f"[XiaoHongShuCrawler.start] Close cleanup error: {close_err}")

    @staticmethod
    def _resolve_search_date_bounds() -> tuple[str, str]:
        """Return validated (start_date, end_date) strings for search filtering."""
        start_filter = (config.START_DATE or "").strip()
        end_filter = (config.END_DATE or "").strip()
        if start_filter and end_filter and start_filter > end_filter:
            utils.logger.warning(
                f"[XiaoHongShuCrawler.search] Invalid date range: start_date ({start_filter}) > end_date ({end_filter}). Ignoring end_date filter."
            )
            end_filter = ""
        return start_filter, end_filter

    @staticmethod
    def _evaluate_note_date_window(post_date_str: str, start_filter: str, end_filter: str) -> tuple[bool, bool]:
        """Check whether post_date_str falls outside [start_filter, end_filter] and if older than start."""
        if not post_date_str:
            return False, False
        is_older_than_start = bool(start_filter and post_date_str < start_filter)
        is_out_of_range = is_older_than_start or bool(end_filter and post_date_str > end_filter)
        return is_out_of_range, is_older_than_start

    @staticmethod
    def _record_out_of_range_skip(
        note_id: str,
        post_date_str: str,
        is_older_than_start: bool,
        sort_type: str,
        start_filter: str,
        date_range_label: str,
        item_consecutive_skips: int,
        max_older_or_dup_streak: int,
        from_cache: bool,
    ) -> tuple[int, bool]:
        """Log out-of-range skip consistently and advance consecutive-older early-stop counter."""
        if is_older_than_start and sort_type == "latest":
            item_consecutive_skips += 1
            if from_cache:
                utils.logger.info(
                    f"⚡ [本地时间缓存跳过] 笔记 {note_id} 发布日期 {post_date_str} 早于 {start_filter}，0延迟跳过详情请求 "
                    f"(Consecutive older skips: {item_consecutive_skips}/{max_older_or_dup_streak})"
                )
            else:
                utils.logger.info(
                    f"[XiaoHongShuCrawler.search] Note date {post_date_str} is earlier than start_date {start_filter}. "
                    f"Consecutive older skips: {item_consecutive_skips}/{max_older_or_dup_streak}."
                )
            if item_consecutive_skips >= max_older_or_dup_streak:
                utils.logger.warning(
                    f"[XiaoHongShuCrawler.search] Stopped early: {max_older_or_dup_streak} consecutive items were older/duplicate vs {start_filter or '历史库'}."
                )
                return item_consecutive_skips, True
            return item_consecutive_skips, False

        if from_cache:
            utils.logger.info(
                f"⚡ [本地时间缓存跳过] 笔记 {note_id} 发布日期 {post_date_str} 超出目标区间 ({date_range_label})，0延迟跳过详情请求。"
            )
        else:
            utils.logger.info(
                f"[XiaoHongShuCrawler.search] Note date {post_date_str} is out of range ({date_range_label}). Skipping."
            )
        return item_consecutive_skips, False

    @staticmethod
    def _normalize_post_time(raw_time) -> tuple[int, str]:
        """Normalize raw note timestamp to (ts_ms, 'YYYY-MM-DD') using store helper when available."""
        norm_fn = getattr(xhs_store, "normalize_note_post_time", None)
        if callable(norm_fn):
            return norm_fn(raw_time)
        if not raw_time:
            return 0, ""
        try:
            ts_val = float(raw_time)
            if ts_val <= 0:
                return 0, ""
            ts_ms = int(ts_val * 1000) if ts_val < 10_000_000_000 else int(ts_val)
            return ts_ms, datetime.datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError, OSError):
            return 0, ""

    async def _preload_page_date_cache(self, items: List[Dict], cache_map: Dict[str, str]) -> None:
        """Batch-load cached publish dates from DB for unseen note IDs on the current search page."""
        batch_fn = getattr(xhs_store, "get_note_date_cache_batch", None)
        if not callable(batch_fn):
            return
        uncached_ids: List[str] = []
        for post_item in items or []:
            if post_item.get("model_type") in ("rec_query", "hot_query"):
                continue
            nid = str(post_item.get("id") or "").strip()
            if nid and nid not in cache_map:
                uncached_ids.append(nid)
        if not uncached_ids:
            return
        try:
            rows = await batch_fn(uncached_ids)
            if isinstance(rows, dict):
                for nid, meta in rows.items():
                    pdate = (meta or {}).get("post_date") if isinstance(meta, dict) else ""
                    if nid and pdate:
                        cache_map[str(nid)] = str(pdate)
        except Exception as e:
            utils.logger.debug(f"[XiaoHongShuCrawler] Date cache preload skipped: {e}")

    async def _remember_note_post_date(
        self,
        note_id: str,
        raw_time,
        keyword: str,
        cache_map: Dict[str, str],
    ) -> str:
        """Update in-memory and persistent note_id -> post_date cache after detail fetch."""
        ts_ms, post_date_str = self._normalize_post_time(raw_time)
        if not note_id or not post_date_str:
            return ""
        cache_map[str(note_id)] = post_date_str
        save_fn = getattr(xhs_store, "save_note_date_cache", None)
        if callable(save_fn):
            try:
                await save_fn(str(note_id), ts_ms, source_keyword=keyword)
            except Exception as e:
                utils.logger.debug(f"[XiaoHongShuCrawler] Date cache persist skipped for {note_id}: {e}")
        return post_date_str

    async def search(self) -> int:
        """Search for notes and retrieve their comment information."""
        utils.logger.info("[XiaoHongShuCrawler.search] Begin search Xiaohongshu keywords")
        
        # Map generic sort type to XHS specific sort type
        sort_mapping = {
            "latest": SearchSortType.LATEST,
            "general": SearchSortType.GENERAL,
            "popular": SearchSortType.MOST_POPULAR
        }
        
        # Split search_sort_type by comma (could contain multiple values e.g. "latest,general,popular")
        sort_types = [t.strip() for t in re.split(r"[,，]+", config.SEARCH_SORT_TYPE or "") if t.strip()]
        if not sort_types:
            sort_types = ["general"]
            
        start_page = config.START_PAGE
        total_valid_count = 0
        is_monitor = bool(getattr(config, "MONITOR_MODE", False))
        target_count = config.CRAWLER_MAX_NOTES_COUNT or 20
        max_search_pages = (
            max(4, math.ceil(target_count / 20) * 2 + 2)
            if is_monitor
            else max(50, math.ceil(target_count / 20) * 3)
        )
        max_consecutive_skip_pages = 2 if (is_monitor and target_count <= 30) else 3
        max_older_or_dup_streak = 20 if (is_monitor and target_count <= 30) else 25
        start_filter, end_filter = self._resolve_search_date_bounds()
        date_range_label = f"{start_filter or '不限'}~{end_filter or '不限'}"
        date_cache = getattr(self, "_note_date_cache", None)
        if not isinstance(date_cache, dict):
            date_cache = {}
            self._note_date_cache = date_cache

        # Split keywords by English or Chinese commas: each keyword searches and counts independently in one round
        raw_keywords = [k.strip() for k in re.split(r"[,，]+", config.KEYWORDS or "") if k.strip()]
        total_keywords = len(raw_keywords)
        search_semaphore = asyncio.Semaphore(1)

        for kw_idx, keyword in enumerate(raw_keywords):
            if kw_idx > 0:
                kw_sleep = self._calc_human_delay("page")
                utils.logger.info(
                    f"[WAIT] stage=keyword secs={kw_sleep} kw={keyword} {kw_idx + 1}/{total_keywords} | 切换关键词，拟人停顿"
                )
                await asyncio.sleep(kw_sleep)

            source_keyword_var.set(keyword)
            kw_valid_count = 0
            consecutive_skip_pages = 0
            next_rest_at = random.randint(4, 9)
            utils.logger.info(
                f"[XiaoHongShuCrawler.search] Current search keyword ({kw_idx + 1}/{total_keywords}): {keyword} (quota: {target_count})"
            )

            for sort_type in sort_types:
                if kw_valid_count >= target_count:
                    break
                
                sort_names = {
                    "latest": "最新",
                    "general": "综合",
                    "popular": "热门"
                }
                sort_display = sort_names.get(sort_type, sort_type)
                utils.logger.info(f"正在用【{sort_display}】的方式进行搜索")
                
                xhs_sort = sort_mapping.get(sort_type, SearchSortType.GENERAL)
                page = start_page
                search_id = get_search_id()
                item_consecutive_skips = 0
                break_while = False
                
                while kw_valid_count < target_count and page <= max_search_pages:
                    if break_while:
                        break
                    try:
                        utils.logger.info(f"[XiaoHongShuCrawler.search] search Xiaohongshu keyword: {keyword}, page: {page}, sort: {xhs_sort.value}")
                        notes_res = await self.xhs_client.get_note_by_keyword(
                            keyword=keyword,
                            search_id=search_id,
                            page=page,
                            sort=xhs_sort,
                        )
                        
                        if not notes_res or not notes_res.get("items"):
                            utils.logger.info(f"[XiaoHongShuCrawler.search] No more results for keyword {keyword} at page {page} with sort {xhs_sort.value}")
                            break
                            
                        page_valid_count = 0
                        note_ids: List[str] = []
                        xsec_tokens: List[str] = []
                        fetched_comments_in_page = False
                        page_items = notes_res.get("items", [])
                        await self._preload_page_date_cache(page_items, date_cache)
                        
                        # Optimization: Process notes one by one to avoid fetching redundant details
                        # If we only need 1 note, we stop after the first successful fetch.
                        for post_item in page_items:
                            if post_item.get("model_type") in ("rec_query", "hot_query"):
                                continue
                                
                            # Stop if we already have enough notes for this keyword
                            if kw_valid_count >= target_count:
                                break

                            # 随机浏览节奏：每采集随机 4~9 条笔记后，模拟人类不规律长停顿
                            if kw_valid_count >= next_rest_at and kw_valid_count < target_count:
                                batch_pause = self._calc_human_delay("batch_pause")
                                utils.logger.info(f"[WAIT] stage=batch_pause secs={batch_pause} | 随机小憩，模拟真人浏览节奏")
                                await asyncio.sleep(batch_pause)
                                next_rest_at = kw_valid_count + random.randint(4, 9)
                                
                            note_id = post_item.get("id")
                            xsec_source = post_item.get("xsec_source")
                            xsec_token = post_item.get("xsec_token")
                            
                            # Check if duplicate or already pushed / in DB
                            note_state = await xhs_store.check_note_state(note_id)
                            if note_state["exists"]:
                                should_skip_existing = (
                                    note_state["is_pushed"]
                                    or is_monitor
                                    or str(note_state["title"]).startswith("[重复]")
                                )
                                if should_skip_existing:
                                    log_msg = (
                                        f"发现已推送过的历史笔记 (note_id: {note_id})，直接跳过以彻底去重。"
                                        if note_state["is_pushed"]
                                        else f"⏭️ [监控增量去重] 数据库已收录历史/未推送笔记 (note_id: {note_id})，跳过详情与评论抓取，避免重复回炉。"
                                    )
                                    utils.logger.info(log_msg)
                                    if is_monitor and sort_type == "latest" and page > 1:
                                        item_consecutive_skips += 1
                                        if item_consecutive_skips >= max_older_or_dup_streak:
                                            utils.logger.info(
                                                f"[XiaoHongShuCrawler.search] 监控早停: 第{page}页起连续 {item_consecutive_skips} 条均已收录/早于起始时间，停止向后翻页。"
                                            )
                                            break_while = True
                                            break
                                    continue
                                utils.logger.info(f"发现重复素材 (note_id: {note_id})，将打上重复标志。")

                            cached_date = date_cache.get(str(note_id), "") if note_id else ""
                            if cached_date:
                                cached_oob, cached_older = self._evaluate_note_date_window(
                                    cached_date, start_filter, end_filter
                                )
                                if cached_oob:
                                    item_consecutive_skips, reached_limit = self._record_out_of_range_skip(
                                        note_id=str(note_id),
                                        post_date_str=cached_date,
                                        is_older_than_start=cached_older,
                                        sort_type=sort_type,
                                        start_filter=start_filter,
                                        date_range_label=date_range_label,
                                        item_consecutive_skips=item_consecutive_skips,
                                        max_older_or_dup_streak=max_older_or_dup_streak,
                                        from_cache=True,
                                    )
                                    if reached_limit:
                                        break_while = True
                                        break
                                    continue
                                
                            utils.logger.info(f"[XiaoHongShuCrawler.search] Fetching detail for note {note_id} (\033[32m[{keyword}] {kw_valid_count}/{target_count}\033[0m)")
                            
                            note_detail = await self.get_note_detail_async_task(
                                note_id=note_id,
                                xsec_source=xsec_source,
                                xsec_token=xsec_token,
                                semaphore=search_semaphore,
                            )
                            
                            if not note_detail:
                                continue
                                
                            # Date filtering logic (+ persist note_id -> post_date cache before any skip)
                            post_date_str = await self._remember_note_post_date(
                                note_id=str(note_id or ""),
                                raw_time=note_detail.get("time", 0),
                                keyword=keyword,
                                cache_map=date_cache,
                            )
                            if post_date_str:
                                is_out_of_range, is_older_than_start = self._evaluate_note_date_window(
                                    post_date_str, start_filter, end_filter
                                )
                                if is_out_of_range:
                                    # (小红书最新流常穿插约10条算法推荐/加热老帖，阈值设25避免误伤后续批次新帖)
                                    item_consecutive_skips, reached_limit = self._record_out_of_range_skip(
                                        note_id=str(note_id or ""),
                                        post_date_str=post_date_str,
                                        is_older_than_start=is_older_than_start,
                                        sort_type=sort_type,
                                        start_filter=start_filter,
                                        date_range_label=date_range_label,
                                        item_consecutive_skips=item_consecutive_skips,
                                        max_older_or_dup_streak=max_older_or_dup_streak,
                                        from_cache=False,
                                    )
                                    if reached_limit:
                                        break_while = True
                                        break
                                    continue
                                
                                # Reset skip counter on valid in-range item
                                item_consecutive_skips = 0

                            from tools.data_filter import should_skip_item
                            skip, reason = should_skip_item(note_detail, user_info=note_detail.get("user", {}), platform="xhs")
                            if skip:
                                utils.logger.info(f"[XiaoHongShuCrawler.search] {reason}. Skipping note {note_id}.")
                                continue

                            item_consecutive_skips = 0
                            await self._enrich_note_creator_insurance_profile(note_detail, post_item=post_item)
                            await xhs_store.update_xhs_note(note_detail)
                            await self.get_notice_media(note_detail)
                            if config.ENABLE_GET_COMMENTS and self._has_zero_comments(note_detail):
                                utils.logger.info(f"💬 [智能省流] 笔记 {note_detail.get('note_id')} 评论数为 0，跳过评论接口请求。")
                            elif is_monitor and config.ENABLE_GET_COMMENTS:
                                # 监控模式下随主帖立即补抓该帖评论，避免 5 分钟发信定时器在翻页间隙把无评论半成品笔记提前发出
                                await self.batch_get_note_comments(
                                    [note_detail.get("note_id")],
                                    [note_detail.get("xsec_token")],
                                )
                                fetched_comments_in_page = True
                            else:
                                note_ids.append(note_detail.get("note_id"))
                                xsec_tokens.append(note_detail.get("xsec_token"))
                            
                            kw_valid_count += 1
                            total_valid_count += 1
                            page_valid_count += 1
                            _q_tag = note_detail.get("quality_tag") or "normal"
                            utils.logger.info(
                                f"[PROGRESS] Xiaohongshu [{keyword}] item \033[32m{kw_valid_count}/{target_count}\033[0m "
                                f"(round total: {total_valid_count}) collected: {note_detail.get('title') or note_detail.get('desc', '')[:20]}... "
                                f"| note={note_detail.get('note_id')} q={_q_tag} kw={kw_idx + 1}/{total_keywords}"
                            )
                            
                            if kw_valid_count >= target_count:
                                break
                        
                        if break_while:
                            break

                        # Update skip tracker
                        if page_valid_count == 0:
                            consecutive_skip_pages += 1
                            utils.logger.warning(f"[XiaoHongShuCrawler.search] Page {page} has 0 valid items. Consecutive skips: {consecutive_skip_pages}/{max_consecutive_skip_pages}")
                        else:
                            consecutive_skip_pages = 0
                        
                        # Stop if we hit the consecutive skip threshold
                        if consecutive_skip_pages >= max_consecutive_skip_pages:
                            utils.logger.info(f"[XiaoHongShuCrawler.search] Stopped early: {max_consecutive_skip_pages} consecutive pages had 0 new valid items (already pushed or filtered).")
                            break
    
                        if note_ids or not fetched_comments_in_page:
                            await self.batch_get_note_comments(note_ids, xsec_tokens)

                        if kw_valid_count >= target_count:
                            break

                        if not notes_res.get("has_more", True):
                            utils.logger.info(
                                f"[XiaoHongShuCrawler.search] No more pages (has_more=False) for keyword {keyword} at page {page} with sort {xhs_sort.value}"
                            )
                            break

                        page += 1
                        if page <= max_search_pages:
                            # 翻页模拟浏览停顿（拉大随机范围，模拟真人翻看搜索列表）
                            page_sleep = self._calc_human_delay("page")
                            utils.logger.info(f"[WAIT] stage=page secs={page_sleep} kw={keyword} page={page} | 翻页停顿")
                            await asyncio.sleep(page_sleep)
                        
                    except FATAL_CRAWL_ERRORS:
                        raise
                    except Exception as e:
                        utils.logger.error(f"[XiaoHongShuCrawler.search] Error at page {page}: {e}")
                        break
                        
            utils.logger.info(f"[XiaoHongShuCrawler.search] 关键词「{keyword}」本轮完成: 采集 {kw_valid_count}/{target_count} 条")

            # 融合搜索：把「昵称命中关键词」的作者作品并入本轮（用户要的是"搜红旗也能搜到红旗这个博主"）
            if getattr(config, "ENABLE_AUTHOR_FUSION", False):
                try:
                    fused = await self._fuse_author_notes_for_keyword(keyword, start_filter, end_filter)
                    total_valid_count += fused
                    utils.logger.info(f"[FusionSearch] 关键词「{keyword}」融合补采 {fused} 篇同名作者作品")
                except FATAL_CRAWL_ERRORS:
                    raise
                except Exception as fusion_err:
                    utils.logger.warning(f"[FusionSearch] 融合搜索失败（不影响主流程）: {fusion_err}")

        utils.logger.info(f"[FINAL] Total items collected across {total_keywords} keyword(s): {total_valid_count}")
        return total_valid_count

    async def _fuse_author_notes_for_keyword(
        self, keyword: str, start_filter: str, end_filter: str
    ) -> int:
        """融合搜索：昵称命中关键词的作者，其近期作品一并采集。

        只做增量：已入库的跳过，按发布时间范围过滤，每位作者最多补 N 篇。
        作者列表来自搜索页「用户」tab（复用已登录页面，不新开 page 以免撞登录墙）。
        """
        max_creators = int(getattr(config, "AUTHOR_FUSION_MAX_CREATORS", 2) or 0)
        per_creator = int(getattr(config, "AUTHOR_FUSION_NOTES_PER_CREATOR", 5) or 0)
        page = getattr(self, "context_page", None)
        if max_creators <= 0 or per_creator <= 0 or page is None:
            return 0

        from media_platform.xhs.author_search import (
            filter_authors_by_keyword,
            resolve_authors_by_keyword,
        )

        authors = await resolve_authors_by_keyword(page, keyword, limit=max(5, max_creators * 3))
        matched = filter_authors_by_keyword(authors, keyword)[:max_creators]
        if not matched:
            utils.logger.info(f"[FusionSearch] 关键词「{keyword}」没有昵称命中的作者，跳过融合")
            return 0

        utils.logger.info(
            "[FusionSearch] 关键词「%s」昵称命中 %d 位作者: %s"
            % (keyword, len(matched), "、".join(f"{a['nickname']}({a['fans']}粉)" for a in matched))
        )

        semaphore = asyncio.Semaphore(1)
        fused = 0
        for author in matched:
            try:
                resp = await self.xhs_client.get_notes_by_creator(
                    creator=author["user_id"],
                    cursor="",
                    page_size=30,
                    xsec_token=author.get("xsec_token") or "",
                    xsec_source="pc_search",
                )
            except FATAL_CRAWL_ERRORS:
                raise
            except Exception as exc:
                utils.logger.warning(f"[FusionSearch] 拉取 {author['nickname']} 作品列表失败: {exc}")
                continue

            note_items = (resp or {}).get("notes") or []
            picked = []
            for item in note_items:
                if len(picked) >= per_creator:
                    break
                note_id = item.get("note_id") or item.get("id")
                if not note_id:
                    continue
                state = await xhs_store.check_note_state(note_id)
                if state.get("exists"):
                    continue
                raw_time = item.get("time")
                if raw_time:
                    post_date = self._normalize_post_time(raw_time)[1]
                    out_of_range, _older = self._evaluate_note_date_window(
                        post_date, start_filter, end_filter
                    )
                    if out_of_range:
                        continue
                picked.append(item)

            if not picked:
                utils.logger.info(f"[FusionSearch] {author['nickname']} 近期作品均已收录或不在时间范围")
                continue

            utils.logger.info(f"[FusionSearch] 开始补采 {author['nickname']} 的 {len(picked)} 篇作品")
            for item in picked:
                await asyncio.sleep(self._calc_human_delay("detail"))
                note_detail = await self.get_note_detail_async_task(
                    note_id=item.get("note_id") or item.get("id"),
                    xsec_source=item.get("xsec_source") or "pc_search",
                    xsec_token=item.get("xsec_token") or "",
                    semaphore=semaphore,
                )
                if not note_detail:
                    continue

                from tools.data_filter import should_skip_item
                skip, reason = should_skip_item(
                    note_detail, user_info=note_detail.get("user", {}), platform="xhs"
                )
                if skip:
                    utils.logger.info(f"[FusionSearch] {reason}. 跳过 {note_detail.get('note_id')}")
                    continue

                await self._enrich_note_creator_insurance_profile(note_detail)
                await xhs_store.update_xhs_note(note_detail)
                await self.get_notice_media(note_detail)
                if config.ENABLE_GET_COMMENTS and not self._has_zero_comments(note_detail):
                    try:
                        await self.batch_get_note_comments(
                            [note_detail.get("note_id")], [note_detail.get("xsec_token")]
                        )
                    except Exception as exc:
                        utils.logger.warning(f"[FusionSearch] 抓评论失败: {exc}")
                fused += 1
                utils.logger.info(f"[PROGRESS] Xiaohongshu [融合:{keyword}] 同名作者作品 {fused} 篇")

        return fused

    async def get_creators_and_notes(self) -> None:
        """Get creator's notes and retrieve their comment information."""
        utils.logger.info("[XiaoHongShuCrawler.get_creators_and_notes] Begin get Xiaohongshu creators")
        for creator_url in config.XHS_CREATOR_ID_LIST:
            try:
                # Parse creator URL to get user_id and security tokens
                creator_info: CreatorUrlInfo = parse_creator_info_from_url(creator_url)
                utils.logger.info(f"[XiaoHongShuCrawler.get_creators_and_notes] Parse creator URL info: {creator_info}")
                user_id = creator_info.user_id

                # get creator detail info from web html content
                createor_info: Dict = await self.xhs_client.get_creator_info(
                    user_id=user_id,
                    xsec_token=creator_info.xsec_token,
                    xsec_source=creator_info.xsec_source
                )
                if createor_info:
                    await xhs_store.save_creator(user_id, creator=createor_info)
            except ValueError as e:
                utils.logger.error(f"[XiaoHongShuCrawler.get_creators_and_notes] Failed to parse creator URL: {e}")
                continue

            # Use fixed crawling interval
            crawl_interval = config.CRAWLER_MAX_SLEEP_SEC
            # Get all note information of the creator
            all_notes_list = await self.xhs_client.get_all_notes_by_creator(
                user_id=user_id,
                crawl_interval=crawl_interval,
                callback=self.fetch_creator_notes_detail,
                xsec_token=creator_info.xsec_token,
                xsec_source=creator_info.xsec_source,
            )

            note_ids = []
            xsec_tokens = []
            for note_item in all_notes_list:
                note_ids.append(note_item.get("note_id"))
                xsec_tokens.append(note_item.get("xsec_token"))
            await self.batch_get_note_comments(note_ids, xsec_tokens)

    async def fetch_creator_notes_detail(self, note_list: List[Dict]):
        """Concurrently obtain the specified post list and save the data"""
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list = [
            self.get_note_detail_async_task(
                note_id=post_item.get("note_id"),
                xsec_source=post_item.get("xsec_source"),
                xsec_token=post_item.get("xsec_token"),
                semaphore=semaphore,
            ) for post_item in note_list
        ]

        note_details = await asyncio.gather(*task_list, return_exceptions=True)
        for note_detail in note_details:
            if isinstance(note_detail, FATAL_CRAWL_ERRORS):
                raise note_detail
            if isinstance(note_detail, RetryError):
                last_exc = note_detail.last_attempt.exception() if getattr(note_detail, "last_attempt", None) else None
                if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                    raise last_exc
                utils.logger.warning(f"[fetch_creator_notes_detail] Task failed: {last_exc or note_detail}")
                continue
            if isinstance(note_detail, Exception):
                utils.logger.warning(f"[fetch_creator_notes_detail] Task failed: {note_detail}")
                continue
            if note_detail:
                await xhs_store.update_xhs_note(note_detail)
                await self.get_notice_media(note_detail)

    async def get_specified_notes(self):
        """Get the information and comments of the specified post

        Note: Must specify note_id, xsec_source, xsec_token
        """
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        get_note_detail_task_list = []
        for full_note_url in config.XHS_SPECIFIED_NOTE_URL_LIST:
            note_url_info: NoteUrlInfo = parse_note_info_from_note_url(full_note_url)
            utils.logger.info(f"[XiaoHongShuCrawler.get_specified_notes] Parse note url info: {note_url_info}")
            crawler_task = self.get_note_detail_async_task(
                note_id=note_url_info.note_id,
                xsec_source=note_url_info.xsec_source,
                xsec_token=note_url_info.xsec_token,
                semaphore=semaphore,
            )
            get_note_detail_task_list.append(crawler_task)

        need_get_comment_note_ids = []
        xsec_tokens = []
        note_details = await asyncio.gather(*get_note_detail_task_list, return_exceptions=True)
        for note_detail in note_details:
            if isinstance(note_detail, FATAL_CRAWL_ERRORS):
                raise note_detail
            if isinstance(note_detail, RetryError):
                last_exc = note_detail.last_attempt.exception() if getattr(note_detail, "last_attempt", None) else None
                if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                    raise last_exc
                utils.logger.warning(f"[get_specified_notes] Task failed: {last_exc or note_detail}")
                continue
            if isinstance(note_detail, Exception):
                utils.logger.warning(f"[get_specified_notes] Task failed: {note_detail}")
                continue
            if note_detail:
                await xhs_store.update_xhs_note(note_detail)
                await self.get_notice_media(note_detail)
                if config.ENABLE_GET_COMMENTS and self._has_zero_comments(note_detail):
                    utils.logger.info(f"💬 [智能省流] 笔记 {note_detail.get('note_id')} 评论数为 0，跳过评论接口请求。")
                else:
                    need_get_comment_note_ids.append(note_detail.get("note_id", ""))
                    xsec_tokens.append(note_detail.get("xsec_token", ""))
        await self.batch_get_note_comments(need_get_comment_note_ids, xsec_tokens)

    async def get_note_detail_async_task(
        self,
        note_id: str,
        xsec_source: str,
        xsec_token: str,
        semaphore: asyncio.Semaphore,
    ) -> Optional[Dict]:
        """Get note detail

        Args:
            note_id:
            xsec_source:
            xsec_token:
            semaphore:

        Returns:
            Dict: note detail
        """
        note_detail = None
        utils.logger.info(f"[get_note_detail_async_task] Begin get note detail, note_id: {note_id}")
        async with semaphore:
            try:
                try:
                    note_detail = await self.xhs_client.get_note_by_id(note_id, xsec_source, xsec_token)
                except FATAL_CRAWL_ERRORS:
                    raise
                except RetryError as retry_err:
                    last_exc = retry_err.last_attempt.exception() if getattr(retry_err, "last_attempt", None) else None
                    if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                        raise last_exc
                    utils.logger.warning(f"[get_note_detail_async_task] API RetryError for note {note_id}: {last_exc or retry_err}")

                if not note_detail:
                    try:
                        note_detail = await self.xhs_client.get_note_by_id_from_html(note_id, xsec_source, xsec_token,
                                                                                     enable_cookie=True)
                    except FATAL_CRAWL_ERRORS:
                        raise
                    except Exception as e:
                        utils.logger.warning(f"[get_note_detail_async_task] get_note_by_id_from_html error: {e}")
                        note_detail = None

                    if not note_detail:
                        utils.logger.warning(f"[get_note_detail_async_task] HTTP detail fetch failed, fallback to loading via Playwright browser page for note: {note_id}")
                        url = f"{self.index_url}/explore/{note_id}?xsec_token={xsec_token or ''}&xsec_source={xsec_source or ''}"
                        
                        # Reuse self.context_page to avoid opening/closing tabs and stealing window focus
                        page_to_use = self.context_page
                        if not page_to_use or page_to_use.is_closed():
                            page_to_use = await self.get_or_create_page(self.browser_context)
                            self.context_page = page_to_use

                        try:
                            await page_to_use.goto(url, wait_until="domcontentloaded", timeout=30000)

                            for attempt in range(5):
                                html_content = await page_to_use.content()
                                if "noteDetailMap" in html_content:
                                    break

                                is_slider, reason_detail = await self._check_browser_slider_captcha(page_to_use)
                                if is_slider:
                                    msg = f"[小红书风控提醒] 检测到浏览器滑块/安全验证 (Verifytype=slider, note_id={note_id}, {reason_detail})"
                                    utils.logger.warning(msg)
                                    raise RiskControlError(msg, status_code=461, verify_type="slider")
                                await asyncio.sleep(1)

                            initial_state = await page_to_use.evaluate("() => window.__INITIAL_STATE__")
                            if initial_state and isinstance(initial_state, dict):
                                import humps
                                note_dict = humps.decamelize(initial_state)
                                if "note" in note_dict and "note_detail_map" in note_dict["note"]:
                                    note_detail = (note_dict["note"]["note_detail_map"].get(note_id) or {}).get("note")
                                    if note_detail:
                                        utils.logger.info(f"[get_note_detail_async_task] Successfully retrieved note details from browser fallback for note {note_id}")
                                        await self.xhs_client.update_cookies(self.browser_context, self.cookie_urls)
                        except FATAL_CRAWL_ERRORS:
                            raise
                        except Exception as e:
                            utils.logger.error(f"[get_note_detail_async_task] Playwright page fallback error for note {note_id}: {e}")

                    if not note_detail:
                        utils.logger.warning(f"[get_note_detail_async_task] Failed to get note detail, Id: {note_id}")
                        return None

                note_detail.update({"xsec_token": xsec_token, "xsec_source": xsec_source})

                # 拟人化宽幅非均匀随机等待，模拟真人快划/停顿/精读多态节奏
                sleep_sec = self._calc_human_delay("detail", getattr(config, "CRAWLER_SLEEP_SEC_MIN", 6))
                utils.logger.info(f"[WAIT] stage=detail secs={sleep_sec} note={note_id} | 抓下一篇前停顿（防风控）")
                await asyncio.sleep(sleep_sec)

                return note_detail

            except NoteNotFoundError as ex:
                utils.logger.warning(f"[XiaoHongShuCrawler.get_note_detail_async_task] Note not found: {note_id}, {ex}")
                return None
            except DataFetchError as ex:
                utils.logger.error(f"[XiaoHongShuCrawler.get_note_detail_async_task] Get note detail error: {ex}")
                return None
            except KeyError as ex:
                utils.logger.error(f"[XiaoHongShuCrawler.get_note_detail_async_task] have not fund note detail note_id:{note_id}, err: {ex}")
                return None

    async def batch_get_note_comments(self, note_list: List[str], xsec_tokens: List[str]):
        """Batch get note comments"""
        if not config.ENABLE_GET_COMMENTS:
            utils.logger.debug(f"[XiaoHongShuCrawler.batch_get_note_comments] Crawling comment mode is not enabled")
            return

        utils.logger.info(f"[XiaoHongShuCrawler.batch_get_note_comments] Begin batch get note comments, note list: {note_list}")
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list: List[Task] = []
        for index, note_id in enumerate(note_list):
            task = asyncio.create_task(
                self.get_comments(note_id=note_id, xsec_token=xsec_tokens[index], semaphore=semaphore),
                name=note_id,
            )
            task_list.append(task)
        results = await asyncio.gather(*task_list, return_exceptions=True)
        for note_id, res in zip(note_list, results):
            if isinstance(res, FATAL_CRAWL_ERRORS):
                raise res
            if isinstance(res, RetryError):
                last_exc = res.last_attempt.exception() if getattr(res, "last_attempt", None) else None
                if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                    raise last_exc
            if isinstance(res, Exception):
                utils.logger.error(f"[XiaoHongShuCrawler.batch_get_note_comments] Comment fetch failed for note {note_id}: {res}")

    @staticmethod
    def _has_zero_comments(note_detail: Dict) -> bool:
        """Return True when XHS note detail metadata explicitly indicates 0 comments."""
        interact_info = note_detail.get("interact_info")
        if isinstance(interact_info, dict) and "comment_count" in interact_info:
            raw_cnt = interact_info.get("comment_count")
        elif "comment_count" in note_detail:
            raw_cnt = note_detail.get("comment_count")
        else:
            return False
        text = str(raw_cnt).strip() if raw_cnt is not None else ""
        return text in ("", "0")

    async def _enrich_note_creator_insurance_profile(
        self,
        note_detail: Dict,
        post_item: Optional[Dict] = None,
    ) -> None:
        """
        Fetch/reuse creator homepage profile & recent ~20 note titles (via list API)
        when ENABLE_INSURANCE_SALES_CHECK is enabled and the note is NOT an obvious hard ad.
        """
        if not getattr(config, "ENABLE_INSURANCE_SALES_CHECK", False):
            return

        user_info = note_detail.get("user") or {}
        user_id = str(user_info.get("user_id") or "").strip()
        if not user_id:
            return
        nickname = str(user_info.get("nickname") or "").strip()
        note_id = str(note_detail.get("note_id") or "")

        from tools.local_ai_tagger import (
            is_creator_insurance_cache_valid,
            match_obvious_insurance_sales_profile,
            match_insurance_advisor_profile,
        )

        # 1. Zero-request cache lookup from xhs_creator
        cached = await xhs_store.get_cached_creator_insurance_profile(user_id)
        now_ms = int(time.time() * 1000)
        if cached:
            c_flag = cached.get("is_insurance_sales", -1)
            c_ts = int(cached.get("insurance_checked_ts", 0) or 0)
            # 人工标记（运营在查询页后期修补）永久生效，规则与模型都不再覆盖
            if str(cached.get("insurance_sales_source") or "") == "manual" and c_flag in (0, 1):
                note_detail["creator_is_insurance_sales"] = int(c_flag)
                note_detail["creator_insurance_reason"] = (
                    cached.get("insurance_sales_reason") or "人工标记（运营后期修补）"
                )
                utils.logger.info(
                    f"🖐️ [保险销售排查] 命中人工标记 {nickname or user_id}: is_sales={c_flag}"
                )
                return
            if is_creator_insurance_cache_valid(c_flag, c_ts, now_ms=now_ms):
                c_reason = cached.get("insurance_sales_reason") or "命中博主历史缓存"
                note_detail["creator_is_insurance_sales"] = int(c_flag)
                note_detail["creator_insurance_reason"] = c_reason
                utils.logger.info(
                    f"♻️ [保险销售排查] 命中作者缓存 {nickname or user_id}: is_sales={c_flag} ({c_reason})"
                )
                return
            # Avoid re-fetching homepage within 24h if real titles were already fetched,
            # and skip re-fetching empty profiles within 2h (ignoring literal "[]" serialization).
            recent_raw = str(cached.get("recent_note_titles") or "").strip()
            has_cached_titles = bool(recent_raw and recent_raw != "[]")
            c_source = str(cached.get("insurance_sales_source") or "").strip()
            if (has_cached_titles or c_source == "homepage_fetched") and (now_ms - c_ts) < 24 * 3600 * 1000:
                utils.logger.info(
                    f"♻️ [保险销售排查] 作者 {nickname or user_id} 主页作品列表已在24h内采集，复用待模型判定。"
                )
                return
            if c_source == "homepage_empty" and (now_ms - c_ts) < 2 * 3600 * 1000:
                utils.logger.info(
                    f"♻️ [保险销售排查] 作者 {nickname or user_id} 2h内主页无有效简介与作品，跳过重复抓取。"
                )
                return

        # 2. Zero-request obvious practitioner nickname match
        hit_nick, nick_reason = match_obvious_insurance_sales_profile(nickname=nickname)
        if hit_nick:
            note_detail["creator_is_insurance_sales"] = 1
            note_detail["creator_insurance_reason"] = nick_reason
            await xhs_store.save_creator_insurance_profile(
                user_id=user_id,
                nickname=nickname,
                is_insurance_sales=1,
                reason=nick_reason,
                source="rule_profile",
                checked_ts=now_ms,
            )
            utils.logger.info(f"🛡️ [保险销售排查] 昵称直判命中: {nickname}({user_id}) -> {nick_reason}")
            return

        # 3. Skip homepage network requests for notes already classified as obvious hard ads
        try:
            from tools.data_filter import classify_note_quality
            q_tag, _ = classify_note_quality(note_detail, user_info=user_info, platform="xhs")
        except Exception as e:
            utils.logger.debug(f"[保险销售排查] classify_note_quality skipped for {note_id}: {e}")
            q_tag = "normal"
        if q_tag == "peer_marketing":
            if self._creator_backfill_remaining <= 0:
                utils.logger.info(
                    f"⏭️ [保险销售排查] 笔记 {note_id} 规则已判为营销/硬广，本轮作者主页补抓预算已用尽，跳过博主 {nickname or user_id} 主页请求以降低风控。"
                )
                return
            self._creator_backfill_remaining -= 1
            utils.logger.info(
                f"🕵️ [保险销售排查] 笔记 {note_id} 规则判为营销/硬广，但仍消耗补抓预算核查博主 {nickname or user_id} 主页"
                f"（本轮剩余 {self._creator_backfill_remaining} 个名额），避免该记录长期停留在“未核查”。"
            )

        # 4. Lightweight homepage profile + single list API call (~20 recent titles)
        post_user = ((post_item or {}).get("note_card") or {}).get("user") or {}
        user_xsec_token = (
            user_info.get("xsec_token")
            or post_user.get("xsec_token")
            or note_detail.get("xsec_token")
            or (post_item or {}).get("xsec_token")
            or ""
        )
        bio_desc = ""
        creator_nick = nickname
        fetch_succeeded = False
        await asyncio.sleep(round(random.uniform(1.2, 2.8), 2))
        try:
            creator_info = await self.xhs_client.get_creator_info(
                user_id=user_id,
                xsec_token=user_xsec_token,
                xsec_source="pc_note",
            )
            if isinstance(creator_info, dict):
                fetch_succeeded = True
                basic = creator_info.get("basicInfo") or {}
                bio_desc = str(basic.get("desc") or "").strip()
                creator_nick = str(basic.get("nickname") or nickname).strip()
        except FATAL_CRAWL_ERRORS:
            raise
        except RetryError as retry_err:
            last_exc = retry_err.last_attempt.exception() if getattr(retry_err, "last_attempt", None) else None
            if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                raise last_exc
            utils.logger.warning(f"[保险销售排查] 获取作者主页简介失败 ({user_id}): {last_exc or retry_err}")
        except Exception as e:
            utils.logger.warning(f"[保险销售排查] 获取作者主页简介失败 ({user_id}): {e}")

        hit_bio, bio_reason = match_obvious_insurance_sales_profile(nickname=creator_nick, bio_desc=bio_desc)
        if hit_bio:
            note_detail["creator_is_insurance_sales"] = 1
            note_detail["creator_insurance_reason"] = bio_reason
            await xhs_store.save_creator_insurance_profile(
                user_id=user_id,
                nickname=creator_nick,
                bio_desc=bio_desc,
                is_insurance_sales=1,
                reason=bio_reason,
                source="rule_profile",
                checked_ts=now_ms,
            )
            utils.logger.info(f"🛡️ [保险销售排查] 简介直判命中: {creator_nick}({user_id}) -> {bio_reason}")
            return

        recent_titles: List[str] = []
        await asyncio.sleep(round(random.uniform(0.8, 1.8), 2))
        try:
            notes_res = await self.xhs_client.get_notes_by_creator(
                creator=user_id,
                cursor="",
                page_size=20,
                xsec_token=user_xsec_token,
                xsec_source="pc_note",
            )
            if isinstance(notes_res, dict):
                fetch_succeeded = True
            for item in ((notes_res or {}).get("notes") or [])[:20]:
                t_val = str(item.get("display_title") or item.get("title") or "").strip()
                if t_val:
                    recent_titles.append(t_val)
        except FATAL_CRAWL_ERRORS:
            raise
        except RetryError as retry_err:
            last_exc = retry_err.last_attempt.exception() if getattr(retry_err, "last_attempt", None) else None
            if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                raise last_exc
            utils.logger.warning(f"[保险销售排查] 获取作者作品列表失败 ({user_id}): {last_exc or retry_err}")
        except Exception as e:
            utils.logger.warning(f"[保险销售排查] 获取作者作品列表失败 ({user_id}): {e}")

        if bio_desc or recent_titles:
            adv_hit, adv_reason = match_insurance_advisor_profile(
                nickname=creator_nick,
                bio_desc=bio_desc,
                recent_titles=recent_titles,
            )
            if adv_hit:
                note_detail["creator_is_insurance_sales"] = 1
                note_detail["creator_insurance_reason"] = adv_reason
                await xhs_store.save_creator_insurance_profile(
                    user_id=user_id,
                    nickname=creator_nick,
                    bio_desc=bio_desc,
                    recent_titles=recent_titles,
                    is_insurance_sales=1,
                    reason=adv_reason,
                    source="rule_profile",
                    checked_ts=now_ms,
                )
                utils.logger.info(
                    f"🛡️ [保险销售排查] 简介+作品直判命中: {creator_nick or user_id} -> {adv_reason}"
                )
                return
            await xhs_store.save_creator_insurance_profile(
                user_id=user_id,
                nickname=creator_nick,
                bio_desc=bio_desc,
                recent_titles=recent_titles,
                is_insurance_sales=-1,
                reason="",
                source="homepage_fetched",
                checked_ts=now_ms,
            )
            utils.logger.info(
                f"🕵️ [保险销售排查] 已采集作者 {creator_nick or user_id} 主页简介及最近 {len(recent_titles)} 条作品标题待本地模型分析。"
            )
        elif fetch_succeeded:
            await xhs_store.save_creator_insurance_profile(
                user_id=user_id,
                nickname=creator_nick,
                bio_desc="",
                recent_titles=[],
                is_insurance_sales=-1,
                reason="",
                source="homepage_empty",
                checked_ts=now_ms,
            )

    @staticmethod
    def _calc_human_delay(stage: str = "detail", base_sec: float = 8.0) -> float:
        """Compute non-uniform human-like dwell delay to eliminate robotic periodic signatures."""
        r = random.random()
        if stage == "detail":
            if r < 0.58:
                val = random.uniform(4.2, 10.8)
            elif r < 0.88:
                val = random.uniform(10.8, 19.0)
            else:
                val = random.uniform(19.0, 28.0)
        elif stage == "batch_pause":
            if r < 0.78:
                val = random.uniform(12.0, 26.0)
            else:
                val = random.uniform(26.0, 40.0)
        elif stage == "page":
            if r < 0.78:
                val = random.uniform(8.0, 20.0)
            else:
                val = random.uniform(20.0, 32.0)
        elif stage == "comment":
            base = float(base_sec or 8.0)
            low = max(3.5, base * 0.55)
            high = min(14.0, max(low + 4.0, base * 1.75))
            if r < 0.78:
                val = random.uniform(low, high)
            else:
                val = random.uniform(high, min(20.0, high * 1.35))
        else:
            val = random.uniform(5.0, 14.0)
        return round(val, 2)

    async def get_comments(self, note_id: str, xsec_token: str, semaphore: asyncio.Semaphore):
        """Get note comments with keyword filtering and quantity limitation"""
        async with semaphore:
            try:
                utils.logger.info(f"[XiaoHongShuCrawler.get_comments] Begin get note id comments {note_id}")
                base_interval = float(getattr(config, "CRAWLER_MAX_SLEEP_SEC", 8) or 8)
                await self.xhs_client.get_note_all_comments(
                    note_id=note_id,
                    xsec_token=xsec_token,
                    crawl_interval=base_interval,
                    callback=xhs_store.batch_update_xhs_note_comments,
                    max_count=config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES,
                    single_page=bool(getattr(config, "MONITOR_MODE", False)),
                )
                post_sleep = self._calc_human_delay("comment", base_interval)
                await asyncio.sleep(post_sleep)
                utils.logger.info(f"[WAIT] stage=comment secs={post_sleep} note={note_id} | 评论区抓完停顿")
            except FATAL_CRAWL_ERRORS:
                raise
            except RetryError as retry_err:
                last_exc = retry_err.last_attempt.exception() if getattr(retry_err, "last_attempt", None) else None
                if isinstance(last_exc, FATAL_CRAWL_ERRORS):
                    raise last_exc
                utils.logger.error(f"[XiaoHongShuCrawler.get_comments] Failed to fetch comments for note {note_id}: {retry_err}")
            except Exception as e:
                utils.logger.error(f"[XiaoHongShuCrawler.get_comments] Failed to fetch comments for note {note_id}: {e}")

    async def _check_browser_slider_captcha(self, page: Optional[Page]) -> tuple[bool, str]:
        """Inspect rendered DOM (excluding hidden/script text) to detect a genuine active slider captcha."""
        if not page:
            return False, ""
        cur_url = getattr(page, "url", "") or ""
        if is_xhs_verify_or_captcha_page(cur_url, ""):
            return True, f"URL={cur_url[:80]}"

        try:
            dom_probe = await page.evaluate(
                """() => {
                    const selectors = [
                        '[id*="captcha" i]',
                        '[class*="captcha" i]',
                        '[class*="verify-modal" i]',
                        '[class*="slider-verify" i]',
                        '.tiny-captcha',
                        '.red-captcha'
                    ];
                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
                            return false;
                        }
                        const rect = el.getBoundingClientRect();
                        return rect.width > 80 && rect.height > 80;
                    };
                    for (const sel of selectors) {
                        const nodes = document.querySelectorAll(sel);
                        for (const el of nodes) {
                            if (!isVisible(el)) continue;
                            const txt = (el.innerText || '').trim();
                            if (txt.includes('验证') || txt.includes('滑块') || txt.includes('滑动') || txt.includes('拼图')) {
                                return { hit: true, selector: sel, text: txt.slice(0, 60) };
                            }
                        }
                    }
                    const bodyText = (document.body && document.body.innerText) ? document.body.innerText : '';
                    const explicitPhrases = ['请通过安全验证', '请完成安全验证', '向右滑动填充拼图', '拖动下方滑块'];
                    for (const p of explicitPhrases) {
                        if (bodyText.includes(p)) {
                            return { hit: true, selector: 'body.innerText', text: p };
                        }
                    }
                    return { hit: false, selector: '', text: '' };
                }"""
            )
            if isinstance(dom_probe, dict) and dom_probe.get("hit"):
                return True, f"selector={dom_probe.get('selector')}, text={dom_probe.get('text')}"
        except Exception as e:
            utils.logger.debug(f"[XiaoHongShuCrawler] DOM captcha probe skipped: {e}")
        return False, ""

    async def _extract_browser_env(self) -> Dict[str, str]:
        """Extract real browser UA, platform, and localStorage b1 from the active CDP page."""
        env = {"ua": self.user_agent, "platform": "", "b1": ""}
        if getattr(self, "context_page", None):
            try:
                info = await self.context_page.evaluate(
                    """() => ({
                        ua: navigator.userAgent || '',
                        platform: (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || '',
                        b1: (window.localStorage && window.localStorage.getItem('b1')) || ''
                    })"""
                )
                if isinstance(info, dict):
                    env["ua"] = (info.get("ua") or "").strip() or self.user_agent
                    env["platform"] = (info.get("platform") or "").strip()
                    env["b1"] = (info.get("b1") or "").strip()
            except Exception as e:
                utils.logger.debug(f"[XiaoHongShuCrawler] Unable to inspect browser env via evaluate: {e}")
        return env

    async def _build_aligned_browser_headers(self, browser_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """Align HTTP client User-Agent & Client Hints with the live browser context."""
        env = browser_env if browser_env is not None else await self._extract_browser_env()
        ua = env.get("ua") or self.user_agent
        self.user_agent = ua
        detected_platform = env.get("platform") or ""

        if "Win" in detected_platform or "Windows" in ua:
            platform_hint = '"Windows"'
        elif "Linux" in detected_platform or "Linux" in ua:
            platform_hint = '"Linux"'
        elif "Mac" in detected_platform or "Macintosh" in ua:
            platform_hint = '"macOS"'
        else:
            platform_hint = '"macOS"' if "Macintosh" in ua else '"Windows"'

        chrome_major = "137"
        m = re.search(r"Chrome/(\d+)", ua)
        if m:
            chrome_major = m.group(1)
        sec_ch_ua = f'"Chromium";v="{chrome_major}", "Google Chrome";v="{chrome_major}", "Not/A)Brand";v="24"'

        b1_status = f"len={len(env.get('b1', ''))}" if env.get("b1") else "fallback"
        utils.logger.info(
            f"[XiaoHongShuCrawler] 已对齐真实浏览器指纹与签名上下文: platform={platform_hint}, chrome_major={chrome_major}, b1={b1_status}, ua={ua}"
        )
        return {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "cache-control": "no-cache",
            "content-type": "application/json;charset=UTF-8",
            "origin": self.index_url,
            "pragma": "no-cache",
            "priority": "u=1, i",
            "referer": f"{self.index_url}/",
            "sec-ch-ua": sec_ch_ua,
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": platform_hint,
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": ua,
        }

    async def create_xhs_client(self, httpx_proxy: Optional[str]) -> XiaoHongShuClient:
        """Create Xiaohongshu client"""
        utils.logger.info("[XiaoHongShuCrawler.create_xhs_client] Begin create Xiaohongshu API client ...")
        cookie_str, cookie_dict = await utils.convert_browser_context_cookies(
            self.browser_context,
            urls=self.cookie_urls,
        )
        browser_env = await self._extract_browser_env()
        headers = await self._build_aligned_browser_headers(browser_env)
        headers["Cookie"] = cookie_str
        xhs_client_obj = XiaoHongShuClient(
            proxy=httpx_proxy,
            headers=headers,
            playwright_page=self.context_page,
            cookie_dict=cookie_dict,
            proxy_ip_pool=self.ip_proxy_pool,  # Pass proxy pool for automatic refresh
            browser_b1=browser_env.get("b1", ""),
            platform_hint=browser_env.get("platform", ""),
        )
        utils.logger.info(
            f"[XiaoHongShuCrawler.create_xhs_client] 浏览器 Cookie 摘要: [{xhs_client_obj._mask_cookie_summary()}]"
        )
        return xhs_client_obj

    async def launch_browser(
        self,
        chromium: BrowserType,
        playwright_proxy: Optional[Dict],
        user_agent: Optional[str],
        headless: bool = True,
    ) -> BrowserContext:
        """Launch browser and create browser context"""
        utils.logger.info("[XiaoHongShuCrawler.launch_browser] Begin create browser context ...")
        if config.SAVE_LOGIN_STATE:
            # feat issue #14
            # we will save login state to avoid login every time
            user_data_dir = os.path.join(os.getcwd(), "browser_data", config.USER_DATA_DIR % config.PLATFORM)  # type: ignore
            browser_context = await chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                accept_downloads=True,
                headless=headless,
                proxy=playwright_proxy,  # type: ignore
                viewport={
                    "width": 1920,
                    "height": 1080
                },
                user_agent=user_agent
            )
            return browser_context
        else:
            browser = await chromium.launch(headless=headless, proxy=playwright_proxy)  # type: ignore
            self.browser = browser
            browser_context = await browser.new_context(
                viewport={"width": 1920, "height": 1080},
                user_agent=user_agent
            )
            return browser_context

    async def launch_browser_with_cdp(
        self,
        playwright: Playwright,
        playwright_proxy: Optional[Dict],
        user_agent: Optional[str],
        headless: bool = True,
    ) -> BrowserContext:
        """Launch browser using CDP mode"""
        try:
            self.cdp_manager = CDPBrowserManager()
            browser_context = await self.cdp_manager.launch_and_connect(
                playwright=playwright,
                playwright_proxy=playwright_proxy,
                user_agent=user_agent,
                headless=headless,
            )

            # Display browser information
            browser_info = await self.cdp_manager.get_browser_info()
            utils.logger.info(f"[XiaoHongShuCrawler] CDP browser info: {browser_info}")

            return browser_context

        except Exception as e:
            if getattr(config, "CDP_CONNECT_EXISTING", False):
                utils.logger.error(
                    f"[XiaoHongShuCrawler] CDP 浏览器连接失败 (端口 {getattr(config, 'CDP_DEBUG_PORT', 9223)}): {e}。"
                    f"已禁止静默降级到空白目录 ({config.USER_DATA_DIR % config.PLATFORM}) 以防造成假性掉登录！"
                    "请检查并确保 Chrome 调试窗口正在运行 (./start_cdp.sh)。"
                )
                raise
            utils.logger.error(f"[XiaoHongShuCrawler] CDP mode launch failed, falling back to standard mode: {e}")
            try:
                if self.cdp_manager:
                    await self.cdp_manager.cleanup(force=True)
            except Exception:
                pass
            self.cdp_manager = None
            chromium = playwright.chromium
            return await self.launch_browser(chromium, playwright_proxy, user_agent, headless)

    async def close(self):
        """Close browser context cleanly and idempotently."""
        if self.cdp_manager:
            await self.cdp_manager.cleanup(force=True)
            self.cdp_manager = None
            self.browser_context = None
        else:
            if self.browser_context:
                try:
                    await self.browser_context.close()
                except Exception as e:
                    if "closed" not in str(e).lower():
                        utils.logger.debug(f"[XiaoHongShuCrawler.close] Context close error: {e}")
                finally:
                    self.browser_context = None
            if getattr(self, "browser", None):
                try:
                    await self.browser.close()
                except Exception:
                    pass
                finally:
                    self.browser = None
        utils.logger.info("[XiaoHongShuCrawler.close] Browser context closed ...")

    async def get_notice_media(self, note_detail: Dict):
        if not config.ENABLE_GET_MEIDAS:
            utils.logger.debug(f"[XiaoHongShuCrawler.get_notice_media] Crawling image mode is not enabled")
            return
        await self.get_note_images(note_detail)
        await self.get_notice_video(note_detail)

    async def get_note_images(self, note_item: Dict):
        """Get note images. Please use get_notice_media

        Args:
            note_item: Note item dictionary
        """
        if not config.ENABLE_GET_MEIDAS:
            return
        note_id = note_item.get("note_id")
        image_list: List[Dict] = note_item.get("image_list", [])

        for img in image_list:
            if img.get("url_default") != "":
                img.update({"url": img.get("url_default")})

        if not image_list:
            return
        picNum = 0
        for pic in image_list:
            url = pic.get("url")
            if not url:
                continue
            content = await self.xhs_client.get_note_media(url)
            await asyncio.sleep(random.random())
            if content is None:
                continue
            extension_file_name = f"{picNum}.jpg"
            picNum += 1
            await xhs_store.update_xhs_note_image(note_id, content, extension_file_name)

    async def get_notice_video(self, note_item: Dict):
        """Get note videos. Please use get_notice_media

        Args:
            note_item: Note item dictionary
        """
        if not config.ENABLE_GET_MEIDAS:
            return
        note_id = note_item.get("note_id")

        videos = xhs_store.get_video_url_arr(note_item)

        if not videos:
            return
        videoNum = 0
        for url in videos:
            content = await self.xhs_client.get_note_media(url)
            await asyncio.sleep(random.random())
            if content is None:
                continue
            extension_file_name = f"{videoNum}.mp4"
            videoNum += 1
            await xhs_store.update_xhs_note_video(note_id, content, extension_file_name)
