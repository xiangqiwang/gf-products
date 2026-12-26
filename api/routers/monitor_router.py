# -*- coding: utf-8 -*-
import asyncio
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Any, Optional, List, Dict
from api.services.monitor_service import (
    DEFAULT_AI_EVAL_BATCH_SIZE,
    DEFAULT_EMAIL_MAX_WAIT_MINUTES,
    DEFAULT_EMAIL_REAL_VOICE_THRESHOLD,
    DEFAULT_EMAIL_SCHEDULE_TIMES,
    DEFAULT_MONITOR_KEYWORDS,
    monitor_service,
)
from api.services.env_check_service import env_check_service
from tools.local_ai_tagger import (
    DEFAULT_AI_API_KEY,
    DEFAULT_AI_API_KEYS_TEXT,
    DEFAULT_AI_MODEL,
    REMOTE_AI_MODELS,
    list_available_ai_models,
    probe_available_remote_models,
)
from tools.keyword_derivation import build_derivation_map as _build_derivation_map

router = APIRouter(prefix="/monitor", tags=["monitor"])


class ReceiverRuleItem(BaseModel):
    name: Optional[str] = ""
    email: Optional[str] = ""
    keywords: Optional[str] = ""
    exclude_keywords: Optional[str] = ""


class ReceiverConfigRequest(BaseModel):
    super_receiver_emails: Optional[str] = None
    receiver_emails: Optional[str] = None
    classified_exclude_keywords: Optional[str] = ""
    receiver_rules: Optional[List[ReceiverRuleItem]] = None


class SalesKeywordsConfigRequest(BaseModel):
    hard_keywords: Optional[List[str]] = None
    weak_keywords: Optional[List[str]] = None


class AiModelsRequest(BaseModel):
    api_key: Optional[str] = None


class EnvCheckRequest(BaseModel):
    probe_detail: Optional[bool] = True
    keywords: Optional[str] = "猫咪"
    search_sort_type: Optional[str] = "latest"
    sender_email: Optional[str] = ""
    auth_code: Optional[str] = ""


class MonitorStartRequest(BaseModel):
    title: Optional[str] = "小红书实时监控"
    keywords: Optional[str] = DEFAULT_MONITOR_KEYWORDS
    interval_minutes: Optional[int] = 60
    email_dispatch_mode: Optional[str] = "count"
    email_first_delay_minutes: Optional[int] = 10
    email_interval_minutes: Optional[int] = 60
    email_schedule_times: Optional[List[str]] = Field(
        default_factory=lambda: list(DEFAULT_EMAIL_SCHEDULE_TIMES)
    )
    ai_eval_batch_size: Optional[int] = DEFAULT_AI_EVAL_BATCH_SIZE
    email_real_voice_threshold: Optional[int] = DEFAULT_EMAIL_REAL_VOICE_THRESHOLD
    email_max_wait_minutes: Optional[int] = DEFAULT_EMAIL_MAX_WAIT_MINUTES
    max_notes_count: Optional[int] = 200
    start_date: Optional[str] = ""
    end_date: Optional[str] = ""
    search_sort_type: Optional[str] = "latest"
    enable_comments: Optional[bool] = True
    enable_sub_comments: Optional[bool] = True
    enable_peer_filter: Optional[bool] = True
    peer_filter_action: Optional[str] = "tag"
    exclude_verified_users: Optional[bool] = True
    real_user_keywords: Optional[str] = ""
    peer_author_keywords: Optional[str] = ""
    peer_title_keywords: Optional[str] = ""
    peer_text_keywords: Optional[str] = ""
    peer_emoji_threshold: Optional[int] = 3
    max_text_length: Optional[int] = 0
    main_mandatory_keyword: Optional[str] = ""
    exclude_keywords: Optional[str] = ""
    enable_ai_tag: Optional[bool] = True
    enable_insurance_sales_check: Optional[bool] = True
    only_send_real_user_voice: Optional[bool] = True
    ai_model: Optional[str] = DEFAULT_AI_MODEL
    ai_keep_alive: Optional[str] = "90s"
    ai_api_key: Optional[str] = DEFAULT_AI_API_KEYS_TEXT or DEFAULT_AI_API_KEY
    sender_email: Optional[str] = "pagetmore@126.com"
    auth_code: Optional[str] = "GQZhDcvnAWhE7mAz"
    sender_pool: Optional[Any] = ""
    receiver_emails: Optional[str] = "pagetmore2@126.com"
    classified_exclude_keywords: Optional[str] = ""
    receiver_rules: Optional[List[ReceiverRuleItem]] = None


class TestEmailRequest(BaseModel):
    sender_email: str
    auth_code: str
    receiver_emails: Optional[str] = ""
    sender_pool: Optional[Any] = ""
    classified_exclude_keywords: Optional[str] = ""
    receiver_rules: Optional[List[ReceiverRuleItem]] = None
    keywords: Optional[str] = ""
    include_sample_report: Optional[bool] = True


@router.get("/status")
async def get_monitor_status():
    """获取当前实时监控运行状态与指标"""
    return await monitor_service.get_status()


@router.get("/keyword_derivation")
async def get_keyword_derivation(keywords: str = ""):
    """预览主关键词将派生出的搜索词（主词 -> 派生词映射），供 WebUI 实时展示。"""
    return {"map": _build_derivation_map(keywords)}


@router.post("/start")
async def start_monitor_task(request: MonitorStartRequest):
    """启动小红书实时监控任务"""
    if not (request.keywords or "").strip():
        raise HTTPException(status_code=400, detail="监控关键词不能为空")
    data = request.model_dump() if hasattr(request, "model_dump") else request.dict()
    res = await monitor_service.start_monitor(data)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("msg", "启动监控失败"))
    return res


@router.post("/stop")
async def stop_monitor_task():
    """停止实时监控任务"""
    res = await monitor_service.stop_monitor()
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("msg", "停止监控失败"))
    return res


@router.post("/test_email")
async def test_email_endpoint(request: TestEmailRequest):
    """测试 126 邮箱发信连通性（默认附带正文汇总表与自动导出 Excel 附件）"""
    if not request.sender_email or not request.auth_code:
        raise HTTPException(status_code=400, detail="发件邮箱与授权码均不能为空")
    raw_rules = [
        (r.model_dump() if hasattr(r, "model_dump") else r.dict())
        for r in (request.receiver_rules or [])
    ]
    has_rule_email = any((r.get("email") or "").strip() for r in raw_rules)
    if not (request.receiver_emails or "").strip() and not has_rule_email:
        raise HTTPException(status_code=400, detail="请至少填写超级收件箱或一个有效分类收件箱地址")
    res = await monitor_service.test_email(
        sender_email=request.sender_email,
        auth_code=request.auth_code,
        receiver_emails=(request.receiver_emails or ""),
        sender_pool=request.sender_pool or "",
        receiver_rules=raw_rules,
        keywords=request.keywords or "",
        include_sample_report=True if request.include_sample_report is None else bool(request.include_sample_report),
    )
    if not res.get("success") and int(res.get("sender_pool_count", 1) or 1) <= 1:
        raise HTTPException(status_code=400, detail=res.get("msg", "邮件测试失败"))
    return res


@router.get("/receiver_config")
async def get_receiver_config():
    """读取已保存的超级收件箱与分类收件箱关键词映射配置"""
    return await monitor_service.load_receiver_config()


@router.post("/receiver_config")
async def save_receiver_config(request: ReceiverConfigRequest):
    """保存超级收件箱与分类收件箱关键词映射配置（同时热更新运行中监控任务）"""
    super_raw = (
        request.super_receiver_emails
        if request.super_receiver_emails is not None
        else (request.receiver_emails if request.receiver_emails is not None else "")
    )
    raw_rules = [
        (r.model_dump() if hasattr(r, "model_dump") else r.dict())
        for r in (request.receiver_rules or [])
    ]
    return await monitor_service.save_receiver_config(
        super_receiver_emails=super_raw,
        receiver_rules=raw_rules,
        classified_exclude_keywords=request.classified_exclude_keywords or "",
        apply_to_running=True,
    )


@router.get("/sales_keywords_config")
async def get_sales_keywords_config():
    """读取保险销售识别词表（hard=直判 / weak=疑似信号交模型裁决）"""
    return await monitor_service.load_sales_keywords_config()


@router.post("/sales_keywords_config")
async def save_sales_keywords_config(request: SalesKeywordsConfigRequest):
    """保存保险销售识别词表；运行中的监控按文件 mtime 自动热加载"""
    res = await monitor_service.save_sales_keywords_config(
        hard_keywords=request.hard_keywords,
        weak_keywords=request.weak_keywords,
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("msg", "保存失败"))
    return res


class ReviewActionRequest(BaseModel):
    review_note: Optional[str] = ""


@router.get("/review_queue")
async def get_review_queue(status: str = "pending", limit: int = 200):
    """门控误伤复核池列表"""
    return await monitor_service.list_review_queue(status=status, limit=limit)


@router.post("/review_queue/{note_id}/approve")
async def approve_review_item(note_id: str, request: Optional[ReviewActionRequest] = None):
    """复核通过：恢复作者为非销售，并重跑该帖打标"""
    res = await monitor_service.review_note_action(
        note_id, "approved", (request.review_note if request else "") or ""
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("msg", "操作失败"))
    return res


@router.post("/review_queue/{note_id}/reject")
async def reject_review_item(note_id: str, request: Optional[ReviewActionRequest] = None):
    """复核驳回：维持销售判定"""
    res = await monitor_service.review_note_action(
        note_id, "rejected", (request.review_note if request else "") or ""
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("msg", "操作失败"))
    return res


@router.get("/records")
async def get_monitor_records(limit: int = 20):
    """获取监控巡检历史流水记录"""
    return await monitor_service.get_records(limit=limit)


@router.post("/resume")
async def resume_monitor():
    """重新扫码后恢复监控"""
    return await monitor_service.resume_after_login()


@router.get("/ai_models")
async def get_supported_ai_models(api_key: Optional[str] = None):
    """获取 NVIDIA NIM 云端模型 + 本机已安装 Ollama 模型。"""
    return await list_available_ai_models(api_key=(api_key or "").strip() or None)


@router.post("/ai_models")
async def get_supported_ai_models_with_key(request: Optional[AiModelsRequest] = None):
    """前端使用 POST 携带 UI 输入的 NIM Key 刷新模型列表，避免 key 出现在 URL。"""
    key = ((request.api_key if request else "") or "").strip() or None
    return await list_available_ai_models(api_key=key)


def _format_probe_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """把探测结果整理成弹窗/接口统一格式（补上模型中文标签）。"""
    label_map = {m["name"]: m["label"] for m in REMOTE_AI_MODELS}
    available = result.get("available") or []
    return {
        "available": available,
        "models": [
            {"name": name, "label": label_map.get(name, name)}
            for name in available
        ],
        "unavailable": result.get("unavailable") or {},
    }


@router.post("/probe_ai_models")
async def probe_ai_models_for_start(request: Optional[AiModelsRequest] = None):
    """点击启动任务时实测本轮可成功打标的远程模型，供弹窗勾选（强制重新探测，不用缓存）。"""
    key = ((request.api_key if request else "") or "").strip() or None
    result = await probe_available_remote_models(api_key=key, force=True, timeout_seconds=10.0)
    return _format_probe_result(result)


@router.post("/probe_ai_models/stream")
async def probe_ai_models_stream(request: Optional[AiModelsRequest] = None):
    """弹窗用 SSE 流式接口：每批（6 个）测完即推送进度，最后推送实测结果。

    事件格式（``data: {json}``）：
    - ``{"type": "progress", "done": 6, "total": 18}``
    - ``{"type": "done", "result": {"available": [...], "models": [...], "unavailable": {...}}}``
    - ``{"type": "error", "message": "..."}``
    """
    key = ((request.api_key if request else "") or "").strip() or None
    queue: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()

    async def _progress(done: int, total: int) -> None:
        await queue.put({"type": "progress", "done": done, "total": total})

    async def _runner() -> None:
        try:
            result = await probe_available_remote_models(
                api_key=key,
                force=True,
                timeout_seconds=10.0,
                progress_cb=_progress,
            )
            await queue.put({"type": "done", "result": _format_probe_result(result)})
        except Exception as exc:
            await queue.put({"type": "error", "message": f"{type(exc).__name__}: {exc}"})

    async def _event_stream():
        task = asyncio.create_task(_runner())
        try:
            while True:
                item = await queue.get()
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                if item.get("type") in ("done", "error"):
                    break
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/check_env")
async def check_environment(request: Optional[EnvCheckRequest] = None):
    """一键运行环境体检（模拟真实爬虫发包：网络/分流IP、CDP浏览器与Cookie、selfinfo+search+feed探活、数据库与邮箱SMTP鉴权）"""
    probe_detail = True if request is None or request.probe_detail is None else bool(request.probe_detail)
    keywords = (request.keywords if request and request.keywords else "猫咪").strip() or "猫咪"
    sort_type = (request.search_sort_type if request and request.search_sort_type else "latest").strip() or "latest"
    sender_email = (request.sender_email if request and request.sender_email else "").strip()
    auth_code = (request.auth_code if request and request.auth_code else "").strip()
    return await env_check_service.run_full_check(
        probe_detail=probe_detail,
        keywords=keywords,
        search_sort_type=sort_type,
        sender_email=sender_email,
        auth_code=auth_code,
    )
