# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/xhs/client.py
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
import json
import random
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union
from urllib.parse import quote, urlencode

import httpx
from playwright.async_api import BrowserContext, Page
from tenacity import retry, stop_after_attempt, wait_fixed, retry_if_not_exception_type
from tools.httpx_util import make_async_client

import config
from base.base_crawler import AbstractApiClient
from proxy.proxy_mixin import ProxyRefreshMixin
from tools import utils

if TYPE_CHECKING:
    from proxy.proxy_ip_pool import ProxyIpPool

from .exception import AuthExpiredError, DataFetchError, FATAL_CRAWL_ERRORS, IPBlockError, NoteNotFoundError, RiskControlError
from .field import SearchNoteType, SearchSortType
from .help import get_search_id
from .extractor import XiaoHongShuExtractor
from .playwright_sign import XhsSignContext, sign_with_xhshow


class XiaoHongShuClient(AbstractApiClient, ProxyRefreshMixin):

    def __init__(
        self,
        timeout=60,  # If media crawling is enabled, Xiaohongshu long videos need longer timeout
        proxy=None,
        *,
        headers: Dict[str, str],
        playwright_page: Page,
        cookie_dict: Dict[str, str],
        proxy_ip_pool: Optional["ProxyIpPool"] = None,
        browser_b1: str = "",
        platform_hint: str = "",
    ):
        self.proxy = proxy
        self.timeout = timeout
        self.headers = headers
        if config.XHS_INTERNATIONAL:
            self._host = "https://webapi.rednote.com"
            self._domain = "https://www.rednote.com"
        else:
            self._host = "https://edith.xiaohongshu.com"
            self._domain = "https://www.xiaohongshu.com"
        self.cookie_urls = [self._domain]
        self.IP_ERROR_STR = "Network connection error, please check network settings or restart"
        self.IP_ERROR_CODE = 300012
        self.NOTE_NOT_FOUND_CODE = -510000
        self.NOTE_ABNORMAL_STR = "Note status abnormal, please check later"
        self.NOTE_ABNORMAL_CODE = -510001
        self.playwright_page = playwright_page
        self.cookie_dict = cookie_dict
        self._extractor = XiaoHongShuExtractor()
        header_ua = headers.get("user-agent") or headers.get("User-Agent") or ""
        header_platform = platform_hint or headers.get("sec-ch-ua-platform") or ""
        raw_appid = (cookie_dict or {}).get("xsecappid") or ""
        effective_appid = raw_appid if raw_appid == "xhs-pc-web" else "xhs-pc-web"
        self._sign_ctx = XhsSignContext(
            user_agent=header_ua,
            platform_hint=header_platform,
            xsec_appid=effective_appid,
            browser_b1=browser_b1,
        )
        # Initialize proxy pool (from ProxyRefreshMixin)
        self.init_proxy_pool(proxy_ip_pool)

    @staticmethod
    def _jittered_comment_sleep(crawl_interval: float) -> float:
        """Compute wide, irregular human dwell interval around crawl_interval."""
        if not crawl_interval or crawl_interval <= 0:
            return 0.0
        low = max(3.5, crawl_interval * 0.55)
        high = max(low + 5.0, crawl_interval * 2.25)
        if random.random() < 0.22:
            return round(random.uniform(high, high * 1.45), 2)
        return round(random.uniform(low, high), 2)

    async def _pre_headers(self, url: str, params: Optional[Dict] = None, payload: Optional[Dict] = None) -> Dict:
        """请求头参数签名 (使用与浏览器指纹对齐的 xhshow 签名上下文)

        Args:
            url: 请求 URI path
            params: GET 请求参数
            payload: POST 请求参数

        Returns:
            Dict: 签名后的请求头参数
        """
        if params is not None:
            data = params
            method = "GET"
        elif payload is not None:
            data = payload
            method = "POST"
        else:
            raise ValueError("params or payload is required")

        # 使用会话级对齐的签名上下文生成签名
        signs = sign_with_xhshow(
            uri=url,
            data=data,
            cookie_str=self.headers.get("Cookie", ""),
            method=method,
            sign_ctx=self._sign_ctx,
        )

        headers = {
            "X-S": signs["x-s"],
            "X-T": signs["x-t"],
            "x-S-Common": signs["x-s-common"],
            "X-B3-Traceid": signs["x-b3-traceid"],
            "x-xray-traceid": signs["x-xray-traceid"],
        }
        req_headers = dict(self.headers)
        req_headers.update(headers)
        return req_headers

    def _mask_cookie_summary(self) -> str:
        """Return safe masked diagnostic summary of key XHS cookies."""
        cookies = self.cookie_dict or utils.convert_str_cookie_to_dict(self.headers.get("Cookie", ""))
        keys = ("web_session", "a1", "gid", "xsecappid")
        parts = []
        for k in keys:
            val = cookies.get(k, "")
            if val:
                prefix = val[:4] if len(val) >= 4 else val
                parts.append(f"{k}={prefix}*(len={len(val)})")
            else:
                parts.append(f"{k}=MISSING")
        return ", ".join(parts) + f" | total_keys={len(cookies)}"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_fixed(1),
        retry=retry_if_not_exception_type((NoteNotFoundError, *FATAL_CRAWL_ERRORS)),
    )
    async def request(self, method, url, **kwargs) -> Union[str, Any]:
        """
        Wrapper for httpx common request method, processes request response
        Args:
            method: Request method
            url: Request URL
            **kwargs: Other request parameters, such as headers, body, etc.

        Returns:

        """
        # Check if proxy is expired before each request
        await self._refresh_proxy_if_expired()

        call_kwargs = dict(kwargs)
        sign_args = call_kwargs.pop("_sign_args", None)
        if sign_args is not None:
            sig_uri, sig_params, sig_payload = sign_args
            call_kwargs["headers"] = await self._pre_headers(sig_uri, params=sig_params, payload=sig_payload)

        # return response.text
        return_response = call_kwargs.pop("return_response", False)
        async with make_async_client(proxy=self.proxy) as client:
            response = await client.request(method, url, timeout=self.timeout, **call_kwargs)

        if response.status_code == 471 or response.status_code == 461:
            # Captcha or risk control challenge triggered -> immediate circuit break, DO NOT retry
            verify_type = (response.headers.get("Verifytype") or "").strip()
            verify_uuid = (response.headers.get("Verifyuuid") or "").strip()
            cookie_summary = self._mask_cookie_summary()
            current_ip = utils.get_current_ip_nonblocking()
            msg = (
                f"[小红书风控提醒] 触发安全验证(HTTP {response.status_code}), "
                f"Verifytype={verify_type or 'none'}, Verifyuuid={verify_uuid or 'none'}, "
                f"请求={method} {url}, IP={current_ip}, Cookie=[{cookie_summary}]. 已立即熔断停止重试"
            )
            utils.logger.warning(msg)
            if verify_type == "124":
                utils.logger.error(
                    f"[小红书风控升级] 检测到 Verifytype=124 (账号级强安全验证，继续请求会直接踢掉登录态需要重验手机号)，"
                    f"立即中止本轮抓取！响应摘要: {response.text[:200]}"
                )
            raise RiskControlError(
                msg,
                status_code=response.status_code,
                verify_type=verify_type,
                verify_uuid=verify_uuid,
            )

        if return_response:
            return response.text
        try:
            data: Dict = response.json()
        except ValueError as json_err:
            raise DataFetchError(
                f"Invalid JSON response status={response.status_code}, body={response.text[:200]}"
            ) from json_err
        if data.get("success"):
            return data.get("data", data.get("success", {}))
        elif data.get("code") == self.IP_ERROR_CODE:
            utils.logger.warning(
                f"[XiaoHongShuClient.request] 命中 IPBlockError (code={data.get('code')}), "
                f"URL={url}, IP={utils.get_current_ip_nonblocking()}, Cookie=[{self._mask_cookie_summary()}]"
            )
            raise IPBlockError(self.IP_ERROR_STR)
        elif data.get("code") in (self.NOTE_NOT_FOUND_CODE, self.NOTE_ABNORMAL_CODE):
            raise NoteNotFoundError(f"Note not found or abnormal, code: {data.get('code')}")
        else:
            api_code = data.get("code")
            err_msg = data.get("msg", None) or f"{response.text}"
            if api_code in (-104, -100) and "/user/selfinfo" not in str(url):
                self_info: Optional[Dict] = None
                try:
                    self_info = await self.query_self()
                except RiskControlError:
                    raise
                except Exception as self_err:
                    utils.logger.debug(f"[XiaoHongShuClient.request] selfinfo 复核异常: {self_err}")
                self_data = (self_info.get("data") if isinstance(self_info, dict) else None) or {}
                result_info = (self_data.get("result") if isinstance(self_data, dict) else None) or {}
                result_ok = bool(isinstance(result_info, dict) and result_info.get("success"))
                if self_info is not None and not result_ok:
                    auth_msg = (
                        f"[小红书登录失效提醒] 抓取中途接口返回未授权/登录失效 (code={api_code}, msg={str(err_msg)[:120]}), "
                        f"经 selfinfo 复核确认登录态已失效，Cookie=[{self._mask_cookie_summary()}]，请重新扫码登录！"
                    )
                    utils.logger.error(auth_msg)
                    raise AuthExpiredError(auth_msg)
            utils.logger.warning(
                f"[XiaoHongShuClient.request] API 异常 status={response.status_code}, code={api_code}, "
                f"URL={url}, err={err_msg[:200]}, Cookie=[{self._mask_cookie_summary()}]"
            )
            raise DataFetchError(err_msg)

    @staticmethod
    def _build_query_string(params: Dict) -> str:
        """Build URL query string with encoding matching browser behavior (commas not encoded)"""
        parts = []
        for key, value in params.items():
            value_str = str(value) if value is not None else ""
            parts.append(f"{key}={quote(value_str, safe=',')}")
        return "&".join(parts)

    async def get(self, uri: str, params: Optional[Dict] = None) -> Dict:
        """
        GET request, signs request headers per attempt
        Args:
            uri: Request route
            params: Request parameters

        Returns:

        """
        # Build URL manually to ensure query string encoding matches the sign string
        # (httpx's default params encoding differs from browser/XHS frontend behavior)
        if params:
            full_url = f"{self._host}{uri}?{self._build_query_string(params)}"
        else:
            full_url = f"{self._host}{uri}"

        return await self.request(
            method="GET", url=full_url, _sign_args=(uri, params, None)
        )

    async def post(self, uri: str, data: dict, **kwargs) -> Dict:
        """
        POST request, signs request headers per attempt
        Args:
            uri: Request route
            data: Request body parameters

        Returns:

        """
        json_str = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        return await self.request(
            method="POST",
            url=f"{self._host}{uri}",
            data=json_str,
            _sign_args=(uri, None, data),
            **kwargs,
        )

    async def get_note_media(self, url: str) -> Union[bytes, None]:
        # Check if proxy is expired before request
        await self._refresh_proxy_if_expired()

        async with make_async_client(proxy=self.proxy) as client:
            try:
                response = await client.request("GET", url, timeout=self.timeout)
                response.raise_for_status()
                if not (200 <= response.status_code < 300):
                    utils.logger.error(
                        f"[XiaoHongShuClient.get_note_media] request {url} err, status={response.status_code}, res:{response.text[:200]}"
                    )
                    return None
                else:
                    return response.content
            except (
                httpx.HTTPError
            ) as exc:  # some wrong when call httpx.request method, such as connection error, client error, server error or response status code is not 2xx
                req_url = getattr(getattr(exc, "request", None), "url", url)
                utils.logger.error(
                    f"[XiaoHongShuClient.get_note_media] {exc.__class__.__name__} for {req_url} - {exc}"
                )  # Keep original exception type name for developer debugging
                return None

    async def query_self(self) -> Optional[Dict]:
        """
        Query self user info to check login state
        Returns:
            Dict: User info if logged in, None otherwise
        """
        uri = "/api/sns/web/v1/user/selfinfo"
        headers = await self._pre_headers(uri, params={})
        async with make_async_client(proxy=self.proxy) as client:
            response = await client.get(f"{self._host}{uri}", headers=headers, timeout=self.timeout)
            if response.status_code in (461, 471):
                verify_type = (response.headers.get("Verifytype") or "").strip()
                verify_uuid = (response.headers.get("Verifyuuid") or "").strip()
                msg = (
                    f"[小红书风控提醒] 登录自检(selfinfo)触发安全验证(HTTP {response.status_code}), "
                    f"Verifytype={verify_type or 'none'}, Verifyuuid={verify_uuid or 'none'}, "
                    f"IP={utils.get_current_ip_nonblocking()}, Cookie=[{self._mask_cookie_summary()}]"
                )
                utils.logger.warning(msg)
                raise RiskControlError(
                    msg,
                    status_code=response.status_code,
                    verify_type=verify_type,
                    verify_uuid=verify_uuid,
                )
            if response.status_code == 200:
                return response.json()
            utils.logger.warning(
                f"[XiaoHongShuClient.query_self] 非200响应 status={response.status_code}, "
                f"body={response.text[:250]}, Cookie=[{self._mask_cookie_summary()}]"
            )
        return None

    async def pong(self) -> bool:
        """
        Check if login state is still valid by querying self user info
        Returns:
            bool: True if logged in, False otherwise
        """
        utils.logger.info(
            f"[XiaoHongShuClient.pong] Begin to check login state... "
            f"IP={utils.get_current_ip_nonblocking()}, proxy={'yes' if self.proxy else 'direct'}, "
            f"Cookie=[{self._mask_cookie_summary()}]"
        )
        ping_flag = False
        try:
            self_info: Optional[Dict] = await self.query_self()
            self_data = (self_info.get("data") if isinstance(self_info, dict) else None) or {}
            result_info = (self_data.get("result") if isinstance(self_data, dict) else None) or {}
            if self_info and isinstance(result_info, dict) and result_info.get("success"):
                ping_flag = True
            else:
                guest_flag = self_data.get("guest") if isinstance(self_data, dict) else None
                utils.logger.warning(
                    f"[XiaoHongShuClient.pong] selfinfo 判定登录态无效详情: "
                    f"code={self_info.get('code') if self_info else 'none'}, "
                    f"msg={self_info.get('msg') if self_info else 'none'}, "
                    f"guest={guest_flag}, result={result_info}, "
                    f"Cookie=[{self._mask_cookie_summary()}]"
                )
        except RiskControlError:
            # Propagate risk control instead of mistaking it for logout
            raise
        except Exception as e:
            utils.logger.error(
                f"[XiaoHongShuClient.pong] Check login state failed: {type(e).__name__}: {e}, "
                f"Cookie=[{self._mask_cookie_summary()}]"
            )
            ping_flag = False
        utils.logger.info(f"[XiaoHongShuClient.pong] Login state result: {ping_flag}")
        return ping_flag

    async def update_cookies(self, browser_context: BrowserContext, urls: Optional[list[str]] = None):
        """
        Update cookies method provided by API client, usually called after successful login
        Args:
            browser_context: Browser context object

        Returns:

        """
        cookie_str, cookie_dict = await utils.convert_browser_context_cookies(
            browser_context,
            urls=urls or self.cookie_urls,
        )
        self.headers["Cookie"] = cookie_str
        self.cookie_dict = cookie_dict

    async def get_note_by_keyword(
        self,
        keyword: str,
        search_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort: SearchSortType = SearchSortType.GENERAL,
        note_type: SearchNoteType = SearchNoteType.ALL,
    ) -> Dict:
        """
        Search notes by keyword
        Args:
            keyword: Keyword parameter
            page: Page number
            page_size: Page data length
            sort: Search result sorting specification
            note_type: Type of note to search

        Returns:

        """
        if not search_id:
            search_id = get_search_id()
        uri = "/api/sns/web/v1/search/notes"
        data = {
            "keyword": keyword,
            "page": page,
            "page_size": page_size,
            "search_id": search_id,
            "sort": sort.value,
            "note_type": note_type.value,
        }
        return await self.post(uri, data)

    async def get_note_by_id(
        self,
        note_id: str,
        xsec_source: str,
        xsec_token: str,
    ) -> Dict:
        """
        Get note detail API
        Args:
            note_id: Note ID
            xsec_source: Channel source
            xsec_token: Token returned from search keyword result list

        Returns:

        """
        if not xsec_source:
            xsec_source = "pc_search"

        data = {
            "source_note_id": note_id,
            "image_formats": ["jpg", "webp", "avif"],
            "extra": {"need_body_topic": 1},
            "xsec_source": xsec_source,
            "xsec_token": xsec_token,
        }
        uri = "/api/sns/web/v1/feed"
        res = await self.post(uri, data)
        if res and res.get("items"):
            res_dict: Dict = res["items"][0]["note_card"]
            return res_dict
        # When crawling frequently, some notes may have results while others don't
        utils.logger.error(
            f"[XiaoHongShuClient.get_note_by_id] get note id:{note_id} empty and res:{res}"
        )
        return dict()

    async def get_note_comments(
        self,
        note_id: str,
        xsec_token: str,
        cursor: str = "",
    ) -> Dict:
        """
        Get first-level comments API
        Args:
            note_id: Note ID
            xsec_token: Verification token
            cursor: Pagination cursor

        Returns:

        """
        uri = "/api/sns/web/v2/comment/page"
        params = {
            "note_id": note_id,
            "cursor": cursor,
            "top_comment_id": "",
            "image_formats": "jpg,webp,avif",
            "xsec_token": xsec_token,
        }
        return await self.get(uri, params)

    async def get_note_sub_comments(
        self,
        note_id: str,
        root_comment_id: str,
        xsec_token: str,
        num: int = 10,
        cursor: str = "",
    ):
        """
        Get sub-comments under specified parent comment API
        Args:
            note_id: Post ID of sub-comments
            root_comment_id: Root comment ID
            xsec_token: Verification token
            num: Pagination quantity
            cursor: Pagination cursor

        Returns:

        """
        uri = "/api/sns/web/v2/comment/sub/page"
        params = {
            "note_id": note_id,
            "root_comment_id": root_comment_id,
            "num": str(num),
            "cursor": cursor,
            "image_formats": "jpg,webp,avif",
            "top_comment_id": "",
            "xsec_token": xsec_token,
        }
        return await self.get(uri, params)

    async def get_note_all_comments(
        self,
        note_id: str,
        xsec_token: str,
        crawl_interval: float = 1.0,
        callback: Optional[Callable] = None,
        max_count: int = 10,
        single_page: bool = False,
    ) -> List[Dict]:
        """
        Get all first-level comments under specified note, this method will continuously find all comment information under a post
        Args:
            note_id: Note ID
            xsec_token: Verification token
            crawl_interval: Crawl delay per note (seconds)
            callback: Callback after one note crawl ends
            max_count: Maximum number of comments to crawl per note
            single_page: When True (monitor mode), fetch at most 1 page of root comments without multi-page/sub-comment loops
        Returns:

        """
        result = []
        comments_has_more = True
        comments_cursor = ""
        root_comments_count = 0
        while comments_has_more and root_comments_count < max_count:
            comments_res = await self.get_note_comments(
                note_id=note_id, xsec_token=xsec_token, cursor=comments_cursor
            )
            comments_has_more = False if single_page else comments_res.get("has_more", False)
            comments_cursor = comments_res.get("cursor", "")
            if "comments" not in comments_res:
                utils.logger.info(
                    f"[XiaoHongShuClient.get_note_all_comments] No 'comments' key found in response: {comments_res}"
                )
                break
            comments = comments_res.get("comments", [])
            if not comments:
                break
            if root_comments_count + len(comments) > max_count:
                comments = comments[: max_count - root_comments_count]
            root_comments_count += len(comments)
            if callback:
                await callback(note_id, comments, is_sub_comment=False)
            result.extend(comments)
            if comments_has_more and root_comments_count < max_count:
                await asyncio.sleep(self._jittered_comment_sleep(crawl_interval))
            if not single_page:
                sub_comments = await self.get_comments_all_sub_comments(
                    comments=comments,
                    note_id=note_id,
                    xsec_token=xsec_token,
                    crawl_interval=crawl_interval,
                    callback=callback,
                )
                result.extend(sub_comments)
        return result

    async def get_comments_all_sub_comments(
        self,
        comments: List[Dict],
        note_id: str = "",
        xsec_token: str = "",
        crawl_interval: float = 1.0,
        callback: Optional[Callable] = None,
    ) -> List[Dict]:
        """
        Get all second-level comments under specified first-level comments, this method will continuously find all second-level comment information under first-level comments
        Args:
            comments: Comment list
            note_id: Note ID
            xsec_token: Verification token
            crawl_interval: Crawl delay per comment (seconds)
            callback: Callback after one comment crawl ends

        Returns:
            List of sub-comments
        """
        if not config.ENABLE_GET_SUB_COMMENTS:
            utils.logger.info(
                f"[XiaoHongShuCrawler.get_comments_all_sub_comments] Crawling sub_comment mode is not enabled"
            )
            return []

        result = []
        for comment in comments:
            try:
                target_note_id = note_id or comment.get("note_id")
                if not target_note_id:
                    utils.logger.warning(
                        f"[XiaoHongShuClient.get_comments_all_sub_comments] Missing note_id for comment: {comment.get('id')}"
                    )
                    continue

                sub_comments = comment.get("sub_comments")
                if sub_comments and callback:
                    await callback(target_note_id, sub_comments, is_sub_comment=True)

                sub_comment_has_more = comment.get("sub_comment_has_more")
                if not sub_comment_has_more:
                    continue

                root_comment_id = comment.get("id")
                sub_comment_cursor = comment.get("sub_comment_cursor")
                seen_sub_cursors = set()
                sub_page_count = 0

                while sub_comment_has_more and sub_page_count < 20:
                    sub_page_count += 1
                    try:
                        comments_res = await self.get_note_sub_comments(
                            note_id=target_note_id,
                            root_comment_id=root_comment_id,
                            xsec_token=xsec_token,
                            num=10,
                            cursor=sub_comment_cursor,
                        )

                        if comments_res is None:
                            utils.logger.info(
                                f"[XiaoHongShuClient.get_comments_all_sub_comments] No response found for note_id: {target_note_id}"
                            )
                            break
                        sub_comment_has_more = comments_res.get("has_more", False)
                        next_cursor = comments_res.get("cursor", "")
                        if "comments" not in comments_res:
                            utils.logger.info(
                                f"[XiaoHongShuClient.get_comments_all_sub_comments] No 'comments' key found in response: {comments_res}"
                            )
                            break
                        comments = comments_res.get("comments", [])
                        if not comments:
                            break
                        if callback:
                            await callback(target_note_id, comments, is_sub_comment=True)
                        result.extend(comments)
                        if not sub_comment_has_more or not next_cursor or next_cursor in seen_sub_cursors:
                            break
                        seen_sub_cursors.add(next_cursor)
                        sub_comment_cursor = next_cursor
                        await asyncio.sleep(self._jittered_comment_sleep(crawl_interval))
                    except FATAL_CRAWL_ERRORS:
                        raise
                    except DataFetchError as e:
                        utils.logger.warning(
                            f"[XiaoHongShuClient.get_comments_all_sub_comments] Failed to get sub-comments for note_id: {target_note_id}, root_comment_id: {root_comment_id}, error: {e}. Skipping this comment's sub-comments."
                        )
                        break  # Break out of the sub-comment acquisition loop of the current comment and continue processing the next comment
                    except Exception as e:
                        utils.logger.error(
                            f"[XiaoHongShuClient.get_comments_all_sub_comments] Unexpected error when getting sub-comments for note_id: {target_note_id}, root_comment_id: {root_comment_id}, error: {e}"
                        )
                        break
            except FATAL_CRAWL_ERRORS:
                raise
            except Exception as e:
                utils.logger.error(
                    f"[XiaoHongShuClient.get_comments_all_sub_comments] Error processing comment: {comment.get('id', 'unknown')}, error: {e}. Continuing with next comment."
                )
                continue  # Continue to next comment
        return result

    async def get_creator_info(
        self, user_id: str, xsec_token: str = "", xsec_source: str = ""
    ) -> Dict:
        """
        Get user profile brief information by parsing user homepage HTML
        The PC user homepage has window.__INITIAL_STATE__ variable, just parse it

        Args:
            user_id: User ID
            xsec_token: Verification token (optional, pass if included in URL)
            xsec_source: Channel source (optional, pass if included in URL)

        Returns:
            Dict: Creator information
        """
        # Build URI, add xsec parameters to URL if available
        uri = f"/user/profile/{user_id}"
        if xsec_token and xsec_source:
            uri = f"{uri}?xsec_token={xsec_token}&xsec_source={xsec_source}"

        html_content = await self.request(
            "GET", self._domain + uri, return_response=True, headers=self.headers
        )
        return self._extractor.extract_creator_info_from_html(html_content)

    async def get_notes_by_creator(
        self,
        creator: str,
        cursor: str,
        page_size: int = 30,
        xsec_token: str = "",
        xsec_source: str = "pc_feed",
    ) -> Dict:
        """
        Get creator's notes
        Args:
            creator: Creator ID
            cursor: Last note ID from previous page
            page_size: Page data length
            xsec_token: Verification token
            xsec_source: Channel source

        Returns:

        """
        uri = f"/api/sns/web/v1/user_posted"
        params = {
            "num": page_size,
            "cursor": cursor,
            "user_id": creator,
            "image_formats": "jpg,webp,avif",
            "xsec_token": xsec_token,
            "xsec_source": xsec_source,
        }
        return await self.get(uri, params)

    async def get_all_notes_by_creator(
        self,
        user_id: str,
        crawl_interval: float = 1.0,
        callback: Optional[Callable] = None,
        xsec_token: str = "",
        xsec_source: str = "pc_feed",
    ) -> List[Dict]:
        """
        Get all posts published by specified user, this method will continuously find all post information under a user
        Args:
            user_id: User ID
            crawl_interval: Crawl delay (seconds)
            callback: Update callback function after one pagination crawl ends
            xsec_token: Verification token
            xsec_source: Channel source

        Returns:

        """
        result = []
        notes_has_more = True
        notes_cursor = ""
        while notes_has_more and len(result) < config.CRAWLER_MAX_NOTES_COUNT:
            notes_res = await self.get_notes_by_creator(
                user_id, notes_cursor, xsec_token=xsec_token, xsec_source=xsec_source
            )
            if not notes_res:
                utils.logger.error(
                    f"[XiaoHongShuClient.get_notes_by_creator] The current creator may have been banned by xhs, so they cannot access the data."
                )
                break

            notes_has_more = notes_res.get("has_more", False)
            notes_cursor = notes_res.get("cursor", "")
            if "notes" not in notes_res:
                utils.logger.info(
                    f"[XiaoHongShuClient.get_all_notes_by_creator] No 'notes' key found in response: {notes_res}"
                )
                break

            notes = notes_res["notes"]
            utils.logger.info(
                f"[XiaoHongShuClient.get_all_notes_by_creator] got user_id:{user_id} notes len : {len(notes)}"
            )

            remaining = config.CRAWLER_MAX_NOTES_COUNT - len(result)
            if remaining <= 0:
                break

            notes_to_add = notes[:remaining]
            if callback:
                await callback(notes_to_add)

            result.extend(notes_to_add)
            await asyncio.sleep(crawl_interval)

        utils.logger.info(
            f"[XiaoHongShuClient.get_all_notes_by_creator] Finished getting notes for user {user_id}, total: {len(result)}"
        )
        return result

    async def get_note_short_url(self, note_id: str) -> Dict:
        """
        Get note short URL
        Args:
            note_id: Note ID

        Returns:

        """
        uri = f"/api/sns/web/short_url"
        data = {"original_url": f"{self._domain}/discovery/item/{note_id}"}
        return await self.post(uri, data=data, return_response=True)

    async def get_note_by_id_from_html(
        self,
        note_id: str,
        xsec_source: str,
        xsec_token: str,
        enable_cookie: bool = False,
    ) -> Optional[Dict]:
        """
        Get note details by parsing note detail page HTML
        copy from https://github.com/ReaJason/xhs/blob/eb1c5a0213f6fbb592f0a2897ee552847c69ea2d/xhs/core.py#L217-L259
        thanks for ReaJason
        Args:
            note_id:
            xsec_source:
            xsec_token:
            enable_cookie:

        Returns:

        """
        url = (
            f"{self._domain}/explore/"
            + note_id
            + f"?xsec_token={xsec_token}&xsec_source={xsec_source}"
        )
        copy_headers = self.headers.copy()
        for sig_key in ("X-S", "X-T", "x-S-Common", "X-B3-Traceid", "x-xray-traceid"):
            copy_headers.pop(sig_key, None)
        if not enable_cookie:
            copy_headers.pop("Cookie", None)

        html = await self.request(
            method="GET", url=url, return_response=True, headers=copy_headers
        )

        return self._extractor.extract_note_detail_from_html(note_id, html)
