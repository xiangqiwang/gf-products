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
from typing import Any, Dict, List, Optional, Tuple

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
# 2026-12-17 实测：每词 3 个（5+15=20 词）撑满 60 分钟窗口，末尾派生词整天扫不到；
# 收紧到每词 2 个（5+10=15 词），兼顾召回宽度与单轮完整度，也降低 461 风控概率。
MAX_DERIVED_PER_KEYWORD = 2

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


def expand_from_map(primary_keywords: Any, derivation_map: Dict[str, List[str]]) -> List[str]:
    """用给定的「主词 -> 派生词」映射展开搜索词（主词在前、保序去重）。

    与 ``expand_keywords`` 等价，但接受本轮生成/缓存的映射，确保搜索注入与
    过滤等价集使用的是同一批词（动态派生时尤其重要）。
    """
    primary = _split_primary(primary_keywords)
    result: List[str] = list(primary)
    seen = {k.lower() for k in primary}
    dmap = derivation_map or {}
    for kw in primary:
        for term in dmap.get(kw, []) or []:
            t = str(term or "").strip()
            if not t or t.lower() in seen:
                continue
            seen.add(t.lower())
            result.append(t)
    return result


def attribute_keyword(
    hit_keyword: str,
    primary_keywords: Any,
    enabled: Any = None,
    derivation_map: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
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
        dmap = derivation_map if derivation_map is not None else build_derivation_map(primary, enabled=True)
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


# ============================================================================
# AI 派生词生成（每轮实时生成，远程 API Key -> 本地 Ollama -> config 静态词表）
# ============================================================================

DERIVE_SYSTEM_PROMPT = (
    "你是保险领域的搜索关键词扩展专家。用户会给出若干「主关键词」，"
    "请为每个主关键词生成真实用户在社交平台（如小红书）搜索同类保险产品或服务时"
    "最可能用到的搜索词，覆盖三类表达：同义简称、具体场景/人群、口语化求购或疑问。"
    "要求：\n"
    "1. 每个主词只生成 2 个派生词，优先选转化意图最强、用户最常搜的同义/场景表达，"
    "都是简短搜索短语（不超过 12 个字）；\n"
    "2. 派生词不要包含主词本身，彼此不要重复；\n"
    "3. 必须是用户真实会搜的表达，不要营销话术、不要产品型号全称；\n"
    "4. 只输出一个 JSON 对象：键为主关键词原文，值为派生词字符串数组，不要任何解释或 Markdown。"
)


def _ai_derivation_schema(primary: List[str]) -> Dict[str, Any]:
    """构造约束 JSON Schema：键固定为主词，值为字符串数组。"""
    return {
        "type": "object",
        "properties": {
            kw: {"type": "array", "items": {"type": "string"}} for kw in primary
        },
        "required": list(primary),
    }


def _sanitize_ai_derivation(raw_map: Any, primary: List[str]) -> Dict[str, List[str]]:
    """清洗模型输出：只保留主词键、去空/去重/去与主词相同、限量。"""
    result: Dict[str, List[str]] = {kw: [] for kw in primary}
    if not isinstance(raw_map, dict):
        return result
    cap = _load_config().get("max_derived_per_keyword", MAX_DERIVED_PER_KEYWORD)
    primary_lower = {kw.lower() for kw in primary}
    for kw in primary:
        # 兼容模型把键写成了变体：优先精确键，其次大小写不敏感匹配
        values = raw_map.get(kw)
        if values is None:
            for rk, rv in raw_map.items():
                if str(rk).strip().lower() == kw.lower():
                    values = rv
                    break
        if not isinstance(values, list):
            continue
        seen = {kw.lower()}
        out: List[str] = []
        for v in values:
            term = str(v or "").strip().lstrip("#").strip()
            if not term or term.lower() in seen or term.lower() in primary_lower:
                continue
            if len(term) > 12:
                term = term[:12]
            seen.add(term.lower())
            out.append(term)
            if len(out) >= cap:
                break
        result[kw] = out
    return result


async def generate_derivation_map_async(
    primary_keywords: Any,
    *,
    ai_model: str = "",
    ai_models: Optional[List[str]] = None,
    ai_base_url: str = "",
    ai_api_key: str = "",
    ai_provider: str = "",
    enabled: Any = None,
    timeout_seconds: float = 20.0,
    reasoning_out: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, List[str]], str]:
    """每轮实时生成派生词映射，带三级降级。

    降级链：远程 API Key / 模型 -> 本地 Ollama -> config 静态同义词表。
    返回 ``(derivation_map, source)``，source 为 ``"ai"`` 或 ``"config"``，
    便于日志与 UI 标注本轮派生词来自模型还是静态兜底。

    模型调用复用 ``LocalOllamaTagger._chat_json`` 的多候选 + 冷却 + fallback 机制：
    只要配置了任一可用模型（远程或本地），就能生成；全部失败才回退 config。
    """
    primary = _split_primary(primary_keywords)
    if not primary:
        return {}, "config"
    if not derivation_enabled(enabled):
        return {kw: [] for kw in primary}, "config"

    # 延迟导入：避免与 tagger 模块的循环依赖
    try:
        from tools.local_ai_tagger import LocalOllamaTagger, _attach_default_fallbacks
    except Exception:
        return build_derivation_map(primary, enabled=True), "config"

    user_prompt = "主关键词（每行一个）：\n" + "\n".join(primary)
    schema = _ai_derivation_schema(primary)
    try:
        tagger = LocalOllamaTagger(
            model=ai_model,
            base_url=ai_base_url,
            api_key=ai_api_key,
            provider=ai_provider,
            models=ai_models,
            timeout_seconds=timeout_seconds,
        )
        # 派生是轻量任务：收紧远程超时，避免多候选逐个超时拖慢轮次
        tagger.remote_timeout_seconds = min(float(tagger.remote_timeout_seconds), timeout_seconds)
        # 三级降级：任务指定模型 -> 其它远程模型 -> 本机 Ollama（大参数优先）
        await _attach_default_fallbacks(tagger)
        # 派生任务开启思考：让支持的模型产出原始推理链，供 UI 展示「AI 为什么这样派生」。
        # 仅影响本次派生调用（实例级覆盖），不改全局打标链路；关闭思考的模型推理为空，自动降级展示。
        tagger.reasoning_effort_override = "low"
        tagger.last_reasoning = ""
        if reasoning_out is not None:
            reasoning_out["text"] = ""
        # 用 httpx 复用 tagger 的模型候选与 fallback，但派生任务需要更大 token 预算
        import httpx
        use_loopback = "127.0.0.1" in tagger.base_url or "localhost" in tagger.base_url
        async with httpx.AsyncClient(timeout=tagger.timeout_seconds, trust_env=not use_loopback) as client:
            raw = await tagger._chat_json(
                client,
                system_prompt=DERIVE_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                schema=schema,
                max_predict=1024,
                call_label="关键词派生",
            )
        # 回填本次派生调用的原始推理链（可能为空：模型未开启思考或不支持）
        if reasoning_out is not None:
            reasoning_out["model"] = tagger.model
            reasoning_out["text"] = str(getattr(tagger, "last_reasoning", "") or "")
        cleaned = _sanitize_ai_derivation(raw, primary)
        if any(cleaned.values()):
            return cleaned, "ai"
        # 模型成功返回但清洗后为空：退回静态保证可用
        try:
            from tools import utils as _u
            _u.logger.warning("[关键词派生] 模型返回无有效派生词，降级到 config 静态词表")
        except Exception:
            pass
        return build_derivation_map(primary, enabled=True), "config"
    except Exception as exc:
        # 三级降级的最后一级：config 静态同义词表
        try:
            from tools import utils as _u
            _u.logger.warning(
                f"[关键词派生] 模型调用全部失败({type(exc).__name__}: {str(exc)[:100]})，"
                f"降级到 config 静态词表"
            )
        except Exception:
            pass
        return build_derivation_map(primary, enabled=True), "config"
