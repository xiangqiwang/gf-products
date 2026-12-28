# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/api/services/crawler_manager.py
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

import asyncio
import os
import re
import signal
import subprocess
from typing import Dict, Optional, List
from datetime import datetime
from pathlib import Path

from ..schemas import CrawlerStartRequest, LogEntry
from database.db_session import get_session
from database.models import CollectionLog
from tools import utils
from tools import sleep_guard
from tools.run_logger import append_log_line, update_latest_symlink


_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class CrawlerManager:
    """Crawler process manager"""

    @staticmethod
    def _build_subprocess_env(base_env: Optional[dict] = None, task_id: Optional[int] = None) -> dict:
        """Build crawler subprocess environment without inheriting shell proxy env vars."""
        env_vars = dict(os.environ if base_env is None else base_env)
        for key in _PROXY_ENV_KEYS:
            env_vars.pop(key, None)
        env_vars["PYTHONUNBUFFERED"] = "1"
        if task_id:
            env_vars["CRAWLER_TASK_ID"] = str(task_id)
        return env_vars

    def __init__(self):
        self._lock = asyncio.Lock()
        self.process: Optional[subprocess.Popen] = None
        self.status = "idle"
        self.started_at: Optional[datetime] = None
        self.current_config: Optional[CrawlerStartRequest] = None
        self._log_id = 0
        self._logs: List[LogEntry] = []
        self._read_task: Optional[asyncio.Task] = None
        self._current_task_id: Optional[int] = None
        self._current_log_file: Optional[Path] = None
        self._monitor_log_file: Optional[Path] = None
        self.ended_at: Optional[datetime] = None
        self.total_collected: int = 0
        self.new_count: int = 0
        self.updated_count: int = 0
        self.duplicate_count: int = 0
        self.auth_expired: bool = False
        self.risk_controlled: bool = False
        self.verify_type: str = ""
        self.has_error: bool = False
        self.last_error: str = ""
        # 关键词爬取进度（从 [PROGRESS] / Current search keyword 日志增量解析）
        self.kw_total: int = 0
        self.kw_current_index: int = 0  # 1-based，0 表示尚未开始
        self.kw_current_name: str = ""
        self.kw_current_collected: int = 0
        self.kw_done_names: List[str] = []
        self.kw_collected_map: Dict[str, int] = {}
        self.kw_all_names: List[str] = []  # 本轮全部关键词（按实际爬取顺序）
        # Project root directory
        self._project_root = Path(__file__).parent.parent.parent
        # Log queue - for pushing to WebSocket
        self._log_queue: Optional[asyncio.Queue] = None
        # 是否持有系统防休眠锁（macOS caffeinate）
        self._sleep_guard_held: bool = False

    def _acquire_sleep_guard(self) -> bool:
        """爬虫运行期间阻止电脑空闲休眠（macOS caffeinate）。"""
        if self._sleep_guard_held:
            return True
        try:
            ok = sleep_guard.acquire_sleep_guard()
        except Exception:
            ok = False
        if ok:
            self._sleep_guard_held = True
        return ok

    def _release_sleep_guard(self) -> bool:
        """爬虫结束/停止时释放防休眠锁（幂等）。"""
        if not self._sleep_guard_held:
            return False
        self._sleep_guard_held = False
        try:
            return sleep_guard.release_sleep_guard()
        except Exception:
            return False

    @property
    def logs(self) -> List[LogEntry]:
        return self._logs

    def get_log_queue(self) -> asyncio.Queue:
        """Get or create bounded log queue (prevents unbounded growth when WS unused)."""
        if self._log_queue is None:
            self._log_queue = asyncio.Queue(maxsize=2000)
        return self._log_queue

    def _create_log_entry(self, message: str, level: str = "info") -> LogEntry:
        """Create log entry"""
        self._log_id += 1
        current_ip = utils.get_current_ip_nonblocking()
        entry = LogEntry(
            id=self._log_id,
            timestamp=datetime.now().strftime("%H:%M:%S"),
            level=level,
            message=message,
            ip=current_ip
        )
        self._logs.append(entry)
        # Keep last 500 logs
        if len(self._logs) > 500:
            self._logs = self._logs[-500:]
        return entry

    async def _push_log(self, entry: LogEntry):
        """Push log to bounded queue, evicting oldest entry if full."""
        if self._log_queue is not None:
            if self._log_queue.full():
                try:
                    self._log_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                self._log_queue.put_nowait(entry)
            except asyncio.QueueFull:
                pass

    def get_monitor_log_file(self) -> Optional[Path]:
        """Return active monitor session log file path if any."""
        return self._monitor_log_file

    def start_monitor_log(self, task_id: Optional[int] = None, log_dir: Optional[Path] = None) -> Path:
        """Create a dedicated unified log file for the current monitoring run."""
        target_dir = log_dir or (self._project_root / "logs")
        target_dir.mkdir(parents=True, exist_ok=True)
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        tid_part = f"task_{task_id}" if task_id else "session"
        log_path = target_dir / f"monitor_{tid_part}_{ts_str}.log"
        self._monitor_log_file = log_path
        append_log_line(
            log_path,
            f"=== Monitor Run Started (task_id={task_id or 0}) -> {log_path} ===",
            include_timestamp=True,
        )
        update_latest_symlink(log_path, "latest_monitor.log")
        return log_path

    def stop_monitor_log(self, reason: str = "Monitor session ended") -> None:
        """Finalize and detach active monitor session log file."""
        if self._monitor_log_file is not None:
            append_log_line(self._monitor_log_file, f"=== {reason} ===", include_timestamp=True)
            self._monitor_log_file = None

    async def add_system_log(self, message: str, level: str = "info"):
        """Add a system-level log entry that will appear in the UI and persist to local log files."""
        entry = self._create_log_entry(f"[SYSTEM] {message}", level)
        await self._push_log(entry)
        # Also print to terminal（发信关键日志用上下空行 + 分割线 + 高亮横幅）
        terminal_line = f"SYSTEM: {message}"
        if utils.is_dispatch_log_line(message):
            print(utils.format_dispatch_banner(terminal_line, level=level))
        else:
            print(utils.colorize_console_line(terminal_line, level=level))
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        formatted_line = f"[{ts}] [{level.upper()}] SYSTEM: {message}"
        if self._monitor_log_file is not None:
            append_log_line(self._monitor_log_file, formatted_line, include_timestamp=False)
        if self._current_log_file is not None:
            append_log_line(self._current_log_file, formatted_line, include_timestamp=False)

    def _parse_log_level(self, line: str) -> str:
        """Parse log level"""
        line_upper = line.upper()
        if "ERROR" in line_upper or "FAILED" in line_upper or utils.is_failure_log_line(line):
            return "error"
        elif "WARNING" in line_upper or "WARN" in line_upper:
            return "warning"
        elif "SUCCESS" in line_upper or "完成" in line or "成功" in line:
            return "success"
        elif "DEBUG" in line_upper:
            return "debug"
        return "info"

    async def start(self, config: CrawlerStartRequest) -> bool:
        """Start crawler process"""
        async with self._lock:
            if self.process and self.process.poll() is None:
                return False

            # Clear old logs
            self._logs = []
            self._log_id = 0
            self.ended_at = None
            self.total_collected = 0
            self.new_count = 0
            self.updated_count = 0
            self.auth_expired = False
            self.risk_controlled = False
            self.verify_type = ""
            self.duplicate_count = 0
            self.has_error = False
            self.last_error = ""
            self.kw_total = 0
            self.kw_current_index = 0
            self.kw_current_name = ""
            self.kw_current_collected = 0
            self.kw_done_names = []
            self.kw_collected_map = {}
            self.kw_all_names = []

            # Clear pending queue (don't replace object to avoid WebSocket broadcast coroutine holding old queue reference)
            if self._log_queue is None:
                self._log_queue = asyncio.Queue(maxsize=2000)
            else:
                try:
                    while True:
                        self._log_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass

            # Record to database first to get task_id
            try:
                async with get_session() as session:
                    if session:
                        db_log = CollectionLog(
                            platform=config.platform.value,
                            crawler_type=config.crawler_type.value,
                            keyword=config.keywords or config.specified_ids or config.creator_ids or "",
                            status="running",
                            start_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        )
                        session.add(db_log)
                        await session.flush()
                        self._current_task_id = db_log.id
                        await session.commit()
                        
                        # Create fresh timestamped log file per run to avoid appending onto stale history logs
                        log_dir = self._project_root / "logs"
                        log_dir.mkdir(parents=True, exist_ok=True)
                        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
                        self._current_log_file = log_dir / f"task_{self._current_task_id}_{ts_str}.log"
                        self._current_log_file.write_text("", encoding="utf-8")
                        
                        # Save log file path back to DB
                        db_log.log_file_path = str(self._current_log_file.relative_to(self._project_root))
                        await session.commit()
            except Exception as db_e:
                print(f"Failed to save collection log to DB: {db_e}")

            # Build command line arguments with task_id
            cmd = self._build_command(config, task_id=self._current_task_id)

            # Log start information
            entry = self._create_log_entry(f"Starting crawler: {' '.join(cmd)}", "info")
            await self._push_log(entry)

            try:
                # Start subprocess with proxy env vars stripped so crawler stays direct unless IP pool is enabled
                env_vars = self._build_subprocess_env(task_id=self._current_task_id)

                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    bufsize=1,
                    cwd=str(self._project_root),
                    env=env_vars,
                    start_new_session=(os.name != "nt")
                )

                self.status = "running"
                self.started_at = datetime.now()
                self.current_config = config

                current_ip = utils.get_current_ip_nonblocking()
                guard_on = self._acquire_sleep_guard()
                entry = self._create_log_entry(
                    f"Crawler started on platform: {config.platform.value}, type: {config.crawler_type.value}, task_id: {self._current_task_id or 'unknown'}, IP: {current_ip}"
                    + (" | ☕ 防休眠已开启" if guard_on else ""),
                    "success"
                )
                await self._push_log(entry)

                # Start log reading task
                self._read_task = asyncio.create_task(self._read_output())

                return True
            except Exception as e:
                self._release_sleep_guard()
                self.status = "error"
                entry = self._create_log_entry(f"Failed to start crawler: {str(e)}", "error")
                await self._push_log(entry)
                return False

    @staticmethod
    def _reap_and_close_process(proc: Optional[subprocess.Popen]) -> None:
        """Close subprocess stdout pipe and reap exited child without leaking zombie FDs."""
        if proc is None:
            return
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.wait(timeout=2)
            else:
                proc.wait(timeout=0)
        except Exception:
            pass

    async def stop(self) -> bool:
        """Stop crawler process"""
        async with self._lock:
            if not self.process or self.process.poll() is not None:
                return False

            self.status = "stopping"
            proc = self.process
            entry = self._create_log_entry("Sending SIGTERM to crawler process...", "warning")
            await self._push_log(entry)

            try:
                if os.name != "nt":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except Exception:
                        proc.send_signal(signal.SIGTERM)
                else:
                    proc.send_signal(signal.SIGTERM)

                # Wait for graceful exit (up to 8 seconds to let main.py close CDP tabs / flush Excel)
                for _ in range(16):
                    if proc.poll() is not None:
                        break
                    await asyncio.sleep(0.5)

                # If still not exited, force kill the entire process group
                if proc.poll() is None:
                    entry = self._create_log_entry("Process not responding, sending SIGKILL...", "warning")
                    await self._push_log(entry)
                    if os.name != "nt":
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        except Exception:
                            proc.kill()
                    else:
                        proc.kill()

                await asyncio.to_thread(self._reap_and_close_process, proc)

                entry = self._create_log_entry("Crawler process terminated", "info")
                await self._push_log(entry)

            except Exception as e:
                entry = self._create_log_entry(f"Error stopping crawler: {str(e)}", "error")
                await self._push_log(entry)

            self.status = "idle"
            self.ended_at = datetime.now()
            self._release_sleep_guard()

            # Allow log reading task briefly to drain trailing output before cancelling
            if self._read_task:
                read_task = self._read_task
                if not read_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(read_task), timeout=1.0)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        read_task.cancel()
                        try:
                            await read_task
                        except (asyncio.CancelledError, Exception):
                            pass
                self._read_task = None

            # Update database log
            if self._current_task_id:
                try:
                    async with get_session() as session:
                        if session:
                            from sqlalchemy import select
                            result = await session.execute(select(CollectionLog).where(CollectionLog.id == self._current_task_id))
                            db_log = result.scalar_one_or_none()
                            if db_log:
                                db_log.status = "stopped"
                                db_log.end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                final_count = self.total_collected if self.total_collected > 0 else (self.new_count + self.updated_count)
                                db_log.total_count = final_count
                                await session.commit()
                except Exception as db_e:
                    print(f"Failed to update collection log in DB: {db_e}")
                self._current_task_id = None

            self.current_config = None
            return True

    def get_status(self) -> dict:
        """Get current status"""
        return {
            "status": self.status,
            "platform": self.current_config.platform.value if self.current_config else None,
            "crawler_type": self.current_config.crawler_type.value if self.current_config else None,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "total_collected": self.total_collected,
            "error_message": None
        }

    def _build_command(self, config: CrawlerStartRequest, task_id: Optional[int] = None) -> list:
        """Build main.py command line arguments"""
        cmd = ["uv", "run", "python", "main.py"]

        cmd.extend(["--platform", config.platform.value])
        cmd.extend(["--lt", config.login_type.value])
        cmd.extend(["--type", config.crawler_type.value])
        cmd.extend(["--save_data_option", config.save_option.value])

        # Pass different arguments based on crawler type
        if config.crawler_type.value == "search" and config.keywords:
            cmd.extend(["--keywords", config.keywords])
        elif config.crawler_type.value == "detail" and config.specified_ids:
            cmd.extend(["--specified_id", config.specified_ids])
        elif config.crawler_type.value == "creator" and config.creator_ids:
            cmd.extend(["--creator_id", config.creator_ids])

        if config.start_page != 1:
            cmd.extend(["--start", str(config.start_page)])

        cmd.extend(["--get_comment", "true" if config.enable_comments else "false"])
        cmd.extend(["--get_sub_comment", "true" if config.enable_sub_comments else "false"])

        if config.cookies:
            cmd.extend(["--cookies", config.cookies])

        cmd.extend(["--headless", "true" if config.headless else "false"])

        if config.max_notes_count > 0:
            cmd.extend(["--max_notes_count", str(config.max_notes_count)])
            
        cmd.extend(["--start_date", config.start_date if config.start_date else ""])
        cmd.extend(["--end_date", config.end_date if config.end_date else ""])

        if config.platform.value == "wb" and config.search_sort_type:
            # For backward compatibility or internal mapping if needed
            cmd.extend(["--search_sort_type", config.search_sort_type])
        elif config.search_sort_type:
            cmd.extend(["--search_sort_type", config.search_sort_type])

        if hasattr(config, "weibo_exclude_verified_users"):
            cmd.extend(["--weibo_exclude_verified_users", "true" if config.weibo_exclude_verified_users else "false"])

        max_text_len = getattr(config, "max_text_length", 50)
        cmd.extend(["--max_text_length", str(max_text_len)])

        if hasattr(config, "main_mandatory_keyword") and config.main_mandatory_keyword:
            cmd.extend(["--main_mandatory_keyword", config.main_mandatory_keyword])

        if hasattr(config, "exclude_keywords") and config.exclude_keywords:
            cmd.extend(["--exclude_keywords", config.exclude_keywords])

        if hasattr(config, "enable_peer_filter"):
            cmd.extend(["--enable_peer_filter", "true" if config.enable_peer_filter else "false"])

        if hasattr(config, "peer_filter_action") and config.peer_filter_action:
            cmd.extend(["--peer_filter_action", str(config.peer_filter_action)])

        if hasattr(config, "real_user_keywords") and config.real_user_keywords:
            cmd.extend(["--real_user_keywords", config.real_user_keywords])

        if hasattr(config, "peer_author_keywords") and config.peer_author_keywords:
            cmd.extend(["--peer_author_keywords", config.peer_author_keywords])

        if hasattr(config, "peer_title_keywords") and config.peer_title_keywords:
            cmd.extend(["--peer_title_keywords", config.peer_title_keywords])

        if hasattr(config, "peer_text_keywords") and config.peer_text_keywords:
            cmd.extend(["--peer_text_keywords", config.peer_text_keywords])

        if hasattr(config, "peer_emoji_threshold") and config.peer_emoji_threshold is not None:
            cmd.extend(["--peer_emoji_threshold", str(config.peer_emoji_threshold)])

        if task_id:
            cmd.extend(["--task_id", str(task_id)])

        if getattr(config, "monitor_mode", False):
            cmd.extend(["--monitor_mode", "true"])

        # 采集来源标记：监控/采集中心/主题任务各写各的，监控只发自己采的数据
        _collect_source = getattr(config, "collect_source", None)
        if not _collect_source:
            _collect_source = "monitor" if getattr(config, "monitor_mode", False) else "collection"
        cmd.extend(["--collect_source", str(_collect_source)])

        if getattr(config, "enable_insurance_sales_check", False):
            cmd.extend(["--enable_insurance_sales_check", "true"])

        if getattr(config, "enable_author_fusion", False):
            cmd.extend(["--enable_author_fusion", "true"])

        return cmd

    @staticmethod
    def _extract_collected_count(line: str) -> tuple[bool, int]:
        """Parse collected item count from both [FINAL] and live [PROGRESS] crawler stdout lines."""
        clean_line = re.sub(r"\x1b\[[0-9;]*m", "", line or "")
        if "Total" in clean_line and "collected" in clean_line:
            final_match = re.search(
                r"Total(?:\s+items)?\s+collected(?:\s+across\s+\d+\s+keyword\(s\))?\s*:\s*(\d+)",
                clean_line,
            )
            if final_match:
                return True, int(final_match.group(1))
        if "[PROGRESS]" in clean_line and "collected:" in clean_line:
            round_match = re.search(r"\[PROGRESS\][^\n]*?\(round total:\s*(\d+)\)\s*collected:", clean_line)
            if round_match:
                return False, int(round_match.group(1))
            item_match = re.search(r"\[PROGRESS\][^\n]*?\bitem\s+(\d+)/\d+\s+collected:", clean_line)
            if item_match:
                return False, int(item_match.group(1))
        return False, -1

    @staticmethod
    def _is_data_payload_log(clean_line: str) -> bool:
        """Return True if a crawler stdout line dumps scraped post/comment dicts or AI summaries."""
        payload_markers = (
            "[store.",
            "xhs note:",
            "xhs note comment:",
            "xhs creator:",
            "[Storage]",
            "[DataFilter]",
            "Exclude item containing",
            "🤖 [AI打标",
            "🕵️ [作者AI画像",
            "🛡️ [作者直判",
        )
        return any(marker in clean_line for marker in payload_markers)

    def _update_keyword_progress(self, clean_line: str) -> None:
        """Incrementally parse keyword progress from crawler stdout.

        Handles three line shapes:
        - `Current search keyword (3/9): 宠物险 (quota: 20)`  -> current index/name/total
        - `[PROGRESS] ... [宠物险] item 5/20 (round total: 17) collected: ...` -> per-keyword count
        - `关键词「宠物险」本轮完成: 采集 20/20 条` -> mark keyword done
        """
        if not clean_line:
            return
        try:
            m_cur = re.search(r"Current search keyword\s*\((\d+)/(\d+)\)\s*:\s*([^\n(]+)", clean_line)
            if m_cur:
                self.kw_current_index = int(m_cur.group(1))
                self.kw_total = int(m_cur.group(2))
                self.kw_current_name = m_cur.group(3).strip()
                self.kw_current_collected = 0
                if self.kw_current_name:
                    # 按「首次出现顺序」累积本轮关键词全名单，供告警列出已爬/未爬
                    if self.kw_current_name not in self.kw_all_names:
                        self.kw_all_names.append(self.kw_current_name)
                return

            m_prog = re.search(
                r"\[PROGRESS\][^\n]*?\[([^\]]+)\]\s+item\s+(\d+)/(\d+)\s*\(round total:\s*(\d+)\)",
                clean_line,
            )
            if m_prog:
                kw = m_prog.group(1).strip()
                cnt = int(m_prog.group(2))
                m_kwseq = re.search(r"\bkw=(\d+)/(\d+)\s*$", clean_line)
                if kw and not kw.startswith("融合"):
                    self.kw_collected_map[kw] = max(self.kw_collected_map.get(kw, 0), cnt)
                    # 按首次出现顺序累积本轮关键词全名单（兼容没打出 Current search keyword 的情况）
                    if kw not in self.kw_all_names:
                        self.kw_all_names.append(kw)
                    self.kw_current_name = kw
                    self.kw_current_collected = cnt
                if m_kwseq:
                    self.kw_current_index = int(m_kwseq.group(1))
                    self.kw_total = int(m_kwseq.group(2))
                return

            m_done = re.search(r"关键词「(.+?)」本轮完成", clean_line)
            if m_done:
                kw = m_done.group(1).strip()
                if kw and kw not in self.kw_done_names:
                    self.kw_done_names.append(kw)
                if kw and kw not in self.kw_all_names:
                    self.kw_all_names.append(kw)
                # 该词已跑完：不再算「当前正在爬的词」（否则告警会把它列进未爬）
                if kw and self.kw_current_name == kw:
                    self.kw_current_name = ""
                return
        except Exception:
            # 进度解析永远不能影响爬虫主流程
            pass

    def get_keyword_progress(self) -> Dict:
        """Return a snapshot of keyword crawl progress for alerts / logs."""
        total = int(self.kw_total or 0)
        cur_idx = int(self.kw_current_index or 0)
        # 已完成词数：优先用日志中明确的「本轮完成」，其次按进度推断（当前词之前的都已跑完）
        done_names = list(self.kw_done_names or [])
        if total and cur_idx and cur_idx > 1 and not done_names:
            # 尚未看到「本轮完成」日志时，按前序关键词补齐，避免误报 0 个已爬
            done_names = [k for k in self.kw_all_names[: cur_idx - 1] if k]
        done_cnt = len(done_names)

        # 已爬 = 已跑完的词；未爬 = 未跑完的词（含当前正在爬、还没结束的那个词）
        done_set = set(done_names)
        pending_names: List[str] = []
        if self.kw_all_names:
            for k in self.kw_all_names:
                if k and k not in done_set and k not in pending_names:
                    pending_names.append(k)
        # 当前词若尚未出现在名单（例如日志还没打出 Current search keyword），补进去
        cur_name = (self.kw_current_name or "").strip()
        if cur_name and cur_name not in done_set and cur_name not in pending_names:
            pending_names.insert(0, cur_name)

        return {
            "total": total,
            "current_index": cur_idx,
            "current_name": cur_name,
            "current_collected": int(self.kw_current_collected or 0),
            "done_names": done_names,
            "done_count": done_cnt,
            "done_names_all": list(done_names),
            "pending_names": pending_names,
            "pending_count": len(pending_names),
            # 含当前词（当前词尚未跑完），如 3/9 时剩余 7 个（第 3 个未完成 + 后面 6 个）
            "remaining_count": max(0, total - cur_idx + 1) if (total and cur_idx) else len(pending_names),
            "all_names": list(self.kw_all_names or []),
            "collected_map": dict(self.kw_collected_map or {}),
            "collected_total": int(self.total_collected or 0),
        }

    async def _process_log_line(self, line: str, is_remaining: bool = False):
        """Parse and dispatch a single crawler stdout line uniformly."""
        clean_line = re.sub(r"\x1b\[[0-9;]*m", "", line or "")
        level = self._parse_log_level(clean_line)
        entry = self._create_log_entry(line, level)
        await self._push_log(entry)

        is_final_count, parsed_count = self._extract_collected_count(clean_line)
        if parsed_count >= 0:
            if is_final_count:
                self.total_collected = parsed_count
            else:
                self.total_collected = max(self.total_collected, parsed_count)

        self._update_keyword_progress(clean_line)

        if "[Storage]" in clean_line and "Status:" in clean_line:
            if "Status: New" in clean_line:
                self.new_count += 1
            elif "Status: Update" in clean_line:
                self.updated_count += 1
            elif "Status: Duplicate" in clean_line:
                self.duplicate_count += 1

        if not self._is_data_payload_log(clean_line):
            # Check for temporary risk control / rate limit / captcha challenge / polluted cookie context
            is_risk_hit = any(
                k in clean_line
                for k in (
                    "触发安全验证",
                    "检测到浏览器滑块",
                    "滑块/安全验证",
                    "Cookie 上下文被覆写",
                    "Cookie 上下文异常",
                    "HTTP 461",
                    "HTTP 471",
                    "IPBlockError",
                    "RiskControlError",
                    "CAPTCHA detected",
                    "请求过于频繁",
                )
            ) or bool(re.search(r"(?<![0-9a-fA-F])300012(?![0-9a-fA-F])", clean_line))

            if is_risk_hit:
                self.risk_controlled = True
                self.last_error = "触发小红书频控/安全验证限制"
                vt_match = re.search(r"Verifytype[:=]\s*([0-9A-Za-z_-]+)", clean_line)
                if vt_match and vt_match.group(1).lower() != "none":
                    self.verify_type = vt_match.group(1)
                    self.last_error = f"触发小红书安全验证 (Verifytype={self.verify_type})"
                elif not self.verify_type and "Cookie 上下文" in clean_line:
                    self.verify_type = "cookie_context"
                    self.last_error = "检测到 Cookie 上下文异常 (Verifytype=cookie_context)"

            # Check for genuine login expiration (QR code / not logged in / mid-crawl expired / missing login UI)
            if any(
                k in clean_line
                for k in (
                    "waiting for scan code login",
                    "Login xiaohongshu failed",
                    "未登录",
                    "请扫码",
                    "请重新扫码",
                    "登录态已失效",
                    "AuthExpiredError",
                    "点击登录按钮失败",
                    "仍未找到二维码",
                )
            ):
                self.auth_expired = True

            # Check for crawler fatal error or CDP connection block
            if "Crawler failed:" in clean_line or "Traceback (most recent call last)" in clean_line or "CDP 浏览器连接失败" in clean_line:
                self.has_error = True
                self.last_error = line

        prefix = "CRAWLER (remaining): " if is_remaining else "CRAWLER: "
        print(utils.colorize_console_line(f"{prefix}{clean_line}"))

        ip_tag = f" [IP: {utils.get_current_ip_nonblocking()}]" if "[IP:" not in line else ""
        if self._current_log_file:
            append_log_line(
                self._current_log_file,
                f"[{datetime.now().strftime('%H:%M:%S')}] [{level.upper()}]{ip_tag} {line}",
                include_timestamp=False,
            )
        if self._monitor_log_file:
            append_log_line(
                self._monitor_log_file,
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level.upper()}]{ip_tag} {prefix}{line}",
                include_timestamp=False,
            )

    async def _read_output(self):
        """Asynchronously read process output"""
        loop = asyncio.get_event_loop()

        try:
            while self.process and self.process.poll() is None:
                # Read a line in thread pool
                line = await loop.run_in_executor(
                    None, self.process.stdout.readline
                )
                if line:
                    line = line.strip()
                    if line:
                        await self._process_log_line(line, is_remaining=False)

            # Process ended
            if self.process and self.process.stdout:
                remaining = await loop.run_in_executor(
                    None, self.process.stdout.read
                )
                if remaining:
                    for line in remaining.strip().split('\n'):
                        line = line.strip()
                        if line:
                            await self._process_log_line(line, is_remaining=True)

            # Process ended
            if self.status == "running":
                exit_code = self.process.returncode if self.process else -1
                if exit_code == 0 and not self.has_error:
                    entry = self._create_log_entry("Crawler completed successfully", "success")
                else:
                    self.has_error = True
                    err_msg = self.last_error or f"Exited with code {exit_code}"
                    entry = self._create_log_entry(f"Crawler failed: {err_msg}", "error")
                await self._push_log(entry)
                self.status = "idle"
                self.ended_at = datetime.now()
                
                # Update database log
                if self._current_task_id:
                    try:
                        async with get_session() as session:
                            if session:
                                from sqlalchemy import select
                                result = await session.execute(select(CollectionLog).where(CollectionLog.id == self._current_task_id))
                                db_log = result.scalar_one_or_none()
                                if db_log:
                                    db_log.status = "completed" if (exit_code == 0 and not self.has_error) else "error"
                                    db_log.end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                    # Strictly use the sum of new and updated items as the ground truth, fallback to total_collected if 0
                                    final_count = self.total_collected if self.total_collected > 0 else (self.new_count + self.updated_count)
                                    db_log.total_count = final_count
                                    
                                    # Add detail summary to logs field
                                    summary = f"Total: {final_count}, New: {self.new_count}, Updated: {self.updated_count}, Duplicates: {self.duplicate_count} | IP: {utils.get_current_ip_nonblocking()}"
                                    # Save a snippet of logs
                                    log_text = summary + "\n" + "\n".join([l.message for l in self._logs[-50:]])
                                    db_log.logs = log_text
                                    await session.commit()
                    except Exception as db_e:
                        print(f"Failed to update collection log in DB: {db_e}")
                    self._current_task_id = None

        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.has_error = True
            if not self.last_error:
                self.last_error = f"Error reading output: {str(e)}"
            entry = self._create_log_entry(f"Error reading output: {str(e)}", "error")
            await self._push_log(entry)
            if self.status == "running":
                self.status = "error"
                self.ended_at = datetime.now()
            if self._current_task_id:
                try:
                    async with get_session() as session:
                        if session:
                            from sqlalchemy import select
                            result = await session.execute(select(CollectionLog).where(CollectionLog.id == self._current_task_id))
                            db_log = result.scalar_one_or_none()
                            if db_log and db_log.status == "running":
                                db_log.status = "error"
                                db_log.end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                db_log.logs = f"Output reader exception: {e}"
                                await session.commit()
                except Exception as db_e:
                    print(f"Failed to update error collection log in DB: {db_e}")
                self._current_task_id = None
        finally:
            if self.status == "running" and self.process and self.process.poll() is not None:
                self.status = "idle"
                self.ended_at = self.ended_at or datetime.now()
            if self.process and self.process.poll() is not None:
                self._reap_and_close_process(self.process)
            self._release_sleep_guard()


# Global singleton
crawler_manager = CrawlerManager()
