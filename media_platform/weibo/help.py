# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/weibo/help.py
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


# -*- coding: utf-8 -*-
# @Author  : relakkes@gmail.com
# @Time    : 2023/12/24 17:37
# @Desc    :

from typing import Dict, List


def filter_search_result_card(card_list: List[Dict]) -> List[Dict]:
    """
    Filter Weibo search results, only keep data with card_type of 9
    :param card_list: List of card items from search results
    :return: Filtered list of note items
    """
    note_list: List[Dict] = []
    for card_item in card_list:
        if card_item.get("card_type") == 9:
            note_list.append(card_item)
        if len(card_item.get("card_group", [])) > 0:
            card_group = card_item.get("card_group")
            for card_group_item in card_group:
                if card_group_item.get("card_type") == 9:
                    note_list.append(card_group_item)

    return note_list


def is_verified_user(user_info: Dict) -> bool:
    """
    Check if a Weibo user object is a verified user (Gold V, Blue V, Yellow V, Red V, etc.)
    :param user_info: User dict from Weibo post/comment API
    :return: True if user is verified, False otherwise
    """
    if not isinstance(user_info, dict):
        return False

    # 1. Check verified boolean flag
    if user_info.get("verified", False):
        return True

    # 2. Check verified_type integer code (-1 is normal user)
    verified_type = user_info.get("verified_type", -1)
    if verified_type != -1:
        return True

    # 3. Check verified_type_ext
    verified_type_ext = user_info.get("verified_type_ext", 0)
    if verified_type_ext > 0:
        return True

    return False


def get_mblog_text(mblog: Dict) -> str:
    """
    Extract full clean text from Weibo mblog dictionary
    Handles longText, text_raw, raw_text, text and strips HTML tags/entities
    """
    import re
    if not isinstance(mblog, dict):
        return ""

    text = ""
    long_text = mblog.get("longText")
    if isinstance(long_text, dict) and long_text.get("longTextContent"):
        text = long_text.get("longTextContent")

    if not text:
        text = mblog.get("text_raw") or mblog.get("raw_text") or mblog.get("text") or ""

    clean_text = re.sub(r"<.*?>", "", text)
    clean_text = re.sub(r"&[a-zA-Z]+;", " ", clean_text)
    return clean_text.strip()

