#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一次性补跑脚本：作者保险销售判定补位 + 消费潜力评分。

设计原则：
- 只写「新增字段」（affluence_* / creator_is_insurance_sales），不改动既有的
  ai_is_marketing / has_real_user_voice / insurance_type 等历史结论；
- 全程 0 新增小红书请求，只复用本地 xhs_creator 里已有的主页作品标题；
- 可重复执行（只挑未完成的记录），可中断、可限流。

用法：
    .venv/bin/python scripts/backfill_affluence.py --dry-run
    .venv/bin/python scripts/backfill_affluence.py --mode creator
    .venv/bin/python scripts/backfill_affluence.py --mode affluence --limit 5
    .venv/bin/python scripts/backfill_affluence.py --mode all
"""

import argparse
import asyncio
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.db_config import sqlite_db_config  # noqa: E402
from tools.local_ai_tagger import (  # noqa: E402
    DEFAULT_AI_MODEL,
    DEFAULT_KEEP_ALIVE,
    LocalOllamaTagger,
    tag_notes_batch_serially,
)

LOG_DIR = ROOT / "logs"


def _db_path() -> Path:
    configured = sqlite_db_config.get("db_path")
    return Path(configured) if configured else ROOT / "database" / "sqlite_tables.db"


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


class Tee:
    """同时输出到控制台与日志文件，方便后台运行时回看。"""

    def __init__(self, log_file: Path):
        self.log_file = log_file
        self.fh = open(log_file, "a", encoding="utf-8")

    def __call__(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        self.fh.write(line + "\n")
        self.fh.flush()

    def close(self) -> None:
        try:
            self.fh.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- 作者判定

def collect_pending_creators(conn: sqlite3.Connection, limit: Optional[int]) -> List[Dict[str, Any]]:
    """挑出「未核查 + 有主页素材」的作者，每个作者只取一条代表作。"""
    sql = """
        SELECT n.note_id, n.user_id, n.nickname, n.title, n.desc, n.comments,
               n.creator_is_insurance_sales
        FROM xhs_note n
        JOIN xhs_creator cr ON cr.user_id = n.user_id
        WHERE COALESCE(n.user_id, '') <> ''
          AND n.creator_is_insurance_sales = -1
          AND COALESCE(cr.recent_note_titles, '') NOT IN ('', '[]')
        GROUP BY n.user_id
        ORDER BY n.id DESC
    """
    rows = conn.execute(sql).fetchall()
    notes = []
    for r in rows:
        notes.append({
            "note_id": str(r["note_id"] or ""),
            "user_id": str(r["user_id"] or ""),
            "nickname": r["nickname"] or "",
            "title": r["title"] or "",
            "desc": r["desc"] or "",
            "comments": r["comments"] or "",
            "creator_is_insurance_sales": -1,
        })
    if limit:
        notes = notes[:limit]
    return notes


def persist_creator_verdicts(conn: sqlite3.Connection, notes: List[Dict[str, Any]]) -> Dict[str, int]:
    """把作者判定结果写回笔记（作者级缓存由 tagger 内部写入 xhs_creator）。"""
    stats = {"sales": 0, "clean": 0}
    for n in notes:
        uid = str(n.get("user_id") or "")
        flag = n.get("creator_is_insurance_sales", -1)
        if not uid or flag not in (0, 1):
            continue
        reason = str(n.get("creator_insurance_reason") or "")
        if flag == 1:
            stats["sales"] += 1
            conn.execute(
                "UPDATE xhs_note SET creator_is_insurance_sales = 1, "
                "creator_insurance_reason = ?, quality_tag = 'peer_marketing', "
                "quality_reason = ? WHERE user_id = ?",
                (reason, f"[保险销售识别] {reason}", uid),
            )
        else:
            stats["clean"] += 1
            conn.execute(
                "UPDATE xhs_note SET creator_is_insurance_sales = 0, "
                "creator_insurance_reason = ? WHERE user_id = ? AND creator_is_insurance_sales = -1",
                (reason, uid),
            )
    conn.commit()
    return stats


async def run_creator_mode(
    conn: sqlite3.Connection,
    tagger: LocalOllamaTagger,
    db_path: Path,
    limit: Optional[int],
    dry_run: bool,
    log: Tee,
) -> Dict[str, int]:
    notes = collect_pending_creators(conn, limit)
    log(f"[作者判定] 待处理作者 {len(notes)} 位（只复本地主页素材，0 新增请求）")
    if dry_run or not notes:
        return {"pending": len(notes), "sales": 0, "clean": 0}

    async def _log_fn(msg: str, level: str = "info") -> None:
        log(f"[作者判定] {msg}")

    summary = await tag_notes_batch_serially(
        notes=notes,
        model=tagger.model,
        base_url=tagger.base_url,
        keep_alive=tagger.keep_alive,
        db_path=db_path,
        log_fn=_log_fn,
        enable_post_tag=False,
        enable_insurance_sales_check=True,
    )
    log(f"[作者判定] 模型汇总: {summary.get('insurance_sales_count', 0)} 位判为销售")
    stats = persist_creator_verdicts(conn, notes)
    stats["pending"] = len(notes)
    return stats


# --------------------------------------------------------------------------- 消费潜力

def collect_pending_affluence(conn: sqlite3.Connection, limit: Optional[int]) -> List[Dict[str, Any]]:
    sql = """
        SELECT note_id, user_id, nickname, title, desc, comments, time,
               source_keyword
        FROM xhs_note
        WHERE has_real_user_voice = 1
          AND (affluence_score IS NULL OR affluence_score < 0)
        ORDER BY id DESC
    """
    rows = conn.execute(sql).fetchall()
    notes = []
    for r in rows:
        notes.append({
            "note_id": str(r["note_id"] or ""),
            "user_id": str(r["user_id"] or ""),
            "nickname": r["nickname"] or "",
            "title": r["title"] or "",
            "desc": r["desc"] or "",
            "comments": r["comments"] or "",
            "time": r["time"],
            "source_keyword": r["source_keyword"] or "",
            "creator_is_insurance_sales": 0,
        })
    if limit:
        notes = notes[:limit]
    return notes


def _upsert_creator_affluence(
    conn: sqlite3.Connection,
    user_id: str,
    nickname: str,
    score: int,
    reason: str,
    source: str,
    checked_ts: int,
) -> None:
    if not user_id or score < 0:
        return
    cur = conn.execute(
        "UPDATE xhs_creator SET affluence_score = ?, affluence_reason = ?, "
        "affluence_source = ?, affluence_checked_ts = ?, last_modify_ts = ? "
        "WHERE user_id = ?",
        (score, reason, source, checked_ts, checked_ts, user_id),
    )
    if cur.rowcount == 0:
        conn.execute(
            "INSERT INTO xhs_creator (user_id, nickname, add_ts, last_modify_ts, "
            "affluence_score, affluence_reason, affluence_source, affluence_checked_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, nickname, checked_ts, checked_ts, score, reason, source, checked_ts),
        )


async def run_affluence_mode(
    conn: sqlite3.Connection,
    tagger: LocalOllamaTagger,
    db_path: Path,
    limit: Optional[int],
    dry_run: bool,
    sleep_sec: float,
    log: Tee,
) -> Dict[str, int]:
    import httpx

    notes = collect_pending_affluence(conn, limit)
    with_mat = 0
    if notes:
        uids = list(dict.fromkeys([n["user_id"] for n in notes if n.get("user_id")]))
        if uids:
            placeholders = ",".join(["?"] * len(uids))
            with_mat = conn.execute(
                f"SELECT COUNT(*) FROM xhs_creator WHERE user_id IN ({placeholders}) "
                f"AND COALESCE(recent_note_titles,'') NOT IN ('','[]')",
                uids,
            ).fetchone()[0]
    log(f"[消费潜力] 待评分笔记 {len(notes)} 条（作者有主页素材 {with_mat} 位）")
    if dry_run or not notes:
        return {"pending": len(notes), "scored": 0, "unknown": 0, "comment_scores": 0}

    stats = {"pending": len(notes), "scored": 0, "unknown": 0, "comment_scores": 0}
    t0 = time.time()
    async with httpx.AsyncClient(timeout=tagger.timeout_seconds, trust_env=False) as client:
        for idx, note in enumerate(notes, 1):
            nid = note["note_id"]
            try:
                res = await tagger.classify_single_note(client, note, db_path=db_path)
            except Exception as exc:
                log(f"[消费潜力] {idx}/{len(notes)} {nid} 失败: {exc}")
                await asyncio.sleep(1.0)
                continue

            score = int(res.get("affluence_score", -1) or -1)
            reason = str(res.get("affluence_reason") or "")
            source = str(res.get("affluence_source") or "")
            now_ms = int(time.time() * 1000)

            conn.execute(
                "UPDATE xhs_note SET affluence_score = ?, affluence_reason = ? WHERE note_id = ?",
                (score, reason, nid),
            )
            _upsert_creator_affluence(
                conn, note.get("user_id", ""), note.get("nickname", ""), score, reason, source, now_ms
            )

            c_cnt = 0
            for c_aff in res.get("comment_affluence") or []:
                c_uid = str(c_aff.get("user_id") or "").strip()
                c_score = int(c_aff.get("score", -1) or -1)
                if c_score < 0 or not c_uid:
                    continue
                conn.execute(
                    "UPDATE xhs_note_comment SET affluence_score = ?, affluence_reason = ? "
                    "WHERE note_id = ? AND user_id = ?",
                    (c_score, str(c_aff.get("reason") or ""), nid, c_uid),
                )
                c_cnt += 1
            conn.commit()

            if score >= 0:
                stats["scored"] += 1
            else:
                stats["unknown"] += 1
            stats["comment_scores"] += c_cnt

            elapsed = time.time() - t0
            eta = elapsed / idx * (len(notes) - idx) / 60 if idx else 0
            log(
                f"[消费潜力] {idx}/{len(notes)} {str(note.get('nickname', ''))[:12]} "
                f"分数={score}{'（' + reason[:28] + '）' if reason else ''} "
                f"评论打分={c_cnt} | 已用 {elapsed / 60:.1f} 分钟, 预计剩余 {eta:.0f} 分钟"
            )
            if sleep_sec > 0:
                await asyncio.sleep(sleep_sec)

    return stats


async def main_async(args: argparse.Namespace) -> int:
    db_path = _db_path()
    if not db_path.exists():
        print(f"数据库不存在: {db_path}")
        return 2

    LOG_DIR.mkdir(exist_ok=True)
    log = Tee(LOG_DIR / f"backfill_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    log(f"数据库: {db_path} | 模型: {args.model} | 模式: {args.mode} | dry_run={args.dry_run}")

    tagger = LocalOllamaTagger(model=args.model, keep_alive=args.keep_alive)
    conn = _connect(db_path)
    try:
        if args.mode in ("creator", "all"):
            stats = await run_creator_mode(conn, tagger, db_path, args.limit, args.dry_run, log)
            log(f"[作者判定] 完成: {stats}")

        if args.mode in ("affluence", "all"):
            stats = await run_affluence_mode(
                conn, tagger, db_path, args.limit, args.dry_run, args.sleep, log
            )
            log(f"[消费潜力] 完成: {stats}")
    finally:
        conn.close()
        log.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="补跑作者判定与消费潜力评分（只写新增字段）")
    parser.add_argument("--mode", choices=["creator", "affluence", "all"], default="all")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    parser.add_argument("--dry-run", action="store_true", help="只统计待处理数量，不调用模型")
    parser.add_argument("--model", default=DEFAULT_AI_MODEL)
    parser.add_argument("--keep-alive", default=DEFAULT_KEEP_ALIVE)
    parser.add_argument("--sleep", type=float, default=0.2, help="每条之间的额外停顿秒数")
    args = parser.parse_args()
    args.limit = args.limit or None
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
