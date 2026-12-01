"""YouTube AE 批量审号排雷验证脚本（零前端 MVP）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from deepseek_auditor import DeepSeekAPIError, audit_channel  # noqa: E402
from metrics import compute_channel_metrics  # noqa: E402
from youtube_client import YouTubeAPIError, YouTubeClient  # noqa: E402

DEFAULT_EXCEL_NAME = "examples/sample_input.xlsx"
DEFAULT_SHEET_NAME = "有报价"

APPENDED_COLUMNS = [
    "处理状态",
    "AI判定结论",
    "置信度",
    "风险标签",
    "频道真实画像",
    "审号依据",
    "砍价/复核建议",
    "YouTube频道名",
    "频道国家",
    "默认语言",
    "API订阅数",
    "近15条视频数",
    "长视频数",
    "Shorts占比(%)",
    "长视频中位播放",
    "长视频平均播放",
    "单条爆款倍差",
    "爆款注水风险",
    "表内均播/中位播放倍差",
    "中位互动率(%)",
    "最近更新距今天数",
    "疑似推广视频数",
    "错误信息",
]


def resolve_input_path(raw_path: str) -> Path:
    """解析输入 Excel 路径，支持相对仓库根目录路径。"""
    p = Path(raw_path)
    if p.exists():
        return p
    candidate = BASE_DIR / raw_path
    if candidate.exists():
        return candidate
    raise FileNotFoundError(f"找不到输入 Excel 文件：{raw_path}")


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def load_excel_rows(excel_path: Path, sheet_name: str) -> tuple[list[str], list[dict[str, Any]]]:
    """使用非只读模式加载 Excel（兼容飞书/WPS导出），优先提取超链接 target。"""
    with open(excel_path, "rb") as f:
        wb = openpyxl.load_workbook(f, read_only=False, data_only=True)
        try:
            if sheet_name not in wb.sheetnames:
                raise ValueError(f"工作表 '{sheet_name}' 不存在，可用工作表：{wb.sheetnames}")
            sh = wb[sheet_name]
            headers = [
                str(sh.cell(1, c).value).strip() if sh.cell(1, c).value is not None else f"列{c}"
                for c in range(1, sh.max_column + 1)
            ]

            rows: list[dict[str, Any]] = []
            for r in range(2, sh.max_row + 1):
                row_dict: dict[str, Any] = {}
                non_empty = False
                for c_idx, col_name in enumerate(headers, start=1):
                    cell = sh.cell(r, c_idx)
                    val = cell.value
                    if val is not None and str(val).strip() != "":
                        non_empty = True
                    if col_name == "主页" and cell.hyperlink and cell.hyperlink.target:
                        val = cell.hyperlink.target.strip()
                        non_empty = True
                    row_dict[col_name] = val
                if non_empty:
                    row_dict["_excel_row"] = r
                    rows.append(row_dict)
            return headers, rows
        finally:
            wb.close()


def _str_val(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def filter_target_rows(
    rows: list[dict[str, Any]],
    labeled_only: bool = False,
    positive_test: bool = False,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """按 --labeled-only / --positive-test 和 --limit 筛选要处理的行。"""
    selected = rows
    if positive_test:
        selected = [
            r
            for r in selected
            if _str_val(r.get("平台")).lower() == "youtube"
            and _str_val(r.get("状态")) in ("已提报", "可提报")
            and not _str_val(r.get("内审意见"))
        ]
        effective_limit = limit if (limit is not None and limit > 0) else 15
        return selected[:effective_limit]
    if labeled_only:
        selected = [r for r in selected if _str_val(r.get("内审意见"))]
    if limit is not None and limit > 0:
        selected = selected[:limit]
    return selected


def run_screening(
    input_path: Path,
    sheet_name: str,
    brief_path: Path,
    output_path: Path,
    labeled_only: bool = False,
    positive_test: bool = False,
    limit: int | None = None,
    use_cache: bool = True,
    dry_run: bool = False,
    yt_client: YouTubeClient | None = None,
    auditor_fn: Any = None,
) -> dict[str, Any]:
    """执行批量审号流水线并写出 Excel 与 JSON 结果。"""
    headers, all_rows = load_excel_rows(input_path, sheet_name)
    target_rows = filter_target_rows(
        all_rows,
        labeled_only=labeled_only,
        positive_test=positive_test,
        limit=limit,
    )

    yt_rows = [r for r in target_rows if _str_val(r.get("平台")).lower() == "youtube"]
    non_yt_rows = [r for r in target_rows if _str_val(r.get("平台")).lower() != "youtube"]

    print(f"[输入] 文件: {input_path} | Sheet: {sheet_name}")
    print(
        f"[筛选] 总有效行={len(all_rows)} | 本轮范围={len(target_rows)} "
        f"(YouTube={len(yt_rows)}, 非YouTube跳过={len(non_yt_rows)}) "
        f"| labeled_only={labeled_only} | positive_test={positive_test} | limit={limit or '默认'}"
    )

    if dry_run:
        print("[Dry-Run] 预览待审 YouTube 频道（前 15 条）：")
        for idx, r in enumerate(yt_rows[:15], start=1):
            print(
                f"  {idx}. 序号={_str_val(r.get('序号'))} | 达人={_str_val(r.get('达人'))} | "
                f"主页={_str_val(r.get('主页'))} | 有内审意见={'是' if _str_val(r.get('内审意见')) else '否'}"
            )
        return {
            "dry_run": True,
            "total_rows": len(all_rows),
            "target_rows": len(target_rows),
            "youtube_rows": len(yt_rows),
            "skipped_non_youtube": len(non_yt_rows),
            "results": [],
        }

    if not brief_path.exists():
        raise FileNotFoundError(f"找不到 Brief 文件：{brief_path}")
    brief_text = brief_path.read_text(encoding="utf-8")

    yt_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    ds_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    ds_base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
    ds_model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip()

    client = yt_client or YouTubeClient(
        api_key=yt_key,
        cache_dir=BASE_DIR / ".cache" / "youtube",
        use_cache=use_cache,
    )
    audit_fn = auditor_fn or audit_channel

    results: list[dict[str, Any]] = []
    stats = {
        "total_target": len(target_rows),
        "skipped_non_youtube": 0,
        "audited_ok": 0,
        "api_failed": 0,
        "decisions": {"优先推荐": 0, "待人工复核": 0, "淘汰": 0},
    }

    for idx, row in enumerate(target_rows, start=1):
        platform = _str_val(row.get("平台"))
        creator = _str_val(row.get("达人"))
        url = _str_val(row.get("主页"))
        seq = _str_val(row.get("序号"))

        out_row = {k: row.get(k) for k in headers}
        for col in APPENDED_COLUMNS:
            out_row[col] = ""

        if platform.lower() != "youtube":
            out_row["处理状态"] = "跳过-非YouTube"
            stats["skipped_non_youtube"] += 1
            results.append(out_row)
            continue

        print(f"[{idx}/{len(target_rows)}] 正在审号: {creator or seq} ({url}) ...")
        try:
            bundle = client.fetch_channel_bundle(url, max_videos=15)
            ch = bundle["channel"]
            videos = bundle["videos"]

            table_fans = _to_float(row.get("粉丝数"))
            table_avg_views = _to_float(row.get("平均播放"))
            metrics = compute_channel_metrics(videos, table_avg_views=table_avg_views)

            # 严禁将原表 内审意见 / 状态 / 报价说明 传给审号函数
            audit = audit_fn(
                api_key=ds_key,
                brief_text=brief_text,
                channel_info=ch,
                metrics=metrics,
                selected_videos=metrics["selected_videos"],
                table_fans=table_fans,
                table_avg_views=table_avg_views,
                base_url=ds_base,
                model=ds_model,
            )

            decision = audit["ai_decision"]
            out_row.update(
                {
                    "处理状态": "已审完成(缓存)" if bundle.get("from_cache") else "已审完成",
                    "AI判定结论": decision,
                    "置信度": audit["confidence"],
                    "风险标签": "、".join(audit["risk_tags"]),
                    "频道真实画像": audit["channel_profile"],
                    "审号依据": audit["audit_reason"],
                    "砍价/复核建议": audit.get("negotiation_tip", ""),
                    "YouTube频道名": ch.get("title", ""),
                    "频道国家": ch.get("country", "") or "未公开",
                    "默认语言": ch.get("default_language", "") or "未公开",
                    "API订阅数": ch.get("subscriber_count", 0),
                    "近15条视频数": metrics["recent_video_count"],
                    "长视频数": metrics["long_video_count"],
                    "Shorts占比(%)": metrics["shorts_ratio_pct"],
                    "长视频中位播放": metrics["long_median_views"],
                    "长视频平均播放": metrics["long_mean_views"],
                    "单条爆款倍差": metrics["burst_ratio"] if metrics["burst_ratio"] is not None else "",
                    "爆款注水风险": metrics["burst_risk_note"],
                    "表内均播/中位播放倍差": (
                        metrics["table_vs_median_ratio"]
                        if metrics["table_vs_median_ratio"] is not None
                        else ""
                    ),
                    "中位互动率(%)": metrics["median_engagement_rate_pct"],
                    "最近更新距今天数": (
                        metrics["days_since_last_upload"]
                        if metrics["days_since_last_upload"] is not None
                        else ""
                    ),
                    "疑似推广视频数": metrics["suspected_promo_count"],
                    "错误信息": "",
                }
            )
            stats["audited_ok"] += 1
            if decision in stats["decisions"]:
                stats["decisions"][decision] += 1
            print(f"    -> 结论: {decision} ({audit['confidence']}) | 标签: {out_row['风险标签'] or '无'}")
        except (ValueError, YouTubeAPIError, DeepSeekAPIError, Exception) as exc:
            out_row["处理状态"] = "API失败"
            out_row["错误信息"] = str(exc)[:500]
            stats["api_failed"] += 1
            print(f"    -> 失败: {exc}")

        results.append(out_row)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    out_headers = list(headers) + APPENDED_COLUMNS
    out_wb = openpyxl.Workbook()
    try:
        out_ws = out_wb.active
        out_ws.title = "审号结果"
        out_ws.append(out_headers)
        for r in results:
            out_ws.append([r.get(col, "") for col in out_headers])
        out_wb.save(output_path)
    finally:
        out_wb.close()

    json_path = output_path.with_suffix(".json")
    json_path.write_text(
        json.dumps({"stats": stats, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== 审号汇总 ===")
    print(
        f"总计={stats['total_target']} | 已审完成={stats['audited_ok']} | "
        f"跳过非YouTube={stats['skipped_non_youtube']} | 失败={stats['api_failed']}"
    )
    print(f"结论分布: {stats['decisions']}")
    print(f"结果 Excel: {output_path}")
    print(f"结果 JSON : {json_path}")

    labeled_results = [
        r for r in results if _str_val(r.get("内审意见")) and _str_val(r.get("AI判定结论"))
    ]
    if labeled_results:
        print("\n=== 盲测对照（原内审意见 vs AI判定） ===")
        for r in labeled_results:
            print(
                f"- {r.get('达人')} | 原内审: {r.get('内审意见')} "
                f"|| AI: {r.get('AI判定结论')} [{r.get('风险标签') or '无'}]"
            )

    return {
        "dry_run": False,
        "output_excel": str(output_path),
        "output_json": str(json_path),
        "stats": stats,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    load_dotenv(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(description="YouTube AE 批量审号排雷验证脚本（零前端 MVP）")
    parser.add_argument("--input", default=DEFAULT_EXCEL_NAME, help="输入 Excel 文件路径")
    parser.add_argument("--sheet", default=DEFAULT_SHEET_NAME, help="读取的工作表名称（默认: 有报价）")
    parser.add_argument(
        "--brief",
        default=str(BASE_DIR / "examples" / "sample_brief.txt"),
        help="客户 Brief 规则文件路径",
    )
    parser.add_argument("--output", default="", help="输出 Excel 路径")
    parser.add_argument(
        "--labeled-only",
        action="store_true",
        help="仅处理『内审意见』非空的行（用于盲测对答案）",
    )
    parser.add_argument(
        "--positive-test",
        action="store_true",
        help="正样本补测：筛选 youtube + 状态为已提报/可提报 + 内审意见为空（默认前15条）",
    )
    parser.add_argument("--limit", type=int, default=None, help="仅处理筛选后的前 N 行")
    parser.add_argument("--no-cache", action="store_true", help="禁用本地 YouTube API 缓存")
    parser.add_argument("--dry-run", action="store_true", help="仅预览筛选结果，不调用外部 API")
    args = parser.parse_args(argv)

    input_path = resolve_input_path(args.input)
    if args.output:
        output_path = Path(args.output)
    elif args.positive_test:
        output_path = BASE_DIR / "output" / "positive_audit_result.xlsx"
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = BASE_DIR / "output" / f"audit_result_{ts}.xlsx"

    run_screening(
        input_path=input_path,
        sheet_name=args.sheet,
        brief_path=Path(args.brief),
        output_path=output_path,
        labeled_only=args.labeled_only,
        positive_test=args.positive_test,
        limit=args.limit,
        use_cache=not args.no_cache,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
