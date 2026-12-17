# -*- coding: utf-8 -*-
"""监控关键词派生：为每个主关键词生成一组同义/场景/口语化的搜索词。

设计目标
--------
现有监控只用用户配置的少量主关键词（如「宠物险,旅游险,意外险,家财险,百万医疗」）
直接搜索，实测会漏掉大量同义表达的真实用户笔记（如「宠物保险」「旅行保险」
「少儿意外险」「免健告医疗险」）。本模块在主关键词基础上派生搜索词，
扩大召回面，同时保持「归因关键词 = 主关键词」，确保发信过滤不会漏发。

派生规则（通用，不绑死具体保险词）：
  1. 后缀模板：{kw}推荐 / {kw}怎么买 / {kw}求推荐 / {kw}理赔  —— 覆盖口语/意图搜索
  2. 同义词表：内置一份保险领域同义/场景词映射，可通过 config 文件热加载覆盖。

派生默认开启；如需关闭，在 monitor 配置里传 ``keyword_derivation_enabled: false``，
或设置环境变量 ``MONITOR_KEYWORD_DERIVATION_ENABLED=false``。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List

# ---- 默认同义词/场景词映射：主关键词片段 -> 派生词列表 ----
# key 用「包含匹配」：主关键词中包含 key 时，追加对应派生词（去重）。
DEFAULT_SYNONYM_MAP: Dict[str, List[str]] = {
    "宠物": ["宠物保险", "宠物医疗险", "宠物医保"],
    "旅游": ["旅行保险", "旅游意外险", "出境旅行保险"],
    "旅行": ["旅游保险", "旅游意外险"],
    "意外": ["少儿意外险", "人身意外险", "旅游意外险"],
    "家财": ["家庭财产保险", "房屋保险", "租房家财险"],
    "家庭财产": ["家财险", "房屋保险"],
    "医疗": ["百万医疗险", "免健告医疗险", "医疗险怎么选"],
    "百万医疗": ["百万医疗险", "免健康告知医疗险"],
    "重疾": ["重疾险怎么选", "重大疾病保险"],
    "车险": ["汽车保险", "车险报价"],
    "保险": ["保险怎么买"],
}

# 后缀模板派生：给主词加上常见口语/意图后缀（同义词已够用时不再追加，减少风控与轮次时长）
SUFFIX_TEMPLATES: tuple[str, ...] = (
    "{kw}怎么买",
    "{kw}求推荐",
)

# 单个主关键词最多派生的搜索词数量（防止派生过多触发平台风控 / 拖长轮次）
# 实测 15 个搜索词里有 2 个触发小红书 461 风控；控制在每词最多 3 个，全量约 20 词较稳。
MAX_DERIVED_PER_KEYWORD = 3

_CONFIG_FILENAME = "keyword_derivation_config.json"
_config_cache: Dict[str, Any] = {"mtime_ns": None, "data": None}
_config_lock = threading.Lock()


def _config_path() -> Path:
    env_path = os.getenv("XQE_KEYWORD_DERIVATION_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return Path(__file__).resolve().parents[1] / "config" / _CONFIG_FILENAME


def _load_config() -> Dict[str, Any]:
    """读取可编辑配置；文件缺失/损坏时用内置默认，并按 mtime 热重载。"""
    path = _config_path()
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return {"synonym_map": {k: list(v) for k, v in DEFAULT_SYNONYM_MAP.items()},
                "suffix_templates": list(SUFFIX_TEMPLATES),
                "max_derived_per_keyword": MAX_DERIVED_PER_KEYWORD}
    with _config_lock:
        cache = _config_cache
        if cache.get("mtime_ns") == mtime_ns and cache.get("data") is not None:
            return cache["data"]
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            syn_raw = raw.get("synonym_map") or {}
            synonym_map = {
                str(k).strip(): [str(x).strip() for x in v if str(x).strip()]
                for k, v in syn_raw.items() if str(k).strip() and isinstance(v, list)
            }
            if not synonym_map:
                raise ValueError("empty synonym_map")
            # 显式 [] 表示关闭后缀派生；仅键缺失时回退默认
            if "suffix_templates" in raw:
                suffix = [str(x) for x in (raw.get("suffix_templates") or []) if str(x).strip()]
            else:
                suffix = list(SUFFIX_TEMPLATES)
            max_derived = max(1, min(20, int(raw.get("max_derived_per_keyword", MAX_DERIVED_PER_KEYWORD))))
            data = {"synonym_map": synonym_map, "suffix_templates": suffix,
                    "max_derived_per_keyword": max_derived}
        except Exception:
            data = {"synonym_map": {k: list(v) for k, v in DEFAULT_SYNONYM_MAP.items()},
                    "suffix_templates": list(SUFFIX_TEMPLATES),
                    "max_derived_per_keyword": MAX_DERIVED_PER_KEYWORD}
        cache.update({"mtime_ns": mtime_ns, "data": data})
        return data


def derivation_enabled(explicit: Any = None) -> bool:
    """派生开关：显式参数 > 环境变量 > 默认开启。"""
    if explicit is not None:
        if isinstance(explicit, str):
            return explicit.strip().lower() not in ("false", "0", "no", "off", "")
        return bool(explicit)
    env_val = os.getenv("MONITOR_KEYWORD_DERIVATION_ENABLED", "").strip().lower()
    if env_val in ("false", "0", "no", "off"):
        return False
    return True


def derive_terms(keyword: str) -> List[str]:
    """为单个主关键词生成派生搜索词（不含主词本身），按相关性去重、限量。"""
    kw = str(keyword or "").strip()
    if not kw:
        return []
    cfg = _load_config()
    out: List[str] = []
    seen = {kw.lower()}

    def add(term: str) -> None:
        t = str(term or "").strip()
        if not t or t.lower() in seen:
            return
        seen.add(t.lower())
        out.append(t)

    low = kw.lower()
    # 1) 同义词表：主词包含 key 时追加派生
    for key, variants in cfg["synonym_map"].items():
        if key.lower() in low:
            for v in variants:
                add(v)
                if len(out) >= cfg["max_derived_per_keyword"]:
                    break
        if len(out) >= cfg["max_derived_per_keyword"]:
            break
    # 2) 后缀模板（若还有余量）
    if len(out) < cfg["max_derived_per_keyword"]:
        for tpl in cfg["suffix_templates"]:
            if len(out) >= cfg["max_derived_per_keyword"]:
                break
            try:
                add(tpl.format(kw=kw))
            except Exception:
                pass
    return out[: cfg["max_derived_per_keyword"]]


def expand_keywords(keywords: Any, enabled: Any = None) -> List[str]:
    """把逗号分隔的主关键词扩展为「主词 + 各自主词的派生词」列表（去重、保序）。

    返回的列表既用于搜索，也用于 source_keyword 过滤等价集。
    派生关闭时等价于 split，不改变行为。
    """
    if isinstance(keywords, list):
        parts = [str(k or "").strip() for k in keywords]
    else:
        parts = [p.strip() for p in str(keywords or "").replace("，", ",").split(",")]
    primary: List[str] = []
    seen = set()
    for p in parts:
        if not p or p.lower() in seen:
            continue
        seen.add(p.lower())
        primary.append(p)

    result: List[str] = list(primary)
    seen_all = {k.lower() for k in primary}
    if derivation_enabled(enabled):
        for kw in primary:
            for derived in derive_terms(kw):
                if derived.lower() not in seen_all:
                    seen_all.add(derived.lower())
                    result.append(derived)
    return result


def _split_primary(keywords: Any) -> List[str]:
    """把主关键词拆成去重保序的列表（expand_keywords 的主词部分）。"""
    if isinstance(keywords, list):
        parts = [str(k or "").strip() for k in keywords]
    else:
        parts = [p.strip() for p in str(keywords or "").replace("，", ",").split(",")]
    primary: List[str] = []
    seen = set()
    for p in parts:
        if not p or p.lower() in seen:
            continue
        seen.add(p.lower())
        primary.append(p)
    return primary


def build_derivation_map(keywords: Any, enabled: Any = None) -> Dict[str, List[str]]:
    """构建「主词 -> 派生词列表」映射，供 WebUI/日志展示实际会搜索哪些派生词。

    只包含真正派生出的词；派生关闭时返回 {主词: []}。键为原始主词，值为该主词
    派生出去重后的搜索词（与 expand_keywords 的归因口径一致）。
    """
    primary = _split_primary(keywords)
    if not derivation_enabled(enabled):
        return {kw: [] for kw in primary}
    primary_lower = {kw.lower() for kw in primary}
    result: Dict[str, List[str]] = {kw: [] for kw in primary}
    seen_all = set(primary_lower)
    for kw in primary:
        for term in derive_terms(kw):
            low = term.lower()
            # 派生词若恰好是另一个主词，则归到那个主词名下更直观，避免重复计入
            if low in primary_lower:
                continue
            if low in seen_all:
                # 多个主词派生出同一个词：同时记录到各自主词名下（展示用，去重即可）
                for owner, terms in result.items():
                    if term not in terms and any(derive_terms(owner) and t.lower() == low for t in derive_terms(owner)):
                        terms.append(term)
                continue
            seen_all.add(low)
            result[kw].append(term)
    return result


def attribute_keyword(hit_keyword: str, primary_keywords: Any, enabled: Any = None) -> Dict[str, Any]:
    """把一条笔记的实际命中词归因到主词，标记是否为派生词命中。

    返回 dict：
      - hit_keyword: 原样命中词
      - primary_kw: 归因到的主词（命中词本身就是主词时为主词本身；无法归因时为空）
      - is_derived: 命中词是否为某个主词的派生词（True 表示"由派生词检索到"）
      - label: 便于展示的归因文案，如「派生词·宠物保险 → 宠物险」或「主词·宠物险」
    """
    hit = str(hit_keyword or "").strip()
    primary = _split_primary(primary_keywords)
    out: Dict[str, Any] = {
        "hit_keyword": hit,
        "primary_kw": "",
        "is_derived": False,
        "label": "",
    }
    if not hit:
        return out

    for kw in primary:
        if hit.lower() == kw.lower():
            out["primary_kw"] = kw
            out["label"] = f"主词·{kw}"
            return out

    if derivation_enabled(enabled):
        dmap = build_derivation_map(primary, enabled=True)
        for owner, terms in dmap.items():
            for term in terms:
                if hit.lower() == term.lower():
                    out["primary_kw"] = owner
                    out["is_derived"] = True
                    out["label"] = f"派生词·{hit} → {owner}"
                    return out

    # 兜底：大小写/空白归一后仍匹配不到主词表，保留命中词本身
    out["label"] = f"命中词·{hit}"
    return out
