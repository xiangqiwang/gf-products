#!/usr/bin/env python3
"""离线评测本地 AI 打标：用人工金标集对照 Ollama 的真实输出。

用法：
    .venv/bin/python -m tools.eval_tagger                 # 跑全量金标集
    .venv/bin/python -m tools.eval_tagger --limit 10      # 只跑前 10 条（快速冒烟）
    .venv/bin/python -m tools.eval_tagger --only 6b1a8124 # 只跑指定 note_id
    .venv/bin/python -m tools.eval_tagger --json-out eval_report.json

指标口径：
    作者门控   = creator_is_insurance_sales（1=销售）vs 金标 is_insurance_sales；-1(未判定)单列
    真实线索   = has_real_user_voice vs 金标 is_lead（precision/recall/F1）
    营销推广   = ai_is_marketing vs 金标 is_marketing
    intent     = 模型原始返回的 intent vs 金标 intent（精确匹配）
    险种       = insurance_type vs 金标 insurance_type（仅 is_lead=true 且金标给了险种的样本）
    消费力     = affluence_score vs 金标 affluence_score（仅金标给了分数的样本；差一档内视为一致）

依赖本机 Ollama 已加载模型（默认 qwen2.5:2b），不写数据库、不影响正在运行的监控。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools.local_ai_tagger as tagger_mod  # noqa: E402
from tools.local_ai_tagger import (  # noqa: E402
    DEFAULT_AI_MODEL,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_OLLAMA_URL,
)

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "golden_posts.json"
INTENT_LEAD_SET = {"明确求购", "比较咨询", "经验推荐"}
AFFLUENCE_TOLERANCE = 20  # 档位间距为 20，允许同档误差


class RecordingTagger(tagger_mod.LocalOllamaTagger):
    """按 note_id 记录主帖模型返回的 intent（该字段不入库，评测需要单独抽取）。

    打标走全局串行锁，因此用「当前 note_id」关联本次 _chat_json 调用是安全的。
    """

    post_intents: Dict[str, Any] = {}  # 由 run_eval 注入共享字典
    _current_nid: Optional[str] = None

    async def classify_single_note(
        self,
        client: Any,
        note: Dict[str, Any],
        db_path: Optional[Any] = None,
    ) -> Dict[str, Any]:
        type(self)._current_nid = str((note or {}).get("note_id") or "") or None
        try:
            return await super().classify_single_note(client, note, db_path)
        finally:
            type(self)._current_nid = None

    async def _chat_json(
        self,
        client: Any,
        system_prompt: str,
        user_prompt: str,
        schema: Dict[str, Any],
        few_shot_messages: Optional[List[Dict[str, str]]] = None,
        max_predict: int = 256,
        call_label: str = "AI调用",
    ) -> Dict[str, Any]:
        res = await super()._chat_json(
            client, system_prompt, user_prompt, schema, few_shot_messages, max_predict, call_label
        )
        nid = type(self)._current_nid
        if nid and system_prompt == tagger_mod.POST_SYSTEM_PROMPT:
            type(self).post_intents[nid] = res.get("intent")
        return res


def _load_fixture(path: Path) -> List[Dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise SystemExit(f"标注集为空或格式不对: {path}")
    return items


def _to_note(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "note_id": str(item.get("note_id") or ""),
        "user_id": str(item.get("user_id") or ""),
        "nickname": item.get("nickname") or "",
        "title": item.get("title") or "",
        "desc": item.get("desc") or "",
        "source_keyword": item.get("source_keyword") or "",
        "_creator_desc": item.get("creator_desc") or "",
        "_creator_recent_titles": json.dumps(
            list(item.get("creator_recent_titles") or []), ensure_ascii=False
        ),
    }


def _prf(tp: int, fp: int, fn: int) -> Dict[str, float]:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


async def run_eval(args: argparse.Namespace) -> int:
    fixture_path = Path(args.fixture).expanduser()
    if not fixture_path.exists():
        print(f"❌ 找不到金标集: {fixture_path}")
        return 2

    items = _load_fixture(fixture_path)
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        items = [it for it in items if str(it.get("note_id")) in wanted]
    if args.limit and args.limit > 0:
        items = items[: args.limit]
    if not items:
        print("❌ 过滤后没有可评测的样本")
        return 2

    notes = [_to_note(it) for it in items]

    original_tagger = tagger_mod.LocalOllamaTagger
    recorded_intents: Dict[str, Any] = {}
    RecordingTagger.post_intents = recorded_intents

    async def _silent_log(_msg: str, _level: str = "info") -> None:
        return None

    tagger_mod.LocalOllamaTagger = RecordingTagger  # type: ignore[assignment]
    try:
        summary = await tagger_mod.tag_notes_batch_serially(
            notes,
            model=args.model,
            base_url=args.base_url,
            keep_alive=args.keep_alive,
            db_path=None,
            log_fn=_silent_log,
            enable_post_tag=True,
            enable_insurance_sales_check=True,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 评测运行失败: {exc}")
        return 1
    finally:
        tagger_mod.LocalOllamaTagger = original_tagger  # type: ignore[assignment]

    rows: List[Dict[str, Any]] = []
    counters = {
        "sales_tp": 0, "sales_fp": 0, "sales_fn": 0, "sales_tn": 0, "sales_unknown": 0,
        "lead": _prf(0, 0, 0), "marketing": _prf(0, 0, 0),
        "intent_total": 0, "intent_hit": 0, "intent_gated": 0,
        "type_total": 0, "type_hit": 0,
        "aff_total": 0, "aff_exact": 0, "aff_band": 0,
        "gated_dropped": 0,
    }

    for item, note in zip(items, notes):
        gold = item.get("gold") or {}
        g_sales = bool(gold.get("is_insurance_sales"))
        g_intent = gold.get("intent")
        g_mkt = bool(gold.get("is_marketing"))
        g_lead = bool(gold.get("is_lead"))
        g_type = gold.get("insurance_type")
        g_aff = gold.get("affluence_score")

        pred_sales_raw = note.get("creator_is_insurance_sales", -1)
        try:
            pred_sales = int(pred_sales_raw)
        except (TypeError, ValueError):
            pred_sales = -1
        pred_sales_bool: Optional[bool] = None if pred_sales not in (0, 1) else bool(pred_sales)

        pred_lead = int(note.get("has_real_user_voice") or 0) == 1
        pred_mkt = int(note.get("ai_is_marketing") or 0) == 1
        pred_intent = recorded_intents.get(str(item.get("note_id") or ""))
        pred_type = note.get("insurance_type") or ""
        pred_aff = note.get("affluence_score")
        try:
            pred_aff = int(pred_aff) if pred_aff is not None else None
        except (TypeError, ValueError):
            pred_aff = None

        if pred_sales_bool is None:
            counters["sales_unknown"] += 1
        elif pred_sales_bool == g_sales:
            if g_sales:
                counters["sales_tp"] += 1
            else:
                counters["sales_tn"] += 1
        else:
            if pred_sales_bool:
                counters["sales_fp"] += 1
            else:
                counters["sales_fn"] += 1

        for key, pred_val, gold_val in (
            ("lead", pred_lead, g_lead),
            ("marketing", pred_mkt, g_mkt),
        ):
            box = counters[key]
            if pred_val and gold_val:
                box["tp"] += 1
            elif pred_val and not gold_val:
                box["fp"] += 1
            elif not pred_val and gold_val:
                box["fn"] += 1
            box.update(_prf(box["tp"], box["fp"], box["fn"]))

        if g_intent:
            if pred_intent is None:
                # 作者判销售被门控，主帖未过模型，intent 不可观测
                counters["intent_gated"] += 1
            else:
                counters["intent_total"] += 1
                if str(pred_intent).strip() == g_intent:
                    counters["intent_hit"] += 1

        if g_lead and g_type:
            counters["type_total"] += 1
            if tagger_mod.normalize_insurance_type(str(pred_type or "")) == tagger_mod.normalize_insurance_type(str(g_type)):
                counters["type_hit"] += 1

        if g_aff is not None:
            counters["aff_total"] += 1
            if pred_aff is not None:
                if pred_aff == int(g_aff):
                    counters["aff_exact"] += 1
                    counters["aff_band"] += 1
                elif abs(pred_aff - int(g_aff)) <= AFFLUENCE_TOLERANCE:
                    counters["aff_band"] += 1

        if pred_sales_bool and pred_sales_bool != g_sales:
            counters["gated_dropped"] += 1

        rows.append({
            "note_id": item.get("note_id"),
            "nickname": item.get("nickname") or "",
            "title": (item.get("title") or "")[:30],
            "gold_sales": g_sales,
            "pred_sales": pred_sales,
            "gold_intent": g_intent,
            "pred_intent": pred_intent,
            "gold_lead": g_lead,
            "pred_lead": pred_lead,
            "gold_type": g_type,
            "pred_type": pred_type,
            "gold_aff": g_aff,
            "pred_aff": pred_aff,
        })

    lines: List[str] = []
    lines.append(f"# XQEyes 打标离线评测（{len(items)} 条 · 模型 {args.model}）\n")
    lines.append("## 汇总\n")
    sales_eval = counters["sales_tp"] + counters["sales_fp"] + counters["sales_fn"] + counters["sales_tn"]
    sales_acc = (counters["sales_tp"] + counters["sales_tn"]) / sales_eval if sales_eval else 0.0
    lines.append("| 维度 | 指标 | 数值 |")
    lines.append("| --- | --- | --- |")
    lines.append(f"| 作者门控 | 准确率 | {sales_acc:.1%} ({counters['sales_tp'] + counters['sales_tn']}/{sales_eval}) |")
    lines.append(f"| 作者门控 | 误杀(判销售·实为非销售) | {counters['sales_fp']} |")
    lines.append(f"| 作者门控 | 漏放(判非销售·实为销售) | {counters['sales_fn']} |")
    lines.append(f"| 作者门控 | 未判定(-1) | {counters['sales_unknown']} |")
    for key, label in (("lead", "真实线索"), ("marketing", "营销推广")):
        box = counters[key]
        lines.append(
            f"| {label} | P/R/F1 | {box['precision']:.1%} / {box['recall']:.1%} / {box['f1']:.1%}"
            f" (tp={box['tp']} fp={box['fp']} fn={box['fn']}) |"
        )
    intent_suffix = (
        f"，另 {counters['intent_gated']} 条因作者判销售被门控未过模型"
        if counters["intent_gated"]
        else ""
    )
    lines.append(
        f"| intent | 精确一致率 | {counters['intent_hit'] / counters['intent_total']:.1%}"
        f" ({counters['intent_hit']}/{counters['intent_total']}){intent_suffix} |"
        if counters["intent_total"]
        else f"| intent | 精确一致率 | n/a（{intent_suffix.strip('，')}）|"
    )
    lines.append(
        f"| 险种 | 准确率 | {counters['type_hit'] / counters['type_total']:.1%}"
        f" ({counters['type_hit']}/{counters['type_total']}) |"
        if counters["type_total"]
        else "| 险种 | 准确率 | n/a |"
    )
    lines.append(
        f"| 消费力 | 精确/同档 | {counters['aff_exact'] / counters['aff_total']:.1%} /"
        f" {counters['aff_band'] / counters['aff_total']:.1%} ({counters['aff_total']} 条参与) |"
        if counters["aff_total"]
        else "| 消费力 | 精确/同档 | n/a |"
    )
    lines.append(f"| 门控 | 因作者判销售被拦截的真实线索 | {counters['gated_dropped']} |")
    lines.append("")

    lines.append("## 逐条明细\n")
    lines.append("| note_id | 标题 | 作者(金/预) | intent(金/预) | 线索(金/预) | 险种(金/预) | 消费力(金/预) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for r in rows:
        flag = ""
        if r["gold_sales"] != (None if r["pred_sales"] not in (0, 1) else bool(r["pred_sales"])) and r["pred_sales"] in (0, 1):
            flag = " ⚠️作者"
        if r["gold_lead"] != r["pred_lead"]:
            flag += " ⚠️线索"
        if r["gold_intent"] and r["pred_intent"] and r["gold_intent"] != r["pred_intent"]:
            flag += " ⚠️意图"
        lines.append(
            f"| {r['note_id']} | {r['title']}{flag} | {'销' if r['gold_sales'] else '非'}/{r['pred_sales']} "
            f"| {r['gold_intent'] or '-'}/{r['pred_intent'] or '-'} "
            f"| {'是' if r['gold_lead'] else '否'}/{'是' if r['pred_lead'] else '否'} "
            f"| {r['gold_type'] or '-'}/{r['pred_type'] or '-'} "
            f"| {r['gold_aff'] if r['gold_aff'] is not None else '-'}/{r['pred_aff']} |"
        )

    report_md = "\n".join(lines)
    print(report_md)

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.write_text(
            json.dumps(
                {
                    "summary": {
                        "total": len(items),
                        "model": args.model,
                        "fixture": str(fixture_path),
                        "author_accuracy": sales_acc,
                        "author_false_positive": counters["sales_fp"],
                        "author_false_negative": counters["sales_fn"],
                        "author_unknown": counters["sales_unknown"],
                        "lead": counters["lead"],
                        "marketing": counters["marketing"],
                        "intent_agreement": (
                            counters["intent_hit"] / counters["intent_total"]
                            if counters["intent_total"]
                            else None
                        ),
                        "intent_compared": counters["intent_total"],
                        "intent_gated_unobserved": counters["intent_gated"],
                        "insurance_type_accuracy": (
                            counters["type_hit"] / counters["type_total"]
                            if counters["type_total"]
                            else None
                        ),
                        "affluence": {
                            "total": counters["aff_total"],
                            "exact": counters["aff_exact"],
                            "within_band": counters["aff_band"],
                        },
                        "gated_dropped_leads": counters["gated_dropped"],
                        "batch_summary": {
                            k: summary.get(k)
                            for k in ("total", "checked_count", "failed_count", "real_voice_count",
                                      "marketing_count", "insurance_sales_count", "swap_occurred")
                        },
                    },
                    "rows": rows,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n📄 JSON 报告已写入: {out_path}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="本地 AI 打标离线评测")
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE), help="金标集 JSON 路径")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条")
    parser.add_argument("--only", default="", help="逗号分隔的 note_id 白名单")
    parser.add_argument("--model", default=DEFAULT_AI_MODEL, help="Ollama 模型名")
    parser.add_argument("--base-url", default=DEFAULT_OLLAMA_URL, help="Ollama 地址")
    parser.add_argument("--keep-alive", default=DEFAULT_KEEP_ALIVE, help="keep_alive 时长")
    parser.add_argument("--json-out", default="", help="把结构化结果写入该 JSON 文件")
    return parser


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_eval(build_parser().parse_args())))
