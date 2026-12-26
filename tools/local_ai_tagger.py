# -*- coding: utf-8 -*-
"""
Local Ollama-based serial text cleaning & real-user-voice detection utility.

Designed specifically for resource-constrained Apple Silicon Macs (e.g. 8GB M2):
1. Enforces global linear serial inference via an asyncio.Lock (one request at a time).
2. Always sends `"think": false` and structured JSON schema `"format"` to disable
   reasoning chain overhead on Qwen3/Qwen3.5 models.
3. Separates post evaluation from comment evaluation so ad spam in comments cannot
   contaminate post-level intent classification, and skips comment inference entirely
   when a note has no comments.
4. Logs system free/available RAM, Ollama RSS, and Swap delta before/during/after each
   batch so memory pressure or swap thrashing is immediately visible in logs.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from tools import utils

# 加载项目根目录 .env（此前项目未接入 dotenv，导致 .env 里的 AI/代理配置不生效）
# 必须在下方模块级常量求值之前执行，否则读到的仍是旧环境变量。
try:
    from dotenv import load_dotenv as _load_dotenv

    _load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except Exception:  # dotenv 缺失或 .env 不存在时静默降级为纯环境变量
    pass


def _load_ai_api_config() -> Dict[str, Any]:
    """读取随仓库同步的云端 AI API 配置（config/ai_api_config.json）。

    可用环境变量 AI_API_CONFIG_FILE 指定其他路径；显式设为空字符串则禁用（测试隔离用）。
    本文件只保存云端 AI API 配置，不含 Ollama 地址/本地模型——后者始终读本机配置。
    """
    if "AI_API_CONFIG_FILE" in os.environ:
        cfg_path = os.environ.get("AI_API_CONFIG_FILE", "").strip()
        if not cfg_path:
            return {}
    else:
        cfg_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "config",
            "ai_api_config.json",
        )
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_AI_API_FILE_CFG = _load_ai_api_config()


def _ai_setting(env_name: str, file_key: str, default: str = "") -> str:
    """AI 配置取值优先级：环境变量(含本机 .env) > config/ai_api_config.json > 代码默认值。

    空字符串视为未设置，避免 .env.example 里的空占位把仓库配置盖掉。
    """
    val = (os.getenv(env_name) or "").strip()
    if val:
        return val
    fv = _AI_API_FILE_CFG.get(file_key)
    if fv is not None:
        s = str(fv).strip()
        if s:
            return s
    return default


DEFAULT_AI_MODEL = (
    _ai_setting("AI_MODEL", "model", "")
    or os.getenv("LOCAL_AI_MODEL", "qwen3.5:2b-q4_K_M")
)
# Ollama 始终读本机配置：本机 OLLAMA_BASE_URL（或默认 127.0.0.1:11434）+ 本机 ollama list
DEFAULT_OLLAMA_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_KEEP_ALIVE = os.getenv("LOCAL_AI_KEEP_ALIVE", "30s")

# ==================== 打标服务提供方配置 ====================
# AI_PROVIDER: 留空自动判断 | "ollama" 本地 Ollama | "openai" 任意 OpenAI 兼容远程 API
# 自动判断规则：AI_BASE_URL 指向非本机地址 -> openai；否则沿用本地 ollama
DEFAULT_AI_PROVIDER = _ai_setting("AI_PROVIDER", "provider", "").lower()
DEFAULT_AI_BASE_URL = _ai_setting("AI_BASE_URL", "base_url", "").rstrip("/")
DEFAULT_AI_API_KEY = _ai_setting("AI_API_KEY", "api_key", "")


def parse_api_keys(value: Any) -> List[str]:
    """把单个 key 或「逗号/分号/空白/换行分隔的多个 key」解析为去重后的 key 列表。

    支持 str（含 ``AI_API_KEYS`` 环境变量里的逗号/换行）与 list（config 里的 api_keys）。
    保留输入顺序，去掉空项；返回空列表表示未配置任何 key。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = re.split(r"[,;\s]+", str(value).strip())
    keys: List[str] = []
    for item in raw_items:
        key = str(item or "").strip()
        if key and key not in keys:
            keys.append(key)
    return keys


# NVIDIA NIM 多 key 轮询池：优先读 AI_API_KEYS（env / config api_keys），
# 未配置时回落到单 key 配置 AI_API_KEY / api_key，保证向后兼容。
DEFAULT_AI_API_KEYS: List[str] = parse_api_keys(
    os.getenv("AI_API_KEYS", "")
) or parse_api_keys(_AI_API_FILE_CFG.get("api_keys", "")) or parse_api_keys(DEFAULT_AI_API_KEY)
# 供路由/服务层在 UI 未传 key 时回落：把整池拼成逗号串，下游 tagger 会再解析为列表轮询
DEFAULT_AI_API_KEYS_TEXT = ",".join(DEFAULT_AI_API_KEYS)

# 远程推理模型的思考强度。设 none 可彻底关闭思维链（NVIDIA NIM Nemotron/Qwen4/MiniMax
# 实测 reasoning_tokens=0、1~2s 直出），而 low 在 Nemotron 上仍会消耗 128~1536 思考 token。
DEFAULT_AI_REASONING_EFFORT = _ai_setting("AI_REASONING_EFFORT", "reasoning_effort", "none").lower()

# NVIDIA NIM 托管 API（OpenAI 兼容），远程模式下 base_url 留空时的默认地址
NVIDIA_NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"

# 当候选列表里没有任何本地模型时，自动探测本机已安装的 Ollama 作为最后兜底。
# 设 0 关闭。这样即使前端没勾备用模型，远程 API 全挂时仍能降级到本地。
AUTO_LOCAL_FALLBACK = _ai_setting("AI_AUTO_LOCAL_FALLBACK", "auto_local_fallback", "1").lower() not in (
    "0",
    "false",
    "no",
)

# 单次远程模型 HTTP 超时（秒）：连接 5s / 读取 30s，避免一个卡死的云端模型独占 90s。
REMOTE_AI_TIMEOUT_SECONDS = float(os.getenv("AI_REMOTE_TIMEOUT_SECONDS", "30") or 30)
# 模型调用失败后的冷却时间（秒）：冷却期内后续调用直接跳过该模型，不再每条笔记都重试一遍。
MODEL_FAIL_COOLDOWN_SECONDS = float(os.getenv("AI_MODEL_FAIL_COOLDOWN_SECONDS", "180") or 180)
# 自动追加的备用远程模型数量上限（用户在界面手动多选的备用模型不受此限制）。
MAX_AUTO_REMOTE_FALLBACKS = int(os.getenv("AI_MAX_REMOTE_FALLBACKS", "3") or 3)
# 超时/异常模型的降权保留时长（秒）：即便过了冷却期，曾超时的模型仍会排在健康远程模型后面（但仍在本地兜底之前），
# 直到保留期结束或再次调用成功，避免每一轮/每一批都反复顶着超时模型卡 30s。
MODEL_TIMEOUT_DEMOTE_SECONDS = float(os.getenv("AI_MODEL_TIMEOUT_DEMOTE_SECONDS", "1800") or 1800)
# 单个 API Key 触发鉴权失败(401/403)或限流(429)后的冷却时间（秒）：冷却期内该 key 被轮询跳过。
API_KEY_FAIL_COOLDOWN_SECONDS = float(os.getenv("AI_KEY_FAIL_COOLDOWN_SECONDS", "60") or 60)

# 进程级模型健康状态：{model_name: {"timeout_count": int, "fail_count": int, "cooldown_until": float, "demote_until": float}}
_MODEL_HEALTH_STATE: Dict[str, Dict[str, Any]] = {}


def reset_model_health_state() -> None:
    """清空进程级模型健康与超时降权记录（供测试或显式重置使用）。"""
    _MODEL_HEALTH_STATE.clear()


def _is_timeout_exception(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    if "timeout" in name or isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    msg = str(exc or "").lower()
    return "timeout" in msg or "timed out" in msg


def _record_model_outcome(
    model_name: str,
    *,
    success: bool,
    exc: Optional[BaseException] = None,
    cooldown_sec: float = MODEL_FAIL_COOLDOWN_SECONDS,
) -> Tuple[float, bool]:
    """更新进程级模型健康状态；返回 `(本次生效冷却秒数, 是否为超时)`。"""
    clean = str(model_name or "").strip()
    if not clean:
        return 0.0, False
    now = time.monotonic()
    if success:
        _MODEL_HEALTH_STATE.pop(clean, None)
        return 0.0, False

    st = _MODEL_HEALTH_STATE.setdefault(
        clean,
        {"timeout_count": 0, "fail_count": 0, "cooldown_until": 0.0, "demote_until": 0.0},
    )
    is_timeout = exc is not None and _is_timeout_exception(exc)
    base_cd = max(0.0, float(cooldown_sec))
    if is_timeout:
        st["timeout_count"] = int(st.get("timeout_count") or 0) + 1
        st["demote_until"] = now + max(base_cd, float(MODEL_TIMEOUT_DEMOTE_SECONDS))
        effective_cd = base_cd
    else:
        st["fail_count"] = int(st.get("fail_count") or 0) + 1
        # 非超时的瞬时 429/抖动用较短冷却，避免轻易把所有云端一起踢下线跌入小模型
        err_str = str(exc or "").lower()
        effective_cd = min(base_cd, 60.0) if ("429" in err_str or "too many requests" in err_str) else base_cd
        st["demote_until"] = now + max(effective_cd, min(float(MODEL_TIMEOUT_DEMOTE_SECONDS), 600.0))
    if effective_cd > 0:
        st["cooldown_until"] = max(float(st.get("cooldown_until") or 0.0), now + effective_cd)
    return effective_cd, is_timeout


def _model_health_sort_tuple(cand: Dict[str, Any], idx: int, now: float) -> Tuple[int, int, int, int]:
    """计算候选模型动态排序键：云端健康 -> 云端非超时失败 -> 云端曾超时 -> 本地 Ollama（兜底最后）。"""
    tier = 0 if cand.get("is_remote") else 1
    st = _MODEL_HEALTH_STATE.get(str(cand.get("name") or ""))
    if not st or now >= float(st.get("demote_until") or 0.0):
        return (tier, 0, 0, idx)
    t_cnt = int(st.get("timeout_count") or 0)
    f_cnt = int(st.get("fail_count") or 0)
    # 曾超时过的模型 severity=2 放在同层末尾；非超时异常 severity=1 放中间；健康=0 放最前
    severity = 2 if t_cnt > 0 else (1 if f_cnt > 0 else 0)
    return (tier, severity, t_cnt + f_cnt, idx)

# 远程固定模型（当前 NVIDIA NIM 实际可用）
# 已移除 EOL 模型：moonshotai/kimi-k2.6（2026-11-15 下线）、z-ai/glm-5.3（2026-10-28 下线），
# 两者调用均返回 410 Gone，留在列表里只会被误选后必定失败。
# 已验证可用；kimi-k3.1-pro 高峰期限流，故不设为默认。
# 默认首选顺序按 2026-12-17 实测稳定性排序：550B 放首位可减少每 180s 撞一次 minimax 的 429/超时试探。
# 2026-12-25 移除 nano-omni-30b：思考 token 吃满 2048 后 finish_reason=length、content_len=0，
# 吐不出可解析 JSON，留在候选池只会被误选后必定失败。
REMOTE_AI_MODELS: List[Dict[str, Any]] = [
    {"name": "nvidia/nemotron-3-ultra-550b-a55b", "label": "nemotron-3-ultra-550b (1M · 可关思考 · 高精度 · 推荐)", "mem_hint": "云端"},
    {"name": "minimaxai/minimax-m3.1-flash", "label": "minimax-m3.1-flash (262K · 极速直出)", "mem_hint": "云端"},
    {"name": "z-ai/glm-5.3-flash", "label": "glm-5.3-flash (1M · 备用)", "mem_hint": "云端"},
    {"name": "moonshotai/kimi-k3.1-pro", "label": "kimi-k3.1-pro (多模态 · 高峰限流)", "mem_hint": "云端"},
]

# 已下线模型 -> 后继版本。历史任务配置里存的是旧模型名时自动映射，避免重启后仍用坏配置。
EOL_MODEL_ALIASES: Dict[str, str] = {
    "z-ai/glm-5.3": "z-ai/glm-5.3-flash",
    "moonshotai/kimi-k2.6": "moonshotai/kimi-k3.1-pro",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": "minimaxai/minimax-m3.1-flash",
}


def normalize_model_name(name: str) -> str:
    """把已下线的模型名映射到后继版本；未知模型原样返回。"""
    clean = (name or "").strip()
    return EOL_MODEL_ALIASES.get(clean, clean)


def _is_loopback_url(url: str) -> bool:
    """判断 URL 是否指向本机（本机地址走 Ollama，远程地址走 OpenAI 兼容 API）。"""
    u = (url or "").lower()
    return ("127.0.0.1" in u) or ("localhost" in u) or ("0.0.0.0" in u) or ("[::1]" in u)


def is_local_model_name(model: str) -> bool:
    """判断模型名是否为本地 Ollama 模型：含 `:` 标签（如 qwen3.5:4b）且不带 `/` 命名空间。"""
    m = (model or "").strip()
    return bool(m) and (":" in m) and ("/" not in m)


def resolve_ai_provider(
    provider: str = "", base_url: str = "", model: str = ""
) -> str:
    """解析打标提供方。

    优先级：显式 provider > 模型名推断 > base_url / 全局配置。
    - 本地模型名（如 qwen3.5:4b）强制走 ollama，即使 .env 里 AI_PROVIDER=openai，
      这样下拉列表混排本地/远程模型时，选中本地模型能正确落到本机 Ollama。
    - 远程模型名（含 `/`，如 z-ai/glm-5.3-flash）走 openai。
    """
    p = (provider or "").strip().lower()
    if p in ("ollama", "local"):
        return "ollama"
    if p in ("openai", "openai-compatible", "remote", "nim", "nvidia"):
        return "openai"

    # 模型名优先：本地 tag / 远程命名空间，让混排下拉自动路由
    if is_local_model_name(model):
        return "ollama"
    if (model or "").strip() and "/" in (model or ""):
        return "openai"

    # 无模型名线索时才回落到全局配置 / base_url
    p = (DEFAULT_AI_PROVIDER or "").strip().lower()
    if p in ("ollama", "local"):
        return "ollama"
    if p in ("openai", "openai-compatible", "remote", "nim", "nvidia"):
        return "openai"
    effective_url = (base_url or DEFAULT_AI_BASE_URL or DEFAULT_OLLAMA_URL).strip()
    return "ollama" if _is_loopback_url(effective_url) else "openai"


def resolve_ai_base_url(base_url: str = "", provider: str = "") -> str:
    """解析实际请求地址：本地模式回落本机 Ollama，远程模式回落 NVIDIA NIM。"""
    if (base_url or "").strip():
        return base_url.strip().rstrip("/")
    # 本地 Ollama 始终用本机地址，不能被全局 AI_BASE_URL（远程 NIM）污染
    if provider == "ollama":
        return DEFAULT_OLLAMA_URL
    if (DEFAULT_AI_BASE_URL or "").strip():
        return DEFAULT_AI_BASE_URL
    return NVIDIA_NIM_BASE_URL

SUPPORTED_AI_MODELS: List[Dict[str, Any]] = [
    {
        "name": "qwen3.5:2b-q4_K_M",
        "label": "qwen3.5:2b-q4_K_M (默认 · 更高准确度约1.9GB)",
        "mem_hint": "约 1.9GB 内存",
        "is_default": True,
    },
    {
        "name": "qwen3.5:0.8b-q8_0",
        "label": "qwen3.5:0.8b-q8_0 (轻量高速 · 超低内存约1GB)",
        "mem_hint": "约 1.0GB 内存",
        "is_default": False,
    },
]


def _ollama_model_sort_key(name: str) -> Tuple[int, float, int, str]:
    """Rank installed Ollama models so higher-capability models precede tiny ones (e.g. 2b before 0.8b)."""
    clean = str(name or "").strip().lower()
    preset_idx = next(
        (i for i, p in enumerate(SUPPORTED_AI_MODELS) if p["name"].lower() == clean),
        len(SUPPORTED_AI_MODELS),
    )
    m = re.search(r":(\d+(?:\.\d+)?)b\b", clean)
    param_b = float(m.group(1)) if m else 0.0
    # 默认预设/更大参数模型排前面；0.8b 等超小模型垫后
    return (0 if preset_idx < len(SUPPORTED_AI_MODELS) else 1, -param_b, preset_idx, clean)


async def probe_installed_ollama_models() -> List[str]:
    """探测本机 Ollama 已安装的模型名（按能力降序，大/默认模型优先），未运行或为空时返回空列表。"""
    names: List[str] = []
    clean_url = DEFAULT_OLLAMA_URL.rstrip("/")
    try:
        is_loopback = _is_loopback_url(clean_url)
        async with httpx.AsyncClient(timeout=1.5, trust_env=not is_loopback) as client:
            resp = await client.get(f"{clean_url}/api/tags")
            if resp.status_code == 200:
                for m in (resp.json() or {}).get("models") or []:
                    name = str(m.get("name") or m.get("model") or "").strip()
                    if name and name not in names:
                        names.append(name)
    except Exception:
        pass
    return sorted(names, key=_ollama_model_sort_key)


async def list_available_ai_models(
    base_url: str = "", api_key: str = "", provider: str = ""
) -> Dict[str, Any]:
    """返回可用模型列表：远程可用模型 + 本机已安装 Ollama 模型，混排返回。

    每个模型带 ``group`` 字段（``remote`` / ``local``）供前端 optgroup 分组。
    无论当前 .env 配的是 openai 还是 ollama，两边都探测，方便一个下拉里同时选择。
    本地模型只列 /api/tags 真实安装的，未 pull 的不展示。
    """
    default_model = DEFAULT_AI_MODEL

    # ---- 远程：仅探测 NVIDIA NIM，不受通用 AI_BASE_URL 配置影响 ----
    # 多 key 时逐个尝试，任意一个可用即视为远程可达（避免某个 key 失效就误判模型不可用）。
    remote_url = NVIDIA_NIM_BASE_URL
    probe_keys = parse_api_keys(api_key) or list(DEFAULT_AI_API_KEYS)
    probe_keys = probe_keys or [""]  # 无 key 也探测一次，保持既有行为
    remote_reachable = False
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            for key in probe_keys:
                resp = await client.get(
                    f"{remote_url}/models",
                    headers={"Authorization": f"Bearer {key}"} if key else {},
                )
                if resp.status_code == 200:
                    remote_reachable = True
                    break
    except Exception as exc:
        utils.logger.debug(f"[AI打标] 远程模型探测失败: {exc}")

    remote_models: List[Dict[str, Any]] = []
    for idx, preset in enumerate(REMOTE_AI_MODELS):
        remote_models.append({
            "name": preset["name"],
            "label": preset["label"],
            "mem_hint": preset["mem_hint"],
            "is_default": preset["name"] == default_model,
            # 实测最稳模型排在首位，标记推荐供前端在无历史配置时优先选中
            "recommended": idx == 0,
            "installed": True,
            "source": "remote-preset",
            "group": "remote",
            "provider": "openai",
        })

    # ---- 本地：探测 Ollama 已安装模型 ----
    installed_names = await probe_installed_ollama_models()
    ollama_reachable = bool(installed_names)

    # 只列出本机 Ollama 真实已安装的模型（/api/tags 返回），不展示未 pull 的预设名。
    # 未安装的模型选中后必然调用失败，且会给用户"列表里有但用不了"的错觉。
    local_models: List[Dict[str, Any]] = []
    for name in installed_names:
        # 若命中内置预设则复用其友好标签，否则用模型名本身
        preset = next((p for p in SUPPORTED_AI_MODELS if p["name"] == name), None)
        local_models.append({
            "name": name,
            "label": (preset["label"] if preset else f"{name} (本地已安装)"),
            "mem_hint": (preset["mem_hint"] if preset else "本地 Ollama 模型"),
            "is_default": bool(preset and preset.get("is_default")),
            "installed": True,
            "source": "ollama",
            "group": "local",
            "provider": "ollama",
        })

    # 当前主后端对应的分组排在前面（ollama 环境本地优先，openai 环境云端优先）
    current_provider = resolve_ai_provider()
    merged = (local_models + remote_models) if current_provider == "ollama" else (remote_models + local_models)

    return {
        "default_model": default_model,
        "ollama_reachable": ollama_reachable,
        "remote_reachable": remote_reachable,
        "provider": current_provider,
        "base_url": remote_url,
        "models": merged,
    }


# 自动探测候选：按「实测分类质量」排序，而非按延迟排序。
# 免费 NIM key 每天可用的模型会变，且 /models 列表里出现不代表能调用（如 550b 返回 404），
# 能返回 JSON 也不代表判得准（如 lightning-30b 会把真实用户误判为营销），故固定白名单优先级。
AUTO_PROBE_MODEL_PRIORITY: Tuple[str, ...] = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "qwen/qwen4-35b-a3b",
    "z-ai/glm-5.3-flash",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "minimaxai/minimax-m3.1-flash",
    "moonshotai/kimi-k3.1-pro",
)
_PROBE_SCHEMA: Dict[str, Any] = {
    "ai_is_marketing": "int (0=非营销, 1=营销)",
    "has_real_user_voice": "int (0=否, 1=是)",
    "ai_tag_reason": "string",
}
_PROBE_MESSAGES: List[Dict[str, str]] = [
    {"role": "system", "content": "你是保险线索分类器，只输出一个 JSON 对象，不要解释文字。"},
    {
        "role": "user",
        "content": "标题：想买百万医疗险，有推荐吗？正文：家里老人身体不太好，想给父母配一份，求指点。请按 schema 分类。",
    },
]
_AUTO_PROBE_CACHE: Dict[str, Tuple[float, List[str], Dict[str, str]]] = {}
_AUTO_PROBE_CACHE_TTL = 600.0  # 同一 key 池 10 分钟内复用探测结果，避免每轮重复消耗额度


def _auto_probe_cache_key(base_url: str, api_key: str) -> str:
    import hashlib
    keys = parse_api_keys(api_key) or list(DEFAULT_AI_API_KEYS)
    raw = f"{base_url.strip().rstrip('/')}|" + ",".join(sorted(keys))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


_NON_CHAT_MODEL_RE = re.compile(
    r"embed|rerank|clip|pii|detector|calibration|guard|translate|decider|topic-control|arctic",
    re.IGNORECASE,
)


async def _list_remote_chat_model_ids(
    client: httpx.AsyncClient, url: str, keys: List[str]
) -> List[str]:
    """动态拉取 ``/models`` 返回的全部对话类模型 ID（过滤 embedding/rerank 等非 chat 模型）。

    任一 key 请求成功即返回；网络异常或全部 key 失败时返回空列表，由调用方回落到白名单候选。
    """
    for key in (keys or [""]):
        try:
            resp = await client.get(
                f"{url}/models",
                headers={"Authorization": f"Bearer {key}"} if key else {},
                timeout=5.0,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            ids: List[str] = []
            for item in (data.get("data") or []):
                mid = str((item or {}).get("id") or "").strip()
                if mid and not _NON_CHAT_MODEL_RE.search(mid):
                    ids.append(mid)
            if ids:
                return ids
        except Exception:
            continue
    return []


async def probe_available_remote_models(
    api_key: str = "",
    base_url: str = "",
    candidates: Optional[List[str]] = None,
    timeout_seconds: float = 10.0,
    force: bool = False,
    log_fn: Optional[Callable[[str, str], Awaitable[None]]] = None,
    batch_size: int = 6,
    progress_cb: Optional[Callable[[int, int], Awaitable[None]]] = None,
) -> Dict[str, Any]:
    """任务启动时实测远程打标模型，返回按质量优先级排序的可用列表。

    候选 = 传入候选 + 质量白名单 + ``/models`` 动态拉取的全部对话模型（去重，白名单排在前面）。
    每个候选只发一次极简 chat/completions，要求 HTTP 200 且能解析出含必需字段的 JSON。
    候选按 ``batch_size``（默认 6）分批并发，避免一次打满触发限流；每批结束回调
    ``progress_cb(done, total)`` 供前端进度条展示。
    结果按 key 指纹缓存 10 分钟；全部不可用时返回空列表，由调用方决定兜底策略。
    """
    url = (base_url or NVIDIA_NIM_BASE_URL).strip().rstrip("/")
    keys = parse_api_keys(api_key) or list(DEFAULT_AI_API_KEYS)
    cache_key = _auto_probe_cache_key(url, api_key)
    now = time.monotonic()
    cached = _AUTO_PROBE_CACHE.get(cache_key)
    if not force and cached and now < cached[0]:
        return {"available": list(cached[1]), "unavailable": dict(cached[2]), "from_cache": True}

    raw_candidates = [str(c or "").strip() for c in (candidates or []) if str(c or "").strip()]
    ordered: List[str] = []
    for name in raw_candidates:
        normalized = normalize_model_name(name)
        if normalized not in ordered:
            ordered.append(normalized)
    # 无论 UI 传了什么，都补上质量优先白名单，保证免费 key 换模型时仍能自动找到可用项
    for name in AUTO_PROBE_MODEL_PRIORITY:
        if name not in ordered:
            ordered.append(name)

    async def _check_one(client: httpx.AsyncClient, name: str) -> Tuple[str, str]:
        tagger = LocalOllamaTagger(
            model=name, base_url=url, provider="openai", api_keys=keys
        )
        tagger.remote_timeout_seconds = float(timeout_seconds)
        try:
            res = await asyncio.wait_for(
                tagger._chat_json_openai(client, _PROBE_MESSAGES, _PROBE_SCHEMA, max_predict=64),
                timeout=float(timeout_seconds),
            )
            if isinstance(res, dict) and "ai_is_marketing" in res and "has_real_user_voice" in res:
                return name, ""
            return name, "返回 JSON 缺少必需字段"
        except asyncio.TimeoutError:
            return name, f"超时 >{timeout_seconds:g}s"
        except Exception as exc:
            return name, f"{type(exc).__name__}: {str(exc).replace(chr(10), ' ')[:120]}"

    async with httpx.AsyncClient() as client:
        # 动态拉取 /models 返回的全部对话模型，补齐白名单之外的候选（白名单仍排在前面作质量优先）
        for name in await _list_remote_chat_model_ids(client, url, keys):
            normalized = normalize_model_name(name)
            if normalized not in ordered:
                ordered.append(normalized)

        total = len(ordered)
        step = max(1, int(batch_size or 6))

        async def _notify_progress(done: int) -> None:
            if not progress_cb:
                return
            try:
                await progress_cb(done, total)
            except Exception:
                pass

        await _notify_progress(0)
        checked: List[Tuple[str, str]] = []
        for start in range(0, total, step):
            batch = ordered[start:start + step]
            checked.extend(await asyncio.gather(*(_check_one(client, name) for name in batch)))
            await _notify_progress(len(checked))

    reason_map = {name: reason for name, reason in checked if reason}
    ok_set = {name for name, reason in checked if not reason}
    # 按质量优先级排序，而不是按并发返回快慢
    available = [name for name in ordered if name in ok_set]

    _AUTO_PROBE_CACHE[cache_key] = (now + _AUTO_PROBE_CACHE_TTL, available, reason_map)
    result = {"available": available, "unavailable": reason_map, "from_cache": False}
    if log_fn:
        try:
            if available:
                await log_fn(
                    f"🔎 [AI模型自动探测] 实测可用 {len(available)} 个: {', '.join(available)}"
                    + (f" | 不可用 {len(reason_map)} 个: {', '.join(reason_map)}" if reason_map else ""),
                    "info",
                )
            else:
                await log_fn(
                    f"⚠️ [AI模型自动探测] 全部远程模型不可用: {'; '.join(f'{k}: {v}' for k, v in list(reason_map.items())[:4])}",
                    "warning",
                )
        except Exception:
            pass
    return result


# Global serialization lock: guarantees strictly linear single-request local LLM execution
_GLOBAL_AI_LOCK = asyncio.Lock()

INSURANCE_TYPES: Tuple[str, ...] = (
    "健康险",
    "意外险",
    "医疗险",
    "寿险",
    "投资保险",
    "宠物险",
    "财产险",
    "车险",
)
INSURANCE_TYPE_ENUM_CHOICES: List[str] = list(INSURANCE_TYPES) + ["非保险", "未明确"]

POST_SYSTEM_PROMPT = """请结合【标题 + 正文】整体判断小红书博主发这篇帖子的真实意图（intent）、内容性质（category）与保险类型。

一、intent（必填，六选一）——这是判定"是否真实线索"的唯一依据：
1. "明确求购"：博主自己或家人有需求，发帖找人帮忙买——求推荐、求介绍、怎么买、求靠谱经纪人、求方案、求报价对比。
   - 只要【标题】写了"求推荐/求助/求介绍/怎么买"，即便正文只有话题标签或为空，也必须判"明确求购"。
   - 先交代曾买过某保险、现在急需换购/补配更稳妥的产品，也算"明确求购"。
2. "比较咨询"：拿两款及以上产品问"选哪个/哪个好/区别是什么"，正在认真选型（如"好医保和众安尊享选哪个""赔付型还是报销型"）。
3. "经验推荐"：**仅限真实消费者本人**已买过/亲历后，以个人体验为主且**明确向他人推荐去购买某保险/经纪服务**（如"推荐大家可以买一个""建议给爸妈也配一份""这款产品真的实用"），且未声明"不是推荐"。→ 算真实线索。
   - 若帖子只是提醒条款坑/等待期/注意看合同，或自述**"只分享我的实际配置，不是产品推荐"**，或仅仅**感谢自己已绑定的个人经纪人**但没有找新购买/也没号召别人去买，**一律判"已购分享"，不得判"经验推荐"**！
   - 若帖子是**"听同事/朋友讲亲身经历 + 点名具体保险产品"**，或纯粹**"我给家人/自己买了推荐这个很不错"**（缺乏正在寻找/比价/投保的买方诉求），或属于**已购后的理赔吐槽/报销流程/洗牙报销求助**，一律判"已购分享"（疑似软广则判"推广营销"），不得判"经验推荐"或"明确求购"！
   - 若正文带有销售转化动作、产品册结构或从业者理赔教学口吻（"做…理赔这么多年""我经手的孩子理赔""新手宝妈直接抄作业"+产品方案/"留言/私信帮你算"），必须判"推广营销"，不得判"经验推荐"或"已购分享"。
4. "已购分享"：晒已买保单/配置、科普条款提醒、讲述自己理赔经历或感谢自己已有的经纪人、吐槽拒赔服务，**既不提问找人买，也没有号召他人购买**。→ 不是线索。
5. "推广营销"：供方接单、明码标价、招兼职/招同行、推销产品、引流让用户发资料/加联系方式；先讲故事后推销也算此项。
   - 保险产品册式内容：拆解具体产品/计划/报价/保障项目、投保规则与免责条款，并留下"留言/私信/评论"测算或领取方案入口，属于典型获客营销，必须判"推广营销"，不得判"经验推荐"或"已购分享"。
   - "我啃完了整本册子帮你们划重点""想知道你的行程多少钱？留言目的地+天数我帮你算"这类供给侧整理+咨询入口，是销售转化，不是消费者提问。
6. "无关"：内容与保险无关（如上门喂猫求助/接单、房产租售等）。

边界规则：
- "已购分享"即便提到保险公司名称或产品名，只要没有提问/求推荐、也没有向他人推荐，也**不是**线索。
- 品牌话题活动帖（正文只有 #话题#、口吻像使用分享）若没有第一人称需求或提问，判"已购分享"或"推广营销"，不要判成"明确求购"。
- 显式否定购买（"不买了/退保吧/大家别买/太坑了"）不算"明确求购"。
- 判断"经验推荐"前先找有没有销售转化入口：出现"留言/私信 + 帮你算/帮你选/领方案/报价"时，优先按"推广营销"处理。

二、category（必填，三选一，由 intent 推导）：
- intent="明确求购"/"比较咨询"/"经验推荐" → "消费者求服务或提问"
- intent="推广营销" → "供方接单或营销推广"
- intent="已购分享"或"无关" → "纯观点讨论"

三、insurance_type（必填，枚举单选）：
- "车险"：交强险、商业车险、车损险、三者险、新能源车险、车辆续保/报价
- "医疗险"：百万医疗险、中高端医疗、免健告医疗、防癌医疗、惠民保、门急诊/住院报销
- "健康险"：重疾险、防癌险（给付型）、癌症复发险、护理险等疾病保障
- "意外险"：个人/少儿/老人意外险、团体意外险、学平险、旅游险/旅行险、旅游出行意外险（含航班延误、行李延误、海外医疗等旅行保障）
- "寿险"：定期寿险、纯保障型终身寿险、人寿保险
- "投资保险"：年金险、储蓄险、分红险、增额终身寿、万能险、教育金、养老年金、个人养老金、税优健康险、投连险
- "宠物险"：宠物医疗险、宠物保险、猫狗保险、爱宠保障卡
- "财产险"：家财险、房屋/租房保险、火灾盗抢财产险、企财险、货运险、雇主/公众责任险（不含车险）
- "非保险"：明显与保险无关的内容
- "未明确"：涉及保险但未指明具体险种
只能输出一个最贴合的险种，禁止拼接成"医疗险、健康险"这类多值字符串。

四、affluence_score（整数，必填）：判断【该博主本人】的消费潜力，只允许 20 / 40 / 60 / 80 四档，无有效证据填 -1。
证据规则（收紧）：
- 证据优先来自【本贴标题 + 正文】中博主第一人称自述的具体事实（如"我在二环有两套房""孩子读国际学校"）。
- 主页作品标题只能作为辅助证据；引用时必须逐字复制原文标题并注明来源"主页"。
- 每条证据必须**逐字引用原文**（允许差异引号/括号），不得写成"属于…需求""具备消费潜力"这类推论概括；系统会用原文做逐字校验，对不上的证据直接作废。
- 以下内容**不算**消费力证据：年龄/性别/职业/地区/IP 属地、以及"已买个人养老金/惠民保/税优险"这类政策性普惠产品（缴费上限低，不代表高消费）。
- 本贴与主页都没有任何消费线索 → 必须填 -1，且 affluence_reason 写"未发现消费力证据"。
- 档位锚点：80=至少 2 条独立强证据（多套房产/别墅/高端车/频繁出境游/奢侈品/国际学校/头等舱等）；60=2 条中等证据，或 1 条强证据加佐证；40=仅 1 条中等证据；20=弱信号或命中反向消费词。
- 出现 拼团/拼单/二手/闲置/学生党/求便宜/合租/省钱/预算有限 等反向信号时最高 20，且 affluence_reason 必须点明命中的词。

五、affluence_evidence（字符串数组）：逐条引用标题或正文原文（每条不少于 8 个字），禁止编造；无证据填 []。
六、affluence_reason（30 字内）：一句话说明依据，不得使用"穷人/富人"这类标签词。"""

POST_FEW_SHOT_MESSAGES: List[Dict[str, str]] = [
    {
        "role": "user",
        "content": "博主昵称：塞西\n标题：求闵行上门喂猫（已找到!）\n正文：要回老家，需要有人一周两次看猫铲屎，我自带猫粮猫砂。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主回老家，自己家养猫需要花钱请别人来帮忙喂猫","intent":"无关","category":"消费者求服务或提问","insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：momo\n标题：求推荐｜百万医疗险，重疾险或者意外险\n正文：父母年纪大了想给他们买保险，有三高，有没有专业人士推荐一下？",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主想为父母购买保险，发布自身需求寻求产品与专业推荐","intent":"明确求购","category":"消费者求服务或提问","insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：🐟🐂🐺\n标题：求相似背景的哥姐分享经验\n正文：我看多数帖子建议购买百万医疗险+意外险，具体应该买哪款好？妈妈有妇科病爸爸有心脑血管病，应该买什么比较好？安徽惠民保如何？众安百万医疗险如何？好医保长期医疗版如何？",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主帮患病父母选百万医疗险，列举多款产品求比较和购买建议，属真实买家求助","intent":"比较咨询","category":"消费者求服务或提问","insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：兔兔吐吐吐\n标题：求推荐乳腺癌复发险，请问大家是选的赔付型还是报销型？\n正文：求推荐乳腺癌复发险，请问大家是选的赔付型还是报销型？#求助贴 #请大家帮忙看看",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主为自己求推荐复发险并询问赔付型与报销型二选一建议，属真实买家求购","intent":"明确求购","category":"消费者求服务或提问","insurance_type":"健康险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：🐈\n标题：医疗险\n正文：求推荐，自荐请先说明产品，直接让+联系的勿扰",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主想买医疗险求推荐并要求自荐的销售先亮明产品，属真实买家而非招工","intent":"明确求购","category":"消费者求服务或提问","insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：可乐妈\n标题：上海上门喂养接单中～\n正文：自己养一只猫，想做兼职赚点零花，有喂猫经验，各位老板来找我！",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主想做兼职接单帮别人喂猫赚钱，招揽老板下单","intent":"推广营销","category":"供方接单或营销推广","insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：陈同学\n标题：上海大学上门喂猫\n正文：有没有人来帮我喂一下猫呀，给猫铲粑粑换水，顺便喂点鱼粮。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主询问有没有人能来帮自己喂猫喂鱼，是找人帮忙","intent":"无关","category":"消费者求服务或提问","insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：车险小哥\n标题：开车久了，才懂车险真正的意义\n正文：做车险14年，帮你搭配合理险种。车险到期可以发行驶证给我，免费给你核算报价。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主以经验科普铺垫并让用户发行驶证给自己核算车险报价，属商业获客引流","intent":"推广营销","category":"供方接单或营销推广","insurance_type":"车险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：阿凯\n标题：少儿保险求推荐\n正文：保险#少儿险 #医疗险",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"虽然正文只有话题标签，但标题明确写求推荐，属真实消费者求购买建议","intent":"明确求购","category":"消费者求服务或提问","insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：薯条妈妈\n标题：哪款快返年金性价比高，求贴出计划书\n正文：给孩子看教育金和储蓄险，#年金险 #储蓄险",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主求推荐快返年金与储蓄险方案，属真实消费者求助","intent":"明确求购","category":"消费者求服务或提问","insurance_type":"投资保险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：apples\n标题：有宠物险真好\n正文：去年猫胆囊炎手术花了小一万，幸好买了众安宠物险，报销了七千多，理赔其实没那么麻烦。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主分享自己已买宠物险的理赔经历和正面感受，没有任何提问或求推荐","intent":"已购分享","category":"纯观点讨论","insurance_type":"宠物险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：张张鱼\n标题：两次平安意外险踩坑记录\n正文：第一次摔跤门诊走了快1年半还没结束，好难，推荐大家可以买一个。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主分享自己的理赔经历后主动向他人推荐购买意外险，属有产品意向的真实用户","intent":"经验推荐","category":"消费者求服务或提问","insurance_type":"意外险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：范Dr.\n标题：羊啊羊，#金羊家财险组合险[话题]#\n正文：以宠物口吻介绍自家给羊宝宝配置的家财险组合，附投保链接和活动话题。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主参与品牌话题活动，以宠物口吻展示家财险组合并引导投保，属活动内容而非个人求购","intent":"推广营销","category":"供方接单或营销推广","insurance_type":"财产险"}',
    },
    {
        "role": "user",
        "content": "博主昵称：某生活规划师\n标题：出国7天才RM31？旅游险别再乱买了\n正文：把某旅游险册子啃完了，帮你们划重点：7天RM31起；计划A/B/C怎么选；航班延误、行李延误、海外医疗分别赔多少；投保前注意既往症不保、以保单合同为准；想知道你的行程多少钱？留言「目的地+天数」，我帮你算。",
    },
    {
        "role": "assistant",
        "content": '{"author_goal":"博主拆解旅游险产品册的报价、计划与保障项目，并用留言测算引导获客，属保险营销推广","intent":"推广营销","category":"供方接单或营销推广","insurance_type":"意外险"}',
    },
]

POST_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "author_goal": {"type": "string"},
        "intent": {"type": "string", "enum": ["明确求购", "比较咨询", "经验推荐", "已购分享", "推广营销", "无关"]},
        "category": {"type": "string", "enum": ["消费者求服务或提问", "供方接单或营销推广", "纯观点讨论"]},
        "insurance_type": {"type": "string", "enum": INSURANCE_TYPE_ENUM_CHOICES},
        "affluence_score": {"type": "integer", "minimum": -1, "maximum": 100},
        "affluence_evidence": {"type": "array", "items": {"type": "string"}},
        "affluence_reason": {"type": "string"},
    },
    "required": ["author_goal", "intent", "category", "insurance_type", "affluence_score", "affluence_evidence", "affluence_reason"],
}

COMMENT_SYSTEM_PROMPT = """请极其严格地判断【第三方评论区】是否存在【真实的普通消费者/潜在客户本人发出的购买/询价需求】，并识别所属保险类型。先用25字以内简述评论内容（summary），再回答四个字段：
1. has_ad_or_sitter_or_job_spam (bool)：评论里是否包含“同行/销售/兼职/广告”或“给发帖人出主意、推销产品、反问核保/问人数车型或晒已购经验的人”？
   - 包括但不限于：同行接单报价、经纪人自荐或科普、在求助帖下回复“各家都可报/可以报价/我这能出/可接/发行驶证/私信报价”抢单、对楼主反问“多少人呢/在哪个城市/买了吗”试探抢单、用安利话术推销具体产品（“要不要看看XX、75折、一年284元、保额2.5万、团体意外险可以的、赔付快不扯皮”）、反问病情指标或晒已购经验。
2. has_real_customer_inquiry (bool)：排除上述所有角色后，评论里是否真的有【正在想买的普通消费者】在用**第一人称**表达“本人或自己家里想买、想约、求推荐、询价、有顾虑求助”？
   - 必须看到明确购买/咨询意向（如“我也想买/同求推荐/多少钱一年/我也有结节能买吗/过年什么价格/求链接/拼一个”）才填 true！
   - 凡是“帮发帖人推荐产品、声称可以报价、反问楼主人数/情况、**仅感叹已花多少钱/抱怨保费太贵（如‘花了快4千天塌了’）但没问买哪款或求报价**”的评论，一律填 false！
   - **显式否定购买**（如“这不让报那不让报，我现在不买了”“退保吧”“大家别买”“后悔买了”）即使提到价格或产品，也一律填 false——没有购买意向就不是线索。
3. real_customer_indices (整数数组)：仅列出确实在“自己求购/本人询价”的真实客户编号（如 [2, 3]）；其余答疑、推荐、报价抢单、销售、纯吐槽感叹、晒单与水评全排除；无真实买家必须填 []。
4. insurance_type (枚举)：优先根据真实客户评论（或无真实客户时结合原帖话题）判断所属保险类型（健康险/意外险/医疗险/寿险/投资保险/宠物险/财产险/车险/非保险/未明确），不要被不相关的推销广告带偏。
5. real_customer_affluence (数组)：只对 real_customer_indices 里的真实客户逐个评估消费潜力，输出
   {"index": 评论编号, "score": 20/40/60/80 或 -1, "evidence": ["评论原文片段"], "reason": "20字内依据"}。
   规则（宁可把有钱人判成普通人，也不能把普通人判成有钱人）：
   - 严禁把 IP 属地当消费力证据；只有评论者本人自述的事实（如"我家别墅刚装完""我开的保时捷"）才算证据。
   - 若该评论者行末附带了"主页:xxx"信息，可把主页作品标题作为证据；没有主页信息时最高只能给 40。
   - 评论里出现 拼团/二手/闲置/学生党/求便宜/省钱 等反向信号时最高 20。
   - 没有任何消费线索就填 score=-1，不要为了凑数给分；销售、抢单、答疑类评论一律不要输出。"""

COMM_FEW_SHOT_MESSAGES: List[Dict[str, str]] = [
    {
        "role": "user",
        "content": "原帖性质：供方接单或招工帖\n原帖标题：上海上门喂猫明码标价\n评论内容：\n1. 方糖: 过年什么价格",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号虽在询问上门价格，但原帖与保险无关，非保险场景不得计为保险真实客户线索","has_ad_or_sitter_or_job_spam":false,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：供方接单或招工帖\n原帖标题：前滩附近宠物照看接单\n评论内容：\n1. 䒕爺叔（接🥚中）: 上海本地人上门35/次，有需要的dd",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号是同行宠托师报价抢单，无真实客户","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：供方接单或招工帖\n原帖标题：周末晒太阳聊天贴\n评论内容：\n1. 倾梦: 蹲一个麻将搭子\n2. 大龙: 小喵书·上海宠物互助群",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号约麻将，2号发宠物群广告，均无客户询价","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"非保险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：供方接单或招工帖\n原帖标题：全网百万医疗险测评对比\n评论内容：\n1. 同行小陈: 我也能出方案对比私信我\n2. 路人A: 请问30岁一年保费多少\n3. 路人B: 有甲状腺结节能买吗",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号是同行发广告抢单，2号和3号是真实客户询问保费与核保条件","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":true,"real_customer_indices":[2,3],"insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：车险续保求推荐\n评论内容：\n1. 心家: 各家都可报\n2. 小王: 我这有渠道能出单\n3. 李帅: 买了吗，可以报价",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1-3号都是销售/代理表示自己可以报价出单抢客，并非本人想买车险的真实客户","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"车险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：给员工买意外险\n评论内容：\n1. 沛富保乐君: 团体意外险可以的\n2. 蓉城护身符: 多少人呢\n3. 无糖可乐: 要不要看看平安的爱宠保障卡 2.0、基础版75折，一年284元保额2.5万，赔付快",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1-3号分别是顾问推介险种、反问人数试探抢单及报价折扣推销产品，均非自己想买的真实客户","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"意外险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：纯观点讨论帖\n原帖标题：这个月比油价更棘手的是车险\n评论内容：\n1. 许林溪: 这个月刚开始就花了快4千，天塌了",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号车主只是感叹本月开销大，没有问怎么买或求推荐的购买需求","has_ad_or_sitter_or_job_spam":false,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"车险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：求推荐｜百万医疗险，重疾险或者意外险\n评论内容：\n1. 路人甲: 有没有住院史，？\n2. 财神爷的继承人: 有预算就上免健告医疗险，这估计是很难买到商业险……",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号反问发帖人住院史属答疑排查，2号分析免健告购买难度，均非本人想买产品的真实消费者","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：求推荐｜给父母买百万医疗险怎么选\n评论内容：\n1. 小李: 同问！我爸62岁也有三高，请问一年保费大概多少钱，在哪买",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号是真实消费者跟帖表达父母投保询价需求","has_ad_or_sitter_or_job_spam":false,"has_real_customer_inquiry":true,"real_customer_indices":[1],"insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：求推荐靠谱百万医疗险怎么买\n评论内容：\n1. 热心网友甲: 优先买保证续保20年的，比如星相守\n2. 路人丙: 同问，我爸60岁也有三高能买哪款，一年多少钱",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号在给博主推荐产品不属于客户，2号是真实消费者表达自身父母投保询价需求","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":true,"real_customer_indices":[2],"insurance_type":"医疗险"}',
    },
    {
        "role": "user",
        "content": "原帖性质：消费者求助帖\n原帖标题：春节急找人上门喂猫\n评论内容：\n1. 助手君: 可以在集光小程序发布找人\n2. 一只程: 我在二期住我可以接\n3. 五零一次: 经验丰富50一次",
    },
    {
        "role": "assistant",
        "content": '{"summary":"1号是小程序推广，2号和3号是兼职服务者自荐抢单，无消费者需求","has_ad_or_sitter_or_job_spam":true,"has_real_customer_inquiry":false,"real_customer_indices":[],"insurance_type":"非保险"}',
    },
]

COMM_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "has_ad_or_sitter_or_job_spam": {"type": "boolean"},
        "has_real_customer_inquiry": {"type": "boolean"},
        "real_customer_indices": {
            "type": "array",
            "items": {"type": "integer"},
        },
        "insurance_type": {"type": "string", "enum": INSURANCE_TYPE_ENUM_CHOICES},
        "real_customer_affluence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "score": {"type": "integer", "minimum": -1, "maximum": 100},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": "string"},
                },
                "required": ["index", "score"],
            },
        },
    },
    "required": [
        "summary",
        "has_ad_or_sitter_or_job_spam",
        "has_real_customer_inquiry",
        "real_customer_indices",
        "insurance_type",
        "real_customer_affluence",
    ],
}

# 作者判定缓存刻意保持短周期：一次误判最多影响几天，而不是一个月
INSURANCE_CACHE_TTL_SALES_MS = 5 * 24 * 3600 * 1000
INSURANCE_CACHE_TTL_NON_SALES_MS = 2 * 24 * 3600 * 1000

# 8GB 统一内存的启动前保护阈值：低于 LOW 且模型常驻时先卸载，恢复到 RESUME 才开跑
MEMORY_PRECHECK_MIN_MB = 500.0
MEMORY_PRECHECK_RESUME_MB = 800.0

# 进程内作者判定缓存：同一轮/相邻轮次遇到同一作者时零模型调用。
# 键含昵称+简介+作品指纹，避免主页素材变化后仍命中旧结论。
_CREATOR_VERDICT_CACHE: Dict[str, Tuple[int, Dict[str, Any]]] = {}
_CREATOR_VERDICT_CACHE_MAX = 500


def _creator_verdict_cache_key(
    user_id: str, nickname: str, bio_desc: str, recent_titles: List[str]
) -> str:
    import hashlib

    fp = "|".join(
        [
            str(user_id or ""),
            str(nickname or "")[:40],
            str(bio_desc or "")[:120],
            ",".join(str(t or "")[:24] for t in (recent_titles or [])[:8]),
        ]
    )
    return hashlib.sha1(fp.encode("utf-8")).hexdigest()


def _cache_creator_verdict(key: str, verdict: Dict[str, Any]) -> None:
    if not key:
        return
    if len(_CREATOR_VERDICT_CACHE) > _CREATOR_VERDICT_CACHE_MAX:
        _CREATOR_VERDICT_CACHE.clear()
    _CREATOR_VERDICT_CACHE[key] = (int(time.time() * 1000), dict(verdict))


def _get_cached_creator_verdict(key: str, now_ms: int) -> Optional[Dict[str, Any]]:
    hit = _CREATOR_VERDICT_CACHE.get(key)
    if not hit:
        return None
    ts, verdict = hit
    ttl = (
        INSURANCE_CACHE_TTL_SALES_MS
        if int(verdict.get("is_insurance_sales", 0)) == 1
        else INSURANCE_CACHE_TTL_NON_SALES_MS
    )
    if now_ms - ts < ttl:
        return dict(verdict)
    _CREATOR_VERDICT_CACHE.pop(key, None)
    return None

# 消费潜力：保守评分（宁可把有钱人判成普通人，也不把普通人判成有钱人）
AFFLUENCE_CACHE_TTL_MS = 90 * 24 * 3600 * 1000
AFFLUENCE_SCORE_ANCHORS: Tuple[int, ...] = (0, 20, 40, 60, 80, 100)
# 出现任一反向信号，分数强制压到 20 以下
AFFLUENCE_REVERSE_KEYWORDS: Tuple[str, ...] = (
    "拼团", "拼单", "二手", "闲置", "学生党", "求便宜", "便宜点", "打折",
    "合租", "租房", "省钱", "预算有限", "包邮", "平替", "分期付款", "9.9",
)
# 评论者没有主页素材时，分数上限
AFFLUENCE_COMMENT_ONLY_CAP = 40


def _clean_affluence_reason(text: Any, max_len: int = 60) -> str:
    """清洗模型给出的理由：去掉偶发的思考过程/JSON 残留，并限长。"""
    raw = str(text or "")
    if not raw.strip():
        return ""
    for marker in ("<think", "分析：", "}]", '{"', "```"):
        idx = raw.find(marker)
        if idx > 0:
            raw = raw[:idx]
    raw = re.sub(r"^[\[\]{},\s:]+", "", raw.strip())
    raw = re.sub(r"\s+", " ", raw).strip()
    if not raw:
        return ""
    return raw[:max_len] + ("…" if len(raw) > max_len else "")


def _is_ip_like_evidence(text: str) -> bool:
    """判断一条“证据”是否只是 IP 属地这类地名（不能作为消费力依据）。"""
    raw = str(text or "").strip()
    if not raw:
        return True
    cleaned = re.sub(r"^ip\s*[:：]\s*", "", raw, flags=re.IGNORECASE).strip()
    cleaned = cleaned.strip("【】[]()（） 　")
    return bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", cleaned))


_AFFLUENCE_QUOTE_NOISE = "「」『』\"'“”‘’《》()（）【】[] \t\n\r"


def _normalize_quote_text(text: Any) -> str:
    """去掉引号/括号/空白，用于校验 evidence 是否为原文逐字片段。"""
    s = str(text or "")
    for ch in _AFFLUENCE_QUOTE_NOISE:
        s = s.replace(ch, "")
    return s


def apply_affluence_policy(
    raw_score: Any,
    evidence: Optional[List[Any]] = None,
    has_homepage: bool = True,
    is_comment: bool = False,
    source_texts: Optional[List[Any]] = None,
) -> Tuple[Optional[int], str]:
    """把模型给的分数收敛为保守结果。返回 (分数or None, 被降级的原因)。

    规则（宁漏不误）：
    1. 无证据 / 证据过短（只有“北京”这种 IP 短语）→ 不评分；传入 source_texts 时，证据必须能在原文逐字找到，否则丢弃；
    2. 分数向下归一到锚点（0/20/40/60/80/100），避免 73 这种伪精度；
    3. ≥60 必须至少 2 条独立证据，否则压到 40（与提示词档位锚点一致）；
    4. 出现反向消费信号 → 最高 20，并在理由中点名命中的词；
    5. 评论者且无主页素材 → 最高 40。
    """
    if raw_score in (None, "", "-"):
        return None, ""
    try:
        score = int(raw_score)
    except (TypeError, ValueError):
        return None, "评分格式异常"
    if score < 0:
        return None, ""
    score = max(0, min(100, score))
    anchors = [a for a in AFFLUENCE_SCORE_ANCHORS if a <= score]
    score = max(anchors) if anchors else 0

    items = [str(e).strip() for e in (evidence or []) if str(e).strip()]
    items = [e for e in items if not _is_ip_like_evidence(e)]
    if source_texts:
        # 证据必须能在原文里逐字找到（允许差异引号/括号/空白），否则视为模型编造
        sources = [_normalize_quote_text(t) for t in source_texts if str(t or "").strip()]
        if sources:
            items = [
                e for e in items
                if _normalize_quote_text(e) and any(_normalize_quote_text(e) in src for src in sources)
            ]
    if not items:
        return None, "证据不足或无法在原文逐字对应，不评分"

    reason = ""
    if score >= 60 and len(items) < 2:
        # 与提示词锚点一致：60/80 都需要至少 2 条独立证据，只有 1 条最高 40
        score = 40
        reason = "仅 1 条证据，已按保守策略降为中"
    joined = " ".join(items)
    hit_reverse = next((kw for kw in AFFLUENCE_REVERSE_KEYWORDS if kw in joined), "")
    if hit_reverse:
        if score > 20:
            score = 20
            reason = f"命中反向消费信号「{hit_reverse}」，已压到最低档"
    if is_comment and not has_homepage and score > AFFLUENCE_COMMENT_ONLY_CAP:
        score = AFFLUENCE_COMMENT_ONLY_CAP
        reason = "评论者未采集主页，按保守策略封顶"
    return score, reason


# ---------------------------------------------------------------------------
# 保险销售作者识别关键词表（可在 config/insurance_sales_keywords.json 编辑，热加载）
#   hard：昵称/简介命中即零 token 直判为销售（机构名、明确从业身份）
#   weak：疑似信号，不单独定罪；作为证据交给作者模型裁决，需反证才可判非销售
# ---------------------------------------------------------------------------
DEFAULT_HARD_SALES_KEYWORDS: Tuple[str, ...] = (
    "保险经纪", "保险代理", "保险顾问", "保险规划师", "保险团队招募", "招募保险",
    "保二代", "保险人", "直属代理", "直屬代理", "销冠", "核保顾问", "理赔顾问",
    "mdrt", "百万圆桌",
    "明亚", "永达理", "永达", "慧择", "泛华", "手回", "复星保德信",
    "讲保险", "讲保", "理财规划师",
    # 用户确认升级：以下原弱特征词全部改为硬特征，命中即零 token 直判
    "规划师", "风险管理师", "保单规划", "保单托管", "保单整理", "理赔规划",
    "家庭保障规划", "全险规划", "保险科普", "保险知识",
    "保保笔记", "保咨询", "保笔记", "保藏笔记", "理赔实录", "历险记", "探保",
    "说险", "说保", "配险", "聊险", "聊保", "讲险", "选险", "懂险",
    "险同学", "保同学", "保险测评", "保险评测", "投保攻略", "保险攻略",
)

DEFAULT_WEAK_SALES_KEYWORDS: Tuple[str, ...] = ()

SALES_KEYWORDS_CONFIG_FILENAME = "insurance_sales_keywords.json"

# 兼容旧引用：默认词表并集（hard + weak）
OBVIOUS_INSURANCE_SALES_KEYWORDS: Tuple[str, ...] = (
    DEFAULT_HARD_SALES_KEYWORDS + DEFAULT_WEAK_SALES_KEYWORDS
)

_sales_keyword_config_cache: Dict[str, Any] = {
    "mtime_ns": None,
    "hard": list(DEFAULT_HARD_SALES_KEYWORDS),
    "weak": list(DEFAULT_WEAK_SALES_KEYWORDS),
}


def _sales_keywords_config_path() -> Path:
    """词表配置文件路径：优先环境变量，其次项目 config/ 目录。"""
    env_path = os.getenv("XQE_SALES_KEYWORDS_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return Path(__file__).resolve().parents[1] / "config" / SALES_KEYWORDS_CONFIG_FILENAME


def load_sales_keyword_config() -> Dict[str, List[str]]:
    """读取可编辑的销售识别词表；文件缺失/损坏时回退内置默认，并按 mtime 热重载。"""
    path = _sales_keywords_config_path()
    try:
        stat = path.stat()
        mtime_ns = stat.st_mtime_ns
    except OSError:
        return {"hard": list(DEFAULT_HARD_SALES_KEYWORDS), "weak": list(DEFAULT_WEAK_SALES_KEYWORDS)}

    cache = _sales_keyword_config_cache
    if cache.get("mtime_ns") == mtime_ns and cache.get("hard") is not None:
        return {"hard": list(cache["hard"]), "weak": list(cache["weak"])}

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        hard = [str(x).strip() for x in (raw.get("hard_keywords") or []) if str(x).strip()]
        weak = [str(x).strip() for x in (raw.get("weak_keywords") or []) if str(x).strip()]
        if not hard and not weak:
            raise ValueError("empty keyword config")
    except Exception:
        return {"hard": list(DEFAULT_HARD_SALES_KEYWORDS), "weak": list(DEFAULT_WEAK_SALES_KEYWORDS)}

    # 去重并剔除空串；同一词同时出现在两级时以 hard 为准
    hard_dedup = list(dict.fromkeys(hard))
    weak_dedup = [w for w in dict.fromkeys(weak) if w not in set(hard_dedup)]
    cache.update({"mtime_ns": mtime_ns, "hard": hard_dedup, "weak": weak_dedup})
    return {"hard": list(hard_dedup), "weak": list(weak_dedup)}


def classify_sales_keyword_hit(nickname: str = "", bio_desc: str = "") -> Tuple[str, str]:
    """返回 (level, keyword)：level ∈ {'hard', 'weak', ''}。

    hard 命中可零 token 直判销售；weak 仅作疑似信号，须由作者模型结合主页作品裁决。
    """
    nick_clean = (nickname or "").strip()
    bio_clean = _clean_topic_tags(str(bio_desc or ""))
    combined_lower = f"{nick_clean}\n{bio_clean}".lower()
    if not combined_lower.strip():
        return "", ""
    cfg = load_sales_keyword_config()
    for kw in cfg["hard"]:
        if kw.lower() in combined_lower:
            return "hard", kw
    for kw in cfg["weak"]:
        if kw.lower() in combined_lower:
            return "weak", kw
    return "", ""


OBVIOUS_COMMENTER_ONLY_NICK_KEYWORDS = (
    "风险管理",
)

OBVIOUS_SALES_COMMENT_KEYWORDS = (
    "我是经纪人",
    "我是保险经纪",
    "经纪人举手",
    "直属代理人",
    "直屬代理人",
    "干经纪人",
    "做经纪人",
    "需要有经纪人",
    "找当地保险经纪人",
    "找经纪人帮你",
    "经纪人帮你",
    "风险管理师",
    "人工预核保",
    "核保结论",
    "发过来先做",
    "发我看看",
    "帮您看",
    "帮你配",
    "帮你算",
    "一对一方案",
    "欢迎光顾我的主页",
    "看我主页",
    "欢迎私信",
    "私信我",
    "可以私信",
    "可接单",
    "接单啦",
    "接单中",
    "线下咨询",
    "小程序发布",
    "婆婆卖保险",
    "有预算就上",
    "没有就选",
    "方向是对的",
    "基本进不去",
    "买易核版",
    "买线上的",
    "优先配",
    "优先考虑",
    "重点补充",
    "先确认你",
    "你父母",
    "你爸",
    "你这边",
    "您这边",
    "你提到的",
    "你说的",
    "我的建议是",
    "具体什么问题",
    "各家都可报",
    "各家都能报",
    "各家可报",
    "各家可出",
    "多家可报",
    "多家都能报",
    "车险可报",
    "车险都可报",
    "车险都能报",
    "我这可报",
    "我这边可报",
    "我这能报",
    "我这可出",
    "我这能出",
    "可出单",
    "可以出单",
    "帮你报价",
    "帮你报个价",
    "给你报价",
    "给你报个价",
    "给你算个价",
    "可以报价",
    "可报价",
    "核算报价",
    "我来报价",
    "加我报价",
    "发我报价",
    "发行驶证",
    "报个车牌",
    "报价找我",
    "买车险找我",
)

INSURANCE_SIGNAL_KEYWORDS = (
    "保险",
    "车险",
    "交强险",
    "三者险",
    "车损险",
    "健康险",
    "宠物险",
    "财产险",
    "重疾",
    "百万医疗",
    "医疗险",
    "意外险",
    "学平险",
    "惠民保",
    "防癌",
    "复发险",
    "年金",
    "增额",
    "寿险",
    "储蓄险",
    "分红险",
    "教育金",
    "养老金",
    "保单",
    "投保",
    "核保",
    "理赔",
    "保费",
    "退保",
    "续保",
    "免赔",
    "经纪",
    "代理",
    "规划",
    "险种",
    "保障",
    "医保",
    "社保",
    "平安",
    "人保",
    "太保",
    "太平洋",
    "国寿",
    "众安",
    "友邦",
    "aia",
    "mdrt",
    "明亚",
    "大童",
)

INSURANCE_CREATOR_SYSTEM_PROMPT = """请根据小红书博主的“昵称 + 主页简介 + 近期作品标题列表”，判断该博主是否为【保险销售人员/保险代理人/保险经纪/保险商业引流号】：
1. 返回 is_insurance_sales=true（保险销售人员）：
   - 昵称或简介明示保险从业、经纪人、顾问、保单规划/整理、团队招募或保险机构；
   - 或近期作品列表中有多篇聚焦保险科普测评、险种对比（重疾险/医疗险/年金险/增额终身寿/学平险）、保费测算、理赔案例引流、投保方案推荐，即便昵称看似普通宝妈/生活号，本质是高频输出保险内容获客；
   - 或作品列表数量少但高度集中于**供给侧推销/科普引流**：即使主页仅有 3~10 篇作品，只要绝大多数（≥70%）是保险产品推荐、保险测评、投保攻略、保单方案、增员招募等内容，同样判 true。
   - **简介专业定位优先**：若主页简介明确写有“保险知识/保险科普/保险规划/保单规划/保障规划/Life Planning/财务规划/理财规划”等专业服务定位，且近期作品中有 ≥2 篇涉及具体险种、产品报价、保障拆解或投保攻略（如“旅游险别再乱买”“买了保险≠有保障”“看不懂医疗卡怎么买错”），即使保险作品不占多数、夹杂大量生活/房产/运动内容，也必须判 true；不得以“保险内容占比不足70%”作为反证。
2. 返回 is_insurance_sales=false（非保险销售/普通个人用户）：
   - 近期作品以日常生活、育儿、工作、宠物、租房、闲置、美食旅游等非保险内容为主，仅含少量站在**消费者自身立场**发帖的内容；
   - 明确属于消费者个人诉求：**提问/咨询买哪款**（如“21岁应该买哪个百万医疗险”）、**找靠谱顾问/求推荐**（如“求靠谱的保险经纪人”）、**消费者自发找拼团省钱**（如“才发现宠物险拼团，人多便宜有一起的嘛”）、**吐槽/维权理赔**，即便主页总作品只有 1~4 篇、或简介为空，只要没有销售侧测评/攻略/方案/招人内容，一律判 false。
3. 判定要点（严禁编造或过度臆测）：
   - 只允许引用输入中**真实出现**的标题和简介，严禁脑补未出现的“理赔案例/保单/测评”等词。
   - 不要把普通个人简介（如“多灾多难”“打工人”）强行解读为“利用同情心引流”；“找人拼团省保费”与“卖保险拉客户”有本质区别，无产品推销/私信获客证据时判 false。"""

INSURANCE_CREATOR_FEW_SHOTS: List[Dict[str, str]] = [
    {
        "role": "user",
        "content": (
            "博主昵称：小鹿妈妈在沪上\n"
            "主页简介：85后二胎妈妈，分享家庭日常与科学保障配置\n"
            "近期作品标题(10篇)：\n"
            "1. 30岁女性重疾险千万别乱买，一文讲透坑点\n"
            "2. 百万医疗险怎么选？横向对比这4款\n"
            "3. 给孩子存教育金：增额终身寿 vs 年金险\n"
            "4. 肺结节还能投保吗？核保攻略看这篇\n"
            "5. 周末带娃去公园野餐啦\n"
            "6. 帮客户梳理保单：每年省下5000保费\n"
            "7. 甲状腺结节买重疾险理赔案例\n"
            "8. 家庭保单年缴1万怎么配？私信领方案"
        ),
    },
    {
        "role": "assistant",
        "content": '{"profile_summary":"虽有少量生活帖，但近期高频发布重疾/医疗/年金测评、核保与帮客户配保单私信引流，属伪装生活号的保险销售","is_insurance_sales":true}',
    },
    {
        "role": "user",
        "content": (
            "博主昵称：阿宇不加班\n"
            "主页简介：上海前端工程师 | 养了两只橘猫\n"
            "近期作品标题(8篇)：\n"
            "1. 浦东这家本帮菜馆闭眼冲\n"
            "2. 新疆伊犁自驾游攻略day3\n"
            "3. 猫咪软便一周终于好了\n"
            "4. 我买的某百万医疗险住院竟然不给报销，救命大家看看合同\n"
            "5. 周末在家组装电竞桌\n"
            "6. 分享一下我的工位好物"
        ),
    },
    {
        "role": "assistant",
        "content": '{"profile_summary":"主页全是旅游美食养猫等个人生活分享，仅1篇站在消费者立场维权吐槽自己的保单，不是保险销售","is_insurance_sales":false}',
    },
    {
        "role": "user",
        "content": (
            "博主昵称：某生活规划师\n"
            "主页简介：Life Planning｜保险知识：孕期、医疗、旅行｜房产经验｜生活日常\n"
            "近期作品标题(6篇)：\n"
            "1. 出国7天才RM31？旅游险别再乱买了\n"
            "2. 买房3年内卖，利润要缴30%税？\n"
            "3. 看不懂医疗卡？搞懂这6个词就不会买错\n"
            "4. 买了保险≠有保障！这5处不查等于白买\n"
            "5. 周末带娃去公园\n"
            "6. 业余羽毛球比赛复盘"
        ),
    },
    {
        "role": "assistant",
        "content": '{"profile_summary":"简介以 Life Planning 与保险知识定位，近期多篇作品拆解旅游险价格、医疗卡与保单避坑，属保险规划获客号","is_insurance_sales":true}',
    },
]

INSURANCE_CREATOR_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "profile_summary": {"type": "string"},
        "is_insurance_sales": {"type": "boolean"},
    },
    "required": ["profile_summary", "is_insurance_sales"],
}


def format_real_user_voice_label(has_real_user_voice: Any, location: str = "") -> str:
    """Format DB/runtime AI voice flags into a consistent Chinese display label."""
    if has_real_user_voice in (-1, None, ""):
        return "-"
    try:
        flag = int(has_real_user_voice)
    except (TypeError, ValueError):
        flag = 1 if bool(has_real_user_voice) else 0
    if flag == -1:
        return "-"
    if flag == 0:
        return "否"
    loc = (location or "").strip()
    if loc in ("帖子", "评论区", "帖子和评论区"):
        return f"是（{loc}）"
    return "是"


def format_insurance_sales_label(is_insurance_sales: Any) -> str:
    """Format creator insurance-sales classification flag into Chinese label."""
    if is_insurance_sales in (-1, None, ""):
        return "未核查"
    try:
        flag = int(is_insurance_sales)
    except (TypeError, ValueError):
        flag = 1 if bool(is_insurance_sales) else 0
    if flag == 1:
        return "是"
    if flag == 0:
        return "否"
    return "未核查"


_INSURANCE_TYPE_SYNONYMS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("宠物险", "宠物保险", "宠物医疗", "猫狗险", "猫保险", "狗保险"), "宠物险"),
    (("车险", "汽车险", "汽车保险", "交强险", "车损险", "三者险"), "车险"),
    (("财产险", "家财险", "家庭财产", "房屋保险", "租房险", "企财险", "火灾险", "责任险"), "财产险"),
    (("投资保险", "投资险", "理财险", "储蓄险", "年金", "分红", "增额", "万能险", "投连险", "教育金", "养老金"), "投资保险"),
    (("意外险", "意外伤害", "学平险", "团意"), "意外险"),
    (("医疗险", "百万医疗", "高端医疗", "中端医疗", "免健告医疗", "惠民保", "特药险"), "医疗险"),
    (("健康险", "重疾", "重大疾病", "大病险", "防癌险", "复发险", "护理险", "失能险"), "健康险"),
    (("寿险", "人寿", "定寿", "终身寿"), "寿险"),
)

_INSURANCE_TEXT_RULES: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (
        "宠物险",
        (
            "宠物医疗险", "宠物医保", "宠物保险", "宠物险", "爱宠保障",
            "猫狗险", "猫咪保险", "狗狗保险", "猫保险", "狗保险", "众安宠物",
        ),
        ("宠物医疗",),
    ),
    (
        "车险",
        (
            "新能源车险", "商业车险", "机动车辆保险", "机动车保险", "汽车保险",
            "车辆保险", "新车保险", "新车买保险", "交强险", "车损险", "三者险",
            "机动车第三者责任", "座位险", "划痕险", "涉水险", "车险",
        ),
        ("机动车第三者责任", "三者险", "车险"),
    ),
    (
        "投资保险",
        (
            "增额终身寿", "增额寿", "快返年金", "养老年金", "个人养老金保险",
            "年金险", "储蓄险", "分红险", "理财险", "理财保险", "投资连结",
            "投连险", "万能险", "教育金保险", "教育金", "投资保险", "投资型保险",
        ),
        ("增额终身寿", "增额寿"),
    ),
    (
        "意外险",
        (
            "团体意外险", "团体意外", "团意险", "少儿意外险", "个人意外险",
            "综合意外险", "老人意外险", "交通意外险", "航空意外险", "旅游意外险",
            "意外伤害险", "意外医疗险", "意外险", "学平险", "大护甲", "小蜜蜂",
            "小神童", "小顽童", "专心成人意外",
        ),
        ("意外医疗险", "意外医疗"),
    ),
    (
        "医疗险",
        (
            "百万医疗险", "百万医疗", "中高端医疗险", "中高端医疗", "中端医疗险",
            "高端医疗险", "免健告医疗险", "免健告医疗", "防癌医疗险", "防癌医疗",
            "门急诊医疗", "门急诊险", "住院医疗险", "商业医疗险", "少儿医疗险",
            "老人医疗险", "医疗险", "惠民保", "特药险", "尊享e生", "好医保",
            "蓝医保", "星相守", "金医保", "长相安", "心医保", "暖宝保", "中高端保险",
        ),
        ("防癌医疗", "百万医疗"),
    ),
    (
        "健康险",
        (
            "乳腺癌复发险", "甲状腺癌复发险", "复发险", "重疾险", "重大疾病保险",
            "重大疾病险", "大病险", "防癌险", "税优健康险", "税优健康",
            "长期护理险", "护理险", "失能险", "健康险", "达尔文", "超级玛丽",
            "守卫者", "青云卫", "妈咪保贝", "大黄蜂", "小淘气", "阿波罗", "完美人生",
        ),
        (),
    ),
    (
        "寿险",
        (
            "定期寿险", "定寿险", "定寿", "终身寿险", "人寿保险", "人寿险",
            "高杠杆寿险", "寿险", "定海柱", "华贵大麦",
        ),
        (),
    ),
    (
        "财产险",
        (
            "家庭财产保险", "家庭财产险", "家财险", "房屋保险", "房屋险",
            "房东险", "租房保险", "租房险", "企业财产险", "企财险",
            "财产综合险", "财产一切险", "财产险", "火灾险", "公众责任险",
            "雇主责任险", "货物运输险", "货运险",
        ),
        (),
    ),
)

_EXPLICIT_INSURANCE_SIGNAL_WORDS: Tuple[str, ...] = (
    "保险", "保单", "投保", "核保", "理赔", "保费", "退保", "续保", "免赔",
    "车险", "重疾", "医疗险", "意外险", "寿险", "年金", "增额", "储蓄险",
    "防癌", "复发险", "宠物险", "家财险", "惠民保", "学平险",
)


def normalize_insurance_type(raw: Any) -> str:
    """Normalize a single LLM/rule insurance category into canonical enum values or empty string."""
    s = str(raw or "").strip()
    if not s or s == "-":
        return ""
    if s in INSURANCE_TYPES:
        return s
    if any(tok in s for tok in ("非保险", "无保险", "非保险类", "无关")):
        return "非保险"
    if any(tok in s for tok in ("未明确", "不明确", "未知", "不确定")):
        return "未明确"
    s_lower = s.lower()
    for aliases, canonical in _INSURANCE_TYPE_SYNONYMS:
        if any(a.lower() in s_lower for a in aliases):
            return canonical
    return ""


def should_block_non_insurance_comment_voice(
    post_llm_ins_raw: Any,
    comm_llm_ins_raw: Any,
    post_has_real_voice: bool,
) -> Tuple[bool, str]:
    """评论区「非保险」拦截护栏。

    当主帖本身不是保险线索（既无真实保险求购声音、保险类型也不是明确险种），
    且评论侧模型把保险类型判为「非保险 / 未明确」时，即使评论模型输出
    has_real_customer_inquiry=true，也不能晋升为 real=1。

    根因案例：派生词「家电雷击理赔」误召回《英国留学集运避雷贴》（命中「大件家电」），
    模型已判 insurance_type=未明确、评论属「非保险类真实消费者需求」（求集运服务），
    但旧逻辑仅凭 comment_has_real_voice 就放行了线索并发出邮件。
    保留真正的保险线索：主帖有保险求购声音，或评论侧给出明确险种时不拦截。
    """
    post_ins = normalize_insurance_type(post_llm_ins_raw)
    comm_ins = normalize_insurance_type(comm_llm_ins_raw)
    # 只有模型「显式」判为非保险/未明确才可能是拦截对象；空值(模型未返回该字段)不拦截，
    # 避免误伤旧响应格式与未带保险类型字段的真实评论线索。
    comm_non_ins = comm_ins in ("非保险", "未明确")
    # 主帖必须是非保险语境：无保险求购声音，且保险类型也不是明确险种
    post_non_ins = (not post_has_real_voice) and post_ins in ("非保险", "未明确", "")
    if comm_non_ins and post_non_ins:
        return True, f"主帖非保险且评论判为{comm_ins}，阻断评论晋升为真实线索"
    return False, ""


def format_insurance_type_label(
    insurance_type: Any,
    has_real_user_voice: Any = 1,
) -> str:
    """Format stored `insurance_type` for UI, email, and Excel display (blank unless real user voice == 1)."""
    if has_real_user_voice not in (1, "1", True):
        return "-"
    txt = str(insurance_type or "").strip()
    return txt or "-"


def infer_insurance_types_from_text(text: str) -> List[str]:
    """Deterministically detect specific insurance categories mentioned in Chinese text."""
    cleaned = _clean_topic_tags(str(text or "")).lower()
    if not cleaned.strip():
        return []
    work_text = cleaned
    hits: List[str] = []
    for canonical, keywords, strip_tokens in _INSURANCE_TEXT_RULES:
        if any(kw.lower() in work_text for kw in keywords):
            if canonical not in hits:
                hits.append(canonical)
            for tok in strip_tokens:
                work_text = work_text.replace(tok.lower(), " ")
    # Order stably according to INSURANCE_TYPES
    order_map = {name: i for i, name in enumerate(INSURANCE_TYPES)}
    return sorted(hits, key=lambda name: order_map.get(name, 999))


def _resolve_scope_insurance_types(
    rule_types: List[str],
    llm_type: str,
) -> List[str]:
    """Merge rule-based hits with an LLM enum verdict while suppressing parent/child double-counts."""
    merged = list(rule_types)
    if llm_type not in INSURANCE_TYPES or llm_type in merged:
        return merged
    # When explicit rule already matched a more specific subclass (e.g. 百万医疗 -> 医疗险,
    # 增额终身寿 -> 投资保险), do not append confused sibling (健康险 or 寿险) alongside it.
    if llm_type == "健康险" and "医疗险" in merged:
        return merged
    if llm_type == "医疗险" and "健康险" in merged:
        return merged
    if llm_type == "寿险" and "投资保险" in merged:
        return merged
    merged.append(llm_type)
    return merged


def resolve_combined_insurance_type(
    post_text: str = "",
    comment_text: str = "",
    post_llm_raw: str = "",
    comment_llm_raw: str = "",
    comment_has_real_voice: bool = False,
    source_keyword: str = "",
    post_has_real_voice: Optional[bool] = None,
) -> str:
    """Resolve final canonical insurance type(s) across verified real-voice post/comment sources."""
    # Gate: notes without any real user voice do not receive an insurance-type badge
    if post_has_real_voice is False and not comment_has_real_voice:
        return ""

    post_rule_types = infer_insurance_types_from_text(post_text)
    post_llm_type = normalize_insurance_type(post_llm_raw)
    post_types = _resolve_scope_insurance_types(post_rule_types, post_llm_type)

    comm_rule_types = infer_insurance_types_from_text(comment_text)
    comm_llm_type = normalize_insurance_type(comment_llm_raw)

    if post_has_real_voice is True and not comment_has_real_voice:
        # Only post holds real buyer voice -> do not mix unverified comments
        active_set = set(post_types)
    elif post_has_real_voice is False and comment_has_real_voice:
        # Only comment section holds real buyer voice (e.g. under sales post):
        # prioritize the real buyers' comments, falling back to post topic only if comments didn't name a type
        comm_types = _resolve_scope_insurance_types(comm_rule_types, comm_llm_type)
        if comm_types:
            active_set = set(comm_types)
        elif comm_llm_type == "非保险" and not comm_rule_types:
            active_set = set()
        else:
            active_set = set(post_types)
    else:
        # Both post & comments hold real voices (or direct helper invocation with post_has_real_voice=None)
        if comment_has_real_voice or not post_types:
            comm_types = _resolve_scope_insurance_types(comm_rule_types, comm_llm_type)
        else:
            comm_types = []
        active_set = set(post_types) | set(comm_types)

    if active_set:
        ordered = [t for t in INSURANCE_TYPES if t in active_set]
        return "、".join(ordered)

    # Fallback: check source_keyword ONLY if active voice scope mentions insurance and wasn't non-insurance
    if post_has_real_voice is False and comment_has_real_voice:
        # For comment-only voices, look at comment text first, then post context if needed
        voice_text = comment_text if comment_text.strip() else post_text
        has_voice_ins_signal = any(sig in _clean_topic_tags(f"{voice_text}\n{post_text}").lower() for sig in _EXPLICIT_INSURANCE_SIGNAL_WORDS)
        if comm_llm_type == "非保险" and not has_voice_ins_signal:
            return "非保险"
        has_ins_signal = has_voice_ins_signal
    else:
        all_text_lower = _clean_topic_tags(f"{post_text}\n{comment_text}").lower()
        has_ins_signal = any(sig in all_text_lower for sig in _EXPLICIT_INSURANCE_SIGNAL_WORDS)
        if post_llm_type == "非保险" and not has_ins_signal and not post_rule_types and not comm_rule_types:
            return "非保险"

    if has_ins_signal and source_keyword:
        kw_hits = infer_insurance_types_from_text(source_keyword)
        if len(kw_hits) == 1:
            return kw_hits[0]

    if post_llm_type == "未明确" or comm_llm_type == "未明确" or has_ins_signal:
        return "未明确"
    return "非保险"


def is_creator_insurance_cache_valid(
    flag: Any,
    checked_ts: Any,
    now_ms: Optional[int] = None,
) -> bool:
    """Check whether cached creator insurance verdict is within TTL."""
    try:
        status_int = int(flag)
        ts_val = int(checked_ts or 0)
    except (TypeError, ValueError):
        return False
    if status_int not in (0, 1) or ts_val <= 0:
        return False
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if ts_val < 100000000000:
        ts_val *= 1000
    ttl = INSURANCE_CACHE_TTL_SALES_MS if status_int == 1 else INSURANCE_CACHE_TTL_NON_SALES_MS
    return (current_ms - ts_val) < ttl


# 强求购信号：命中即认为"作者可能是被误伤的真实买家"，进入人工复核池
STRONG_BUYER_INTENT_SIGNALS: Tuple[str, ...] = (
    "求推荐", "求介绍", "求靠谱", "求链接", "求助", "找经纪人", "怎么买", "如何买", "该买", "选哪",
    "哪家好", "哪家便宜", "能不能买", "可以买吗", "想给", "想为", "给自己买", "给孩子买",
    "给父母买", "求问", "蹲一个", "同求", "怎么选", "买哪个", "要不要买", "值不值",
    "拼团", "一起的", "有人拼",
)


def _match_strong_buyer_signal(*texts: Any) -> str:
    """返回首个命中的强求购信号词，未命中返回空串。"""
    joined = " ".join(str(t or "") for t in texts)
    if not joined.strip():
        return ""
    for kw in STRONG_BUYER_INTENT_SIGNALS:
        if kw in joined:
            return kw
    return ""


def _record_review_candidate(
    db_path: Any,
    note: Dict[str, Any],
    author_reason: str,
    buyer_signal: str,
) -> None:
    """把疑似误伤笔记写入复核池（note_id 唯一，重复采集不重复入池）。"""
    try:
        conn = sqlite3.connect(str(db_path))
        now_ms = int(time.time() * 1000)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS monitor_review_note (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id VARCHAR(255) UNIQUE,
                user_id VARCHAR(255) DEFAULT '',
                nickname TEXT DEFAULT '',
                title TEXT DEFAULT '',
                desc TEXT DEFAULT '',
                source_keyword TEXT DEFAULT '',
                buyer_signal VARCHAR(64) DEFAULT '',
                author_reason TEXT DEFAULT '',
                status VARCHAR(16) DEFAULT 'pending',
                review_note TEXT DEFAULT '',
                detected_ts BIGINT DEFAULT 0,
                reviewed_ts BIGINT DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO monitor_review_note
                (note_id, user_id, nickname, title, desc, source_keyword,
                 buyer_signal, author_reason, status, detected_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                str(note.get("note_id") or ""),
                str(note.get("user_id") or ""),
                str(note.get("nickname") or ""),
                str(note.get("title") or "")[:120],
                str(note.get("desc") or "")[:500],
                str(note.get("source_keyword") or ""),
                str(buyer_signal or "")[:64],
                str(author_reason or "")[:200],
                now_ms,
            ),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def match_obvious_insurance_sales_profile(nickname: str = "", bio_desc: str = "") -> Tuple[bool, str]:
    """Zero-token deterministic rule for unmistakable insurance practitioners in nickname/bio.

    仅 hard 级词命中才返回 True；weak 级疑似信号交由作者模型裁决（见 classify_sales_keyword_hit）。
    """
    level, kw = classify_sales_keyword_hit(nickname=nickname, bio_desc=bio_desc)
    if level == "hard":
        return True, f"昵称/主页简介包含明确保险从业特征词「{kw}」"
    return False, ""


_ADVISOR_BIO_INSURANCE_RE = re.compile(
    r"(保险知识|保险科普|保险规划|保单规划|保障规划|保险咨询|保险方案|保险顾问|保险经纪|保险代理)"
)
_ADVISOR_BIO_PLANNING_RE = re.compile(
    r"(life\s*planning|life\s*planner|保险规划|保单规划|保障规划|保险咨询|保险方案|财务规划|理财规划|家庭保障|风险管理|规划)",
    re.I,
)
_INSURANCE_TITLE_SIGNAL_RE = re.compile(
    r"(保险|医疗险|重疾险|意外险|旅游险|旅行险|宠物险|车险|寿险|年金|储蓄险|医疗卡|保单|投保|核保|理赔|保费|保额|保障)"
)
_OBVIOUS_MARKETING_CTA_RE = re.compile(
    r"(?:留言|评论区|私信|扣\s*1|滴滴|发我|告诉我|加我)[^\n。！？]{0,40}"
    r"(?:帮你算|帮你看|帮你选|帮你配|帮你做|给方案|发方案|出方案|报价|测算|定制|领取)"
    r"|(?:想知道|想了解)[^\n。！？]{0,24}(?:多少钱|怎么买|怎么选)[^\n。！？]{0,30}"
    r"(?:留言|私信|评论)[^\n。！？]{0,30}(?:帮你|给|领)"
)
_OBVIOUS_MARKETING_PRODUCT_RE = re.compile(
    r"(旅游险|旅行险|医疗险|重疾险|意外险|宠物险|车险|寿险|年金险|储蓄险|家财险|百万医疗|学平险|惠民保|保险)"
)
_OBVIOUS_MARKETING_PRICE_RE = re.compile(
    r"(?:计划\s*[A-D一二三四]|保费|保额|多少钱|RM\s*\d+|¥\s*\d+|\d+\s*元(?:起|/年)?|每年[^\n]{0,12}\d+)",
    re.I,
)
_OBVIOUS_MARKETING_BROCHURE_RE = re.compile(
    r"(保障|赔付|理赔|投保|核保|免赔|既往症|条款与条件|保单合同|航班延误|行李延误|海外医疗|紧急医疗|医疗卡|买了保险|别再乱买|怎么选|怎么买|避坑|测评|攻略|必看|投保前)"
)
_OBVIOUS_MARKETING_DISCLAIMER_RE = re.compile(
    r"(须符合条款|条款与条件|详情以保单|以保单合同为准|具体以合同|投保前请|免责声明)"
)
_OBVIOUS_MARKETING_PRACTITIONER_RE = re.compile(
    r"(?:(?:我)?(?:做|干|从事|专做|经手).{0,10}(?:少儿|儿童|商业)?(?:理赔|核保|保险)(?:这么多年|多年|好几年|\d+\s*年)"
    r"|我经手的.{0,12}(?:理赔|保单|客户)"
    r"|(?:新手|宝妈|宝爸|父母).{0,6}直接抄作业)"
)
_EXPERIENCE_NON_RECOMMEND_RE = re.compile(
    r"(?:不是产品推荐|并非产品推荐|不是推荐|并非推荐|不代表适合每|不构成投保建议|只分享我的实际配置|仅分享个人配置|在我经纪人的|我的保险经纪人)"
)


def _should_downgrade_experience_recommend(title: Any, desc: Any, post_reason: str = "") -> Tuple[bool, str]:
    """当主帖被误判为「经验推荐」但含“非产品推荐”自白、已绑定经纪人致谢或无推荐依据时，退回已购分享。"""
    text = f"{title or ''}\n{desc or ''}"
    # 若正文同时有强求购意图（真买家自己也在问怎么买/求推荐），则不降级
    if _match_strong_buyer_signal(title, desc):
        return False, ""
    m_disc = _EXPERIENCE_NON_RECOMMEND_RE.search(text)
    if m_disc:
        return True, f"含非推荐/已有经纪人自述「{m_disc.group(0)}」，归为已购分享"
    reason = str(post_reason or "")
    if reason and ("无提问" in reason or "无推荐" in reason) and not ("推荐" in reason.replace("无推荐", "")):
        return True, "AI总结明确无提问与推荐动作，归为已购分享"
    return False, ""


def match_insurance_advisor_profile(
    nickname: str = "",
    bio_desc: str = "",
    recent_titles: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """Zero-token rule: bio positions as insurance planning/knowledge + multiple insurance titles.

    用于覆盖「生活号里夹带几篇保险内容」的保险规划/获客号：只要简介同时具备保险专业定位
    与规划/服务定位，且近期作品中有 >=2 篇涉及保险/保障内容，即可直接判为销售，不再要求
    保险作品占比达到 70%。
    """
    bio = _clean_topic_tags(str(bio_desc or ""))
    if not bio:
        return False, ""
    if not (_ADVISOR_BIO_INSURANCE_RE.search(bio) and _ADVISOR_BIO_PLANNING_RE.search(bio)):
        return False, ""
    titles = [str(t or "").strip() for t in (recent_titles or []) if str(t or "").strip()]
    hit_titles = [t for t in titles if _INSURANCE_TITLE_SIGNAL_RE.search(t)]
    if len(hit_titles) >= 2:
        return True, f"简介含保险专业/规划定位且近期 {len(hit_titles)} 篇作品涉及保险内容"
    return False, ""


def detect_obvious_insurance_marketing_note(title: Any, desc: Any) -> Tuple[bool, str]:
    """Zero-token rule: catch product-brochure/quote-table posts with lead-gen CTA.

    重点拦截「保险产品册拆解 + 报价/保障表 + 留言/私信帮你算」这类销售帖，避免模型把
    它们误判为真实用户的「经验推荐」。普通消费者询价（如“旅游险多少钱？求推荐”）不会命中。
    """
    text = f"{title or ''}\n{desc or ''}"
    if not text.strip():
        return False, ""
    if not _OBVIOUS_MARKETING_PRODUCT_RE.search(text):
        return False, ""
    cta = _OBVIOUS_MARKETING_CTA_RE.search(text)
    price = _OBVIOUS_MARKETING_PRICE_RE.search(text)
    brochure_hits = sorted({m.group(0) for m in _OBVIOUS_MARKETING_BROCHURE_RE.finditer(text)})
    disclaimer = _OBVIOUS_MARKETING_DISCLAIMER_RE.search(text)
    if cta and (price or len(brochure_hits) >= 2):
        return True, f"含转化引导「{cta.group(0)[:24]}」+ 产品/保障拆解"
    prac = _OBVIOUS_MARKETING_PRACTITIONER_RE.search(text)
    if prac and len(brochure_hits) >= 1:
        return True, f"含从业者理赔/配置教学口吻「{prac.group(0)[:24]}」"
    if disclaimer and price and len(brochure_hits) >= 3:
        return True, "产品报价/保障拆解 + 条款免责声明（产品册式营销）"
    return False, ""


def is_obvious_sales_or_peer_comment(
    nickname: str = "",
    content: str = "",
    user_id: str = "",
    sales_user_ids: Optional[set] = None,
) -> Tuple[bool, str]:
    """Deterministic filter excluding obvious sales practitioners & peer pitches in comments."""
    uid = str(user_id or "").strip()
    if uid and sales_user_ids and uid in sales_user_ids:
        return True, "评论者命中历史保险销售库"
    hit_nick, nick_reason = match_obvious_insurance_sales_profile(nickname=nickname)
    if hit_nick:
        return True, f"评论者昵称命中销售特征({nick_reason})"
    nick_lower = (nickname or "").strip().lower()
    if nick_lower:
        for kw in OBVIOUS_COMMENTER_ONLY_NICK_KEYWORDS:
            if kw.lower() in nick_lower:
                return True, f"评论者昵称包含从业特征词「{kw}」"
    content_lower = _clean_topic_tags(str(content or "")).lower()
    if content_lower:
        for kw in OBVIOUS_SALES_COMMENT_KEYWORDS:
            if kw.lower() in content_lower:
                return True, f"评论内容包含从业/引流特征「{kw}」"
    return False, ""


def has_insurance_homepage_signal(
    nickname: str = "",
    bio_desc: str = "",
    recent_titles: Optional[List[str]] = None,
) -> bool:
    """Check whether creator nickname, homepage bio, or recent titles contain any insurance signal."""
    parts = [nickname or "", bio_desc or ""]
    if recent_titles:
        parts.extend(str(t or "") for t in recent_titles)
    joined_lower = " ".join(parts).lower()
    if not joined_lower.strip():
        return False
    return any(sig.lower() in joined_lower for sig in INSURANCE_SIGNAL_KEYWORDS)


def _parse_ts_ms_and_str(ts_raw: Any) -> Tuple[int, str]:
    """Normalize epoch seconds/ms or datetime strings into `(epoch_ms, 'YYYY-MM-DD HH:MM')`."""
    if ts_raw in (None, "", 0, "0", "-"):
        return 0, ""
    if isinstance(ts_raw, (int, float)):
        val = int(ts_raw)
        if val <= 0:
            return 0, ""
        ms = val if val > 100000000000 else val * 1000
        try:
            return ms, datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return ms, ""
    s = str(ts_raw).strip()
    if not s or s == "-":
        return 0, ""
    try:
        val = int(float(s))
        if val <= 0:
            return 0, ""
        ms = val if val > 100000000000 else val * 1000
        return ms, datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return int(dt.timestamp() * 1000), dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return 0, s[:16]


def build_real_user_voice_times_text(
    post_has_real_voice: bool,
    post_ts_raw: Any,
    comment_entries: Optional[List[Dict[str, Any]]] = None,
    max_lines: int = 6,
) -> Tuple[str, int]:
    """Build multi-line newest-first voice timestamps string and latest epoch ms."""
    events: List[Tuple[int, str, str]] = []
    if post_has_real_voice:
        p_ms, p_str = _parse_ts_ms_and_str(post_ts_raw)
        events.append((p_ms, "[主帖]", p_str or "未知时间"))

    for entry in comment_entries or []:
        c_ms, c_str = _parse_ts_ms_and_str(entry.get("ts_ms") or entry.get("create_time") or entry.get("time_str"))
        nick = " ".join(str(entry.get("nickname") or "客户").split()).strip() or "客户"
        if len(nick) > 10:
            nick = nick[:10] + "…"
        events.append((c_ms, f"[评论·{nick}]", c_str or "未知时间"))

    if not events:
        return "", 0

    events.sort(key=lambda item: item[0], reverse=True)
    seen_pairs = set()
    lines: List[str] = []
    latest_ms = events[0][0]
    for ev_ms, ev_lbl, ev_time in events:
        pair = (ev_lbl, ev_time)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        lines.append(f"{ev_lbl} {ev_time}")

    if len(lines) > max_lines:
        extra = len(lines) - max_lines
        lines = lines[:max_lines] + [f"…其余 {extra} 条真实客户留言"]
    return "\n".join(lines), latest_ms


def _parse_comment_bracket_meta(raw_meta: str) -> Tuple[int, str, str]:
    """Parse `[time | IP:loc]` bracket header into `(ts_ms, time_str, ip_location)`."""
    meta = (raw_meta or "").strip()
    if not meta:
        return 0, "", ""
    time_part = ""
    ip_loc = ""
    for chunk in re.split(r"\s*[|｜·]\s*", meta):
        part = chunk.strip()
        if not part:
            continue
        if re.match(r"^ip[:：]\s*", part, flags=re.IGNORECASE):
            ip_loc = re.sub(r"^ip[:：]\s*", "", part, flags=re.IGNORECASE).strip()
        elif not time_part:
            time_part = part
    ts_ms, time_str = _parse_ts_ms_and_str(time_part)
    return ts_ms, time_str, ip_loc


def _normalize_comment_record(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a commenter entry into `{username, ip_location, time, ts_ms, content}`."""
    c_ms, c_str = _parse_ts_ms_and_str(
        entry.get("ts_ms") or entry.get("create_time") or entry.get("time_str") or entry.get("time")
    )
    username = " ".join(str(entry.get("username") or entry.get("nickname") or "匿名用户").split()).strip() or "匿名用户"
    ip_loc = " ".join(str(entry.get("ip_location") or "").split()).strip() or "未知"
    content = " ".join(str(entry.get("content") or "").split()).strip()
    if len(content) > 300:
        content = content[:300] + "…"
    return {
        "username": username,
        "ip_location": ip_loc,
        "time": c_str or "未知时间",
        "ts_ms": c_ms,
        "content": content,
    }


def build_real_user_voice_comments_list(
    comment_entries: Optional[List[Dict[str, Any]]] = None,
    max_items: int = 6,
    sales_user_ids: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """Build newest-first, deduplicated structured real-customer comment objects (excluding sales/peers)."""
    normalized: List[Dict[str, Any]] = []
    for entry in comment_entries or []:
        rec = _normalize_comment_record(entry)
        if not rec["content"]:
            continue
        is_sales, _ = is_obvious_sales_or_peer_comment(
            nickname=rec["username"],
            content=rec["content"],
            user_id=str(entry.get("user_id") or ""),
            sales_user_ids=sales_user_ids,
        )
        if is_sales:
            continue
        normalized.append(rec)

    if not normalized:
        return []

    normalized.sort(key=lambda item: int(item.get("ts_ms") or 0), reverse=True)
    seen = set()
    result: List[Dict[str, Any]] = []
    for rec in normalized:
        key = (rec["username"].lower(), rec["time"], rec["content"])
        if key in seen:
            continue
        seen.add(key)
        result.append(rec)
        if len(result) >= max_items:
            break
    return result


def parse_real_user_voice_comments(raw_val: Any) -> List[Dict[str, Any]]:
    """Parse stored JSON/list `real_user_voice_comments` into normalized comment dicts."""
    if not raw_val:
        return []
    items: Any = raw_val
    if isinstance(raw_val, str):
        txt = raw_val.strip()
        if not txt or txt == "-":
            return []
        try:
            items = json.loads(txt)
        except Exception:
            return []
    if not isinstance(items, list):
        return []
    return build_real_user_voice_comments_list(
        [item for item in items if isinstance(item, dict)],
        max_items=10,
    )


def format_voice_comments_plain_text(comments_list: Optional[List[Dict[str, Any]]]) -> str:
    """Render structured real-customer comments as readable multi-line plain text."""
    lines: List[str] = []
    for c in comments_list or []:
        username = c.get("username") or "匿名用户"
        ip_loc = c.get("ip_location") or "未知"
        t_str = c.get("time") or "未知时间"
        content = c.get("content") or ""
        if content:
            lines.append(f"[{t_str} | IP:{ip_loc}] {username}: {content}")
    return "\n".join(lines)


BATCH_THEME_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"theme": {"type": "string"}},
    "required": ["theme"],
}

_BATCH_THEME_SYSTEM_PROMPT = (
    "你是保险线索运营助手。请根据下面这批小红书笔记的标题，归纳一个最贴切的保障主题。\n"
    "重要：必须以笔记标题本身的内容为准；搜索关键词只是检索用的词，可能与正文主题不一致，"
    "如果两者冲突，完全忽略关键词。\n"
    "要求：\n"
    "1. 输出 2~8 个汉字，必须是具体保障品类或场景（例如：宠物险、车险、百万医疗、养老保险、家庭财产险、少儿意外险）。\n"
    "2. 不要输出“保险”“保障”这类泛词；不要带标点、空格或引号。\n"
    "3. 如果内容杂乱无法归纳，选覆盖笔记最多的那个主题。\n"
    "只输出 JSON。"
)


async def infer_batch_theme(
    new_notes: Optional[List[Dict[str, Any]]],
    keyword: str = "",
    model: str = DEFAULT_AI_MODEL,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    base_url: str = "",
    timeout_seconds: float = 60.0,
    api_key: str = "",
    provider: str = "",
    models: Optional[List[str]] = None,
) -> str:
    """用本地模型给“一整批”线索归纳一个短主题（邮件标题后缀），失败时返回空串由调用方回退关键词。

    设计上每批只调用一次；调用方负责按批次签名缓存，避免同一批重复请求。
    """
    notes = [n for n in (new_notes or []) if isinstance(n, dict)]
    if not notes:
        return ""
    import httpx

    lines = []
    for i, n in enumerate(notes[:8], 1):
        title = " ".join(str(n.get("title") or "").split()).strip()
        desc = " ".join(str(n.get("desc") or "").split()).strip()
        snippet = (title + " " + desc)[:60] if title else desc[:60]
        if snippet:
            lines.append(f"{i}. {snippet}")
    if not lines:
        return ""
    keyword_text = str(keyword or "").strip()
    user_prompt = (
        "笔记标题如下：\n" + "\n".join(lines) + "\n"
        + (
            f"（附：这些笔记是通过搜索词“{keyword_text}”召回的，仅供背景参考，"
            "若与标题主题不符请忽略该词）"
            if keyword_text else ""
        )
    )
    tagger = LocalOllamaTagger(
        model=model,
        base_url=base_url,
        keep_alive=keep_alive,
        api_key=api_key,
        provider=provider,
        models=models,
    )
    await _attach_default_fallbacks(tagger)
    is_loopback = tagger.is_loopback
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds, trust_env=not is_loopback) as client:
            result = await tagger._chat_json(
                client,
                _BATCH_THEME_SYSTEM_PROMPT,
                user_prompt,
                BATCH_THEME_SCHEMA,
                max_predict=32,
                call_label="批次主题",
            )
    except Exception as exc:  # 模型不可用/超时 -> 静默回退关键词
        utils.logger.warning(f"[BatchTheme] 主题归纳失败，回退关键词: {exc}")
        return ""
    raw_theme = str((result or {}).get("theme") or "").replace("\"", "").replace("'", "")
    theme = " ".join(raw_theme.split())
    if not theme or len(theme) > 12:
        return ""
    return theme


def _comment_match_key(item: Dict[str, Any]) -> Tuple[str, str]:
    """昵称 + 正文前 32 字的归一化键，用于跨列表匹配同一条评论。"""
    nick = str(item.get("username") or item.get("nickname") or "").strip().lower()
    body = " ".join(str(item.get("content") or "").split())[:32]
    return nick, body


def resolve_note_all_comments_list(
    note: Dict[str, Any],
    db_path: Optional[Path] = None,
    max_items: int = 8,
) -> List[Dict[str, Any]]:
    """取该笔记下全部第三方评论（作者自回已剔除），并标记哪些属于真实客户线索。

    - is_voice=True：命中真实发声评论（非销售/非同行），邮件里用红字高亮
    - is_voice=False：普通评论，用蓝字
    排序：真实线索优先，其次按时间倒序。
    """
    note_id = str(note.get("note_id") or "")
    entries = _extract_third_party_comment_entries(
        note.get("comments") or "",
        note.get("nickname") or "",
        db_path=db_path,
        note_id=note_id,
        author_user_id=str(note.get("user_id") or ""),
    )
    if not entries:
        return []
    voice_map = {
        _comment_match_key(v): v for v in resolve_note_voice_comments_list(note, db_path=db_path)
    }
    out: List[Dict[str, Any]] = []
    for e in entries:
        rec = dict(e)
        key = _comment_match_key(rec)
        matched = voice_map.get(key)
        rec["is_voice"] = matched is not None
        if matched:
            # 原文解析可能拿不到 IP / 时间，用真实发声评论里的结构化字段补齐
            if not rec.get("ip_location"):
                rec["ip_location"] = matched.get("ip_location") or ""
            if not rec.get("ts_ms"):
                rec["ts_ms"] = matched.get("ts_ms") or 0
            if not rec.get("time_str"):
                rec["time_str"] = matched.get("time") or matched.get("time_str") or ""
        rec["username"] = rec.get("nickname") or rec.get("username") or "匿名用户"
        out.append(rec)
    out.sort(key=lambda r: (0 if r["is_voice"] else 1, -int(r.get("ts_ms") or 0)))
    return out[:max_items]


def resolve_note_voice_comments_list(
    note: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Resolve structured real-customer comments for email, Excel, and WebUI display."""
    raw_vc = note.get("real_user_voice_comments")
    has_explicit_stored = isinstance(raw_vc, list) or (
        isinstance(raw_vc, str) and raw_vc.strip().startswith("[")
    )
    if has_explicit_stored:
        return parse_real_user_voice_comments(raw_vc)

    try:
        has_voice = int(note.get("has_real_user_voice", -1))
    except (TypeError, ValueError):
        has_voice = 1 if bool(note.get("has_real_user_voice")) else -1

    loc = (note.get("real_user_voice_location") or "").strip()
    if has_voice == 1 and "评论" in loc:
        entries = _extract_third_party_comment_entries(
            note.get("comments") or "",
            note.get("nickname") or "",
            db_path=db_path,
            note_id=str(note.get("note_id") or ""),
            author_user_id=str(note.get("user_id") or ""),
        )
        filtered_entries = [
            e for e in entries
            if not is_obvious_sales_or_peer_comment(
                nickname=e.get("nickname") or "",
                content=e.get("content") or "",
                user_id=str(e.get("user_id") or ""),
            )[0]
        ]
        return build_real_user_voice_comments_list(filtered_entries)
    return []


def resolve_note_voice_times_display(note: Dict[str, Any]) -> str:
    """Resolve displayable multi-line customer voice timestamps for email/UI/Excel."""
    stored = (note.get("real_user_voice_times") or "").strip()
    if stored:
        raw_vc = note.get("real_user_voice_comments")
        filtered_out_nicks: set = set()
        raw_items: Any = None
        if isinstance(raw_vc, list):
            raw_items = raw_vc
        elif isinstance(raw_vc, str) and raw_vc.strip().startswith("["):
            try:
                parsed = json.loads(raw_vc.strip())
                if isinstance(parsed, list):
                    raw_items = parsed
            except Exception:
                raw_items = None
        if raw_items is not None:
            raw_nicks = {
                " ".join(str(it.get("username") or it.get("nickname") or "").split()).strip().lower()
                for it in raw_items
                if isinstance(it, dict) and str(it.get("content") or "").strip()
            }
            clean_nicks = {
                str(c.get("username") or "").strip().lower()
                for c in parse_real_user_voice_comments(raw_items)
            }
            filtered_out_nicks = {n for n in raw_nicks if n and n not in clean_nicks}

        clean_lines: List[str] = []
        has_kept_comment_line = False
        for ln in stored.splitlines():
            s = ln.strip()
            if not s:
                continue
            m = re.match(r"^\[评论·([^\]]+)\]", s)
            if m:
                nick_raw = m.group(1)
                nick_norm = " ".join(nick_raw.split()).strip().lower()
                if nick_norm in filtered_out_nicks:
                    continue
                is_sales, _ = match_obvious_insurance_sales_profile(nickname=nick_raw)
                if is_sales:
                    continue
                has_kept_comment_line = True
            elif s.startswith("…其余") and filtered_out_nicks and not has_kept_comment_line:
                continue
            clean_lines.append(s)
        return "\n".join(clean_lines)

    try:
        creator_ins = int(note.get("creator_is_insurance_sales", -1))
    except (TypeError, ValueError):
        creator_ins = -1

    try:
        has_voice = int(note.get("has_real_user_voice", -1))
    except (TypeError, ValueError):
        has_voice = 1 if bool(note.get("has_real_user_voice")) else -1

    loc = (note.get("real_user_voice_location") or "").strip()
    post_ts_raw = note.get("create_time") or note.get("time")

    if has_voice == 1:
        post_real = (not creator_ins == 1) and (loc in ("帖子", "帖子和评论区", ""))
        comm_entries: List[Dict[str, Any]] = []
        if "评论" in loc:
            raw_entries = _extract_third_party_comment_entries(
                note.get("comments") or "",
                note.get("nickname") or "",
            )
            comm_entries = [
                e for e in raw_entries
                if not is_obvious_sales_or_peer_comment(
                    nickname=e.get("nickname") or "",
                    content=e.get("content") or "",
                    user_id=str(e.get("user_id") or ""),
                )[0]
            ]
        txt, _ = build_real_user_voice_times_text(post_real, post_ts_raw, comm_entries)
        return txt

    if has_voice == -1 and creator_ins != 1 and (note.get("quality_tag") == "real_user"):
        txt, _ = build_real_user_voice_times_text(True, post_ts_raw, None)
        return txt

    return ""


def _extract_latest_voice_ts_from_note(note: Dict[str, Any]) -> int:
    """Extract newest timestamp (ms) from real-customer voices (max of post & comments when both are real)."""
    best_ms = 0
    resolved = resolve_note_voice_times_display(note)
    for line in resolved.splitlines():
        m = re.search(r"(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)", line)
        if m:
            parsed_ms, _ = _parse_ts_ms_and_str(m.group(1))
            if parsed_ms > best_ms:
                best_ms = parsed_ms

    for vc in resolve_note_voice_comments_list(note):
        try:
            c_ms = int(vc.get("ts_ms") or 0)
        except (TypeError, ValueError):
            c_ms = 0
        if c_ms > best_ms:
            best_ms = c_ms

    try:
        creator_ins = int(note.get("creator_is_insurance_sales", -1))
    except (TypeError, ValueError):
        creator_ins = -1
    try:
        has_voice = int(note.get("has_real_user_voice", -1))
    except (TypeError, ValueError):
        has_voice = 1 if bool(note.get("has_real_user_voice")) else -1

    loc = (note.get("real_user_voice_location") or "").strip()
    q_tag = (note.get("quality_tag") or "normal").strip()
    post_is_real = (
        "[主帖]" in resolved
        or (has_voice == 1 and creator_ins != 1 and loc in ("帖子", "帖子和评论区", ""))
        or (has_voice == -1 and creator_ins != 1 and q_tag == "real_user")
    )
    if post_is_real or has_voice != 1 or best_ms == 0:
        p_ms, _ = _parse_ts_ms_and_str(note.get("create_time") or note.get("time"))
        if p_ms > best_ms:
            best_ms = p_ms
    return best_ms


def is_real_user_voice_note(note: Dict[str, Any]) -> bool:
    """Return True if note contains verified real-user voice (or unverified rule-based real_user non-marketing)."""
    n = note or {}
    try:
        creator_ins = int(n.get("creator_is_insurance_sales", -1))
    except (TypeError, ValueError):
        creator_ins = -1

    has_voice_raw = n.get("has_real_user_voice", -1)
    try:
        has_voice = int(has_voice_raw)
    except (TypeError, ValueError):
        has_voice = 1 if bool(has_voice_raw) else -1

    ai_mkt_raw = n.get("ai_is_marketing", -1)
    try:
        ai_mkt = int(ai_mkt_raw)
    except (TypeError, ValueError):
        ai_mkt = 1 if bool(ai_mkt_raw) else -1

    q_tag = (n.get("quality_tag") or "normal").strip()
    loc = (n.get("real_user_voice_location") or "").strip()
    # 作者已被判定/人工标记为保险销售时：主帖不算真实线索，但评论区仍可能有真实客户询价
    if creator_ins == 1:
        return has_voice == 1 and "评论" in loc
    is_marketing = (ai_mkt == 1) or (ai_mkt == -1 and q_tag == "peer_marketing")
    return (has_voice == 1) or (has_voice == -1 and q_tag == "real_user" and not is_marketing)


_DEAL_INTENT_STRONG_RE = re.compile(
    r"(明确求购|求购买|想买|要买|准备买|打算买|打算投保|准备投保|怎么买|如何买|哪里买|哪家买|"
    r"多少钱|什么价格|求报价|求链接|求推荐|求介绍|求靠谱|想配置|想给|想为|给自己买|给孩子买|"
    r"给父母买|给家人买|能买吗|可以买吗|能不能买|买哪个|怎么选|选哪|要不要买|值不值|"
    r"同求|蹲一个|拼团|一起买|有人拼|帮我看看|帮我选|求方案)"
)
_DEAL_INTENT_MODERATE_RE = re.compile(r"(咨询|问一下|了解|纠结|有推荐吗|有没有推荐|对比一下|比较一下)")
_DEAL_NEGATIVE_RE = re.compile(r"(不买了|不买保险|不买这个|退保吧|大家别买|后悔买|没有购买意向)")
_DEAL_REGION_RE = re.compile(
    r"(北京|上海|天津|重庆|河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|"
    r"湖北|湖南|广东|广西|海南|四川|贵州|云南|陕西|甘肃|青海|内蒙古|西藏|宁夏|新疆|"
    r"中国香港|中国澳门|中国台湾|香港|澳门|台湾)"
)
_DEAL_SPECIFICITY_RES = (
    re.compile(r"(\d{1,3}\s*(岁|周岁)|长辈|父母|爸妈|孩子|宝宝|家人|老人|夫妻)"),
    re.compile(r"(高血压|糖尿病|结节|甲状腺|乳腺|癌症|既往症|住院|手术|体检异常|健康告知)"),
    re.compile(r"(预算|万|块钱|保费|价格|报价|性价比|保额|百万医疗|重疾|车险|宠物险)"),
    re.compile(r"(新车|旧车|车主|房子|房贷|装修|养猫|养狗|宠物|公司|团队|家庭)"),
)


def _deal_int_text(*values: Any) -> str:
    return " ".join(" ".join(str(v or "").split()) for v in values).strip()


def _deal_region_from(*locations: Any) -> str:
    for raw in locations:
        txt = str(raw or "").strip()
        if not txt or txt in ("未知", "-", "中国"):
            continue
        matched = _DEAL_REGION_RE.search(txt)
        if matched:
            region = matched.group(0)
            if region == "香港":
                return "中国香港"
            if region == "澳门":
                return "中国澳门"
            if region == "台湾":
                return "中国台湾"
            return region
    return ""


def score_deal_opportunity(
    note: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """规则化评估保险成交机会，不额外调用模型。

    评分只在真实线索上计算，总分 0-100；MAX 需同时满足明确的地域、强求购意向与明确险种。
    """
    result: Dict[str, Any] = {
        "score": 0,
        "level": "none",
        "label": "",
        "reason": "非真实线索或未开启 AI 校验",
        "signals": {},
    }
    if not is_real_user_voice_note(note):
        return result

    try:
        creator_ins = int(note.get("creator_is_insurance_sales", -1))
    except (TypeError, ValueError):
        creator_ins = -1
    try:
        ai_marketing = int(note.get("ai_is_marketing", -1))
    except (TypeError, ValueError):
        ai_marketing = -1
    if creator_ins == 1 or ai_marketing == 1:
        result["reason"] = "作者为保险销售或内容被判营销"
        return result

    voice_comments = resolve_note_voice_comments_list(note, db_path=db_path)
    comment_texts = [c.get("content") or "" for c in voice_comments]
    comment_locations = [c.get("ip_location") or "" for c in voice_comments]
    voice_loc = str(note.get("real_user_voice_location") or "").strip()

    post_text = _deal_int_text(
        note.get("title"), note.get("desc"), note.get("ai_tag_reason"), note.get("quality_reason")
    )
    comment_text = _deal_int_text(*comment_texts, note.get("ai_tag_reason"))
    all_text = _deal_int_text(post_text, comment_text)

    intent_score = 0
    intent_reason = "未识别到明确购买意向"
    if _DEAL_NEGATIVE_RE.search(all_text):
        intent_reason = "存在明确否定购买信号"
    else:
        strong_hit = _DEAL_INTENT_STRONG_RE.search(all_text)
        moderate_hit = _DEAL_INTENT_MODERATE_RE.search(all_text)
        post_strong = _DEAL_INTENT_STRONG_RE.search(post_text)
        comm_strong = _DEAL_INTENT_STRONG_RE.search(comment_text)
        if strong_hit:
            # 评论区里第三方真实买家的明确询价强于作者单方面表态
            intent_score = 35 if comm_strong else 30 if post_strong else 26
            matched = comm_strong or post_strong or strong_hit
            intent_reason = f"明确购买意向: {matched.group(0)}"
        elif moderate_hit:
            intent_score = 14
            intent_reason = f"一般咨询意向: {moderate_hit.group(0)}"

    region = _deal_region_from(note.get("ip_location"), *comment_locations)
    region_score = 15 if region else 0
    region_reason = f"IP地域明确: {region}" if region else "IP地域不明确"

    ins_type = str(note.get("insurance_type") or "").strip()
    ins_hits = infer_insurance_types_from_text(all_text)
    insurance_score = 10 if (ins_type and ins_type not in ("非保险", "未明确", "-")) or ins_hits else 0
    insurance_reason = (
        f"险种明确: {ins_type or '、'.join(ins_hits[:2])}"
        if insurance_score else "险种不明确"
    )

    if "帖子和评论区" in voice_loc:
        voice_score, voice_reason = 10, "真实声音: 主帖和评论区"
    elif "评论区" in voice_loc:
        voice_score, voice_reason = 10, "真实声音: 评论区"
    elif "帖子" in voice_loc or voice_loc == "":
        voice_score, voice_reason = 8, "真实声音: 主帖"
    else:
        voice_score, voice_reason = 0, "真实声音位置不明确"

    affluence = 0
    for value in (note.get("affluence_score"),) + tuple(
        c.get("affluence_score") for c in (note.get("comment_affluence") or [])
        if isinstance(c, dict)
    ):
        try:
            affluence = max(affluence, int(value or 0))
        except (TypeError, ValueError):
            continue
    if affluence >= 80:
        aff_score, aff_reason = 15, f"经济条件强: {affluence}"
    elif affluence >= 60:
        aff_score, aff_reason = 12, f"经济条件较强: {affluence}"
    elif affluence >= 40:
        aff_score, aff_reason = 8, f"经济条件中等: {affluence}"
    elif affluence >= 20:
        aff_score, aff_reason = 4, f"经济条件一般: {affluence}"
    else:
        aff_score, aff_reason = 0, "经济条件未评估"

    specificity = sum(1 for pattern in _DEAL_SPECIFICITY_RES if pattern.search(all_text))
    spec_score = min(10, specificity * 4)
    spec_reason = f"需求具体度: 命中{specificity}类细节" if specificity else "需求细节不足"

    ts_ms, _ = _parse_ts_ms_and_str(note.get("create_time") or note.get("time"))
    now_ms = int(time.time() * 1000)
    fresh_score = 3 if ts_ms and 0 <= now_ms - ts_ms <= 7 * 86400 * 1000 else 0
    fresh_reason = "信息较新(7天内)" if fresh_score else "信息时效一般"

    def _count_int(value: Any) -> int:
        txt = str(value or "0").strip().lower().replace(",", "")
        if "万" in txt:
            try:
                return int(float(txt.replace("万", "")) * 10000)
            except ValueError:
                return 0
        try:
            return int(float(txt))
        except ValueError:
            return 0

    engagement = max(
        _count_int(note.get("comment_count") or note.get("comments_count")),
        len(comment_texts),
    )
    engage_score = 2 if engagement >= 5 else 1 if engagement >= 2 else 0
    engage_reason = f"互动活跃: 评论{engagement}" if engage_score else "互动较少"

    score = min(100, intent_score + region_score + insurance_score + voice_score + aff_score + spec_score + fresh_score + engage_score)
    is_max = (
        score >= 70
        and intent_score >= 25
        and region_score > 0
        and insurance_score > 0
    )
    if is_max:
        level, label = "max", "成交机会 MAX"
    elif score >= 55:
        level, label = "high", f"成交机会 {score}"
    elif score >= 35:
        level, label = "medium", f"成交机会 {score}"
    else:
        level, label = "low", f"成交机会 {score}"

    reasons = [
        intent_reason, region_reason, insurance_reason, voice_reason,
        aff_reason, spec_reason, fresh_reason, engage_reason,
    ]
    reasons = [r for r in reasons if r and not r.startswith("未识别") and not r.startswith("IP地域不明确") and r != "互动较少"]
    return {
        "score": score,
        "level": level,
        "label": label,
        "reason": "；".join(reasons[:6]),
        "signals": {
            "intent": intent_score,
            "region": region_score,
            "insurance": insurance_score,
            "voice": voice_score,
            "affluence": aff_score,
            "specificity": spec_score,
            "freshness": fresh_score,
            "engagement": engage_score,
        },
    }


def sort_notes_by_real_user_voice(notes: List[Dict[str, Any]], ascending: bool = False) -> List[Dict[str, Any]]:
    """
    Sort notes strictly by:
      1) Real user voice presence first (real voice > neutral non-marketing > marketing/sales);
      2) Effective voice timestamp descending by default (max(post_ts, real_comment_ts)), or ascending when requested;
      3) Tie-breakers only when timestamps are equal or absent (both/post before sales comments).
    """

    def _sort_key(note: Dict[str, Any]) -> Tuple[int, int, int, int, int]:
        try:
            creator_ins = int(note.get("creator_is_insurance_sales", -1))
        except (TypeError, ValueError):
            creator_ins = -1

        ai_mkt_raw = note.get("ai_is_marketing", -1)
        try:
            ai_mkt = int(ai_mkt_raw)
        except (TypeError, ValueError):
            ai_mkt = 1 if bool(ai_mkt_raw) else -1

        q_tag = (note.get("quality_tag") or "normal").strip()
        is_marketing = (creator_ins == 1) or (ai_mkt == 1) or (ai_mkt == -1 and q_tag == "peer_marketing")
        loc = (note.get("real_user_voice_location") or "").strip()

        has_real_voice = is_real_user_voice_note(note)
        if has_real_voice:
            primary_group = 0
        elif is_marketing:
            primary_group = 2
        else:
            primary_group = 1

        voice_ts = _extract_latest_voice_ts_from_note(note)
        missing_ts_rank = 0 if voice_ts > 0 else 1
        freshness_key = voice_ts if ascending else -voice_ts

        # Tie-breaker when timestamps match or are unavailable
        if has_real_voice:
            tie_tier = 0 if (not is_marketing and loc in ("帖子", "帖子和评论区", "")) else 1
            if tie_tier == 0:
                tie_sub = 0 if loc == "帖子和评论区" else 1
            else:
                tie_sub = 1 if creator_ins == 1 else 0
        else:
            tie_tier = 0
            tie_sub = 1 if creator_ins == 1 else 0

        return (primary_group, missing_ts_rank, freshness_key, tie_tier, tie_sub)

    return sorted(notes, key=_sort_key)


def _run_cmd_text(args: List[str], timeout: float = 2.0) -> str:
    try:
        res = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return res.stdout or ""
    except Exception:
        return ""


def get_system_resource_snapshot() -> Dict[str, Any]:
    """
    Collect current system memory & swap telemetry without external dependencies.
    Supports macOS (vm_stat + sysctl vm.swapusage + ollama RSS) and Linux fallback.
    """
    snap: Dict[str, Any] = {
        "platform": sys.platform,
        "total_ram_mb": 0.0,
        "free_ram_mb": 0.0,
        "available_ram_mb": 0.0,
        "wired_mb": 0.0,
        "compressed_mb": 0.0,
        "swap_total_mb": 0.0,
        "swap_used_mb": 0.0,
        "swap_free_mb": 0.0,
        "swap_ins": 0,
        "swap_outs": 0,
        "ollama_rss_mb": 0.0,
        "python_rss_mb": 0.0,
        "pressure_level": "normal",
    }

    if sys.platform == "darwin":
        mem_raw = _run_cmd_text(["sysctl", "-n", "hw.memsize"]).strip()
        if mem_raw.isdigit():
            snap["total_ram_mb"] = round(int(mem_raw) / (1024 * 1024), 1)

        vm_out = _run_cmd_text(["vm_stat"])
        page_size = 16384
        m_ps = re.search(r"page size of (\d+) bytes", vm_out)
        if m_ps:
            page_size = int(m_ps.group(1))

        def _pages(label: str) -> int:
            m = re.search(rf"{re.escape(label)}:\s+(\d+)\.", vm_out)
            return int(m.group(1)) if m else 0

        pages_free = _pages("Pages free")
        pages_inactive = _pages("Pages inactive")
        pages_spec = _pages("Pages speculative")
        pages_purgeable = _pages("Pages purgeable")
        pages_wired = _pages("Pages wired down")
        pages_compressed = _pages("Pages occupied by compressor")

        mb_factor = page_size / (1024 * 1024)
        snap["free_ram_mb"] = round(pages_free * mb_factor, 1)
        snap["available_ram_mb"] = round((pages_free + pages_inactive + pages_spec + pages_purgeable) * mb_factor, 1)
        snap["wired_mb"] = round(pages_wired * mb_factor, 1)
        snap["compressed_mb"] = round(pages_compressed * mb_factor, 1)
        snap["swap_ins"] = _pages("Swapins")
        snap["swap_outs"] = _pages("Swapouts")

        swap_out = _run_cmd_text(["sysctl", "vm.swapusage"])
        m_tot = re.search(r"total\s*=\s*([\d.]+)([MG])", swap_out)
        m_used = re.search(r"used\s*=\s*([\d.]+)([MG])", swap_out)
        m_free = re.search(r"free\s*=\s*([\d.]+)([MG])", swap_out)

        def _to_mb(m) -> float:
            if not m:
                return 0.0
            val = float(m.group(1))
            return round(val * 1024.0 if m.group(2) == "G" else val, 1)

        snap["swap_total_mb"] = _to_mb(m_tot)
        snap["swap_used_mb"] = _to_mb(m_used)
        snap["swap_free_mb"] = _to_mb(m_free)

        ps_out = _run_cmd_text(["ps", "-ax", "-o", "pid=,rss=,comm="])
        my_pid = str(os.getpid())
        ollama_kb = 0
        py_kb = 0
        for line in ps_out.splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) < 3:
                continue
            pid_s, rss_s, comm = parts
            if not rss_s.isdigit():
                continue
            rss_val = int(rss_s)
            if pid_s == my_pid:
                py_kb = rss_val
            lower_c = comm.lower()
            if "llama-server" in lower_c or lower_c.endswith("/ollama") or lower_c == "ollama":
                ollama_kb += rss_val
        snap["ollama_rss_mb"] = round(ollama_kb / 1024.0, 1)
        snap["python_rss_mb"] = round(py_kb / 1024.0, 1)
    else:
        try:
            meminfo: Dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        nums = v.strip().split()
                        if nums and nums[0].isdigit():
                            meminfo[k] = int(nums[0])
            snap["total_ram_mb"] = round(meminfo.get("MemTotal", 0) / 1024.0, 1)
            snap["free_ram_mb"] = round(meminfo.get("MemFree", 0) / 1024.0, 1)
            snap["available_ram_mb"] = round(meminfo.get("MemAvailable", 0) / 1024.0, 1)
            swap_t = meminfo.get("SwapTotal", 0)
            swap_f = meminfo.get("SwapFree", 0)
            snap["swap_total_mb"] = round(swap_t / 1024.0, 1)
            snap["swap_free_mb"] = round(swap_f / 1024.0, 1)
            snap["swap_used_mb"] = round(max(0, swap_t - swap_f) / 1024.0, 1)
        except Exception:
            pass

    if snap["swap_used_mb"] >= 2048 or snap["available_ram_mb"] < 900:
        snap["pressure_level"] = "high_swap"
    elif snap["swap_used_mb"] > 128 or snap["available_ram_mb"] < 1600:
        snap["pressure_level"] = "elevated"
    else:
        snap["pressure_level"] = "normal"

    return snap


def format_resource_log(
    snap: Dict[str, Any],
    stage: str = "状态",
    baseline: Optional[Dict[str, Any]] = None,
) -> Tuple[str, bool]:
    """
    Format memory & swap metrics into an operator-friendly log message.
    Returns: (formatted_message, swap_warning_triggered)
    """
    delta_swap_mb = 0.0
    delta_swap_outs = 0
    delta_part = ""
    if baseline:
        delta_swap_mb = round(snap.get("swap_used_mb", 0.0) - baseline.get("swap_used_mb", 0.0), 1)
        delta_swap_outs = int(snap.get("swap_outs", 0) - baseline.get("swap_outs", 0))
        sign_mb = "+" if delta_swap_mb >= 0 else ""
        sign_so = "+" if delta_swap_outs >= 0 else ""
        delta_part = f" | 本轮Swap变化: {sign_mb}{delta_swap_mb}MB (SwapOut {sign_so}{delta_swap_outs}页)"

    swap_used = snap.get("swap_used_mb", 0.0)
    swap_total = snap.get("swap_total_mb", 0.0)
    avail_mb = snap.get("available_ram_mb", 0.0)
    free_mb = snap.get("free_ram_mb", 0.0)
    total_mb = snap.get("total_ram_mb", 0.0)
    wired_mb = snap.get("wired_mb", 0.0)
    comp_mb = snap.get("compressed_mb", 0.0)
    ollama_mb = snap.get("ollama_rss_mb", 0.0)
    py_mb = snap.get("python_rss_mb", 0.0)

    msg = (
        f"[资源监控·{stage}] 物理总内存: {total_mb}MB | 剩余可用(含可回收): {avail_mb}MB (完全空闲 {free_mb}MB) | "
        f"锁定(Wired): {wired_mb}MB | 压缩内存: {comp_mb}MB | "
        f"Swap交换区: 已用 {swap_used}/{swap_total}MB (剩余 {snap.get('swap_free_mb', 0.0)}MB, SwapOuts={snap.get('swap_outs', 0)}) | "
        f"Ollama进程占用: {ollama_mb}MB | 本服务RSS: {py_mb}MB{delta_part}"
    )

    swap_triggered = bool(delta_swap_outs > 0 or delta_swap_mb >= 32.0 or snap.get("pressure_level") == "high_swap")
    if swap_triggered:
        msg += " ⚠️ [检测到较高内存压力/Swap交换，建议关注8G内存占用，必要时关闭多余浏览器标签或应用]"

    return msg, swap_triggered


def _extract_json_object(raw_content: str) -> Optional[Dict[str, Any]]:
    if not raw_content:
        return None
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_content), flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _open_sync_sqlite(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
    except Exception:
        pass
    return conn


def _lookup_db_comment_entries(db_path: Optional[Path], note_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    if not db_path or not note_id or not Path(db_path).exists():
        return []
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sync_sqlite(Path(db_path))
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT nickname, content, create_time, COALESCE(ip_location, ''), COALESCE(user_id, '') FROM xhs_note_comment "
                "WHERE note_id = ? ORDER BY COALESCE(create_time, 0) DESC, id DESC LIMIT ?",
                (str(note_id), limit),
            )
            rows = cur.fetchall()
        except sqlite3.OperationalError:
            try:
                cur.execute(
                    "SELECT nickname, content, create_time, COALESCE(ip_location, ''), '' FROM xhs_note_comment "
                    "WHERE note_id = ? ORDER BY COALESCE(create_time, 0) DESC, id DESC LIMIT ?",
                    (str(note_id), limit),
                )
                rows = cur.fetchall()
            except sqlite3.OperationalError:
                cur.execute(
                    "SELECT nickname, content, create_time, '', '' FROM xhs_note_comment "
                    "WHERE note_id = ? ORDER BY COALESCE(create_time, 0) DESC, id DESC LIMIT ?",
                    (str(note_id), limit),
                )
                rows = cur.fetchall()
        entries: List[Dict[str, Any]] = []
        for idx, (nick, content, create_time, ip_loc, uid) in enumerate(rows, 1):
            c_txt = (content or "").strip()
            if not c_txt:
                continue
            ts_ms, time_str = _parse_ts_ms_and_str(create_time)
            entries.append({
                "idx": idx,
                "user_id": str(uid or "").strip(),
                "nickname": (nick or "匿名用户").strip(),
                "content": c_txt,
                "ts_ms": ts_ms,
                "time_str": time_str,
                "ip_location": (ip_loc or "").strip(),
            })
        return entries
    except Exception as e:
        utils.logger.warning(f"[LocalAITagger] _lookup_db_comment_entries failed ({note_id}): {e}")
        return []
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _lookup_db_sales_user_ids(db_path: Optional[Path], user_ids: List[str]) -> set:
    """Return subset of `user_ids` already verified in `xhs_creator` as insurance sales."""
    clean_ids = [str(u).strip() for u in (user_ids or []) if str(u or "").strip()]
    if not db_path or not clean_ids or not Path(db_path).exists():
        return set()
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sync_sqlite(Path(db_path))
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in clean_ids)
        cur.execute(
            f"SELECT user_id FROM xhs_creator WHERE is_insurance_sales = 1 AND user_id IN ({placeholders})",
            tuple(clean_ids),
        )
        return {str(r[0]).strip() for r in cur.fetchall() if r and r[0]}
    except Exception as e:
        utils.logger.warning(f"[LocalAITagger] _lookup_db_sales_user_ids failed: {e}")
        return set()
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _lookup_db_comments(db_path: Optional[Path], note_id: str, limit: int = 15) -> str:
    entries = _lookup_db_comment_entries(db_path, note_id, limit=limit)
    if not entries:
        return ""
    lines = []
    for idx, e in enumerate(entries, 1):
        meta_parts = []
        if e.get("time_str"):
            meta_parts.append(e["time_str"])
        if e.get("ip_location"):
            meta_parts.append(f"IP:{e['ip_location']}")
        if meta_parts:
            lines.append(f"{idx}. [{' | '.join(meta_parts)}] {e['nickname']}: {e['content']}")
        else:
            lines.append(f"{idx}. {e['nickname']}: {e['content']}")
    return "\n".join(lines)


def _parse_titles_payload(raw_titles: Any) -> List[str]:
    if not raw_titles:
        return []
    if isinstance(raw_titles, list):
        return [str(x).strip() for x in raw_titles if str(x or "").strip()]
    if isinstance(raw_titles, str):
        txt = raw_titles.strip()
        if not txt:
            return []
        try:
            loaded = json.loads(txt)
            if isinstance(loaded, list):
                return [str(x).strip() for x in loaded if str(x or "").strip()]
        except Exception:
            pass
        return [line.strip() for line in txt.splitlines() if line.strip()]
    return []


def _lookup_db_creator_profile(db_path: Optional[Path], user_id: str) -> Dict[str, Any]:
    if not db_path or not user_id or not Path(db_path).exists():
        return {}
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sync_sqlite(Path(db_path))
        cur = conn.cursor()
        cur.execute(
            "SELECT nickname, desc, is_insurance_sales, insurance_sales_reason, "
            "insurance_sales_source, insurance_checked_ts, recent_note_titles "
            "FROM xhs_creator WHERE user_id = ? LIMIT 1",
            (str(user_id),),
        )
        row = cur.fetchone()
        if not row:
            return {}
        return {
            "nickname": row[0] or "",
            "desc": row[1] or "",
            "is_insurance_sales": -1 if row[2] is None else int(row[2]),
            "insurance_sales_reason": row[3] or "",
            "insurance_sales_source": row[4] or "",
            "insurance_checked_ts": int(row[5] or 0),
            "recent_note_titles": _parse_titles_payload(row[6]),
        }
        # 消费潜力是后加字段，旧库可能尚未迁移，单独容错读取
        try:
            cur.execute(
                "SELECT affluence_score, affluence_reason, affluence_checked_ts "
                "FROM xhs_creator WHERE user_id = ? LIMIT 1",
                (str(user_id),),
            )
            aff_row = cur.fetchone()
            if aff_row:
                profile["affluence_score"] = -1 if aff_row[0] is None else int(aff_row[0])
                profile["affluence_reason"] = aff_row[1] or ""
                profile["affluence_checked_ts"] = int(aff_row[2] or 0)
        except sqlite3.OperationalError:
            pass
        return profile
    except Exception as e:
        utils.logger.warning(f"[LocalAITagger] _lookup_db_creator_profile failed ({user_id}): {e}")
        return {}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _lookup_creator_titles_map(
    db_path: Optional[Path],
    user_ids: List[str],
    limit_titles: int = 3,
) -> Dict[str, List[str]]:
    """批量复用 xhs_creator 里的主页作品标题（评论者可能也是被抓过的帖主），0 网络请求。"""
    uids = [str(u).strip() for u in (user_ids or []) if str(u or "").strip()]
    if not db_path or not uids or not Path(db_path).exists():
        return {}
    uniq = list(dict.fromkeys(uids))
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sync_sqlite(Path(db_path))
        cur = conn.cursor()
        placeholders = ",".join(["?"] * len(uniq))
        cur.execute(
            f"SELECT user_id, recent_note_titles FROM xhs_creator WHERE user_id IN ({placeholders})",
            uniq,
        )
        out: Dict[str, List[str]] = {}
        for uid, titles_raw in cur.fetchall():
            titles = _parse_titles_payload(titles_raw)
            if titles:
                out[str(uid)] = titles[:limit_titles]
        return out
    except Exception as e:
        utils.logger.debug(f"[LocalAITagger] _lookup_creator_titles_map failed: {e}")
        return {}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _save_db_creator_insurance_result(
    db_path: Optional[Path],
    user_id: str,
    is_insurance_sales: int,
    reason: str,
    source: str,
    checked_ts: int,
    nickname: str = "",
    bio_desc: str = "",
    recent_titles: Optional[List[str]] = None,
) -> None:
    if not db_path or not user_id or not Path(db_path).exists():
        return
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = _open_sync_sqlite(Path(db_path))
        cur = conn.cursor()
        cur.execute("SELECT id FROM xhs_creator WHERE user_id = ? LIMIT 1", (str(user_id),))
        row = cur.fetchone()
        titles_json = json.dumps(recent_titles or [], ensure_ascii=False)
        if row:
            cur.execute(
                "UPDATE xhs_creator SET is_insurance_sales = ?, insurance_sales_reason = ?, "
                "insurance_sales_source = ?, insurance_checked_ts = ?, last_modify_ts = ? "
                "WHERE user_id = ?",
                (
                    int(is_insurance_sales),
                    reason or "",
                    source or "",
                    int(checked_ts),
                    int(checked_ts),
                    str(user_id),
                ),
            )
        else:
            cur.execute(
                "INSERT INTO xhs_creator (user_id, nickname, desc, add_ts, last_modify_ts, "
                "is_insurance_sales, insurance_sales_reason, insurance_sales_source, "
                "insurance_checked_ts, recent_note_titles) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(user_id),
                    nickname or "",
                    bio_desc or "",
                    int(checked_ts),
                    int(checked_ts),
                    int(is_insurance_sales),
                    reason or "",
                    source or "",
                    int(checked_ts),
                    titles_json,
                ),
            )
        conn.commit()
    except Exception as e:
        utils.logger.warning(f"[LocalAITagger] _save_db_creator_insurance_result failed ({user_id}): {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _clean_topic_tags(text: str) -> str:
    """Compact Xiaohongshu topic tags (`#标签[话题]#` -> `#标签`) to save context tokens."""
    return re.sub(r"#([^#\n]+?)\[话题\]#", r"#\1", text or "").strip()


def _extract_third_party_comment_entries(
    raw_comments: str,
    author_nickname: str,
    db_path: Optional[Path] = None,
    note_id: str = "",
    author_user_id: str = "",
) -> List[Dict[str, Any]]:
    """Parse comments into indexed third-party entries carrying timestamps & IP location, stripping author replies."""
    author_norm = (author_nickname or "").strip().lower()
    author_uid = (author_user_id or "").strip()
    db_entries = _lookup_db_comment_entries(db_path, note_id) if (db_path and note_id) else []
    db_meta_map: Dict[Tuple[str, str], Tuple[int, str, str, str]] = {}
    db_prefix_map: Dict[Tuple[str, str], Tuple[int, str, str, str]] = {}
    for e in db_entries:
        meta_val = (e.get("ts_ms", 0), e.get("time_str", ""), e.get("ip_location", ""), e.get("user_id", ""))
        nick_l = e["nickname"].lower()
        db_meta_map[(nick_l, e["content"])] = meta_val
        norm_prefix = " ".join(e["content"].split())[:32]
        if norm_prefix:
            db_prefix_map.setdefault((nick_l, norm_prefix), meta_val)

    def _is_author_entry(commenter_nick: str, commenter_uid: str) -> bool:
        if author_uid and commenter_uid:
            return commenter_uid == author_uid
        return bool(author_norm and commenter_nick.strip().lower() == author_norm)

    parsed: List[Dict[str, Any]] = []
    if raw_comments and raw_comments.strip() not in ("-", "无", "无评论"):
        for line in str(raw_comments).splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            m = re.match(r"^\d+\.\s*(?:\[([^\]]+)\]\s*)?([^:：\n]{1,40})[:：]\s*(.*)$", stripped)
            if m and (m.group(1) or (len(m.group(2).strip()) <= 24 and not re.search(r"[，。！？、,.!?]", m.group(2)))):
                raw_meta = (m.group(1) or "").strip()
                commenter = m.group(2).strip()
                body = m.group(3).strip()
                if not body:
                    continue
                ts_ms, time_str, ip_loc = _parse_comment_bracket_meta(raw_meta)
                uid = ""
                matched_meta = db_meta_map.get((commenter.lower(), body)) or db_prefix_map.get(
                    (commenter.lower(), " ".join(body.split())[:32])
                )
                if matched_meta:
                    if not ts_ms and matched_meta[0]:
                        ts_ms, time_str = matched_meta[0], matched_meta[1]
                    if not ip_loc and matched_meta[2]:
                        ip_loc = matched_meta[2]
                    uid = matched_meta[3]
                if _is_author_entry(commenter, uid):
                    continue
                parsed.append({
                    "user_id": uid,
                    "nickname": commenter,
                    "content": body,
                    "ts_ms": ts_ms,
                    "time_str": time_str,
                    "ip_location": ip_loc,
                })
            elif parsed:
                parsed[-1]["content"] = f"{parsed[-1]['content']} {stripped}".strip()
            else:
                parsed.append({
                    "user_id": "",
                    "nickname": "匿名用户",
                    "content": stripped,
                    "ts_ms": 0,
                    "time_str": "",
                    "ip_location": "",
                })
    elif db_entries:
        for e in db_entries:
            if _is_author_entry(e["nickname"], e.get("user_id", "")):
                continue
            parsed.append(dict(e))

    for seq, entry in enumerate(parsed, 1):
        entry["idx"] = seq
    return parsed


def _filter_third_party_comments(raw_comments: str, author_nickname: str) -> str:
    """Strip empty lines and replies made by the post author before sending comments to AI."""
    if not raw_comments:
        return ""
    entries = _extract_third_party_comment_entries(raw_comments, author_nickname)
    lines: List[str] = []
    for e in entries:
        if e.get("time_str"):
            lines.append(f"{e['idx']}. [{e['time_str']}] {e['nickname']}: {e['content']}")
        else:
            lines.append(f"{e['idx']}. {e['nickname']}: {e['content']}")
    return "\n".join(lines)


class LocalOllamaTagger:
    """Serial LLM classifier with pluggable backend.

    默认走本地 Ollama（``/api/chat`` + JSON Schema ``format``）。
    当 ``base_url`` 指向非本机地址、或显式传入 ``provider="openai"`` 时，
    自动切换到 OpenAI 兼容的 ``/chat/completions``（NVIDIA NIM / DeepSeek / vLLM 等），
    用 ``Authorization: Bearer <api_key>`` 鉴权，JSON 约束改为 ``response_format`` + 提示词双保险。
    """

    def __init__(
        self,
        model: str = DEFAULT_AI_MODEL,
        base_url: str = "",
        keep_alive: str = DEFAULT_KEEP_ALIVE,
        timeout_seconds: float = 90.0,
        api_key: str = "",
        provider: str = "",
        models: Optional[List[str]] = None,
        api_keys: Optional[List[str]] = None,
    ):
        # 多 key 轮询池：显式 api_keys > api_key（可为逗号分隔多 key）> 模块默认池。
        # self.api_key 保留为「当前使用的 key」，兼容既有读取点；真正请求时由 _headers 轮换。
        keys = parse_api_keys(api_keys if api_keys is not None else api_key)
        if not keys:
            keys = list(DEFAULT_AI_API_KEYS)
        self.api_keys: List[str] = keys
        self.api_key = keys[0] if keys else ""
        self._key_cursor = 0  # 下一次请求使用的 key 下标（round-robin）
        self._key_cooldown_until: Dict[str, float] = {}  # key -> 冷却到期 monotonic 时间
        self.keep_alive = (keep_alive or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE
        self.timeout_seconds = float(timeout_seconds)
        # 远程请求单独使用更短超时；本地 Ollama 保留 timeout_seconds（8GB 机器可能较慢）
        self.remote_timeout_seconds = float(REMOTE_AI_TIMEOUT_SECONDS)
        # 失败模型冷却表：{model_name: 冷却到期 monotonic 时间}
        self._model_cooldown_until: Dict[str, float] = {}

        # 构造模型候选列表：models 优先，兼容单个 model；按名字各自解析后端，支持本地/远程混排
        raw: List[str] = []
        for item in (models or []):
            name = str((item or {}).get("name") if isinstance(item, dict) else item or "").strip()
            if name and name not in raw:
                raw.append(name)
        if not raw:
            single = str(model or "").strip()
            if single:
                raw.append(single)

        self._candidates: List[Dict[str, Any]] = []
        for name in raw:
            resolved_name = normalize_model_name(name)
            if resolved_name != name:
                utils.logger.warning(
                    f"[AI打标] 模型 '{name}' 已下线，自动改用后继版本 '{resolved_name}'"
                )
            if resolved_name in [c["name"] for c in self._candidates]:
                continue  # 映射后与已有候选重复，跳过
            p = resolve_ai_provider(provider, base_url, resolved_name)
            self._candidates.append({
                "name": resolved_name,
                "provider": p,
                "base_url": resolve_ai_base_url(base_url, p).rstrip("/"),
                "is_remote": p == "openai",
            })
        if not self._candidates:
            p = resolve_ai_provider(provider, base_url, "")
            self._candidates.append({
                "name": DEFAULT_AI_MODEL if p == "ollama" else REMOTE_AI_MODELS[0]["name"],
                "provider": p,
                "base_url": resolve_ai_base_url(base_url, p).rstrip("/"),
                "is_remote": p == "openai",
            })

        self._model_index = 0
        self._activate_model(0)

    def _activate_model(self, index: int) -> None:
        """切换到指定候选模型，同步其后端配置。"""
        cand = self._candidates[index]
        self._model_index = index
        self.model = cand["name"]
        self.provider = cand["provider"]
        self.base_url = cand["base_url"]
        self.is_remote = cand["is_remote"]

    def _ordered_candidate_indices(self, now: Optional[float] = None) -> List[int]:
        """按健康度动态排序候选索引：云端健康 -> 云端非超时失败 -> 云端曾超时（置后） -> 本地兜底最后。"""
        ts = time.monotonic() if now is None else float(now)
        total = len(self._candidates)
        return [
            idx for _, idx in sorted(
                ((_model_health_sort_tuple(self._candidates[i], i, ts), i) for i in range(total)),
                key=lambda item: item[0],
            )
        ]

    @property
    def ordered_model_names(self) -> List[str]:
        """按当前健康度排序后的候选模型名列表（超时的远程模型排在健康远程模型后，本地仍在最后）。"""
        return [self._candidates[i]["name"] for i in self._ordered_candidate_indices()]

    @property
    def model_names(self) -> List[str]:
        return [c["name"] for c in self._candidates]

    def add_remote_fallbacks(self, names: Optional[List[str]] = None) -> int:
        """把其它可用远程模型插在本地兜底之前，作为远程首选失败时的次级云端候选。

        自动追加时最多补 MAX_AUTO_REMOTE_FALLBACKS 个，避免候选链过长（同 key 全挂时白等多轮）。
        """
        if names is not None:
            candidates = list(names)
        else:
            candidates = [p["name"] for p in REMOTE_AI_MODELS][: max(0, MAX_AUTO_REMOTE_FALLBACKS)]
        if not candidates or not self.api_key:
            return 0
        # 若末尾已追加了本地模型，把远程候选插到本地模型之前，保证“首选远程 -> 其它远程 -> 本地兜底”
        insert_pos = next(
            (i for i, c in enumerate(self._candidates) if not c["is_remote"]),
            len(self._candidates),
        )
        added = 0
        for raw_name in candidates:
            clean = normalize_model_name(str(raw_name or "").strip())
            if not clean or "/" not in clean or clean in self.model_names:
                continue
            self._candidates.insert(insert_pos, {
                "name": clean,
                "provider": "openai",
                "base_url": resolve_ai_base_url("", "openai").rstrip("/"),
                "is_remote": True,
            })
            insert_pos += 1
            added += 1
        return added

    def add_local_fallbacks(self, names: List[str]) -> int:
        """把本机已安装的 Ollama 模型追加为末尾候选，返回实际新增数量。

        仅追加不在现有候选中的模型；自动按本地后端配置，作为远程 API 全挂时的最后兜底。
        """
        added = 0
        for name in names or []:
            clean = str(name or "").strip()
            if not clean or clean in self.model_names:
                continue
            self._candidates.append({
                "name": clean,
                "provider": "ollama",
                "base_url": DEFAULT_OLLAMA_URL.rstrip("/"),
                "is_remote": False,
            })
            added += 1
        return added

    @property
    def is_loopback(self) -> bool:
        return _is_loopback_url(self.base_url)

    def _active_api_keys(self, now: Optional[float] = None) -> List[str]:
        """当前未被冷却的 key 列表（保持池内顺序）。全部冷却时返回整池，交由调用方继续尝试。"""
        if not self.api_keys:
            return []
        ts = time.monotonic() if now is None else float(now)
        usable = [k for k in self.api_keys if ts >= self._key_cooldown_until.get(k, 0.0)]
        return usable or list(self.api_keys)

    def _next_api_key(self) -> str:
        """Round-robin 取下一个可用 key：跳过冷却中的 key，并把游标停在本次使用的 key 之后。"""
        if not self.api_keys:
            return ""
        usable = self._active_api_keys()
        if not usable:
            return ""
        # 从游标位置开始找第一个可用 key；游标可能已越过末尾，用取模回绕
        start = self._key_cursor % len(self.api_keys)
        ordered = self.api_keys[start:] + self.api_keys[:start]
        chosen = next((k for k in ordered if k in usable), usable[0])
        self.api_key = chosen
        self._key_cursor = (self.api_keys.index(chosen) + 1) % len(self.api_keys)
        return chosen

    def _cooldown_api_key(self, key: str, status_code: int = 0) -> None:
        """把鉴权失败/限流的 key 冷却一段时间，后续请求自动跳过。"""
        if not key or len(self.api_keys) <= 1:
            return  # 只有一个 key 时冷却没有意义（无其它 key 可切换）
        until = time.monotonic() + API_KEY_FAIL_COOLDOWN_SECONDS
        is_rate_limit = status_code == 429
        self._key_cooldown_until[key] = max(self._key_cooldown_until.get(key, 0.0), until)
        reason = "限流(429)" if is_rate_limit else f"鉴权失败({status_code or '未知'})"
        masked = f"{key[:8]}...{key[-4:]}" if len(key) > 12 else key
        utils.logger.warning(
            f"[AI打标] API Key {masked} {reason}，冷却 {int(API_KEY_FAIL_COOLDOWN_SECONDS)}s，自动切换下一个 Key"
        )

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self._next_api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _remote_request_timeout(self) -> httpx.Timeout:
        """远程 API 单次请求超时：连接 5s、读取 remote_timeout_seconds，防止长挂。"""
        read_t = max(1.0, float(self.remote_timeout_seconds or REMOTE_AI_TIMEOUT_SECONDS))
        return httpx.Timeout(read_t, connect=min(5.0, read_t), write=min(10.0, read_t), pool=min(5.0, read_t))

    async def _chat_json(
        self,
        client: httpx.AsyncClient,
        system_prompt: str,
        user_prompt: str,
        schema: Dict[str, Any],
        few_shot_messages: Optional[List[Dict[str, str]]] = None,
        max_predict: int = 256,
        call_label: str = "AI调用",
    ) -> Dict[str, Any]:
        """调用模型返回 JSON；当前模型失败时自动切到下一个候选模型重试。

        ``call_label`` 只用于日志，标明本次逻辑调用属于主帖/评论/作者画像/批次主题，
        便于在终端一眼看到「这次到底用了哪个模型」。
        """
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if few_shot_messages:
            messages.extend(few_shot_messages)
        messages.append({"role": "user", "content": user_prompt})

        total = len(self._candidates)
        now = time.monotonic()
        sorted_indices = self._ordered_candidate_indices(now)
        # 跳过仍在冷却期内的失败模型（同时兼顾实例内和跨批进程级冷却）
        order = [
            i for i in sorted_indices
            if now >= max(
                self._model_cooldown_until.get(self._candidates[i]["name"], 0.0),
                float((_MODEL_HEALTH_STATE.get(self._candidates[i]["name"]) or {}).get("cooldown_until") or 0.0),
            )
        ]
        skipped = [self._candidates[i]["name"] for i in sorted_indices if i not in order]
        if skipped:
            utils.logger.info(
                f"[AI打标] 跳过冷却中的模型: {', '.join(skipped)}"
            )
        if not order:
            # 全部模型都在冷却：清空冷却表重新尝试一轮（仍保留超时置后的顺序）
            self._model_cooldown_until.clear()
            for st in _MODEL_HEALTH_STATE.values():
                st["cooldown_until"] = 0.0
            order = list(sorted_indices)

        last_exc: Optional[BaseException] = None
        for pos, idx in enumerate(order):
            self._activate_model(idx)
            try:
                result = await self._chat_json_once(client, messages, schema, max_predict)
                self._model_cooldown_until.pop(self.model, None)
                _record_model_outcome(self.model, success=True)
                fallback_tag = "，备用接管" if pos > 0 else ""
                utils.logger.info(
                    f"🎯 [AI打标] {call_label} 最终使用模型: {self.model} "
                    f"（候选 {idx + 1}/{total}{fallback_tag}）"
                )
                return result
            except Exception as exc:
                last_exc = exc
                effective_cd, is_timeout = _record_model_outcome(
                    self.model, success=False, exc=exc, cooldown_sec=MODEL_FAIL_COOLDOWN_SECONDS
                )
                if effective_cd > 0:
                    self._model_cooldown_until[self.model] = time.monotonic() + effective_cd
                err_detail = str(exc).strip() or f"{type(exc).__name__}(无详细信息)"
                timeout_hint = "，后续请求已自动置后" if is_timeout else ""
                utils.logger.warning(
                    f"[AI打标] 模型 {self.model} 失败({type(exc).__name__}): {err_detail[:150]}；"
                    f"冷却 {int(effective_cd)}s{timeout_hint}"
                )
                if pos + 1 < len(order):
                    utils.logger.info(
                        f"[AI打标] 尝试下一个候选: {self._candidates[order[pos + 1]]['name']}"
                    )
        # 全部候选都失败：恢复首选模型状态，避免 _model_index 停在最后一个失败候选上
        self._activate_model(0)
        raise last_exc  # type: ignore[misc]

    async def _chat_json_once(
        self,
        client: httpx.AsyncClient,
        messages: List[Dict[str, str]],
        schema: Dict[str, Any],
        max_predict: int,
    ) -> Dict[str, Any]:
        """用当前激活的单个模型执行一次 JSON 调用（不含 fallback）。"""
        if self.is_remote:
            return await self._chat_json_openai(client, messages, schema, max_predict)

        total_chars = sum(len(str(m.get("content") or "")) for m in messages)
        ctx_size = 4096 if total_chars > 2600 else 3072
        payload = {
            "model": self.model,
            "think": False,  # Mandatory: disable reasoning chain for speed and 8GB memory stability
            "stream": False,
            "format": schema,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0,
                "num_ctx": ctx_size,
                "num_predict": max_predict,
            },
            "messages": messages,
        }
        resp = await client.post(f"{self.base_url}/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()
        raw_msg = (data.get("message") or {}).get("content", "")
        parsed = _extract_json_object(raw_msg)
        if not parsed:
            raise ValueError(f"Ollama returned non-JSON content: {raw_msg[:120]}")
        return parsed

    async def _chat_json_openai(
        self,
        client: httpx.AsyncClient,
        messages: List[Dict[str, str]],
        schema: Dict[str, Any],
        max_predict: int,
    ) -> Dict[str, Any]:
        """OpenAI 兼容 ``/chat/completions`` 调用。

        远程模型没有 Ollama 的 ``format`` 强约束，因此用「JSON Schema 写进系统提示词」
        + ``response_format=json_object`` 双保险；部分模型不支持 ``response_format``
        时自动降级重试。
        """
        schema_hint = (
            "\n\n【输出格式硬性要求】只输出一个 JSON 对象，不要任何解释文字，不要 Markdown 代码块。"
            "必须严格符合以下 JSON Schema（键名、类型一致）：\n"
            + json.dumps(schema, ensure_ascii=False)
        )
        msgs = [dict(m) for m in messages]
        if msgs and msgs[0].get("role") == "system":
            msgs[0]["content"] = str(msgs[0].get("content") or "") + schema_hint
        else:
            msgs.insert(0, {"role": "system", "content": schema_hint.strip()})

        # 派生任务可选：覆盖全局 reasoning_effort 以捕获原始推理链（reasoning_content）。
        # 默认仍走全局配置（通常是 none，关闭思考求快），不改变打标/画像等既有链路。
        reasoning_effort = getattr(self, "reasoning_effort_override", None) or DEFAULT_AI_REASONING_EFFORT
        self.last_reasoning = ""  # 每次调用先清空，供上层按需读取
        base_payload: Dict[str, Any] = {
            "model": self.model,
            "messages": msgs,
            "temperature": 0,
            # 默认传 reasoning_effort=none + enable_thinking=false 关闭思考；若特定模型不认或仍思考，
            # 保留足够 max_tokens 兜底，避免思考未结束 hit finish_reason=length 导致正文为空
            "max_tokens": max(int(max_predict) + 1024, 1536),
            "stream": False,
        }
        if reasoning_effort:
            base_payload["reasoning_effort"] = reasoning_effort
        if reasoning_effort in ("none", "off", "false", "0"):
            base_payload["chat_template_kwargs"] = {"enable_thinking": False}

        url = f"{self.base_url}/chat/completions"
        full_payload = {**base_payload, "response_format": {"type": "json_object"}}
        attempts = [full_payload]
        if "chat_template_kwargs" in full_payload:
            attempts.append({k: v for k, v in full_payload.items() if k != "chat_template_kwargs"})
        if "reasoning_effort" in full_payload:
            attempts.append({
                k: v for k, v in full_payload.items()
                if k not in ("chat_template_kwargs", "reasoning_effort")
            })
        attempts.append({
            k: v for k, v in base_payload.items()
            if k not in ("chat_template_kwargs", "reasoning_effort")
        })

        resp = None
        # 外层按 key 轮询重试：某 key 鉴权失败/限流 -> 冷却该 key，换下一个 key 重走 payload 变体。
        # 单 key 时只走一轮，行为与改造前一致。
        max_key_rounds = len(self.api_keys) if len(self.api_keys) > 1 else 1
        for _key_round in range(max_key_rounds):
            for attempt_payload in attempts:
                headers = self._headers()  # 每次请求轮换一个 key
                used_key = self.api_key
                resp = await client.post(
                    url,
                    json=attempt_payload,
                    headers=headers,
                    timeout=self._remote_request_timeout(),
                )
                if resp.status_code in (401, 403, 429):
                    # 鉴权/限流是该 key 的问题，换 key 重试本轮；由 _headers 自动跳过冷却 key
                    self._cooldown_api_key(used_key, resp.status_code)
                    break
                if resp.status_code not in (400, 404, 422):
                    break
            if resp is None or resp.status_code not in (401, 403, 429):
                break
        if resp.status_code >= 400:
            raise RuntimeError(
                f"{self.provider} API {resp.status_code} ({self.model}): {resp.text[:300]}"
            )
        data = resp.json()
        choices = data.get("choices") or []
        choice = (choices[0] or {}) if choices else {}
        msg = choice.get("message") or {}
        raw_msg = str(msg.get("content") or "")
        # 捕获原始推理链（NIM / OpenAI 兼容模型常见字段），供关键词派生等任务展示「思考过程」。
        # 默认关闭思考时这两个字段为空，不影响既有链路。
        reasoning_text = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        if hasattr(self, "last_reasoning"):
            self.last_reasoning = reasoning_text
        parsed = _extract_json_object(raw_msg)
        if not parsed:
            # 兜底：部分推理模型把 JSON 落在 reasoning_content 里，正文为空
            reasoning = reasoning_text or str(msg.get("reasoning_content") or "")
            parsed = _extract_json_object(reasoning)
        if not parsed:
            usage = data.get("usage") or {}
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            raise ValueError(
                f"{self.provider} returned non-JSON content (finish_reason={choice.get('finish_reason')}, "
                f"reasoning_tokens={reasoning_tokens}, content_len={len(raw_msg)}): {raw_msg[:160]}"
            )
        return parsed

    async def classify_single_note(
        self,
        client: httpx.AsyncClient,
        note: Dict[str, Any],
        db_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Classify a single note (post + optional third-party comments) via isolated Ollama calls."""
        nid = str(note.get("note_id") or "")
        nickname = (note.get("nickname") or "未知").strip()
        title = _clean_topic_tags(str(note.get("title") or ""))[:120]
        desc = _clean_topic_tags(str(note.get("desc") or note.get("content") or ""))[:500]
        comments_text = (note.get("comments") or "").strip()
        if comments_text in ("-", "无", "无评论"):
            comments_text = ""
        if not comments_text and db_path:
            comments_text = await asyncio.to_thread(_lookup_db_comments, db_path, nid)

        try:
            is_sales_author = int(note.get("creator_is_insurance_sales", -1)) == 1
        except (TypeError, ValueError):
            is_sales_author = False

        # 作者主页素材（本地库已有，0 网络请求复用）+ 消费潜力缓存
        author_profile: Dict[str, Any] = {}
        if db_path and str(note.get("user_id") or "").strip():
            author_profile = await asyncio.to_thread(
                _lookup_db_creator_profile, db_path, str(note.get("user_id") or "")
            )
        author_titles: List[str] = author_profile.get("recent_note_titles") or []

        post_llm_ins_raw = ""
        post_res: Dict[str, Any] = {}
        comm_res: Dict[str, Any] = {}
        creator_titles_map: Dict[str, List[str]] = {}
        if is_sales_author:
            ins_reason = (note.get("creator_insurance_reason") or "识别为保险销售人员").strip()
            post_is_marketing = True
            post_has_real_voice = False
            post_reason = f"博主为保险销售（{ins_reason}），主帖视为商业引流"
            # 门控命中但内容像真实买家 -> 进复核池（默认仍丢弃，人工可一键还原）
            if db_path:
                signal = _match_strong_buyer_signal(title, desc)
                if signal:
                    await asyncio.to_thread(
                        _record_review_candidate, db_path, note, ins_reason, signal
                    )
        else:
            post_prompt = f"博主昵称：{nickname}\n标题：{title}\n正文：{desc or '无正文'}"
            if author_titles:
                shown_titles = author_titles[:10]
                titles_block = "\n".join(f"{i}. {t}" for i, t in enumerate(shown_titles, 1))
                post_prompt += f"\n博主主页近期作品({len(shown_titles)}篇)：\n{titles_block}"
            post_res = await self._chat_json(
                client,
                POST_SYSTEM_PROMPT,
                post_prompt,
                POST_JSON_SCHEMA,
                few_shot_messages=POST_FEW_SHOT_MESSAGES,
                max_predict=448,
                call_label=f"笔记 {nid or '-'} 主帖",
            )
            post_llm_ins_raw = str(post_res.get("insurance_type") or "").strip()

            if "category" in post_res or "intent" in post_res:
                cat = str(post_res.get("category") or "").strip()
                intent = str(post_res.get("intent") or "").strip()
                llm_type = normalize_insurance_type(str(post_res.get("insurance_type") or ""))
                post_reason = str(post_res.get("author_goal") or cat or intent).strip()
                if intent:
                    # intent 是判定真实线索的唯一依据；非保险内容即使像求助也不算保险线索
                    post_has_real_voice = intent in ("明确求购", "比较咨询", "经验推荐") and llm_type != "非保险"
                    post_is_marketing = intent == "推广营销"
                    if post_has_real_voice and intent == "经验推荐":
                        downgrade, dg_reason = _should_downgrade_experience_recommend(title, desc, post_reason)
                        if downgrade:
                            post_has_real_voice = False
                            post_reason = f"{post_reason}（{dg_reason}）" if post_reason else dg_reason
                else:
                    # 兼容旧响应：模型未返回 intent 时退回 category 口径
                    post_is_marketing = cat == "供方接单或营销推广"
                    post_has_real_voice = cat == "消费者求服务或提问"
            else:
                post_is_marketing = bool(post_res.get("post_is_marketing", False))
                post_has_real_voice = bool(post_res.get("post_has_real_voice", False))
                post_reason = str(post_res.get("reason") or "").strip()

        # 规则兜底：产品册/报价表 + 留言测算等强转化结构直接判营销，避免模型误判为「经验推荐」
        rule_marketing, rule_marketing_reason = detect_obvious_insurance_marketing_note(title, desc)
        if rule_marketing:
            if not post_is_marketing:
                prev_reason = post_reason
                post_reason = f"规则识别为保险营销内容（{rule_marketing_reason}）"
                if prev_reason:
                    post_reason += f"；AI原判: {prev_reason}"
            post_is_marketing = True
            post_has_real_voice = False

        # 作者消费潜力：只对「真实想买保险」的作者评分，销售/纯观点不给分
        author_affluence_score: Optional[int] = None
        author_affluence_reason = ""
        author_affluence_source = ""
        if post_has_real_voice:
            cached_score = author_profile.get("affluence_score", -1)
            cached_ts = int(author_profile.get("affluence_checked_ts") or 0)
            now_for_cache = int(time.time() * 1000)
            if (
                cached_score in AFFLUENCE_SCORE_ANCHORS
                and cached_ts > 0
                and (now_for_cache - cached_ts) < AFFLUENCE_CACHE_TTL_MS
            ):
                author_affluence_score = int(cached_score)
                author_affluence_reason = author_profile.get("affluence_reason") or "命中作者消费潜力缓存"
                author_affluence_source = "cache"
            else:
                raw_score = post_res.get("affluence_score") if post_res else None
                raw_evidence = (post_res.get("affluence_evidence") or []) if post_res else []
                raw_reason = str(post_res.get("affluence_reason") or "").strip() if post_res else ""
                clamped, policy_note = apply_affluence_policy(
                    raw_score, raw_evidence, has_homepage=bool(author_titles), is_comment=False,
                    source_texts=[note.get("title"), note.get("desc")] + list(author_titles),
                )
                author_affluence_score = clamped
                if clamped is None:
                    author_affluence_reason = policy_note or ""
                else:
                    author_affluence_reason = raw_reason or "主页/正文出现消费线索"
                    if policy_note:
                        author_affluence_reason = f"{author_affluence_reason}（{policy_note}）"
                    author_affluence_reason = _clean_affluence_reason(author_affluence_reason)
                    author_affluence_source = "ai_homepage" if author_titles else "ai_post_only"

        third_party_entries = await asyncio.to_thread(
            _extract_third_party_comment_entries,
            comments_text,
            nickname,
            db_path=db_path,
            note_id=nid,
            author_user_id=str(note.get("user_id") or ""),
        )
        comment_has_real_voice = False
        comment_reason = ""
        comm_llm_ins_raw = ""
        matched_customer_entries: List[Dict[str, Any]] = []
        candidate_entries: List[Dict[str, Any]] = []
        if third_party_entries:
            sales_uids = await asyncio.to_thread(
                _lookup_db_sales_user_ids,
                db_path,
                [str(e.get("user_id") or "") for e in third_party_entries],
            )
            filtered_sales_cnt = 0
            for e in third_party_entries:
                is_sales_c, _ = is_obvious_sales_or_peer_comment(
                    nickname=e.get("nickname") or "",
                    content=e.get("content") or "",
                    user_id=str(e.get("user_id") or ""),
                    sales_user_ids=sales_uids,
                )
                if is_sales_c:
                    filtered_sales_cnt += 1
                    continue
                item_copy = dict(e)
                item_copy["idx"] = len(candidate_entries) + 1
                candidate_entries.append(item_copy)

            if not candidate_entries:
                comment_has_real_voice = False
                comment_reason = f"已拦截 {filtered_sales_cnt} 条销售/同行/引流评论，无真实客户"
            else:
                prompt_candidates = candidate_entries[:12]
                creator_titles_map = await asyncio.to_thread(
                    _lookup_creator_titles_map,
                    db_path,
                    [str(e.get("user_id") or "") for e in prompt_candidates],
                    3,
                )
                prompt_comm_lines = []
                for e in prompt_candidates:
                    extra_titles = creator_titles_map.get(str(e.get("user_id") or "")) or []
                    home_hint = f"（主页:{'、'.join(extra_titles)}）" if extra_titles else ""
                    body = " ".join(str(e["content"]).split())[:95]
                    prompt_comm_lines.append(f"{e['idx']}. {e['nickname']}{home_hint}: {body}")
                comm_text_for_llm = "\n".join(prompt_comm_lines)
                role_label = "供方接单或招工帖" if post_is_marketing else ("消费者求助帖" if post_has_real_voice else "纯观点讨论帖")
                comm_prompt = f"原帖性质：{role_label}\n原帖标题：{title[:60]}\n评论内容：\n{comm_text_for_llm}"
                comm_res = await self._chat_json(
                    client,
                    COMMENT_SYSTEM_PROMPT,
                    comm_prompt,
                    COMM_JSON_SCHEMA,
                    few_shot_messages=COMM_FEW_SHOT_MESSAGES,
                    max_predict=512,
                    call_label=f"笔记 {nid or '-'} 评论",
                )
                comm_llm_ins_raw = str(comm_res.get("insurance_type") or "").strip()
                if "has_real_customer_inquiry" in comm_res:
                    comment_has_real_voice = bool(comm_res.get("has_real_customer_inquiry", False))
                    comment_reason = str(comm_res.get("summary") or "").strip()
                else:
                    comment_has_real_voice = bool(comm_res.get("comment_has_real_voice", False))
                    comment_reason = str(comm_res.get("reason") or "").strip()

                if filtered_sales_cnt and comment_reason:
                    comment_reason = f"{comment_reason}（另规则过滤 {filtered_sales_cnt} 条销售评论）"

                if comment_has_real_voice:
                    if "real_customer_indices" in comm_res:
                        raw_indices = comm_res.get("real_customer_indices") or []
                        entry_by_idx = {e["idx"]: e for e in prompt_candidates}
                        if isinstance(raw_indices, list):
                            for raw_idx in raw_indices:
                                try:
                                    idx_int = int(raw_idx)
                                except (TypeError, ValueError):
                                    continue
                                if idx_int in entry_by_idx and entry_by_idx[idx_int] not in matched_customer_entries:
                                    matched_customer_entries.append(entry_by_idx[idx_int])
                        if not matched_customer_entries:
                            # Model returned [] or invalid indices: never dump unverified commenters
                            comment_has_real_voice = False
                    else:
                        matched_customer_entries = list(prompt_candidates)

        # 评论者消费潜力：只给真买家评分；无主页素材的按保守策略封顶
        if matched_customer_entries and comm_res:
            entry_by_idx_all = {e["idx"]: e for e in matched_customer_entries}
            for aff_row in comm_res.get("real_customer_affluence") or []:
                if not isinstance(aff_row, dict):
                    continue
                try:
                    aff_idx = int(aff_row.get("index"))
                except (TypeError, ValueError):
                    continue
                entry = entry_by_idx_all.get(aff_idx)
                if not entry:
                    continue
                has_home = bool(creator_titles_map.get(str(entry.get("user_id") or "")))
                # 收紧：必须有逐字引用的 evidence 才评分，禁止拿 reason 冒充证据
                evidence = aff_row.get("evidence") or []
                clamped, policy_note = apply_affluence_policy(
                    aff_row.get("score"), evidence, has_homepage=has_home, is_comment=True,
                    source_texts=[entry.get("content")] + list(creator_titles_map.get(str(entry.get("user_id") or "")) or []),
                )
                if clamped is None:
                    continue
                reason_txt = str(aff_row.get("reason") or "").strip()
                if policy_note:
                    reason_txt = f"{reason_txt}（{policy_note}）" if reason_txt else policy_note
                entry["affluence_score"] = clamped
                cleaned_reason = _clean_affluence_reason(reason_txt, max_len=40)
                entry["affluence_reason"] = cleaned_reason or "模型未给出可读依据（仅分数）"

        # P0 护栏：主帖非保险 + 评论判非保险/未明确时，阻断评论晋升，杜绝集运/生活贴混入线索
        blocked, block_reason = should_block_non_insurance_comment_voice(
            post_llm_ins_raw, comm_llm_ins_raw, bool(post_has_real_voice)
        )
        if blocked:
            if comment_has_real_voice:
                comment_reason = f"{comment_reason}（已拦截：{block_reason}）".strip("（")
            comment_has_real_voice = False
            matched_customer_entries = []

        has_voice = post_has_real_voice or comment_has_real_voice
        if post_has_real_voice and comment_has_real_voice:
            voice_loc = "帖子和评论区"
        elif post_has_real_voice:
            voice_loc = "帖子"
        elif comment_has_real_voice:
            voice_loc = "评论区"
        else:
            voice_loc = "无"

        if has_voice:
            matched_comm_text = "\n".join(str(e.get("content") or "") for e in matched_customer_entries)
            insurance_type_val = resolve_combined_insurance_type(
                post_text=f"{title}\n{desc}",
                comment_text=matched_comm_text,
                post_llm_raw=post_llm_ins_raw,
                comment_llm_raw=comm_llm_ins_raw,
                comment_has_real_voice=comment_has_real_voice,
                source_keyword=str(note.get("source_keyword") or ""),
                post_has_real_voice=post_has_real_voice,
            )
        else:
            insurance_type_val = ""

        voice_times_text, _ = build_real_user_voice_times_text(
            post_has_real_voice=post_has_real_voice,
            post_ts_raw=note.get("create_time") or note.get("time"),
            comment_entries=matched_customer_entries,
        )
        voice_comments_list = build_real_user_voice_comments_list(matched_customer_entries)
        voice_comments_json = (
            json.dumps(voice_comments_list, ensure_ascii=False) if voice_comments_list else ""
        )

        if post_is_marketing:
            new_q_tag = "peer_marketing"
        elif post_has_real_voice:
            new_q_tag = "real_user"
        else:
            existing_q = (note.get("quality_tag") or "normal").strip()
            new_q_tag = "normal" if existing_q == "peer_marketing" else existing_q

        reason_parts = []
        if post_reason:
            reason_parts.append(f"帖子:{post_reason}")
        if comment_reason:
            reason_parts.append(f"评论区:{comment_reason}")
        combined_reason = " | ".join(reason_parts) or ("营销内容" if post_is_marketing else "非营销内容")

        now_ms = int(time.time() * 1000)
        deal_input = dict(note)
        deal_input.update({
            "ai_is_marketing": 1 if post_is_marketing else 0,
            "has_real_user_voice": 1 if has_voice else 0,
            "real_user_voice_location": voice_loc,
            "real_user_voice_comments": voice_comments_json,
            "insurance_type": insurance_type_val,
            "ai_tag_reason": combined_reason,
            "quality_tag": new_q_tag,
            "affluence_score": -1 if author_affluence_score is None else int(author_affluence_score),
            "comment_affluence": [
                {
                    "user_id": str(e.get("user_id") or ""),
                    "nickname": e.get("nickname") or "",
                    "score": int(e["affluence_score"]),
                    "reason": e.get("affluence_reason") or "",
                }
                for e in matched_customer_entries
                if e.get("affluence_score") is not None
            ],
        })
        deal = score_deal_opportunity(deal_input, db_path=db_path)
        return {
            "ai_is_marketing": 1 if post_is_marketing else 0,
            "has_real_user_voice": 1 if has_voice else 0,
            "real_user_voice_location": voice_loc,
            "real_user_voice_times": voice_times_text,
            "real_user_voice_comments": voice_comments_json,
            "insurance_type": insurance_type_val,
            "ai_tag_reason": combined_reason,
            "ai_model": self.model,
            "ai_tagged_ts": now_ms,
            "quality_tag": new_q_tag,
            "quality_reason": f"[AI校验] {combined_reason}",
            "affluence_score": -1 if author_affluence_score is None else int(author_affluence_score),
            "affluence_reason": author_affluence_reason,
            "affluence_source": author_affluence_source,
            "comment_affluence": deal_input["comment_affluence"],
            "deal_score": deal["score"],
            "deal_level": deal["level"],
            "deal_label": deal["label"],
            "deal_reason": deal["reason"],
            "deal_signals": deal["signals"],
        }

    async def classify_creator_insurance_sales(
        self,
        client: httpx.AsyncClient,
        nickname: str,
        bio_desc: str,
        recent_titles: Optional[List[str]] = None,
        extra_hint: str = "",
    ) -> Dict[str, Any]:
        """Classify whether an author is an insurance sales agent in ONE local Ollama call.

        `extra_hint` 用于传入弱特征词等"疑似从业信号"：模型需结合主页作品裁决，
        有反证才可判非销售，避免仅凭一个词就误伤普通用户。
        """
        titles_clean = [
            _clean_topic_tags(str(t or ""))[:40]
            for t in (recent_titles or [])[:20]
            if str(t or "").strip()
        ]
        titles_block = "\n".join(f"{idx}. {t}" for idx, t in enumerate(titles_clean, 1)) or "（暂无作品列表）"
        bio_clean = _clean_topic_tags(str(bio_desc or ""))[:200] or "（无简介）"
        prompt = (
            f"博主昵称：{(nickname or '未知').strip()}\n"
            f"主页简介：{bio_clean}\n"
            f"近期作品标题({len(titles_clean)}篇)：\n{titles_block}"
        )
        if extra_hint:
            prompt += f"\n补充线索：{extra_hint}（该线索仅为疑似信号，判定非销售必须给出具体反证；若无反证请维持销售判定）"
        res = await self._chat_json(
            client,
            INSURANCE_CREATOR_SYSTEM_PROMPT,
            prompt,
            INSURANCE_CREATOR_JSON_SCHEMA,
            few_shot_messages=INSURANCE_CREATOR_FEW_SHOTS,
            call_label=f"作者 {(nickname or '未知').strip()} 画像",
        )
        is_sales = bool(res.get("is_insurance_sales", False))
        summary_txt = str(res.get("profile_summary") or "").strip()
        if not summary_txt:
            summary_txt = "主页高频发布保险营销内容" if is_sales else "主页以日常内容为主，非保险销售"
        return {
            "is_insurance_sales": 1 if is_sales else 0,
            "reason": summary_txt,
            "source": "ai_homepage",
        }


async def _attach_default_fallbacks(tagger: "LocalOllamaTagger") -> Tuple[int, int]:
    """按「任务指定模型 -> 其它远程模型 -> 本机 Ollama（大参数优先）」补齐兜底链。"""
    remote_added = 0
    local_added = 0
    if any(c["is_remote"] for c in tagger._candidates) and tagger.api_key:
        remote_added = tagger.add_remote_fallbacks()
    if AUTO_LOCAL_FALLBACK and not any(not c["is_remote"] for c in tagger._candidates):
        installed = await probe_installed_ollama_models()
        local_added = tagger.add_local_fallbacks(installed)
    return remote_added, local_added


async def tag_notes_batch_serially(
    notes: List[Dict[str, Any]],
    model: str = DEFAULT_AI_MODEL,
    base_url: str = "",
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    db_path: Optional[Path] = None,
    log_fn: Optional[Callable[[str, str], Awaitable[None]]] = None,
    enable_post_tag: bool = True,
    enable_insurance_sales_check: bool = False,
    api_key: str = "",
    provider: str = "",
    models: Optional[List[str]] = None,
    ignore_creator_cache: bool = False,
) -> Dict[str, Any]:
    """
    Sequentially validate all notes in-place using the configured LLM backend (one-by-one under global lock).
    Supports independent post intent verification (`enable_post_tag`) and creator insurance-sales
    homepage verification (`enable_insurance_sales_check`), sharing one serialized model queue.

    后端由 `provider` / `base_url` / `api_key` 决定：本机地址走 Ollama，
    非本机地址走 OpenAI 兼容远程 API（如 NVIDIA NIM）。
    远程 API 模式不采集/打印本机内存、Swap 等性能信息，避免终端噪音。
    """

    async def _emit(message: str, level: str = "info") -> None:
        if level == "warning":
            utils.logger.warning(message)
        elif level == "error":
            utils.logger.error(message)
        else:
            utils.logger.info(message)
        if log_fn:
            try:
                await log_fn(message, level)
            except Exception:
                pass

    summary: Dict[str, Any] = {
        "total": len(notes),
        "checked_count": 0,
        "failed_count": 0,
        "marketing_count": 0,
        "real_voice_count": 0,
        "insurance_sales_count": 0,
        "creator_results": {},
        "swap_occurred": False,
        "before_snapshot": {},
        "after_snapshot": {},
    }
    if not notes or (not enable_post_tag and not enable_insurance_sales_check):
        return summary

    # 幂等：同一批次内重复出现的帖子只保留第一条，避免重复模型调用与结果互相覆盖
    seen_note_ids: set = set()
    uniq_notes: List[Dict[str, Any]] = []
    for _n in notes:
        _nid = str((_n or {}).get("note_id") or "")
        if _nid:
            if _nid in seen_note_ids:
                continue
            seen_note_ids.add(_nid)
        uniq_notes.append(_n)
    if len(uniq_notes) != len(notes):
        await asyncio.to_thread(
            utils.logger.info,
            f"[AI打标] 本批去重 {len(notes) - len(uniq_notes)} 条重复 note_id",
        )
    notes = uniq_notes
    summary["total"] = len(notes)

    tagger = LocalOllamaTagger(
        model=model,
        base_url=base_url,
        keep_alive=keep_alive,
        api_key=api_key,
        provider=provider,
        models=models,
    )
    remote_added, local_added = await _attach_default_fallbacks(tagger)
    if remote_added:
        await asyncio.to_thread(
            utils.logger.info,
            f"[AI打标] 已追加 {remote_added} 个备用远程模型作为次级候选",
        )
    if local_added:
        local_names = [c["name"] for c in tagger._candidates if not c["is_remote"]]
        await asyncio.to_thread(
            utils.logger.info,
            f"[AI打标] 已自动追加 {local_added} 个本机 Ollama 作为最后兜底: {', '.join(local_names)}",
        )

    if len(tagger.model_names) > 1:
        ordered_names = tagger.ordered_model_names
        reordered_hint = " · 已将曾超时/异常模型置后" if ordered_names != tagger.model_names else ""
        await asyncio.to_thread(
            utils.logger.info,
            f"[AI打标] 候选模型链（失败自动切换{reordered_hint}）: {' -> '.join(ordered_names)}",
        )

    async def _unload_ollama_model() -> None:
        """Immediately evict loaded Ollama model from 8GB unified RAM via keep_alive=0."""
        if tagger.is_remote:
            return  # 远程 API 无本地显存/内存占用，无需卸载
        import urllib.request

        def _post_unload() -> None:
            url = f"{tagger.base_url}/api/generate"
            body = json.dumps({"model": tagger.model, "keep_alive": 0}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=3.0):
                pass

        try:
            await asyncio.to_thread(_post_unload)
        except Exception:
            pass

    async def _check_mid_swap(
        stage_label: str, baseline_snap: Dict[str, Any], prev_swap_outs: int
    ) -> Tuple[int, bool]:
        mid_snap = await asyncio.to_thread(get_system_resource_snapshot)
        cur_so = mid_snap.get("swap_outs", 0)
        d_used = round(mid_snap.get("swap_used_mb", 0.0) - baseline_snap.get("swap_used_mb", 0.0), 1)
        avail_mb = float(mid_snap.get("available_ram_mb", 9999.0) or 0.0)
        should_abort = False
        if cur_so > prev_swap_outs:
            d_so = cur_so - prev_swap_outs
            await _emit(
                f"⚠️ [{stage_label}·发生Swap] 检测到新内存交换 (+{d_so} SwapOuts, Swap累计变化 {d_used:+.1f}MB, 当前可用内存 {avail_mb}MB)",
                "warning",
            )
            summary["swap_occurred"] = True
            prev_swap_outs = cur_so

            # Active 8GB thrashing protection: back off and abort batch if swap spikes critically
            if (d_so >= 25000 or d_used >= 500.0) and avail_mb < 750.0 and mid_snap.get("ollama_rss_mb", 0.0) > 100.0:
                await _emit(
                    f"🧹 [8GB内存保护] 检测到剧烈 Swap 抖动（可用仅 {avail_mb}MB，Swap {d_used:+.1f}MB），立即卸载 Ollama 模型并降温停顿...",
                    "warning",
                )
                await _unload_ollama_model()
                await asyncio.sleep(1.5)
                recheck_snap = await asyncio.to_thread(get_system_resource_snapshot)
                if recheck_snap.get("available_ram_mb", 9999.0) < 600.0 and d_used >= 800.0:
                    should_abort = True
                    await _emit(
                        "🛑 [8GB内存熔断] 物理可用内存过低，已提前中止本批剩余 AI 推理（保留已标结果，其余按规则降级）以防整机卡死。",
                        "warning",
                    )
        return prev_swap_outs, should_abort

    async with _GLOBAL_AI_LOCK:
        # 远程 API 不需要、也不应展示本机内存/Swap 等性能信息；本地 Ollama 才启用性能守护。
        use_local_perf_guard = not tagger.is_remote
        before_snap: Dict[str, Any] = {}
        prev_swap_outs = 0
        if use_local_perf_guard:
            before_snap = await asyncio.to_thread(get_system_resource_snapshot)
            # 前置内存保护：8GB 机器上如果模型仍常驻且可用内存已经很低，先卸载降温再开跑，
            # 否则整批推理都会跑在 Swap 抖动里（既慢又触发中途熔断）。
            _avail = float(before_snap.get("available_ram_mb") or 9999.0)
            _rss = float(before_snap.get("ollama_rss_mb") or 0.0)
            if _avail < MEMORY_PRECHECK_MIN_MB and _rss > 0:
                await _emit(
                    f"🧹 [内存前置保护] 开跑前可用内存仅 {_avail:.0f}MB 且 Ollama 占用 {_rss:.0f}MB，"
                    f"先卸载模型降温...",
                    "warning",
                )
                await _unload_ollama_model()
                for _ in range(4):
                    await asyncio.sleep(1.5)
                    recheck = await asyncio.to_thread(get_system_resource_snapshot)
                    if float(recheck.get("available_ram_mb") or 0.0) >= MEMORY_PRECHECK_RESUME_MB:
                        break
                before_snap = await asyncio.to_thread(get_system_resource_snapshot)
            summary["before_snapshot"] = before_snap
        mode_tags = []
        if enable_insurance_sales_check:
            mode_tags.append("作者保险销售校验")
        if enable_post_tag:
            mode_tags.append("帖子真实声音校验")
        if use_local_perf_guard:
            before_msg, before_warn = format_resource_log(
                before_snap,
                stage=f"AI打标开始({len(notes)}条, 模式:{'+'.join(mode_tags)}, 模型:{tagger.model}, think=false)",
            )
            await _emit(before_msg, "warning" if before_warn else "info")
        else:
            await _emit(
                f"🤖 [AI打标开始({len(notes)}条, 模式:{'+'.join(mode_tags)}, "
                f"模型:{tagger.model}, 远程API)]",
                "info",
            )

        t_batch_start = time.time()
        is_loopback = tagger.is_loopback
        consecutive_failures = 0
        max_consecutive_failures = 3
        aborted_by_guard = False
        try:
            async with httpx.AsyncClient(timeout=tagger.timeout_seconds, trust_env=not is_loopback) as client:
                if use_local_perf_guard:
                    prev_swap_outs = before_snap.get("swap_outs", 0)

                creator_cache: Dict[str, Dict[str, Any]] = {}
                verdict_keys: Dict[str, str] = {}
                pending_uids: Dict[str, Dict[str, Any]] = {}
                manual_non_sales_uids: set[str] = set()

                def _note_creator_flag(n: Dict[str, Any]) -> int:
                    raw = n.get("creator_is_insurance_sales", -1)
                    try:
                        return -1 if raw is None else int(raw)
                    except (TypeError, ValueError):
                        return -1

                async def _promote_author_sales_from_post(
                    uid: str,
                    nickname: str,
                    reason: str,
                    source: str,
                ) -> None:
                    """当前帖子本身为营销内容时，反推作者为保险销售并同步本批同作者笔记。"""
                    if not uid or uid in manual_non_sales_uids:
                        return
                    now_ms = int(time.time() * 1000)
                    verdict = {
                        "is_insurance_sales": 1,
                        "reason": reason,
                        "source": source,
                        "checked_ts": now_ms,
                        "nickname": nickname,
                    }
                    creator_cache[uid] = verdict
                    summary["creator_results"][uid] = verdict
                    if verdict_keys.get(uid):
                        _cache_creator_verdict(verdict_keys[uid], verdict)
                    await asyncio.to_thread(
                        _save_db_creator_insurance_result,
                        db_path, uid, 1, reason, source, now_ms,
                        nickname=nickname,
                    )
                    affected = 0
                    for other in notes:
                        if str(other.get("user_id") or "").strip() != uid:
                            continue
                        if _note_creator_flag(other) != 1:
                            affected += 1
                        other["creator_is_insurance_sales"] = 1
                        other["creator_insurance_reason"] = reason
                        other["ai_is_marketing"] = 1
                        other["quality_tag"] = "peer_marketing"
                        other["quality_reason"] = f"[保险销售识别] {reason}"
                    if affected:
                        summary["insurance_sales_count"] += affected
                    await _emit(
                        f"🛡️ [帖子反推作者] {nickname or uid} => 是保险销售 ({reason})",
                        "info",
                    )

                # Phase 1: Deduplicated creator insurance-sales classification
                if enable_insurance_sales_check:
                    for note in notes:
                        if aborted_by_guard:
                            break
                        uid = str(note.get("user_id") or "").strip()
                        if not uid or uid in creator_cache:
                            continue

                        now_ms = int(time.time() * 1000)
                        nickname = (note.get("nickname") or "").strip()
                        pre_flag = note.get("creator_is_insurance_sales", -1)
                        pre_reason = (note.get("creator_insurance_reason") or "").strip()
                        bio_desc = (note.get("_creator_desc") or "").strip()
                        recent_titles = _parse_titles_payload(note.get("_creator_recent_titles"))

                        db_prof = (
                            await asyncio.to_thread(_lookup_db_creator_profile, db_path, uid)
                            if db_path
                            else {}
                        )
                        if not nickname:
                            nickname = (db_prof.get("nickname") or "").strip()
                        if not bio_desc:
                            bio_desc = (db_prof.get("desc") or "").strip()
                        if not recent_titles:
                            recent_titles = db_prof.get("recent_note_titles") or []

                        verdict_keys[uid] = _creator_verdict_cache_key(
                            uid, nickname, bio_desc, list(recent_titles or [])
                        )

                        # 1a. 人工标记（运营后期修补）永久生效，优先于任何自动规则/帖子反推
                        db_is_manual = bool(
                            db_prof
                            and str(db_prof.get("insurance_sales_source") or "") == "manual"
                            and db_prof.get("is_insurance_sales") in (0, 1)
                        )
                        note_is_manual = bool(pre_flag in (0, 1) and "人工标记" in pre_reason)
                        if db_is_manual or note_is_manual:
                            manual_flag = int(db_prof["is_insurance_sales"]) if db_is_manual else int(pre_flag)
                            manual_reason = (
                                db_prof.get("insurance_sales_reason") if db_is_manual else pre_reason
                            ) or "人工标记（运营后期修补）"
                            if manual_flag == 0:
                                manual_non_sales_uids.add(uid)
                            creator_cache[uid] = {
                                "is_insurance_sales": manual_flag,
                                "reason": manual_reason,
                                "source": "cache",
                                "checked_ts": int((db_prof or {}).get("insurance_checked_ts") or now_ms),
                                "nickname": nickname,
                            }
                            await _emit(
                                f"🖐️ [作者人工标记] {nickname or uid} => 保险销售:"
                                f"{format_insurance_sales_label(manual_flag)} (人工结论优先)",
                                "info",
                            )
                            continue

                        if not ignore_creator_cache and _note_creator_flag(note) == 1 and pre_reason:
                            creator_cache[uid] = {
                                "is_insurance_sales": 1,
                                "reason": pre_reason,
                                "source": "cache",
                                "checked_ts": now_ms,
                                "nickname": nickname,
                            }
                            continue

                        # 1a-1. 当前帖子本身就是广告 -> 直接反推作者为销售；
                        # 当前帖子不是广告，才继续看作者主页的其他作品。
                        post_rule_hit, post_rule_reason = detect_obvious_insurance_marketing_note(
                            note.get("title"), note.get("desc") or note.get("content")
                        )
                        if post_rule_hit:
                            post_reason = (
                                f"当前帖子本身为保险营销内容（{post_rule_reason}），反推作者为保险销售"
                            )
                            verdict = {
                                "is_insurance_sales": 1,
                                "reason": post_reason,
                                "source": "rule_post_marketing",
                                "checked_ts": now_ms,
                                "nickname": nickname,
                            }
                            creator_cache[uid] = verdict
                            await asyncio.to_thread(
                                _save_db_creator_insurance_result,
                                db_path, uid, 1, post_reason, "rule_post_marketing", now_ms,
                                nickname=nickname, bio_desc=bio_desc, recent_titles=recent_titles,
                            )
                            await _emit(
                                f"🛡️ [帖子反推作者] {nickname or uid} => 是保险销售 ({post_reason})",
                                "info",
                            )
                            continue

                        if not ignore_creator_cache:
                            # 1a-2. 进程内画像缓存：同批/相邻批次同一作者直接复用，零模型调用
                            mem_verdict = _get_cached_creator_verdict(verdict_keys[uid], now_ms)
                            if mem_verdict is not None:
                                creator_cache[uid] = mem_verdict
                                await _emit(
                                    f"♻️ [作者画像缓存] {nickname or uid} => "
                                    f"保险销售:{format_insurance_sales_label(mem_verdict.get('is_insurance_sales'))} (命中进程内缓存)",
                                    "info",
                                )
                                continue

                            # 1a-3. Reuse pre-tagged or valid TTL DB cache (0 LLM calls)
                            if _note_creator_flag(note) == 0 and pre_reason:
                                creator_cache[uid] = {
                                    "is_insurance_sales": 0,
                                    "reason": pre_reason,
                                    "source": "cache",
                                    "checked_ts": now_ms,
                                    "nickname": nickname,
                                }
                                continue
                            if db_prof and is_creator_insurance_cache_valid(
                                db_prof.get("is_insurance_sales"),
                                db_prof.get("insurance_checked_ts"),
                                now_ms=now_ms,
                            ):
                                creator_cache[uid] = {
                                    "is_insurance_sales": int(db_prof["is_insurance_sales"]),
                                    "reason": db_prof.get("insurance_sales_reason") or "命中数据库历史画像缓存",
                                    "source": "cache",
                                    "checked_ts": int(db_prof["insurance_checked_ts"]),
                                    "nickname": nickname,
                                }
                                continue

                        # 1b. 词表分级：hard 零 token 直判；weak 只作为疑似信号交模型裁决
                        kw_level, kw_hit = classify_sales_keyword_hit(nickname, bio_desc)
                        weak_hint = ""
                        if kw_level == "hard":
                            rule_reason = f"昵称/主页简介包含明确保险从业特征词「{kw_hit}」"
                            verdict = {
                                "is_insurance_sales": 1,
                                "reason": rule_reason,
                                "source": "rule_profile",
                                "checked_ts": now_ms,
                                "nickname": nickname,
                            }
                            creator_cache[uid] = verdict
                            await asyncio.to_thread(
                                _save_db_creator_insurance_result,
                                db_path, uid, 1, rule_reason, "rule_profile", now_ms,
                                nickname=nickname, bio_desc=bio_desc, recent_titles=recent_titles,
                            )
                            await _emit(f"🛡️ [作者直判] {nickname or uid} => 是保险销售 ({rule_reason})", "info")
                            continue
                        if kw_level == "weak":
                            weak_hint = f"昵称/主页简介含疑似保险从业特征词「{kw_hit}」"

                        # 1b-2. 简介含保险/规划专业定位 + 多篇保险作品：零 token 直判，避免小模型被生活帖带偏
                        adv_hit, adv_reason = match_insurance_advisor_profile(
                            nickname=nickname,
                            bio_desc=bio_desc,
                            recent_titles=recent_titles,
                        )
                        if adv_hit:
                            verdict = {
                                "is_insurance_sales": 1,
                                "reason": adv_reason,
                                "source": "rule_advisor_profile",
                                "checked_ts": now_ms,
                                "nickname": nickname,
                            }
                            creator_cache[uid] = verdict
                            await asyncio.to_thread(
                                _save_db_creator_insurance_result,
                                db_path, uid, 1, adv_reason, "rule_advisor_profile", now_ms,
                                nickname=nickname, bio_desc=bio_desc, recent_titles=recent_titles,
                            )
                            await _emit(f"🛡️ [作者直判] {nickname or uid} => 是保险销售 ({adv_reason})", "info")
                            continue

                        # 1c. Homepage list evaluation (0ms skip if totally clean, else 1 Ollama call)
                        # 注意：命中 weak 词时不走"主页干净即非销售"的短路，必须让模型看到该线索后裁决
                        if bio_desc or recent_titles:
                            if not weak_hint and not has_insurance_homepage_signal(nickname, bio_desc, recent_titles):
                                clean_reason = f"主页简介与近期 {len(recent_titles)} 篇作品均无保险相关内容"
                                verdict = {
                                    "is_insurance_sales": 0,
                                    "reason": clean_reason,
                                    "source": "rule_homepage_clean",
                                    "checked_ts": now_ms,
                                    "nickname": nickname,
                                }
                                creator_cache[uid] = verdict
                                await asyncio.to_thread(
                                    _save_db_creator_insurance_result,
                                    db_path, uid, 0, clean_reason, "rule_homepage_clean", now_ms,
                                    nickname=nickname, bio_desc=bio_desc, recent_titles=recent_titles,
                                )
                                continue

                            t_creator = time.time()
                            try:
                                ai_creator = await tagger.classify_creator_insurance_sales(
                                    client, nickname=nickname, bio_desc=bio_desc,
                                    recent_titles=recent_titles, extra_hint=weak_hint,
                                )
                                consecutive_failures = 0
                                verdict = {
                                    "is_insurance_sales": int(ai_creator["is_insurance_sales"]),
                                    "reason": ai_creator["reason"],
                                    "source": "ai_homepage",
                                    "checked_ts": now_ms,
                                    "nickname": nickname,
                                }
                                creator_cache[uid] = verdict
                                await asyncio.to_thread(
                                    _save_db_creator_insurance_result,
                                    db_path, uid, verdict["is_insurance_sales"], verdict["reason"], "ai_homepage", now_ms,
                                    nickname=nickname, bio_desc=bio_desc, recent_titles=recent_titles,
                                )
                                ins_lbl = format_insurance_sales_label(verdict["is_insurance_sales"])
                                await _emit(
                                    f"🕵️ [作者AI画像] {nickname or uid} (样本{len(recent_titles)}条) => 保险销售:{ins_lbl} | 耗时 {round(time.time() - t_creator, 2)}s ({verdict['reason']})",
                                    "info",
                                )
                            except Exception as exc:
                                summary["failed_count"] += 1
                                consecutive_failures += 1
                                await _emit(f"⚠️ [作者AI画像失败] {nickname or uid}: {exc}", "warning")
                                if consecutive_failures >= max_consecutive_failures:
                                    aborted_by_guard = True
                                    await _emit(
                                        f"🛑 [Ollama熔断] 连续 {consecutive_failures} 次调用失败，提前中止本批剩余 AI 校验（降级使用规则结果）。",
                                        "warning",
                                    )
                                    break
                            if use_local_perf_guard:
                                prev_swap_outs, mem_abort = await _check_mid_swap("作者AI画像", before_snap, prev_swap_outs)
                                if mem_abort:
                                    aborted_by_guard = True
                                    break
                                await asyncio.sleep(0.05)
                        else:
                            # 主页简介与作品标题都没抓到：不再静默留 -1（UI 会长期显示“未核查”），
                            # 记录待补抓原因，由监控侧下一轮补抓作者主页后交给本地模型判定。
                            pending_uids[uid] = {
                                "user_id": uid,
                                "nickname": nickname,
                                "reason": "主页简介与作品列表均未采集，待补抓后由本地模型判定",
                            }

                    # 把本批结论写入进程内缓存，供后续批次幂等复用（无数据库时也生效）
                    for _uid, _v in creator_cache.items():
                        _cache_creator_verdict(verdict_keys.get(_uid, ""), _v)

                    summary["creator_results"] = creator_cache
                    summary["creator_pending"] = list(pending_uids.values())
                    for note in notes:
                        uid = str(note.get("user_id") or "").strip()
                        if uid and uid in creator_cache:
                            note["creator_is_insurance_sales"] = creator_cache[uid]["is_insurance_sales"]
                            note["creator_insurance_reason"] = creator_cache[uid]["reason"]
                        elif uid and uid in pending_uids:
                            note["creator_is_insurance_sales"] = -1
                            note["creator_insurance_reason"] = pending_uids[uid]["reason"]
                        if note.get("creator_is_insurance_sales") == 1:
                            summary["insurance_sales_count"] += 1

                # Phase 2: Post + comment evaluation (independent from creator insurance flag;
                # sales author only disqualifies the post body itself, never hides real buyer comments)
                for idx, note in enumerate(notes, 1):
                    if aborted_by_guard:
                        break
                    t_item = time.time()
                    nid = str(note.get("note_id") or "")
                    title_preview = (note.get("title") or "")[:24]
                    uid = str(note.get("user_id") or "").strip()

                    # 当前帖子本身命中广告规则时，先把作者反推为销售，后续主帖可直接走作者门控
                    if (
                        enable_insurance_sales_check
                        and uid
                        and uid not in manual_non_sales_uids
                        and _note_creator_flag(note) != 1
                    ):
                        post_hit, post_reason = detect_obvious_insurance_marketing_note(
                            note.get("title"), note.get("desc") or note.get("content")
                        )
                        if post_hit:
                            promote_reason = (
                                f"当前帖子本身为保险营销内容（{post_reason}），反推作者为保险销售"
                            )
                            await _promote_author_sales_from_post(
                                uid,
                                str(note.get("nickname") or "").strip(),
                                promote_reason,
                                "rule_post_marketing",
                            )

                    if not enable_post_tag:
                        if enable_insurance_sales_check and note.get("creator_is_insurance_sales") == 1:
                            ins_reason = (note.get("creator_insurance_reason") or "识别为保险销售人员").strip()
                            note.update({
                                "ai_is_marketing": 1,
                                "quality_tag": "peer_marketing",
                                "quality_reason": f"[保险销售识别] {ins_reason}",
                            })
                            summary["marketing_count"] += 1
                            await _emit(
                                f"🛡️ [作者保险销售标注 {idx}/{len(notes)}] {nid} 《{title_preview}》 => 主帖归为营销（未开启帖子/评论真实声音模型打标）",
                                "info",
                            )
                        continue

                    try:
                        res = await tagger.classify_single_note(client, note, db_path=db_path)
                        used_model = str(res.get("ai_model") or tagger.model or "").lower()
                        is_small_model = any(tok in used_model for tok in ("0.8b", "2b", "nano", "30b"))
                        if is_small_model:
                            raw_pool = list(getattr(tagger, "models", None) or getattr(tagger, "fallback_models", None) or [])
                            large_candidates = [
                                m for m in raw_pool
                                if m and not any(tok in str(m).lower() for tok in ("0.8b", "2b", "nano", "30b", "550b"))
                            ]
                            for preferred in ("nvidia/nemotron-3.5-super-vl-120b-a12b", "qwen/qwen4-35b-a3b"):
                                if preferred not in large_candidates:
                                    large_candidates.append(preferred)
                            for large_model in large_candidates[:1]:
                                try:
                                    retry_tagger = LocalOllamaTagger(
                                        model=large_model,
                                        base_url=getattr(tagger, "base_url", ""),
                                        api_key=getattr(tagger, "api_key", ""),
                                    )
                                    res_large = await retry_tagger.classify_single_note(client, note, db_path=db_path)
                                    res = res_large
                                    await _emit(
                                        f"🔁 [大模型复核] {nid} 小模型({used_model})已由大模型({large_model})重试覆盖",
                                        "info",
                                    )
                                except Exception as retry_err:
                                    await _emit(
                                        f"⚠️ [大模型复核跳过] {nid} {large_model} 重试失败，保留小模型结果: {retry_err}",
                                        "warning",
                                    )
                        consecutive_failures = 0
                        note.update(res)
                        summary["checked_count"] += 1
                        if res["ai_is_marketing"] == 1:
                            summary["marketing_count"] += 1
                        if res["has_real_user_voice"] == 1:
                            summary["real_voice_count"] += 1

                        # 主帖被模型判定为营销内容，但作者此前未被判销售 -> 用帖子反推作者为销售
                        if (
                            enable_insurance_sales_check
                            and res.get("ai_is_marketing") == 1
                            and uid
                            and uid not in manual_non_sales_uids
                            and _note_creator_flag(note) != 1
                        ):
                            ai_reason = str(res.get("ai_tag_reason") or "营销帖").strip()[:160]
                            promote_reason = (
                                f"当前帖子被判定为保险营销内容（{ai_reason}），反推作者为保险销售"
                            )
                            await _promote_author_sales_from_post(
                                uid,
                                str(note.get("nickname") or "").strip(),
                                promote_reason,
                                "ai_post_marketing",
                            )

                        voice_lbl = format_real_user_voice_label(res["has_real_user_voice"], res["real_user_voice_location"])
                        mkt_lbl = "营销" if res["ai_is_marketing"] == 1 else "非营销"
                        ins_type_lbl = res.get("insurance_type") or "-"
                        deal_lbl = res.get("deal_label") or ""
                        deal_suffix = f" | 成交机会: {deal_lbl}({res.get('deal_score', 0)})" if deal_lbl else ""
                        await _emit(
                            f"🤖 [AI打标 {idx}/{len(notes)}] {nid} 《{title_preview}》 => {mkt_lbl} | 真实用户声音: {voice_lbl} | 保险类型: {ins_type_lbl}{deal_suffix} | 耗时 {round(time.time() - t_item, 2)}s ({res['ai_tag_reason']})",
                            "success" if res.get("has_real_user_voice") == 1 else "info",
                        )
                    except Exception as exc:
                        summary["failed_count"] += 1
                        consecutive_failures += 1
                        await _emit(
                            f"⚠️ [AI打标失败 {idx}/{len(notes)}] {nid} 《{title_preview}》降级保留原规则属性: {exc}",
                            "warning",
                        )
                        if consecutive_failures >= max_consecutive_failures:
                            aborted_by_guard = True
                            await _emit(
                                f"🛑 [Ollama熔断] 连续 {consecutive_failures} 次调用失败，提前中止本批剩余 AI 校验（降级保留原规则属性）。",
                                "warning",
                            )
                            break

                    if use_local_perf_guard:
                        prev_swap_outs, mem_abort = await _check_mid_swap(f"AI打标 {idx}/{len(notes)}", before_snap, prev_swap_outs)
                        if mem_abort:
                            aborted_by_guard = True
                            break
                        await asyncio.sleep(0.05)
        except Exception as outer_exc:
            await _emit(f"⚠️ [AI打标异常中断] 模型调用异常，降级使用原规则结果: {outer_exc}", "warning")

        after_snap: Dict[str, Any] = {}
        after_warn = False
        if use_local_perf_guard:
            after_snap = await asyncio.to_thread(get_system_resource_snapshot)
            after_msg, after_warn = format_resource_log(
                after_snap,
                stage=f"AI打标完成(成功{summary['checked_count']}/{len(notes)}, 总耗时{round(time.time() - t_batch_start, 2)}s, keep_alive={tagger.keep_alive})",
                baseline=before_snap,
            )
            summary["swap_occurred"] = summary["swap_occurred"] or after_warn
            await _emit(after_msg, "warning" if after_warn else "info")

            if after_snap.get("ollama_rss_mb", 0.0) > 100.0 and (
                after_warn
                or after_snap.get("pressure_level") == "high_swap"
                or float(after_snap.get("available_ram_mb", 9999.0) or 0.0) < 1200.0
            ):
                await _unload_ollama_model()
                await _emit("🧹 [8GB内存保护] 本批打标结束且存在内存压力，已立即释放 Ollama 模型显存/内存。", "info")
        else:
            await _emit(
                f"✅ [AI打标完成] 成功 {summary['checked_count']}/{len(notes)} 条，"
                f"总耗时 {round(time.time() - t_batch_start, 2)}s",
                "info",
            )
        summary["after_snapshot"] = after_snap

    return summary
