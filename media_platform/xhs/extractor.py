# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/xhs/extractor.py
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

import json
import re
from typing import Dict, Optional

import humps

# 小红书页面 window.__INITIAL_STATE__ 是 JS 对象字面量而非严格 JSON：
# 可能出现 new Set([])、new Map(...)、undefined、NaN 等 JS 语法，直接 json.loads 会报
# "Expecting value"（位置正好落在这些 token 上）。解析前先做轻量清洗。
_JS_NEW_SET_RE = re.compile(r"new\s+Set\s*\([^()]*\)")
_JS_NEW_MAP_RE = re.compile(r"new\s+Map\s*\([^()]*\)")
_JS_NEW_GENERIC_RE = re.compile(r"new\s+[A-Za-z_$][\w$]*\s*\([^()]*\)")
_JS_UNDEFINED_COLON_RE = re.compile(r":\s*undefined\b")
_JS_UNDEFINED_AFTER_SEP_RE = re.compile(r"(?<=[:,\[])\s*undefined\b")
_JS_UNDEFINED_BEFORE_CLOSE_RE = re.compile(r"\bundefined(?=\s*[,}\]])")
_JS_NON_FINITE_RE = re.compile(r"-?\b(?:NaN|Infinity)\b")


def sanitize_initial_state_json(raw: str) -> str:
    """把 __INITIAL_STATE__ 里的 JS 字面量清洗成合法 JSON。"""
    s = (raw or "").strip().rstrip(";")
    s = _JS_NEW_SET_RE.sub("[]", s)
    s = _JS_NEW_MAP_RE.sub("{}", s)
    s = _JS_NEW_GENERIC_RE.sub("null", s)
    s = _JS_UNDEFINED_COLON_RE.sub(": null", s)
    s = _JS_UNDEFINED_AFTER_SEP_RE.sub(" null", s)
    s = _JS_UNDEFINED_BEFORE_CLOSE_RE.sub("null", s)
    s = _JS_NON_FINITE_RE.sub("null", s)
    return s


class XiaoHongShuExtractor:
    def __init__(self):
        pass

    def extract_note_detail_from_html(self, note_id: str, html: str) -> Optional[Dict]:
        """Extract note details from HTML

        Args:
            html (str): HTML string

        Returns:
            Dict: Note details dictionary
        """
        if "noteDetailMap" not in html:
            # Either a CAPTCHA appeared or the note doesn't exist
            return None

        state = re.findall(r"window.__INITIAL_STATE__=({.*})</script>", html)[
            0
        ].replace("undefined", '""')
        if state != "{}":
            note_dict = humps.decamelize(json.loads(state))
            return note_dict["note"]["note_detail_map"][note_id]["note"]
        return None

    def extract_creator_info_from_html(self, html: str) -> Optional[Dict]:
        """Extract user information from HTML

        Args:
            html (str): HTML string

        Returns:
            Dict: User information dictionary
        """
        match = re.search(
            r"<script>window\.__INITIAL_STATE__=(.+?)<\/script>", html, re.S
        )
        if match is None:
            return None
        raw = sanitize_initial_state_json(match.group(1))
        try:
            info = json.loads(raw, strict=False)
        except json.JSONDecodeError:
            info, _ = json.JSONDecoder(strict=False).raw_decode(raw)
        if not isinstance(info, dict):
            return None
        return (info.get("user") or {}).get("userPageData")
