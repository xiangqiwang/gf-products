# -*- coding: utf-8 -*-
"""按昵称搜索小红书作者（融合搜索用）。

实现要点：
- 复用爬虫已经连上的 CDP 页面（已登录态）。经验：新开 page 会被小红书挡在
  「登录后查看搜索结果」登录墙，复用已有 page 正常。
- 搜索页默认是笔记 tab，需要点一下「用户」tab（div.channel）才会出现用户卡片，
  URL 会变成 type=51。
- 用户卡片文本形如：
    一汽红旗 | 15小时前更新 | 小红书号：27769056046 | 汽车厂商 | 粉丝・6.2万 | 笔记・1986 | 关注
    红旗 | 小红书号：229971726 | 粉丝・21 | 笔记・5 | 关注
  href 形如 /user/profile/<24位ID>?xsec_token=...&xsec_source=pc_search
"""

import asyncio
import re
import urllib.parse
from typing import Any, Dict, List, Optional

from tools import utils

USER_PROFILE_RE = re.compile(r"/user/profile/([0-9a-f]{24})")
XHS_ID_RE = re.compile(r"小红书号[:：]\s*([0-9A-Za-z_\-]+)")
FANS_RE = re.compile(r"粉丝[・·:：]\s*([0-9.]+\s*[万亿]?)")
NOTES_RE = re.compile(r"笔记[・·:：]\s*([0-9]+\s*[万亿]?)")

_EXTRACT_USER_CARDS_JS = """
() => {
    const links = [...document.querySelectorAll('a[href*="/user/profile/"]')];
    const out = [];
    const seen = new Set();
    links.forEach((a) => {
        const href = a.getAttribute('href') || '';
        if (href.includes('channel_type=web_search_result_notes')) return;  // 笔记卡片里的作者链接
        let el = a, depth = 0;
        while (el && depth < 6) {
            const text = el.innerText || '';
            if (text.includes('粉丝')) break;
            el = el.parentElement; depth++;
        }
        const text = ((el && el.innerText) || '').replace(/\\n+/g, ' | ').trim();
        if (!text || !text.includes('粉丝')) return;
        const key = href + '|' + text.slice(0, 40);
        if (seen.has(key)) return;
        seen.add(key);
        out.push({href, text});
    });
    return out;
}
"""

_CLICK_USER_TAB_JS = """
() => {
    const els = [...document.querySelectorAll('div,span,a,li')]
        .filter((e) => (e.innerText || '').trim() === '用户');
    if (!els.length) return false;
    els[0].click();
    return true;
}
"""


def parse_user_card(href: str, text: str) -> Optional[Dict[str, Any]]:
    """把一张用户卡片的 href + 文本解析成结构化信息。"""
    match = USER_PROFILE_RE.search(href or "")
    if not match:
        return None
    user_id = match.group(1)

    segments = [seg.strip() for seg in str(text or "").split("|") if seg.strip()]
    if not segments:
        return None

    nickname = segments[0]
    xhs_id = ""
    fans = ""
    note_count = ""
    category = ""
    for seg in segments[1:]:
        if not xhs_id:
            m = XHS_ID_RE.search(seg)
            if m:
                xhs_id = m.group(1)
                continue
        if not fans:
            m = FANS_RE.search(seg)
            if m:
                fans = m.group(1).replace(" ", "")
                continue
        if not note_count:
            m = NOTES_RE.search(seg)
            if m:
                note_count = m.group(1).replace(" ", "")
                continue
        if not category and seg not in ("关注", "已关注", "私信") and "更新" not in seg:
            category = seg

    xsec_token = ""
    if "xsec_token=" in (href or ""):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        xsec_token = (query.get("xsec_token") or [""])[0]

    return {
        "user_id": user_id,
        "nickname": nickname,
        "xhs_id": xhs_id,
        "fans": fans,
        "note_count": note_count,
        "category": category,
        "xsec_token": xsec_token,
    }


def filter_authors_by_keyword(
    authors: List[Dict[str, Any]], keyword: str
) -> List[Dict[str, Any]]:
    """昵称命中关键词的作者（双向包含，忽略大小写与空白）。"""
    kw = re.sub(r"\s+", "", str(keyword or "")).lower()
    if not kw:
        return []
    out = []
    for author in authors or []:
        nick = re.sub(r"\s+", "", str(author.get("nickname") or "")).lower()
        if not nick:
            continue
        if kw in nick or nick in kw:
            out.append(author)
    return out


async def resolve_authors_by_keyword(
    page, keyword: str, limit: int = 5, settle_seconds: float = 2.5
) -> List[Dict[str, Any]]:
    """在已登录的页面上按昵称搜索作者，返回结构化列表（按小红书排序）。"""
    if page is None or not str(keyword or "").strip():
        return []
    url = f"https://www.xiaohongshu.com/search_result?keyword={urllib.parse.quote(str(keyword).strip())}"
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(settle_seconds)
        clicked = await page.evaluate(_CLICK_USER_TAB_JS)
        if not clicked:
            utils.logger.warning(f"[AuthorSearch] 未找到「用户」tab，关键词 {keyword} 跳过作者搜索")
            return []
        await asyncio.sleep(settle_seconds + 1.0)
        cards = await page.evaluate(_EXTRACT_USER_CARDS_JS) or []
    except Exception as exc:
        utils.logger.warning(f"[AuthorSearch] 搜索作者失败 keyword={keyword}: {exc}")
        return []

    authors: List[Dict[str, Any]] = []
    seen = set()
    for card in cards:
        parsed = parse_user_card(card.get("href", ""), card.get("text", ""))
        if not parsed or parsed["user_id"] in seen:
            continue
        seen.add(parsed["user_id"])
        authors.append(parsed)
        if len(authors) >= max(1, int(limit or 5)):
            break

    utils.logger.info(
        f"[AuthorSearch] 关键词「{keyword}」搜索到 {len(authors)} 位作者: "
        + ", ".join(f"{a['nickname']}({a['fans']})" for a in authors[:5])
    )
    return authors
