# -*- coding: utf-8 -*-
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime
from sqlalchemy import select

from database.db_session import get_session
from database.models import TopicTask, TopicSubTask
from api.services.llm import generate_keywords_from_topic
from api.services.topic_scheduler import topic_scheduler
from api.services.crawler_manager import crawler_manager

router = APIRouter(prefix="/topic", tags=["topic"])


class TopicAnalyzeRequest(BaseModel):
    title: str


class TopicStartRequest(BaseModel):
    title: str
    platforms: List[str]
    keywords: List[str]
    crawler_type: str = "search"
    start_date: Optional[str] = ""
    end_date: Optional[str] = ""
    max_notes_count: Optional[int] = 20
    weibo_exclude_verified_users: Optional[bool] = True
    max_text_length: Optional[int] = 50
    main_mandatory_keyword: Optional[str] = ""
    exclude_keywords: Optional[str] = ""
    enable_peer_filter: Optional[bool] = True
    peer_filter_action: Optional[str] = "tag"
    real_user_keywords: Optional[str] = ""
    peer_author_keywords: Optional[str] = ""
    peer_title_keywords: Optional[str] = ""
    peer_text_keywords: Optional[str] = ""
    peer_emoji_threshold: Optional[int] = 3
    search_sort_type: Optional[str] = "latest"
    enable_comments: Optional[bool] = True
    enable_sub_comments: Optional[bool] = False


@router.post("/analyze")
async def analyze_topic(request: TopicAnalyzeRequest):
    """Analyze theme and output keywords"""
    if not request.title.strip():
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    keywords = await generate_keywords_from_topic(request.title)
    return {"keywords": keywords}


@router.post("/start")
async def start_topic(request: TopicStartRequest):
    """Create a topic and start the sequential queue"""
    if not request.title.strip():
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    if not request.platforms:
        raise HTTPException(status_code=400, detail="Please select at least one platform")
    if not request.keywords:
        raise HTTPException(status_code=400, detail="Please provide at least one keyword")

    # Check if a topic task or simple crawler is already running
    if topic_scheduler.active_topic_id is not None:
        raise HTTPException(status_code=400, detail="Another topic task is currently running")
    if crawler_manager.process and crawler_manager.process.poll() is None:
        raise HTTPException(status_code=400, detail="A standard crawler task is currently running")

    # 1. Save to DB
    topic_id = None
    try:
        from database.db_session import create_tables
        await create_tables()
        async with get_session() as session:
            if session:
                # Create TopicTask
                task = TopicTask(
                    title=request.title,
                    crawler_type=request.crawler_type,
                    platforms=",".join(request.platforms),
                    keywords=",".join(request.keywords),
                    status="pending",
                    start_date=request.start_date or "",
                    end_date=request.end_date or "",
                    max_notes_count=request.max_notes_count or 20,
                    weibo_exclude_verified_users=1 if request.weibo_exclude_verified_users is not False else 0,
                    max_text_length=request.max_text_length if request.max_text_length is not None else 50,
                    main_mandatory_keyword=request.main_mandatory_keyword.strip() if request.main_mandatory_keyword else "",
                    exclude_keywords=request.exclude_keywords.strip() if request.exclude_keywords else "",
                    enable_peer_filter=1 if request.enable_peer_filter is not False else 0,
                    peer_filter_action=request.peer_filter_action or "tag",
                    real_user_keywords=request.real_user_keywords.strip() if request.real_user_keywords else "",
                    peer_author_keywords=request.peer_author_keywords.strip() if request.peer_author_keywords else "",
                    peer_title_keywords=request.peer_title_keywords.strip() if request.peer_title_keywords else "",
                    peer_text_keywords=request.peer_text_keywords.strip() if request.peer_text_keywords else "",
                    peer_emoji_threshold=request.peer_emoji_threshold if request.peer_emoji_threshold is not None else 3,
                    search_sort_type=request.search_sort_type or "latest",
                    enable_comments=1 if request.enable_comments is not False else 0,
                    enable_sub_comments=1 if request.enable_sub_comments is True else 0
                )
                session.add(task)
                await session.flush()
                topic_id = task.id

                # Create TopicSubTasks: Expand matrix across sort_type -> platform -> keyword
                sort_types = [s.strip() for s in (request.search_sort_type or "latest").split(",") if s.strip()]
                if not sort_types:
                    sort_types = ["latest"]

                for sort_type in sort_types:
                    for platform in request.platforms:
                        for keyword in request.keywords:
                            subtask = TopicSubTask(
                                topic_task_id=topic_id,
                                platform=platform,
                                keyword=keyword,
                                search_sort_type=sort_type,
                                status="pending"
                            )
                            session.add(subtask)
                await session.commit()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to initialize topic task: {e}")

    # 2. Trigger Scheduler
    started = await topic_scheduler.start_topic(topic_id)
    if not started:
        raise HTTPException(status_code=500, detail="Failed to launch topic scheduler")

    return {"status": "ok", "topic_id": topic_id}


@router.post("/stop")
async def stop_topic():
    """Stop currently active topic task"""
    stopped = await topic_scheduler.stop_topic()
    if not stopped:
        raise HTTPException(status_code=400, detail="No active topic task is running")
    return {"status": "ok"}


@router.get("/status")
async def get_topic_status():
    """Get currently running topic progress"""
    return await topic_scheduler.get_progress()


@router.get("/list")
async def get_topics(limit: int = 20):
    """Get topic history list"""
    try:
        async with get_session() as session:
            if session:
                res = await session.execute(
                    select(TopicTask)
                    .order_by(TopicTask.id.desc())
                    .limit(limit)
                )
                tasks = res.scalars().all()
                return {"topics": [
                    {
                        "id": t.id,
                        "title": t.title,
                        "crawler_type": t.crawler_type,
                        "platforms": t.platforms.split(",") if t.platforms else [],
                        "keywords": t.keywords.split(",") if t.keywords else [],
                        "status": t.status,
                        "start_time": t.start_time or "-",
                        "end_time": t.end_time or "-",
                        "created_at": t.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    } for t in tasks
                ]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/detail/{topic_id}")
async def get_topic_detail(topic_id: int):
    """Get details of a topic and its subtasks queue status"""
    try:
        async with get_session() as session:
            if session:
                # Get topic task
                res = await session.execute(select(TopicTask).where(TopicTask.id == topic_id))
                t = res.scalar_one_or_none()
                if not t:
                    raise HTTPException(status_code=404, detail="Topic task not found")

                # Get subtasks
                sub_res = await session.execute(
                    select(TopicSubTask)
                    .where(TopicSubTask.topic_task_id == topic_id)
                    .order_by(TopicSubTask.id.asc())
                )
                subtasks = sub_res.scalars().all()

                return {
                    "topic": {
                        "id": t.id,
                        "title": t.title,
                        "crawler_type": t.crawler_type,
                        "platforms": t.platforms.split(",") if t.platforms else [],
                        "keywords": t.keywords.split(",") if t.keywords else [],
                        "status": t.status,
                        "start_time": t.start_time or "-",
                        "end_time": t.end_time or "-"
                    },
                    "subtasks": [
                        {
                            "id": s.id,
                            "platform": s.platform,
                            "keyword": s.keyword,
                            "search_sort_type": getattr(s, "search_sort_type", "latest") or "latest",
                            "status": s.status,
                            "start_time": s.start_time or "-",
                            "end_time": s.end_time or "-",
                            "collected_count": s.collected_count,
                            "error_message": s.error_message
                        } for s in subtasks
                    ]
                }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
