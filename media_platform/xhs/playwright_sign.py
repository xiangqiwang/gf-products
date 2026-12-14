# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/xhs/playwright_sign.py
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

# Xiaohongshu signature generation using xhshow pure-algorithm library
#
# 致谢：本签名实现依赖 xhshow 开源库, 由 Cloxl 提供
# 仓库地址: https://github.com/Cloxl/xhshow
# 许可协议: MIT License

import hashlib
import json
import time
from typing import Any, Dict, Optional, Union
from urllib.parse import quote

from .xhs_sign import get_trace_id


def _patch_xhshow_a3_hash():
    """
    修复 xhshow 库 build_payload_array 中 a3_hash 计算的 bug。
    xhshow 原实现对所有请求使用 MD5(extract_api_path(content_string)) 计算 a3_hash,
    其中 extract_api_path 会同时去掉 "?" 后的查询参数和 "{" 后的 JSON body。
    但浏览器的实际行为是:
      - POST: a3 使用 MD5(api_path), 即去掉 JSON body 后的路径 → 原实现正确
      - GET:  a3 使用 MD5(完整 URL + 查询参数) → 原实现错误, 因为也去掉了查询参数
    修复方式: 对 GET 请求(content_string 不含 "{"), 使用完整 content_string 的 MD5;
              对 POST 请求(content_string 含 "{"), 保持原始行为。
    相关 issue: https://github.com/Cloxl/xhshow/issues/104
    """
    from xhshow.core.crypto import CryptoProcessor

    _original_build = CryptoProcessor.build_payload_array

    def _patched_build(self, hex_parameter, a1_value, app_identifier="xhs-pc-web",
                       string_param="", timestamp=None, sign_state=None):
        payload = _original_build(self, hex_parameter, a1_value, app_identifier,
                                  string_param, timestamp, sign_state)
        # 仅当 content_string 不含 "{" 时修复 (即 GET 请求)
        if "{" not in string_param:
            correct_md5_hex = hashlib.md5(string_param.encode("utf-8")).hexdigest()
            correct_md5_bytes = [int(correct_md5_hex[i:i + 2], 16) for i in range(0, 32, 2)]
            seed_byte = payload[4]
            ts_bytes = payload[8:16]
            correct_a3_hash = self._custom_hash_v2(list(ts_bytes) + correct_md5_bytes)
            for i in range(16):
                payload[128 + i] = correct_a3_hash[i] ^ seed_byte
        return payload

    CryptoProcessor.build_payload_array = _patched_build


# 启动时应用 monkey-patch
_patch_xhshow_a3_hash()


def _build_sign_string(uri: str, data: Optional[Union[Dict, str]] = None, method: str = "POST") -> str:
    """Build content string to be signed

    Args:
        uri: API path
        data: Request data
        method: Request method (GET or POST)

    Returns:
        Content string for signing
    """
    if method.upper() == "POST":
        c = uri
        if data is not None:
            if isinstance(data, dict):
                c += json.dumps(data, separators=(",", ":"), ensure_ascii=False)
            elif isinstance(data, str):
                c += data
        return c
    else:
        if not data or (isinstance(data, dict) and len(data) == 0):
            return uri
        if isinstance(data, dict):
            params = []
            for key in data.keys():
                value = data[key]
                if isinstance(value, list):
                    value_str = ",".join(str(v) for v in value)
                elif value is not None:
                    value_str = str(value)
                else:
                    value_str = ""
                # URL encoding: preserve commas to match browser behavior
                value_str = quote(value_str, safe=',')
                params.append(f"{key}={value_str}")
            return f"{uri}?{'&'.join(params)}"
        elif isinstance(data, str):
            return f"{uri}?{data}"
        return uri


def _resolve_platform_profile(user_agent: str = "", platform_hint: str = "") -> Dict[str, str]:
    """Derive consistent platform identifiers for HTTP headers, x-s, and x-s-common."""
    ua = (user_agent or "").strip()
    hint = (platform_hint or "").strip().strip('"')
    if "Mac" in hint or "Macintosh" in ua or "Mac OS" in ua:
        return {"x2": "Mac OS", "fp_platform": "MacIntel", "ch_platform": '"macOS"'}
    if "Linux" in hint or "Linux" in ua:
        return {"x2": "Linux", "fp_platform": "Linux x86_64", "ch_platform": '"Linux"'}
    return {"x2": "Windows", "fp_platform": "Win32", "ch_platform": '"Windows"'}


def _safe_parse_cookies(cookie_str: str) -> Dict[str, str]:
    """Parse Cookie header string without SimpleCookie truncation on special characters."""
    cookies: Dict[str, str] = {}
    if not cookie_str:
        return cookies
    for item in cookie_str.split(";"):
        part = item.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        key = k.strip()
        if key:
            cookies[key] = v.strip()
    return cookies


class XhsSignContext:
    """Stateful XHS request signing context aligned with browser UA, OS platform, and b1 fingerprint."""

    def __init__(
        self,
        user_agent: str = "",
        platform_hint: str = "",
        xsec_appid: str = "xhs-pc-web",
        browser_b1: str = "",
    ):
        from xhshow import CryptoConfig, SessionManager, Xhshow
        from xhshow.generators.fingerprint import FingerprintGenerator
        from xhshow.utils.encoder import Base64Encoder

        base_cfg = CryptoConfig()
        self.effective_ua = (user_agent or "").strip() or base_cfg.PUBLIC_USERAGENT
        self.profile = _resolve_platform_profile(self.effective_ua, platform_hint)
        self.xsec_appid = (xsec_appid or "").strip() or "xhs-pc-web"
        self.browser_b1 = (browser_b1 or "").strip()
        self._cached_b1 = ""

        data_tpl = dict(base_cfg.SIGNATURE_DATA_TEMPLATE)
        data_tpl["x1"] = self.xsec_appid
        data_tpl["x2"] = self.profile["x2"]

        xs_common_tpl = dict(base_cfg.SIGNATURE_XSCOMMON_TEMPLATE)
        xs_common_tpl["x2"] = self.profile["x2"]
        xs_common_tpl["x3"] = self.xsec_appid
        if self.profile["x2"] == "Mac OS":
            xs_common_tpl["s0"] = 3

        self.config = base_cfg.with_overrides(
            PUBLIC_USERAGENT=self.effective_ua,
            SIGNATURE_DATA_TEMPLATE=data_tpl,
            SIGNATURE_XSCOMMON_TEMPLATE=xs_common_tpl,
        )
        self.xhshow_client = Xhshow(config=self.config)
        self.session = SessionManager(config=self.config)
        self._fp_generator = FingerprintGenerator(self.config)
        self._encoder = Base64Encoder(self.config)

    def update_browser_env(
        self,
        user_agent: str = "",
        platform_hint: str = "",
        browser_b1: str = "",
    ) -> None:
        """Refresh browser UA/platform/b1 on the active signing context without resetting session state."""
        cleaned_b1 = (browser_b1 or "").strip()
        if cleaned_b1 and cleaned_b1 != self.browser_b1:
            self.browser_b1 = cleaned_b1
            self._cached_b1 = ""
        target_ua = (user_agent or "").strip() or self.effective_ua
        target_profile = _resolve_platform_profile(target_ua, platform_hint)
        if target_ua != self.effective_ua or target_profile != self.profile:
            self.effective_ua = target_ua
            self.profile = target_profile
            data_tpl = dict(self.config.SIGNATURE_DATA_TEMPLATE)
            data_tpl["x2"] = self.profile["x2"]
            xs_common_tpl = dict(self.config.SIGNATURE_XSCOMMON_TEMPLATE)
            xs_common_tpl["x2"] = self.profile["x2"]
            xs_common_tpl["s0"] = 3 if self.profile["x2"] == "Mac OS" else 5
            self.config = self.config.with_overrides(
                PUBLIC_USERAGENT=self.effective_ua,
                SIGNATURE_DATA_TEMPLATE=data_tpl,
                SIGNATURE_XSCOMMON_TEMPLATE=xs_common_tpl,
            )
            self.xhshow_client.config = self.config
            self.xhshow_client.crypto_processor.config = self.config
            self._cached_b1 = ""

    def _get_stable_b1(self, cookie_dict: Dict[str, Any]) -> str:
        """Prefer genuine browser localStorage b1; fallback to session-cached aligned b1."""
        if self.browser_b1:
            return self.browser_b1
        if not self._cached_b1:
            fp = self._fp_generator.generate(cookies=cookie_dict, user_agent=self.effective_ua)
            fp["x1"] = self.effective_ua
            fp["x19"] = self.profile["fp_platform"]
            self._cached_b1 = self._fp_generator.generate_b1(fp)
        return self._cached_b1

    def build_xs_common(self, cookie_dict: Dict[str, Any]) -> str:
        """Build x-s-common header whose x2/x3/x8/x9 align strictly with the active browser session."""
        from xhshow.core.crc32_encrypt import CRC32

        a1_value = cookie_dict.get("a1", "")
        b1 = self._get_stable_b1(cookie_dict)
        x9 = CRC32.crc32_js_int(b1)

        sign_struct = dict(self.config.SIGNATURE_XSCOMMON_TEMPLATE)
        sign_struct["x5"] = a1_value
        sign_struct["x8"] = b1
        sign_struct["x9"] = x9
        sign_json = json.dumps(sign_struct, separators=(",", ":"), ensure_ascii=False)
        return self._encoder.encode(sign_json)

    def sign(
        self,
        uri: str,
        data: Optional[Union[Dict, str]] = None,
        cookie_str: str = "",
        method: str = "POST",
    ) -> Dict[str, Any]:
        """Generate aligned x-s, x-t, x-s-common, x-b3-traceid, x-xray-traceid headers."""
        cookie_dict = _safe_parse_cookies(cookie_str)
        a1_value = cookie_dict.get("a1", "")
        ts = time.time()
        is_post = method.upper() == "POST"

        if is_post:
            x_s = self.xhshow_client.sign_xs(
                method="POST",
                uri=uri,
                a1_value=a1_value,
                xsec_appid=self.xsec_appid,
                payload=data if isinstance(data, dict) else {},
                timestamp=ts,
                session=self.session,
            )
        else:
            content_string = _build_sign_string(uri, data, method)
            d_value = hashlib.md5(content_string.encode("utf-8")).hexdigest()
            sign_state = self.session.get_current_state(uri)
            payload_array = self.xhshow_client.crypto_processor.build_payload_array(
                d_value, a1_value, self.xsec_appid, content_string, ts, sign_state=sign_state
            )
            xor_result = self.xhshow_client.crypto_processor.bit_ops.xor_transform_array(payload_array)
            x3_b64 = self.xhshow_client.crypto_processor.b64encoder.encode_x3(
                xor_result[:self.config.PAYLOAD_LENGTH]
            )
            sig_data = self.config.SIGNATURE_DATA_TEMPLATE.copy()
            sig_data["x3"] = self.config.X3_PREFIX + x3_b64
            x_s = self.config.XYS_PREFIX + self.xhshow_client.crypto_processor.b64encoder.encode(
                json.dumps(sig_data, separators=(",", ":"), ensure_ascii=False)
            )

        return {
            "x-s": x_s,
            "x-t": str(self.xhshow_client.get_x_t(ts)),
            "x-s-common": self.build_xs_common(cookie_dict),
            "x-b3-traceid": self.xhshow_client.get_b3_trace_id(),
            "x-xray-traceid": self.xhshow_client.get_xray_trace_id(timestamp=int(ts * 1000)),
        }


def sign_with_xhshow(
    uri: str,
    data: Optional[Union[Dict, str]] = None,
    cookie_str: str = "",
    method: str = "POST",
    user_agent: str = "",
    platform_hint: str = "",
    xsec_appid: str = "xhs-pc-web",
    browser_b1: str = "",
    sign_ctx: Optional[XhsSignContext] = None,
) -> Dict[str, Any]:
    """
    使用 xhshow 纯算法生成完整签名请求头，并确保与外层 UA / OS 平台 / 浏览器 b1 一致。
    """
    ctx = sign_ctx or XhsSignContext(
        user_agent=user_agent,
        platform_hint=platform_hint,
        xsec_appid=xsec_appid,
        browser_b1=browser_b1,
    )
    return ctx.sign(uri=uri, data=data, cookie_str=cookie_str, method=method)
