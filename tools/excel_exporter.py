# -*- coding: utf-8 -*-
"""
Shared Excel export utility used by both Data Query (/api/data/export_data)
and MonitorService automated email report attachments.
"""

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


def _clean_excel_val(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, str):
        return ILLEGAL_CHARACTERS_RE.sub("", val)
    return val


def _format_ts(ts_raw: Any) -> str:
    if not ts_raw:
        return "-"
    try:
        ts = int(ts_raw)
        if ts > 100000000000:
            ts = ts / 1000
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts_raw)


def _get_formatted_comments(
    cursor: Optional[sqlite3.Cursor],
    p_type: str,
    nid: str,
    default_val: str,
) -> str:
    table_map = {
        "xhs": ("xhs_note_comment", "note_id", "nickname", "content", "create_time"),
        "dy": ("douyin_aweme_comment", "aweme_id", "nickname", "content", "create_time"),
        "ks": ("kuaishou_video_comment", "video_id", "nickname", "content", "create_time"),
        "bili": ("bilibili_video_comment", "video_id", "nickname", "content", "create_time"),
        "wb": ("weibo_note_comment", "note_id", "nickname", "content", "create_time"),
        "tieba": ("tieba_comment", "note_id", "user_nickname", "content", "publish_time"),
        "zhihu": ("zhihu_comment", "content_id", "user_nickname", "content", "publish_time"),
    }
    info = table_map.get(p_type)
    if cursor and info and nid:
        tbl, nid_col, nick_col, cont_col, time_col = info
        try:
            cursor.execute(
                f"SELECT {nick_col}, {cont_col}, {time_col} FROM {tbl} WHERE {nid_col} = ? ORDER BY id ASC LIMIT 15",
                (str(nid),),
            )
            rows = cursor.fetchall()
            if rows:
                lines = []
                for c_idx, r in enumerate(rows, 1):
                    c_nick = r[0] or "未知用户"
                    c_cont = r[1] or ""
                    c_ts = r[2]
                    t_str = ""
                    if c_ts:
                        try:
                            ts_num = int(c_ts)
                            if ts_num > 100000000000:
                                ts_num = ts_num / 1000
                            t_str = datetime.fromtimestamp(ts_num).strftime("%Y-%m-%d %H:%M")
                        except Exception:
                            t_str = str(c_ts)[:16]
                    if t_str:
                        lines.append(f"{c_idx}. [{t_str}] {c_nick}: {c_cont}")
                    else:
                        lines.append(f"{c_idx}. {c_nick}: {c_cont}")
                return "\n".join(lines)
        except Exception:
            pass
    return default_val or "-"


def build_notes_excel(
    items: List[Dict[str, Any]],
    file_path: Path,
    db_path: Optional[Path] = None,
    update_export_history: bool = True,
    sheet_title: str = "已导出数据",
    include_ai_cols: bool = True,
    include_insurance_cols: Optional[bool] = None,
    include_voice_time_col: Optional[bool] = None,
    include_voice_comments_col: Optional[bool] = None,
    include_insurance_type_col: Optional[bool] = None,
    include_affluence_col: Optional[bool] = None,
) -> Path:
    """Build a styled Excel workbook from normalized note items and save to file_path."""
    from tools.local_ai_tagger import (
        format_insurance_sales_label,
        format_insurance_type_label,
        format_real_user_voice_label,
        format_voice_comments_plain_text,
        resolve_note_voice_comments_list,
        resolve_note_voice_times_display,
        score_deal_opportunity,
    )

    if include_insurance_cols is None:
        use_insurance_cols = any(
            (item or {}).get("creator_is_insurance_sales", -1) in (0, 1)
            for item in (items or [])
        )
    else:
        use_insurance_cols = bool(include_insurance_cols)

    resolved_voice_times = [
        resolve_note_voice_times_display(item or {})
        for item in (items or [])
    ]
    has_explicit_voice_times = any(
        bool(((item or {}).get("real_user_voice_times") or "").strip())
        for item in (items or [])
    )
    if include_voice_time_col is None:
        use_voice_time_col = bool(has_explicit_voice_times and any(bool(vt) for vt in resolved_voice_times))
    else:
        use_voice_time_col = bool(include_voice_time_col)

    resolved_voice_comments = [
        resolve_note_voice_comments_list(item or {}, db_path=db_path)
        for item in (items or [])
    ]
    if include_voice_comments_col is None:
        use_voice_comments_col = any(bool(vc) for vc in resolved_voice_comments)
    else:
        use_voice_comments_col = bool(include_voice_comments_col)

    if include_insurance_type_col is None:
        use_insurance_type_col = any(
            (item or {}).get("has_real_user_voice", -1) == 1
            and bool(((item or {}).get("insurance_type") or "").strip())
            for item in (items or [])
        )
    else:
        use_insurance_type_col = bool(include_insurance_type_col)

    if include_affluence_col is None:
        use_affluence_col = any(
            int((item or {}).get("affluence_score", -1) or -1) >= 0
            for item in (items or [])
        )
    else:
        use_affluence_col = bool(include_affluence_col)

    deal_results = [
        score_deal_opportunity(item or {}, db_path=db_path)
        for item in (items or [])
    ]
    # 只给监控链路（笔记字典带 deal_* 字段）追加成交机会列，保持普通数据导出列结构不变
    use_deal_cols = include_ai_cols and any(
        bool((item or {}).get("deal_label"))
        or int((item or {}).get("deal_score", 0) or 0) > 0
        for item in (items or [])
    )

    file_path.parent.mkdir(parents=True, exist_ok=True)

    conn: Optional[sqlite3.Connection] = None
    cursor: Optional[sqlite3.Cursor] = None
    if db_path and db_path.exists():
        conn = sqlite3.connect(str(db_path))
        cursor = conn.cursor()

    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_title
        ws.freeze_panes = "A2"
        ws.views.sheetView[0].showGridLines = True

        headers = [
            "序号", "平台类型", "关键词", "内容ID", "作者ID", "作者昵称",
            "性别", "粉丝数", "IP属地", "标题", "简述", "正文", "评论内容",
            "发布时间", "任务执行时间", "点赞数", "评论数", "分享数", "网页链接", "上次导出时间",
            "数据属性", "系统判定依据",
        ]
        if include_ai_cols:
            headers.extend(["是否含有真实用户声音", "AI校验依据"])
        if use_insurance_cols:
            headers.extend(["博主是否保险销售", "保险销售判定依据"])
        if use_voice_time_col:
            headers.append("真实客户发声时间")
        if use_voice_comments_col:
            headers.append("真实客户评论内容")
        if use_insurance_type_col:
            headers.append("保险类型")
        if use_affluence_col:
            headers.extend(["消费潜力", "消费潜力判断依据"])
        if use_deal_cols:
            headers.extend(["成交机会评分", "成交机会标签", "成交机会打分原因"])

        font_header = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
        fill_header = PatternFill(start_color="2B579A", end_color="2B579A", fill_type="solid")
        fill_row_even = PatternFill(start_color="F9FAFC", end_color="F9FAFC", fill_type="solid")
        fill_row_odd = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
        font_data = Font(name="Microsoft YaHei", size=10)
        font_voice_red = Font(name="Microsoft YaHei", size=10, bold=True, color="DC2626")

        align_header = Alignment(horizontal="center", vertical="center", wrap_text=True)
        align_top_left = Alignment(horizontal="left", vertical="top", wrap_text=True)
        align_top_center = Alignment(horizontal="center", vertical="top", wrap_text=True)

        thin_side = Side(border_style="thin", color="D9DDE3")
        border_all = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        ws.row_dimensions[1].height = 28
        for col_num, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col_num)
            cell.value = header
            cell.font = font_header
            cell.fill = fill_header
            cell.alignment = align_header
            cell.border = border_all

        center_cols = {1, 2, 3, 7, 8, 9, 14, 15, 16, 17, 18, 20, 21}
        next_col_idx = 23
        if include_ai_cols:
            center_cols.add(next_col_idx)
            next_col_idx += 2
        if use_insurance_cols:
            center_cols.add(next_col_idx)
            next_col_idx += 2
        if use_voice_time_col:
            next_col_idx += 1
        if use_voice_comments_col:
            next_col_idx += 1
        if use_insurance_type_col:
            center_cols.add(next_col_idx)
            next_col_idx += 1
        if use_affluence_col:
            center_cols.add(next_col_idx)
            next_col_idx += 2
        if use_deal_cols:
            center_cols.add(next_col_idx)
            center_cols.add(next_col_idx + 1)
            next_col_idx += 3
        platform_labels = {
            "xhs": "小红书", "dy": "抖音", "ks": "快手",
            "bili": "B站", "wb": "微博", "tieba": "贴吧", "zhihu": "知乎",
        }
        tag_map = {"real_user": "真实用户", "peer_marketing": "同行营销", "normal": "普通内容"}

        for idx, item in enumerate(items, 1):
            row_idx = idx + 1
            row_fill = fill_row_even if idx % 2 == 0 else fill_row_odd

            p_code = item.get("platform_type", "xhs")
            p_label = platform_labels.get(p_code, p_code)
            nid_val = str(item.get("note_id") or "")

            c_time_str = _format_ts(item.get("create_time") or item.get("time"))
            task_time_str = _format_ts(item.get("last_modify_ts") or item.get("add_ts"))

            raw_tag = item.get("quality_tag") or "normal"
            display_tag = tag_map.get(raw_tag, raw_tag)
            display_reason = item.get("quality_reason") or "-"

            comments_content = _get_formatted_comments(
                cursor, p_code, nid_val, item.get("comments") or "-"
            )

            row_data = [
                idx,
                p_label,
                item.get("keyword_attr_label") or item.get("source_keyword") or "-",
                nid_val,
                str(item.get("user_id") or ""),
                item.get("nickname") or "-",
                item.get("display_gender") or item.get("gender") or "-",
                str(item.get("display_fans") or item.get("fans") or "-"),
                item.get("display_ip") or item.get("ip") or item.get("ip_location") or "-",
                item.get("title") or "-",
                item.get("desc") or "-",
                item.get("content") or "-",
                comments_content,
                c_time_str,
                task_time_str,
                str(item.get("liked_count") or "0"),
                str(item.get("comments_count") or item.get("comment_count") or "0"),
                str(item.get("shared_count") or item.get("share_count") or "0"),
                item.get("note_url") or "-",
                item.get("display_export_time") or "-",
                display_tag,
                display_reason,
            ]
            if include_ai_cols:
                try:
                    _creator_is_sales = int(item.get("creator_is_insurance_sales", -1))
                except (TypeError, ValueError):
                    _creator_is_sales = -1
                voice_lbl = (
                    ("是（评论区）" if "评论" in str(item.get("real_user_voice_location") or "") else "否")
                    if _creator_is_sales == 1
                    else format_real_user_voice_label(
                        item.get("has_real_user_voice", -1),
                        item.get("real_user_voice_location", ""),
                    )
                )
                row_data.extend([voice_lbl, item.get("ai_tag_reason") or "-"])
            if use_insurance_cols:
                ins_lbl = format_insurance_sales_label(item.get("creator_is_insurance_sales", -1))
                row_data.extend([ins_lbl, item.get("creator_insurance_reason") or "-"])
            voice_time_col_num = None
            if use_voice_time_col:
                voice_time_col_num = len(row_data) + 1
                row_data.append(resolved_voice_times[idx - 1] or "-")
            if use_voice_comments_col:
                vc_txt = format_voice_comments_plain_text(resolved_voice_comments[idx - 1])
                row_data.append(vc_txt or "-")
            if use_insurance_type_col:
                try:
                    _creator_is_sales_for_type = int(item.get("creator_is_insurance_sales", -1))
                except (TypeError, ValueError):
                    _creator_is_sales_for_type = -1
                row_data.append(
                    "-"
                    if _creator_is_sales_for_type == 1
                    and "评论" not in str(item.get("real_user_voice_location") or "")
                    else format_insurance_type_label(
                        item.get("insurance_type"),
                        item.get("has_real_user_voice", -1),
                    )
                )
            if use_affluence_col:
                try:
                    aff_score = int(item.get("affluence_score", -1) or -1)
                except (TypeError, ValueError):
                    aff_score = -1
                row_data.append(aff_score if aff_score >= 0 else "-")
                row_data.append(item.get("affluence_reason") or "-")
            if use_deal_cols:
                deal = deal_results[idx - 1] or {}
                row_data.extend([
                    deal.get("score", 0) or 0,
                    deal.get("label") or "-",
                    deal.get("reason") or "-",
                ])

            try:
                _ins_flag = int(item.get("creator_is_insurance_sales", -1))
            except (TypeError, ValueError):
                _ins_flag = -1
            try:
                _hv = int(item.get("has_real_user_voice", -1))
            except (TypeError, ValueError):
                _hv = -1
            _vloc = (item.get("real_user_voice_location") or "").strip()
            _post_is_real_voice = (
                _ins_flag != 1
                and (
                    (_hv == 1 and _vloc in ("帖子", "帖子和评论区", ""))
                    or (_hv not in (0, 1) and raw_tag == "real_user")
                )
            )

            for col_num, raw_val in enumerate(row_data, 1):
                cell = ws.cell(row=row_idx, column=col_num)
                cell.value = _clean_excel_val(raw_val)
                if (
                    (voice_time_col_num is not None and col_num == voice_time_col_num and str(raw_val or "").strip() != "-")
                    or (col_num == 14 and _post_is_real_voice and str(raw_val or "").strip() != "-")
                ):
                    cell.font = font_voice_red
                else:
                    cell.font = font_data
                cell.fill = row_fill
                cell.border = border_all
                cell.alignment = align_top_center if col_num in center_cols else align_top_left

        col_width_presets = {
            "序号": 8,
            "平台类型": 12,
            "关键词": 16,
            "内容ID": 25,
            "作者ID": 25,
            "作者昵称": 18,
            "性别": 8,
            "粉丝数": 12,
            "IP属地": 12,
            "标题": 42,
            "简述": 45,
            "正文": 55,
            "评论内容": 60,
            "发布时间": 20,
            "任务执行时间": 20,
            "点赞数": 10,
            "评论数": 10,
            "分享数": 10,
            "网页链接": 28,
            "上次导出时间": 20,
            "数据属性": 14,
            "系统判定依据": 28,
            "是否含有真实用户声音": 22,
            "AI校验依据": 32,
            "博主是否保险销售": 18,
            "保险销售判定依据": 32,
            "真实客户发声时间": 28,
            "真实客户评论内容": 48,
            "保险类型": 16,
            "消费潜力": 12,
            "消费潜力判断依据": 40,
            "成交机会评分": 16,
            "成交机会标签": 18,
            "成交机会打分原因": 58,
        }
        for col_idx, header in enumerate(headers, 1):
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = col_width_presets.get(header, 15)

        ws.auto_filter.ref = ws.dimensions
        wb.save(str(file_path))

        if update_export_history and conn and cursor:
            try:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS export_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        platform TEXT NOT NULL,
                        note_id TEXT NOT NULL,
                        export_time TEXT NOT NULL,
                        UNIQUE(platform, note_id)
                    )
                    """
                )
                export_time_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for item in items:
                    p = item.get("platform_type", "xhs")
                    nid = str(item.get("note_id") or "")
                    if p and nid:
                        cursor.execute(
                            "INSERT OR REPLACE INTO export_history (platform, note_id, export_time) VALUES (?, ?, ?)",
                            (p, nid, export_time_now),
                        )
                conn.commit()
            except Exception:
                pass

        return file_path
    finally:
        if conn:
            conn.close()
