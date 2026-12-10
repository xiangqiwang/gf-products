# -*- coding: utf-8 -*-
import asyncio
from datetime import datetime
from typing import Optional, List
from sqlalchemy import select, update

from database.db_session import get_session
from database.models import TopicTask, TopicSubTask
from api.schemas import CrawlerStartRequest, PlatformEnum, LoginTypeEnum, CrawlerTypeEnum, SaveDataOptionEnum
from api.services.crawler_manager import crawler_manager
from tools.utils import utils


class TopicScheduler:
    def __init__(self):
        self.active_topic_id: Optional[int] = None
        self._run_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self.total_rounds = 0
        self.current_round = 0

    async def start_topic(self, topic_id: int) -> bool:
        """Start the sequential queue for a topic task"""
        async with self._lock:
            if self.active_topic_id is not None:
                return False

            self.active_topic_id = topic_id
            self._run_task = asyncio.create_task(self._run_loop(topic_id))
            return True

    async def stop_topic(self) -> bool:
        """Stop the currently running topic task and terminate subprocess"""
        async with self._lock:
            if self.active_topic_id is None:
                return False

            topic_id = self.active_topic_id
            # Terminate active crawler process
            await crawler_manager.stop()
            
            # Cancel the scheduler loop task
            if self._run_task:
                self._run_task.cancel()
                self._run_task = None

            # Mark in DB
            try:
                async with get_session() as session:
                    if session:
                        # Update subtasks
                        await session.execute(
                            update(TopicSubTask)
                            .where(TopicSubTask.topic_task_id == topic_id)
                            .where(TopicSubTask.status.in_(["pending", "running"]))
                            .values(status="failed", error_message="Cancelled by user", end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                        )
                        # Update topic task
                        await session.execute(
                            update(TopicTask)
                            .where(TopicTask.id == topic_id)
                            .values(status="stopped", end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                        )
                        await session.commit()
            except Exception as e:
                utils.logger.error(f"[TopicScheduler] Error updating DB on stop: {e}")

            await crawler_manager.add_system_log(f"Topic task {topic_id} manually stopped by user", "warning")
            self.active_topic_id = None
            return True

    async def get_progress(self) -> dict:
        """Get the current progress of the scheduler"""
        if self.active_topic_id is None:
            return {"active": False}
        return {
            "active": True,
            "topic_id": self.active_topic_id,
            "total_rounds": self.total_rounds,
            "current_round": self.current_round
        }

    async def _run_loop(self, topic_id: int):
        """Background loop executing subtasks sequentially"""
        try:
            # 1. Fetch topic task configuration
            topic_task: Optional[TopicTask] = None
            subtasks: List[TopicSubTask] = []
            
            async with get_session() as session:
                if session:
                    res = await session.execute(select(TopicTask).where(TopicTask.id == topic_id))
                    topic_task = res.scalar_one_or_none()
                    if topic_task:
                        # Mark topic task as running
                        topic_task.status = "running"
                        topic_task.start_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        await session.commit()
                        
                        # Fetch subtasks ordered by id
                        sub_res = await session.execute(
                            select(TopicSubTask)
                            .where(TopicSubTask.topic_task_id == topic_id)
                            .order_by(TopicSubTask.id.asc())
                        )
                        subtasks = list(sub_res.scalars().all())

            if not topic_task or not subtasks:
                await crawler_manager.add_system_log(f"Topic task {topic_id} has no configuration or subtasks. Aborting.", "error")
                self.active_topic_id = None
                return

            self.total_rounds = len(subtasks)
            self.current_round = 0
            
            await crawler_manager.add_system_log(
                f"Starting Topic: '{topic_task.title}'. Total tasks in queue: {self.total_rounds}.", "info"
            )

            # 2. Iterate and run each subtask
            for index, subtask in enumerate(subtasks):
                self.current_round = index + 1
                
                # Check for cancellation
                if self.active_topic_id is None:
                    break

                # Update subtask status to running
                subtask_id = subtask.id
                async with get_session() as session:
                    if session:
                        await session.execute(
                            update(TopicSubTask)
                            .where(TopicSubTask.id == subtask_id)
                            .values(status="running", start_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                        )
                        await session.commit()

                sort_display_map = {"latest": "最新", "general": "综合", "popular": "热门"}
                sub_sort = getattr(subtask, "search_sort_type", "latest") or "latest"
                sort_display = sort_display_map.get(sub_sort, sub_sort)

                await crawler_manager.add_system_log(
                    f"Round {self.current_round}/{self.total_rounds}: Platform: {subtask.platform.upper()} | Sort: {sort_display} | Keyword: '{subtask.keyword}' - STARTING",
                    "info"
                )

                # Construct CrawlerStartRequest
                # Default start parameters similar to standard CrawlerStartRequest
                request = CrawlerStartRequest(
                    platform=PlatformEnum(subtask.platform),
                    login_type=LoginTypeEnum.QRCODE,
                    crawler_type=CrawlerTypeEnum(topic_task.crawler_type),
                    keywords=subtask.keyword,
                    enable_comments=True if getattr(topic_task, "enable_comments", 1) == 1 else False,
                    enable_sub_comments=True if getattr(topic_task, "enable_sub_comments", 0) == 1 else False,
                    save_option=SaveDataOptionEnum.SQLITE,
                    headless=False,
                    max_notes_count=topic_task.max_notes_count or 20,
                    start_date=topic_task.start_date or "",
                    end_date=topic_task.end_date or "",
                    search_sort_type=sub_sort,
                    weibo_exclude_verified_users=True if getattr(topic_task, "weibo_exclude_verified_users", 1) == 1 else False,
                    max_text_length=getattr(topic_task, "max_text_length", 50) if getattr(topic_task, "max_text_length", None) is not None else 50,
                    main_mandatory_keyword=getattr(topic_task, "main_mandatory_keyword", "") or "",
                    exclude_keywords=getattr(topic_task, "exclude_keywords", "") or "",
                    enable_peer_filter=True if getattr(topic_task, "enable_peer_filter", 1) == 1 else False,
                    peer_filter_action=getattr(topic_task, "peer_filter_action", "tag") or "tag",
                    real_user_keywords=getattr(topic_task, "real_user_keywords", "") or "",
                    peer_author_keywords=getattr(topic_task, "peer_author_keywords", "") or "",
                    peer_title_keywords=getattr(topic_task, "peer_title_keywords", "") or "",
                    peer_text_keywords=getattr(topic_task, "peer_text_keywords", "") or "",
                    peer_emoji_threshold=getattr(topic_task, "peer_emoji_threshold", 3) if getattr(topic_task, "peer_emoji_threshold", None) is not None else 3,
                    collect_source="topic",
                )

                # Start the crawler using crawler_manager
                success = await crawler_manager.start(request)
                if not success:
                    # Update subtask to failed
                    async with get_session() as session:
                        if session:
                            await session.execute(
                                update(TopicSubTask)
                                .where(TopicSubTask.id == subtask_id)
                                .values(status="failed", error_message="Failed to start subprocess", end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                            )
                            await session.commit()
                    await crawler_manager.add_system_log(
                        f"Round {self.current_round}/{self.total_rounds}: FAILED to start. Skipping to next.",
                        "error"
                    )
                    continue

                # Wait for the subprocess to complete by checking crawler_manager.status
                while True:
                    await asyncio.sleep(1.0)
                    if crawler_manager.status == "idle":
                        break
                    # If stopped or error in crawler_manager
                    if crawler_manager.status in ("error", "stopped"):
                        break

                # Subtask ended, retrieve final metrics
                collected = crawler_manager.total_collected
                status_outcome = "completed" if crawler_manager.status == "idle" else "failed"
                err_msg = "" if status_outcome == "completed" else "Subprocess exited with warning/error"

                # Update subtask completion in DB
                async with get_session() as session:
                    if session:
                        await session.execute(
                            update(TopicSubTask)
                            .where(TopicSubTask.id == subtask_id)
                            .values(
                                status=status_outcome,
                                collected_count=collected,
                                error_message=err_msg,
                                end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            )
                        )
                        await session.commit()

                await crawler_manager.add_system_log(
                    f"Round {self.current_round}/{self.total_rounds}: Platform: {subtask.platform.upper()} | Keyword: '{subtask.keyword}' - {status_outcome.upper()} (Collected: {collected} items)",
                    "success" if status_outcome == "completed" else "warning"
                )

                # Cooldown period and memory garbage collection between rounds
                import gc
                gc.collect()
                await asyncio.sleep(3.0)

            # 3. Queue finished, update topic task
            async with get_session() as session:
                if session:
                    await session.execute(
                        update(TopicTask)
                        .where(TopicTask.id == topic_id)
                        .values(status="completed", end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    )
                    await session.commit()

            await crawler_manager.add_system_log(f"Topic task '{topic_task.title}' completed successfully!", "success")

        except asyncio.CancelledError:
            utils.logger.info(f"[TopicScheduler] Topic task {topic_id} run loop was cancelled.")
        except Exception as e:
            utils.logger.error(f"[TopicScheduler] Unexpected error in scheduler run loop: {e}")
            # Mark task as error
            try:
                async with get_session() as session:
                    if session:
                        await session.execute(
                            update(TopicTask)
                            .where(TopicTask.id == topic_id)
                            .values(status="error", end_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                        )
                        await session.commit()
            except:
                pass
        finally:
            self.active_topic_id = None
            self._run_task = None


# Global singleton
topic_scheduler = TopicScheduler()
