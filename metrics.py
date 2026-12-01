"""纯本地确定性指标计算（禁止交给 LLM 计算数学统计）。"""

from __future__ import annotations

import re
import statistics
from datetime import datetime, timezone
from typing import Any

_PROMO_KEYWORD_RE = re.compile(
    r"(?:\bsponsor(?:ed)?\b|\bpromo(?:\s+code)?\b|\bdiscount\b|\buse\s+code\b|"
    r"\bcoupon\b|\baffiliate\b|\bpartner(?:ship)?\b|\bbrought\s+to\s+you\s+by\b|"
    r"\bthanks\s+to\b|bit\.ly/|amzn\.to/|geni\.us/|linktr\.ee/|\bref=)",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_suspected_promo(description: str) -> bool:
    if not description:
        return False
    if _PROMO_KEYWORD_RE.search(description):
        return True
    urls = _URL_RE.findall(description)
    return len(urls) >= 4


def compute_channel_metrics(
    videos: list[dict[str, Any]],
    table_avg_views: float | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """根据最近最多 15 条视频计算确定性审号指标，并返回供 LLM 审阅的最多 10 条样本视频。"""
    now = now_utc.astimezone(timezone.utc) if now_utc else datetime.now(timezone.utc)

    recent = list(videos or [])
    recent_count = len(recent)
    long_videos = [v for v in recent if int(v.get("duration_seconds") or 0) > 60]
    shorts_videos = [v for v in recent if int(v.get("duration_seconds") or 0) <= 60]

    long_count = len(long_videos)
    shorts_count = len(shorts_videos)
    shorts_ratio_pct = round((shorts_count / recent_count) * 100, 1) if recent_count > 0 else 0.0

    if long_count > 0:
        selected = long_videos[:10]
        sample_basis = "long_videos"
    else:
        selected = recent[:10]
        sample_basis = "fallback_all_videos"

    sample_views = [int(v.get("view_count") or 0) for v in selected]
    long_median_views = int(round(statistics.median(sample_views))) if sample_views else 0
    long_mean_views = int(round(statistics.mean(sample_views))) if sample_views else 0
    max_views = max(sample_views) if sample_views else 0

    if long_median_views > 0:
        burst_ratio = round(max_views / long_median_views, 2)
    else:
        burst_ratio = None
    burst_risk = bool(burst_ratio is not None and burst_ratio > 3.0)

    engagement_rates: list[float] = []
    for v in selected:
        views = int(v.get("view_count") or 0)
        if views > 0:
            likes = int(v.get("like_count") or 0)
            comments = int(v.get("comment_count") or 0)
            engagement_rates.append((likes + comments) / views * 100.0)
    median_engagement_rate_pct = (
        round(statistics.median(engagement_rates), 2) if engagement_rates else 0.0
    )

    parsed_dates = [_parse_iso_dt(v.get("published_at")) for v in recent]
    valid_dates = [d for d in parsed_dates if d is not None]
    if valid_dates:
        latest_dt = max(valid_dates)
        days_since_last_upload = max(0, (now - latest_dt).days)
    else:
        days_since_last_upload = None

    suspected_promo_titles: list[str] = []
    for v in selected:
        desc = str(v.get("description") or "")
        if _is_suspected_promo(desc):
            suspected_promo_titles.append(str(v.get("title") or "")[:60])

    table_vs_median_ratio: float | None = None
    if table_avg_views is not None and table_avg_views > 0 and long_median_views > 0:
        table_vs_median_ratio = round(float(table_avg_views) / long_median_views, 2)

    return {
        "recent_video_count": recent_count,
        "long_video_count": long_count,
        "shorts_count": shorts_count,
        "shorts_ratio_pct": shorts_ratio_pct,
        "sample_basis": sample_basis,
        "sample_count": len(selected),
        "long_median_views": long_median_views,
        "long_mean_views": long_mean_views,
        "max_views": max_views,
        "burst_ratio": burst_ratio,
        "burst_risk": burst_risk,
        "burst_risk_note": "存在单条爆款拉高均播风险" if burst_risk else "无明显单条爆款拉高",
        "median_engagement_rate_pct": median_engagement_rate_pct,
        "days_since_last_upload": days_since_last_upload,
        "suspected_promo_count": len(suspected_promo_titles),
        "suspected_promo_titles": suspected_promo_titles,
        "table_avg_views": round(float(table_avg_views), 1) if table_avg_views is not None else None,
        "table_vs_median_ratio": table_vs_median_ratio,
        "selected_videos": selected,
    }
