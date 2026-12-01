"""DeepSeek 结构化审号排雷模块（OpenAI 兼容 HTTP 接口，严格盲测隔离）。"""

from __future__ import annotations

import json
import re
from typing import Any

import requests

VALID_DECISIONS = ("淘汰", "待人工复核", "优先推荐")
VALID_CONFIDENCE = ("高", "中", "低")

_SYSTEM_PROMPT = """你是一名资深的海外 ToB / 科技线 YouTube 达人审号专家（AE）。
你的职责是根据【客户需求 Brief】、【频道公开基础信息】、【本地确定性统计指标】和【近期视频样本】，独立判断该频道是否符合要求、是否存在排雷风险，并给出砍价或复核建议。

严格分层判定规则：
1. **硬红线 -> 输出 `淘汰`**：只有明确命中硬红线（① 明确美国地区 `country=US` 或核心受众明显为美国；② 近期视频标题或简介在冷却期内明确推广 Brief 中列明的直接竞品（如 `CompetitorA`/`CompetitorB`）；③ 内容完全无关，如纯生活娱乐、家电日用带货、餐饮加盟、纯音频静态图且零 AI/科技属性）时，才判为 `淘汰`。
2. **软瑕疵 -> 输出 `待人工复核`**：只要频道与 AI/科技/效率工具具备一定相关性且未踩中硬红线，即使存在软瑕疵（如一定商广返佣比例、单条爆款拉高均播、受众偏个人效率/半ToB、Shorts偏多），**不要一票否决**，必须判为 `待人工复核`，并在 `risk_tags` 与 `negotiation_tip` 中写明风险点供业务压价或评估。
3. **无硬伤强匹配 -> 输出 `优先推荐`**：非美国地区、无竞品冲突、明显偏 ToB/开发者/AI Coding/AI 工作流深度测评，且长视频数据稳定健康。
4. **地区白名单纪律**：KR、JP、TW、HK、SG、EU 等非美市场均属允许的目标地区，**严禁**将 KR/JP/TW 等非美本土频道误标为 `地区不符`。
5. 只能依据提供的数据做客观判断，必须在 `audit_reason` 中引用具体视频标题、简介线索或统计数据。

必须返回严格合法的 JSON 对象，不得输出任何额外说明或 Markdown 围栏，字段如下：
{
  "ai_decision": "淘汰 | 待人工复核 | 优先推荐",
  "confidence": "高 | 中 | 低",
  "risk_tags": ["地区不符", "商广浓度过高", "偏C端非ToB", "竞品冲突", "单条爆款注水", "非视频/纯音频", "活跃度低"],
  "channel_profile": "一句话概括频道真实内容定位与受众",
  "audit_reason": "简明扼要的判定依据，必须引用具体视频标题、简介线索或统计数据",
  "negotiation_tip": "一句话砍价或复核建议（例如：中位播放仅6k远低于表内均播，若提报建议按6k播放重新压价；或直接淘汰/可直接提报）"
}
注意：`risk_tags` 仅保留确实命中的风险标签，无风险时返回空数组 `[]`。"""


class DeepSeekAPIError(RuntimeError):
    """DeepSeek API 调用或解析异常。"""


def build_audit_messages(
    brief_text: str,
    channel_info: dict[str, Any],
    metrics: dict[str, Any],
    selected_videos: list[dict[str, Any]],
    table_fans: float | None = None,
    table_avg_views: float | None = None,
) -> list[dict[str, str]]:
    """构造严格盲测隔离的审号 Prompt（绝不接收内审意见、状态、报价说明）。"""
    videos_block: list[str] = []
    for idx, v in enumerate(selected_videos[:10], start=1):
        desc = (v.get("description") or "").replace("\r", " ").replace("\n", " ").strip()
        if len(desc) > 500:
            desc = desc[:500] + "..."
        videos_block.append(
            f"{idx}. 标题: {v.get('title', '')}\n"
            f"   发布时间: {v.get('published_at', '')} | 时长(秒): {v.get('duration_seconds', 0)} | "
            f"播放: {v.get('view_count', 0)} | 点赞: {v.get('like_count', 0)} | 评论: {v.get('comment_count', 0)}\n"
            f"   简介(截断): {desc or '(无)'}"
        )

    user_payload = {
        "brief": brief_text.strip(),
        "channel_info": {
            "channel_id": channel_info.get("channel_id", ""),
            "title": channel_info.get("title", ""),
            "country": channel_info.get("country") or "未公开",
            "default_language": channel_info.get("default_language") or "未公开",
            "subscriber_count": channel_info.get("subscriber_count", 0),
            "video_count": channel_info.get("video_count", 0),
            "description": (channel_info.get("description") or "")[:1200],
        },
        "table_reference_metrics": {
            "table_fans": table_fans,
            "table_avg_views": table_avg_views,
        },
        "computed_metrics": {
            "recent_video_count": metrics.get("recent_video_count"),
            "long_video_count": metrics.get("long_video_count"),
            "shorts_count": metrics.get("shorts_count"),
            "shorts_ratio_pct": metrics.get("shorts_ratio_pct"),
            "sample_basis": metrics.get("sample_basis"),
            "sample_count": metrics.get("sample_count"),
            "long_median_views": metrics.get("long_median_views"),
            "long_mean_views": metrics.get("long_mean_views"),
            "max_views": metrics.get("max_views"),
            "burst_ratio": metrics.get("burst_ratio"),
            "burst_risk": metrics.get("burst_risk"),
            "burst_risk_note": metrics.get("burst_risk_note"),
            "median_engagement_rate_pct": metrics.get("median_engagement_rate_pct"),
            "days_since_last_upload": metrics.get("days_since_last_upload"),
            "suspected_promo_count": metrics.get("suspected_promo_count"),
            "suspected_promo_titles": metrics.get("suspected_promo_titles"),
            "table_vs_median_ratio": metrics.get("table_vs_median_ratio"),
        },
        "recent_videos_text": "\n".join(videos_block) if videos_block else "(无近期视频)",
    }

    user_content = (
        "请根据以下信息对该 YouTube 频道进行严格审号与排雷：\n\n"
        f"【客户需求 Brief】\n{user_payload['brief']}\n\n"
        f"【频道基础信息】\n{json.dumps(user_payload['channel_info'], ensure_ascii=False, indent=2)}\n\n"
        f"【表内参考数值】\n{json.dumps(user_payload['table_reference_metrics'], ensure_ascii=False)}\n\n"
        f"【本地确定性计算指标】\n{json.dumps(user_payload['computed_metrics'], ensure_ascii=False, indent=2)}\n\n"
        f"【近期样本视频（最多10条）】\n{user_payload['recent_videos_text']}\n"
    )

    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not m:
            raise DeepSeekAPIError(f"DeepSeek 返回非 JSON 内容: {text[:300]}")
        obj = json.loads(m.group(0))
    if not isinstance(obj, dict):
        raise DeepSeekAPIError("DeepSeek 返回 JSON 根节点不是对象")
    return obj


def _normalize_result(obj: dict[str, Any]) -> dict[str, Any]:
    decision = str(obj.get("ai_decision") or "").strip()
    if decision not in VALID_DECISIONS:
        decision = "待人工复核"

    confidence = str(obj.get("confidence") or "").strip()
    if confidence not in VALID_CONFIDENCE:
        confidence = "中"

    raw_tags = obj.get("risk_tags")
    if isinstance(raw_tags, list):
        risk_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    elif isinstance(raw_tags, str) and raw_tags.strip():
        risk_tags = [t.strip() for t in re.split(r"[,，、;；]+", raw_tags) if t.strip()]
    else:
        risk_tags = []

    return {
        "ai_decision": decision,
        "confidence": confidence,
        "risk_tags": risk_tags,
        "channel_profile": str(obj.get("channel_profile") or "").strip(),
        "audit_reason": str(obj.get("audit_reason") or "").strip(),
        "negotiation_tip": str(obj.get("negotiation_tip") or "").strip(),
    }


def audit_channel(
    api_key: str,
    brief_text: str,
    channel_info: dict[str, Any],
    metrics: dict[str, Any],
    selected_videos: list[dict[str, Any]],
    table_fans: float | None = None,
    table_avg_views: float | None = None,
    base_url: str = "https://api.deepseek.com",
    model: str = "deepseek-chat",
    timeout: int = 60,
) -> dict[str, Any]:
    """调用 DeepSeek API 执行结构化审号。"""
    key = (api_key or "").strip()
    if not key:
        raise DeepSeekAPIError("未配置 DEEPSEEK_API_KEY，请在 .env 或环境变量中设置。")

    messages = build_audit_messages(
        brief_text=brief_text,
        channel_info=channel_info,
        metrics=metrics,
        selected_videos=selected_videos,
        table_fans=table_fans,
        table_avg_views=table_avg_views,
    )

    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }

    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise DeepSeekAPIError(f"请求 DeepSeek API 网络异常: {exc}") from exc

    if resp.status_code != 200:
        raise DeepSeekAPIError(f"DeepSeek API 返回 HTTP {resp.status_code}: {resp.text[:400]}")

    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise DeepSeekAPIError(f"DeepSeek 返回空 choices: {data}")

    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    parsed = _extract_json_object(content)
    return _normalize_result(parsed)
