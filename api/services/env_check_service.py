# -*- coding: utf-8 -*-
"""
运行环境一键体检服务 (EnvCheckService)
用于模拟真实爬虫执行启动前的全链路环境健康检测：
1. 出口网络与分流检测（国内直连 IP vs 国际出口 IP、IPv6 双栈分流、系统/环境变量代理）
2. CDP Chrome 调试浏览器连接、真实指纹、标签页及关键 Cookie 摘要检测
3. 模拟真实爬虫发请求探活（使用 page_size=20 + 真实排序，串联 selfinfo -> search/notes -> /v1/feed）
4. SQLite 数据库及 126 SMTP 告警通道连通性检测
"""

import asyncio
import os
import re
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

import httpx
from playwright.async_api import async_playwright

import config
from config.db_config import sqlite_db_config
from database.db_session import get_session
from media_platform.xhs.client import XiaoHongShuClient
from media_platform.xhs.exception import IPBlockError, RiskControlError
from media_platform.xhs.field import SearchSortType
from media_platform.xhs.help import get_search_id, inspect_xhs_cookie_context
from tools import utils
from tools.email_sender import EmailSender


def _detect_proxy_settings() -> Dict[str, Any]:
    """检测当前进程环境变量与 macOS 系统代理设置（非阻塞快速检查）"""
    env_keys = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    env_proxies = {k: os.environ[k] for k in env_keys if os.environ.get(k)}

    sys_proxies: Dict[str, Any] = {}
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["scutil", "--proxy"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.returncode == 0 and proc.stdout:
                out = proc.stdout
                for proto, enable_key, host_key, port_key in (
                    ("HTTP", "HTTPEnable", "HTTPProxy", "HTTPPort"),
                    ("HTTPS", "HTTPSEnable", "HTTPSProxy", "HTTPSPort"),
                    ("SOCKS", "SOCKSEnable", "SOCKSProxy", "SOCKSPort"),
                ):
                    m_en = re.search(rf"{enable_key}\s*:\s*(\d+)", out)
                    if m_en and m_en.group(1) == "1":
                        m_host = re.search(rf"{host_key}\s*:\s*(\S+)", out)
                        m_port = re.search(rf"{port_key}\s*:\s*(\d+)", out)
                        host = m_host.group(1) if m_host else "127.0.0.1"
                        port = m_port.group(1) if m_port else ""
                        sys_proxies[proto] = f"{host}:{port}" if port else host
        except Exception:
            pass

    return {
        "env_proxies": env_proxies,
        "system_proxies": sys_proxies,
        "has_proxy": bool(env_proxies or sys_proxies),
    }


async def _lookup_ip_geo(client: httpx.AsyncClient, ip: str) -> Dict[str, Any]:
    """查询指定 IP 的归属地信息"""
    if not ip:
        return {}
    try:
        r_geo = await client.get(
            f"http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,country,countryCode,regionName,city,isp"
        )
        if r_geo.status_code == 200:
            data = r_geo.json()
            if data.get("status") == "success":
                return data
    except Exception:
        pass

    try:
        r_info = await client.get(f"https://ipinfo.io/{ip}/json")
        if r_info.status_code == 200:
            data = r_info.json()
            return {
                "countryCode": data.get("country", ""),
                "country": data.get("country", ""),
                "regionName": data.get("region", ""),
                "city": data.get("city", ""),
                "isp": data.get("org", ""),
            }
    except Exception:
        pass
    return {}


async def _query_outbound_ip_info() -> Dict[str, Any]:
    """同时探测国内直连参考 IP、国际出口 IPv4、以及 IPv6 出口状态"""
    ipv4: Optional[str] = None
    cn_ipv4: Optional[str] = None
    ipv6: Optional[str] = None
    geo: Dict[str, Any] = {}
    cn_geo: Dict[str, Any] = {}

    ip_re = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")

    async with httpx.AsyncClient(timeout=4.0) as client:
        # 1. 国内域名参考 IP（用于判断 Clash 规则模式下国内站点如小红书是否直连）
        for url in ("https://ddns.oray.com/checkip", "http://myip.ipip.net", "https://ip.tool.lu/ip"):
            try:
                resp = await client.get(url, headers={"User-Agent": "curl/7.68.0"})
                if resp.status_code == 200 and resp.text:
                    m = ip_re.search(resp.text)
                    if m:
                        cn_ipv4 = m.group(1)
                        break
            except Exception:
                continue

        # 2. 国际接口 IPv4
        for url in ("https://api.ipify.org", "http://icanhazip.com", "https://checkip.amazonaws.com"):
            try:
                resp = await client.get(url)
                txt = resp.text.strip()
                if resp.status_code == 200 and txt and "." in txt and ":" not in txt and len(txt) <= 20:
                    ipv4 = txt
                    break
            except Exception:
                continue

        # 3. IPv6 探测
        try:
            resp6 = await client.get("https://api64.ipify.org")
            txt6 = resp6.text.strip()
            if resp6.status_code == 200 and txt6 and ":" in txt6 and len(txt6) <= 45:
                ipv6 = txt6
        except Exception:
            pass

        geo_target = cn_ipv4 or ipv4 or ipv6
        if geo_target:
            cn_geo = await _lookup_ip_geo(client, geo_target)
        if ipv4 and ipv4 != cn_ipv4:
            geo = await _lookup_ip_geo(client, ipv4)
        else:
            geo = cn_geo

    return {
        "ipv4": ipv4 or cn_ipv4,
        "cn_ipv4": cn_ipv4,
        "ipv6": ipv6,
        "geo": geo,
        "cn_geo": cn_geo,
    }


class EnvCheckService:
    """全面运行环境体检服务"""

    async def check_network(self) -> Dict[str, Any]:
        proxy_info = await asyncio.to_thread(_detect_proxy_settings)
        ip_info = await _query_outbound_ip_info()

        ipv4 = ip_info.get("ipv4")
        cn_ipv4 = ip_info.get("cn_ipv4")
        ipv6 = ip_info.get("ipv6")
        geo = ip_info.get("geo") or {}
        cn_geo = ip_info.get("cn_geo") or geo

        # 小红书属于国内域名，以国内分流 IP 归属地为主，同时参考全局海外 IP
        effective_ip = cn_ipv4 or ipv4
        effective_geo = cn_geo if cn_ipv4 else geo
        country_code = (effective_geo.get("countryCode") or "").upper()
        country = effective_geo.get("country") or "未知"
        region = effective_geo.get("regionName") or ""
        city = effective_geo.get("city") or ""
        isp = effective_geo.get("isp") or ""
        location_str = " ".join([p for p in (country, region, city) if p]) or "未知地区"

        global_cc = (geo.get("countryCode") or "").upper()
        global_loc = " ".join([p for p in (geo.get("country"), geo.get("city")) if p]) or "海外"

        proxy_desc = []
        if proxy_info["system_proxies"]:
            proxy_desc.append(
                "系统代理: " + ", ".join(f"{k}={v}" for k, v in proxy_info["system_proxies"].items())
            )
        if proxy_info["env_proxies"]:
            proxy_desc.append(
                "环境变量: " + ", ".join(f"{k}={v}" for k, v in proxy_info["env_proxies"].items())
            )
        proxy_label = "；".join(proxy_desc) if proxy_desc else "未检测到系统或环境变量代理"

        summary_parts = [f"直连参考IP: {effective_ip or '未获取到'} ({location_str})"]
        if cn_ipv4 and ipv4 and cn_ipv4 != ipv4:
            summary_parts.append(f"国际出口IP: {ipv4} ({global_loc})")
        if ipv6:
            summary_parts.append(f"IPv6: {ipv6}")

        status = "ok"
        advice = "国内直连出口正常；真实是否被风控请以下方【模拟真实爬虫请求探活】结果为准。"
        if not effective_ip and not ipv6:
            status = "error"
            advice = "无法探测外网出口 IP，请检查本机网络连接或代理是否不可用。"
        elif country_code and country_code != "CN":
            status = "error"
            advice = (
                f"检测到国内域名出口 IP 仍位于非中国内地 ({location_str})，极易触发小红书 HTTP 461 (Verifytype=124)！"
                "请将 Clash 切回【规则模式(Rule)】并确认 xiaohongshu.com 走 DIRECT。"
            )
        elif ipv6:
            status = "warn"
            advice = (
                f"检测到同时存在 IPv6 ({ipv6}) 出口；若代理开启了 IPv6 分流或 TUN 模式，运行中发生 IPv4/IPv6 漂移会加速风控，建议关闭代理 IPv6。"
            )
        elif cn_ipv4 and ipv4 and cn_ipv4 != ipv4 and global_cc != "CN":
            status = "ok"
            advice = f"当前为分流模式（国内直连 {cn_ipv4}，海外走代理 {ipv4}），符合推荐网络拓扑。"
        elif proxy_info["has_proxy"]:
            status = "warn"
            advice = f"检测到代理 ({proxy_label})，请确认 xiaohongshu.com 走国内直连。"

        return {
            "key": "network",
            "title": "出口网络与代理检测",
            "status": status,
            "summary": " | ".join(summary_parts),
            "detail": f"代理状态: {proxy_label}" + (f" | 运营商/ASN: {isp}" if isp else ""),
            "advice": advice,
            "meta": {
                "ipv4": effective_ip,
                "global_ipv4": ipv4,
                "ipv6": ipv6,
                "country_code": country_code,
                "location": location_str,
                "isp": isp,
                "proxy": proxy_info,
            },
        }

    async def check_cdp_and_cookies(self) -> Dict[str, Any]:
        port = getattr(config, "CDP_DEBUG_PORT", 9223)
        enable_cdp = bool(getattr(config, "ENABLE_CDP_MODE", True))
        connect_existing = bool(getattr(config, "CDP_CONNECT_EXISTING", True))

        if not enable_cdp:
            return {
                "key": "cdp",
                "title": "CDP 调试浏览器与 Cookie",
                "status": "warn",
                "summary": "当前配置为非 CDP 模式 (ENABLE_CDP_MODE=False)",
                "detail": "非 CDP 模式无真实 Chrome 环境，更容易被风控识别。",
                "advice": "建议保持 ENABLE_CDP_MODE = True 并使用 ./start_cdp.sh 启动调试 Chrome。",
                "meta": {"connected": False},
            }

        ws_url = ""
        chrome_version = ""
        chrome_ua = ""
        tabs: List[Dict[str, str]] = []

        # 本地 CDP 端口检测显式绕过代理 (trust_env=False)
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                ver_resp = await client.get(f"http://127.0.0.1:{port}/json/version")
                if ver_resp.status_code == 200:
                    ver_data = ver_resp.json()
                    ws_url = ver_data.get("webSocketDebuggerUrl", "")
                    chrome_version = ver_data.get("Browser", "")
                    chrome_ua = ver_data.get("User-Agent", "")
                list_resp = await client.get(f"http://127.0.0.1:{port}/json")
                if list_resp.status_code == 200 and isinstance(list_resp.json(), list):
                    for item in list_resp.json():
                        if item.get("type") == "page":
                            tabs.append({
                                "title": (item.get("title") or "")[:40],
                                "url": item.get("url") or "",
                            })
        except Exception as e:
            return {
                "key": "cdp",
                "title": "CDP 调试浏览器与 Cookie",
                "status": "error",
                "summary": f"无法连接端口 {port} 的 Chrome 调试浏览器",
                "detail": f"连接异常: {e}（connect_existing={connect_existing}）",
                "advice": f"请运行 ./start_cdp.sh 启动带有 --remote-debugging-port={port} 的 Chrome 调试窗口并登录小红书。",
                "meta": {"connected": False, "port": port},
            }

        if not ws_url:
            return {
                "key": "cdp",
                "title": "CDP 调试浏览器与 Cookie",
                "status": "error",
                "summary": f"端口 {port} 响应异常，未返回 WebSocket 调试地址",
                "detail": f"Chrome 版本信息: {chrome_version or '未知'}",
                "advice": "请重启 ./start_cdp.sh 调试浏览器后重试。",
                "meta": {"connected": False, "port": port},
            }

        # 通过 Playwright 连接现有 CDP 只读提取小红书 Cookie 与 localStorage.b1，不打开/关闭任何标签页
        cookie_str = ""
        cookie_dict: Dict[str, str] = {}
        browser_b1 = ""
        try:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(ws_url, timeout=8000)
                if browser.contexts:
                    ctx = browser.contexts[0]
                    cookie_str, cookie_dict = await utils.convert_browser_context_cookies(
                        ctx,
                        urls=["https://www.xiaohongshu.com"],
                    )
                    for pg in getattr(ctx, "pages", []) or []:
                        pg_url = (getattr(pg, "url", "") or "").lower()
                        if "xiaohongshu.com" in pg_url and "captcha" not in pg_url:
                            try:
                                b1_val = await pg.evaluate("() => (window.localStorage && window.localStorage.getItem('b1')) || ''")
                                if isinstance(b1_val, str) and b1_val.strip():
                                    browser_b1 = b1_val.strip()
                                    break
                            except Exception:
                                pass
        except Exception as e:
            return {
                "key": "cdp",
                "title": "CDP 调试浏览器与 Cookie",
                "status": "error",
                "summary": f"CDP WebSocket 握手失败 ({chrome_version or port})",
                "detail": str(e),
                "advice": "请检查 Chrome 弹出的远程调试授权确认框，或重启调试浏览器。",
                "meta": {"connected": False, "port": port},
            }

        web_session = cookie_dict.get("web_session", "")
        a1 = cookie_dict.get("a1", "")
        gid = cookie_dict.get("gid", "")
        xsecappid = cookie_dict.get("xsecappid", "")

        def _mask(val: str) -> str:
            if not val:
                return "MISSING"
            return f"{val[:4]}*(len={len(val)})"

        cookie_summary = (
            f"web_session={_mask(web_session)}, a1={_mask(a1)}, gid={_mask(gid)}, "
            f"xsecappid={_mask(xsecappid)}, b1={'OK' if browser_b1 else 'NONE'}, total={len(cookie_dict)}"
        )

        xhs_tabs = [t for t in tabs if "xiaohongshu.com" in (t.get("url") or "").lower()]
        verify_tabs = [
            t for t in xhs_tabs
            if any(k in (t.get("url") or "").lower() for k in ("captcha", "verify", "login"))
        ]
        target_page_url = (verify_tabs[0]["url"] if verify_tabs else (xhs_tabs[0]["url"] if xhs_tabs else ""))
        ctx_check = inspect_xhs_cookie_context(cookie_dict, target_page_url)

        if not web_session:
            status = "error"
            advice = ctx_check["advice"]
        elif ctx_check.get("polluted_xsecappid"):
            status = "error"
            advice = ctx_check["advice"]
        elif ctx_check.get("is_verify_page") or verify_tabs:
            status = "warn"
            advice = f"检测到浏览器中有处于验证/登录页的标签 ({verify_tabs[0]['url'][:60]})，请先在 Chrome 窗口中手动完成滑块或登录！"
        elif not a1:
            status = "warn"
            advice = ctx_check["advice"]
        else:
            status = "ok"
            advice = "CDP 浏览器与核心登录 Cookie（含 xsecappid 上下文）完整，准备进行真实爬虫请求探活。"

        return {
            "key": "cdp",
            "title": "CDP 调试浏览器与 Cookie",
            "status": status,
            "summary": (
                f"检测到 Cookie 上下文异常 (xsecappid={xsecappid})"
                if ctx_check.get("polluted_xsecappid")
                else f"已连接 {chrome_version or 'Chrome'} (端口 {port}, {len(tabs)} 个标签页)"
            ),
            "detail": f"Cookie 摘要: {cookie_summary}",
            "advice": advice,
            "meta": {
                "connected": True,
                "port": port,
                "chrome_version": chrome_version,
                "chrome_ua": chrome_ua,
                "cookie_str": cookie_str,
                "cookie_dict": cookie_dict,
                "cookie_context": ctx_check,
                "browser_b1": browser_b1,
                "has_web_session": bool(web_session),
                "has_a1": bool(a1),
                "tabs_count": len(tabs),
            },
        }

    async def check_xhs_account_and_risk(
        self,
        cdp_meta: Dict[str, Any],
        probe_detail: bool = True,
        keywords: str = "猫咪",
        search_sort_type: str = "latest",
    ) -> Dict[str, Any]:
        """完全模拟真实爬虫参数（page_size=20、指定关键词与排序）执行端到端请求探活：selfinfo -> search/notes -> /v1/feed"""
        if not cdp_meta.get("connected") or not cdp_meta.get("has_web_session"):
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": "跳过探活：缺少已连接的 CDP 浏览器或 web_session",
                "detail": "需先在调试浏览器登录小红书后才能发真实请求验证。",
                "advice": "请先处理上一步【CDP 调试浏览器与 Cookie】异常。",
                "meta": {},
            }

        ctx_check = cdp_meta.get("cookie_context") or inspect_xhs_cookie_context(cdp_meta.get("cookie_dict") or {})
        if ctx_check.get("polluted_xsecappid"):
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"Cookie 上下文已被覆写 ({ctx_check.get('xsecappid')})，拦截后续搜索发包",
                "detail": ctx_check.get("reason", ""),
                "advice": ctx_check.get("advice", ""),
                "meta": {"selfinfo_ok": False, "cookie_context_ok": False},
            }

        ua = cdp_meta.get("chrome_ua") or (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
        )
        m = re.search(r"Chrome/(\d+)", ua)
        major = m.group(1) if m else "137"
        platform_hint = '"Windows"' if "Windows" in ua else ('"Linux"' if "Linux" in ua else '"macOS"')

        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "cache-control": "no-cache",
            "content-type": "application/json;charset=UTF-8",
            "origin": "https://www.xiaohongshu.com",
            "pragma": "no-cache",
            "priority": "u=1, i",
            "referer": "https://www.xiaohongshu.com/",
            "sec-ch-ua": f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not/A)Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": platform_hint,
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": ua,
            "Cookie": cdp_meta.get("cookie_str", ""),
        }

        xhs_client = XiaoHongShuClient(
            timeout=15,
            headers=headers,
            playwright_page=None,
            cookie_dict=cdp_meta.get("cookie_dict") or {},
            browser_b1=cdp_meta.get("browser_b1", ""),
        )

        # 1. 探测 selfinfo 登录态
        try:
            self_info = await xhs_client.query_self()
            result_info = (self_info or {}).get("data", {}).get("result", {})
            guest_flag = (self_info or {}).get("data", {}).get("guest")
            if not (self_info and result_info.get("success")):
                return {
                    "key": "xhs_api",
                    "title": "模拟真实爬虫请求探活",
                    "status": "error",
                    "summary": "登录态已被服务端拒绝 (selfinfo 未通过)",
                    "detail": f"code={self_info.get('code') if self_info else 'none'}, guest={guest_flag}, result={result_info}",
                    "advice": "当前 Cookie 已在服务端失效，请在 Chrome 调试窗口刷新小红书页面并重新扫码/手机号登录。",
                    "meta": {"selfinfo_ok": False},
                }
        except RiskControlError as rc:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"第1步 selfinfo 自检即被拦截: HTTP {rc.status_code} (Verifytype={rc.verify_type or 'none'})",
                "detail": str(rc),
                "advice": "当前 IP 或账号正处于小红书强风控中，请切换为国内直连 IP 并在 Chrome 窗口手动完成验证。",
                "meta": {"selfinfo_ok": False, "verify_type": rc.verify_type},
            }
        except Exception as e:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"第1步 selfinfo 请求异常: {type(e).__name__}",
                "detail": str(e),
                "advice": "请求小红书接口网络失败，请检查网络连接或代理配置。",
                "meta": {"selfinfo_ok": False},
            }

        # 2. 完全按真实爬虫参数探测 search/notes (page_size=20)
        first_kw = next((k.strip() for k in (keywords or "猫咪").split(",") if k.strip()), "猫咪")
        first_sort = next((s.strip() for s in (search_sort_type or "latest").split(",") if s.strip()), "latest")
        sort_mapping = {
            "latest": SearchSortType.LATEST,
            "general": SearchSortType.GENERAL,
            "popular": SearchSortType.MOST_POPULAR,
        }
        xhs_sort = sort_mapping.get(first_sort, SearchSortType.LATEST)

        sample_item = None
        items_count = 0
        try:
            search_res = await xhs_client.get_note_by_keyword(
                keyword=first_kw,
                search_id=get_search_id(),
                page=1,
                page_size=20,
                sort=xhs_sort,
            )
            items = [
                it for it in (search_res or {}).get("items", [])
                if it.get("model_type") not in ("rec_query", "hot_query") and it.get("id")
            ]
            items_count = len(items)
            if items:
                sample_item = items[0]
        except RiskControlError as rc:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"第2步真实搜索 ({first_kw}/{xhs_sort.value}) 触发 HTTP {rc.status_code} (Verifytype={rc.verify_type or 'none'})",
                "detail": str(rc),
                "advice": "搜索接口已触发安全验证！请在调试 Chrome 中手动搜索并完成验证码后再复测。",
                "meta": {"selfinfo_ok": True, "search_ok": False, "verify_type": rc.verify_type},
            }
        except IPBlockError as ip_err:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"第2步真实搜索 ({first_kw}) 命中 IP 封控 (300012)",
                "detail": str(ip_err),
                "advice": "当前出口 IP 被小红书封控拦截，请更换网络或关闭代理后重试。",
                "meta": {"selfinfo_ok": True, "search_ok": False},
            }
        except Exception as e:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "error",
                "summary": f"第2步真实搜索 ({first_kw}) 请求异常: {type(e).__name__}",
                "detail": str(e),
                "advice": "搜索探活未成功，请检查网络或代理设置。",
                "meta": {"selfinfo_ok": True, "search_ok": False},
            }

        if not sample_item:
            return {
                "key": "xhs_api",
                "title": "模拟真实爬虫请求探活",
                "status": "warn",
                "summary": f"selfinfo 通过，但搜索“{first_kw}”未返回可测笔记，未能验证详情接口",
                "detail": f"search_res keys={list((search_res or {}).keys())}, valid_items={items_count}",
                "advice": "请更换一个常见监控关键词后再次点击环境体检，确保详情 /v1/feed 接口实测通过！",
                "meta": {"selfinfo_ok": True, "search_ok": False, "feed_ok": False},
            }

        # 3. 真实向小红书 /api/sns/web/v1/feed 发一条详情抓取请求
        if probe_detail:
            note_id = sample_item.get("id")
            xsec_source = sample_item.get("xsec_source") or "pc_search"
            xsec_token = sample_item.get("xsec_token") or ""
            try:
                note_card = await xhs_client.get_note_by_id(
                    note_id=note_id,
                    xsec_source=xsec_source,
                    xsec_token=xsec_token,
                )
                feed_ok = bool(note_card)
                title = (note_card or {}).get("title") or (note_card or {}).get("desc", "")[:25] or "（无标题）"
                author = ((note_card or {}).get("user") or {}).get("nickname") or "未知作者"
                return {
                    "key": "xhs_api",
                    "title": "模拟真实爬虫请求探活",
                    "status": "ok" if feed_ok else "warn",
                    "summary": (
                        f"全链路实测通过！真实抓取笔记《{title}》成功"
                        if feed_ok
                        else "搜索成功，但详情 /v1/feed 返回空数据"
                    ),
                    "detail": (
                        f"关键词={first_kw} ({xhs_sort.value}), 搜索返回 {items_count} 条, "
                        f"真实请求 note_id={note_id}, 作者={author}, Chrome {major}"
                    ),
                    "advice": "真实爬虫发包全链路畅通无拦截，现在可以放心启动采集或监控！" if feed_ok else "建议刷新调试浏览器后重新检测。",
                    "meta": {"selfinfo_ok": True, "search_ok": True, "feed_ok": feed_ok, "note_id": note_id},
                }
            except RiskControlError as rc:
                vt = rc.verify_type or "none"
                vt_tip = "【Verifytype=124 账号级强安全验证，需在浏览器内过验证/重验账号】" if vt == "124" else ""
                return {
                    "key": "xhs_api",
                    "title": "模拟真实爬虫请求探活",
                    "status": "error",
                    "summary": f"模拟真实爬虫发包被拦截！详情接口 (/v1/feed) 返回 HTTP {rc.status_code} (Verifytype={vt})",
                    "detail": f"{vt_tip} 测试关键词={first_kw} ({xhs_sort.value}), note_id={note_id}, {rc}",
                    "advice": (
                        "1. 在 9223 调试 Chrome 中手动搜索并点开一篇小红书笔记，若弹出滑块/账号验证请手动通过；"
                        "2. 如验证后仍报 124，请在调试 Chrome 退出后用手机重新扫码登录一次以刷新风控评分；"
                        "3. 确认成功后再次点击【🩺 检测当前环境】验证变绿后再开监控。"
                    ),
                    "meta": {"selfinfo_ok": True, "search_ok": True, "feed_ok": False, "verify_type": vt},
                }
            except IPBlockError as ip_err:
                return {
                    "key": "xhs_api",
                    "title": "模拟真实爬虫请求探活",
                    "status": "error",
                    "summary": "搜索正常，但真实详情请求 (/v1/feed) 命中 IP 封控 (300012)",
                    "detail": str(ip_err),
                    "advice": "请更换国内稳定 IP 后再运行任务。",
                    "meta": {"selfinfo_ok": True, "search_ok": True, "feed_ok": False},
                }
            except Exception as e:
                return {
                    "key": "xhs_api",
                    "title": "模拟真实爬虫请求探活",
                    "status": "error",
                    "summary": f"真实详情请求 (/v1/feed) 异常: {type(e).__name__}",
                    "detail": str(e),
                    "advice": "请检查网络稳定性或稍后复测。",
                    "meta": {"selfinfo_ok": True, "search_ok": True, "feed_ok": False},
                }

        return {
            "key": "xhs_api",
            "title": "模拟真实爬虫请求探活",
            "status": "ok",
            "summary": f"登录态与搜索 ({first_kw}) 接口探活通过",
            "detail": f"search 返回 {items_count} 条候选笔记",
            "advice": "可以启动采集或监控任务。",
            "meta": {"selfinfo_ok": True, "search_ok": True},
        }

    async def check_infra(self, sender_email: str = "", auth_code: str = "") -> Dict[str, Any]:
        """检查数据库读写与邮箱 SMTP 端口连通性及真实登录授权认证"""
        db_ok = False
        db_msg = ""
        try:
            async with get_session() as session:
                if session:
                    from sqlalchemy import text
                    await session.execute(text("SELECT 1"))
                    db_ok = True
                    db_msg = f"SQLite 可读写 ({os.path.basename(sqlite_db_config.get('db_path', 'database.db'))})"
                else:
                    db_msg = f"当前保存模式: {config.SAVE_DATA_OPTION}"
        except Exception as e:
            db_msg = f"数据库异常: {e}"

        effective_sender = (sender_email or "").strip() or "pagetmore@126.com"
        effective_auth = (auth_code or "").strip() or "GQZhDcvnAWhE7mAz"
        sender = EmailSender(sender_email=effective_sender, auth_code=effective_auth)

        tcp_ok = False
        smtp_auth_ok = False
        smtp_msg = ""
        try:
            def _test_tcp():
                with socket.create_connection((sender.smtp_host, sender.smtp_port), timeout=3.0):
                    return True
            tcp_ok = await asyncio.to_thread(_test_tcp)
        except Exception as e:
            smtp_msg = f"{sender.smtp_host}:{sender.smtp_port} 端口不可达 ({e})"

        if tcp_ok:
            auth_res = await asyncio.to_thread(sender.verify_auth, 8)
            smtp_auth_ok = bool(auth_res.get("success"))
            if smtp_auth_ok:
                smtp_msg = f"{sender.smtp_host}:{sender.smtp_port} 连通且 {effective_sender} 登录认证通过"
            else:
                smtp_msg = f"{sender.smtp_host}:{sender.smtp_port} 端口可达，但登录认证失败：{auth_res.get('msg', '认证被拒')}"

        if db_ok and tcp_ok and smtp_auth_ok:
            status = "ok"
            advice = "本地数据库可读写，邮箱 SMTP 端口连通且授权码认证通过，可正常发信。"
        elif not db_ok:
            status = "error"
            advice = "本地数据库读写失败，请检查磁盘权限与路径配置。"
        elif not tcp_ok:
            status = "error"
            advice = f"无法连接 {sender.smtp_host}:{sender.smtp_port}，请检查网络防火墙或代理设置。"
        else:
            status = "error"
            advice = (
                f"邮箱 {effective_sender} SMTP 认证失败（常见 550 用户无权登录）："
                "请登录 mail.126.com → 设置 → POP3/SMTP/IMAP，确认开启 POP3/SMTP 服务并点击『新增授权密码』生成新授权码后替换页面配置！"
            )

        smtp_label = "认证通过" if smtp_auth_ok else ("认证失败" if tcp_ok else "端口不可达")
        return {
            "key": "infra",
            "title": "数据库与邮箱 SMTP 通道",
            "status": status,
            "summary": f"数据库: {'正常' if db_ok else '异常'} | 邮箱 SMTP: {smtp_label}",
            "detail": f"{db_msg}；{smtp_msg}",
            "advice": advice,
            "meta": {"db_ok": db_ok, "smtp_ok": smtp_auth_ok, "tcp_ok": tcp_ok},
        }

    async def run_full_check(
        self,
        probe_detail: bool = True,
        keywords: str = "猫咪",
        search_sort_type: str = "latest",
        sender_email: str = "",
        auth_code: str = "",
    ) -> Dict[str, Any]:
        """执行全套环境体检（含真实模拟爬虫请求与 SMTP 鉴权），返回结构化诊断结果"""
        started = time.time()

        # 并行检测网络、CDP浏览器、基础设施
        net_res, cdp_res, infra_res = await asyncio.gather(
            self.check_network(),
            self.check_cdp_and_cookies(),
            self.check_infra(sender_email=sender_email, auth_code=auth_code),
        )

        # 依赖 CDP Cookie 进行真实爬虫三步探活（selfinfo -> search(page_size=20) -> /v1/feed）
        xhs_res = await self.check_xhs_account_and_risk(
            cdp_res.get("meta") or {},
            probe_detail=probe_detail,
            keywords=keywords,
            search_sort_type=search_sort_type,
        )

        # 清理敏感 Cookie 与浏览器指纹原始串，不向前端返回原文
        if isinstance(cdp_res.get("meta"), dict):
            cdp_res["meta"].pop("cookie_str", None)
            cdp_res["meta"].pop("cookie_dict", None)
            cdp_res["meta"].pop("browser_b1", None)

        checks = [net_res, cdp_res, xhs_res, infra_res]
        statuses = [c["status"] for c in checks]
        if "error" in statuses:
            overall = "error"
            overall_label = "🔴 模拟爬虫探活或环境未通过，当前启动任务将被拦截！"
        elif "warn" in statuses:
            overall = "warn"
            overall_label = "🟡 存在警告项，建议确认提示后再启动监控"
        else:
            overall = "ok"
            overall_label = "🟢 真实爬虫发包与运行环境全部通过，可放心启动！"

        return {
            "success": True,
            "overall": overall,
            "overall_label": overall_label,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_sec": round(time.time() - started, 2),
            "checks": checks,
        }


env_check_service = EnvCheckService()
