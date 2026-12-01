"""YouTube Data API v3 官方客户端（严禁爬虫或非官方抓取）。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import requests

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"

_CHANNEL_ID_RE = re.compile(r"^/channel/(UC[A-Za-z0-9_-]+)")
_HANDLE_RE = re.compile(r"^/@([^/?#]+)")
_USER_RE = re.compile(r"^/user/([^/?#]+)")
_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


class YouTubeAPIError(RuntimeError):
    """YouTube Data API 调用异常。"""


def parse_youtube_url(url: str) -> tuple[str, str]:
    """解析 YouTube 频道主页链接为 channels.list 查询参数对。

    支持：
    - /channel/UC... -> ("id", "UC...")
    - /@handle -> ("forHandle", "handle")
    - /user/username -> ("forUsername", "username")
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("无法解析YouTube主页链接：链接为空")

    if raw.startswith("UC") and "/" not in raw and len(raw) >= 12:
        return ("id", raw)

    parsed = urlparse(raw)
    if not parsed.scheme and ("youtube.com" in raw or "youtu.be" in raw):
        parsed = urlparse("https://" + raw.lstrip("/"))

    host = (parsed.netloc or "").lower()
    if host and "youtube.com" not in host and "youtu.be" not in host:
        raise ValueError(f"无法解析YouTube主页链接：非YouTube域名 ({raw})")

    path = unquote(parsed.path or "").strip()
    m_channel = _CHANNEL_ID_RE.match(path)
    if m_channel:
        return ("id", m_channel.group(1))

    m_handle = _HANDLE_RE.match(path)
    if m_handle:
        handle = m_handle.group(1).lstrip("@").strip()
        if handle:
            return ("forHandle", handle)

    m_user = _USER_RE.match(path)
    if m_user:
        username = m_user.group(1).strip()
        if username:
            return ("forUsername", username)

    raise ValueError(f"无法解析YouTube主页链接：{raw}")


def parse_iso8601_duration(duration: str | None) -> int:
    """将 ISO 8601 时长（如 PT12M30S、P1DT2H）解析为总秒数。"""
    if not duration or not isinstance(duration, str):
        return 0
    text = duration.strip().upper()
    if not text or text == "P0D":
        return 0
    m = _DURATION_RE.match(text)
    if not m:
        return 0
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _to_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


class YouTubeClient:
    """YouTube Data API v3 客户端，带本地缓存与 Quota 友好调用。"""

    def __init__(
        self,
        api_key: str,
        cache_dir: Path | str | None = None,
        use_cache: bool = True,
        timeout: int = 20,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.use_cache = bool(use_cache and cache_dir)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.use_cache and self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.session = requests.Session()

    def _cache_path(self, query_key: str, query_val: str) -> Path | None:
        if not self.use_cache or self.cache_dir is None:
            return None
        safe_raw = f"{query_key}_{query_val}"
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", safe_raw):
            name = f"{safe_raw}.json"
        else:
            digest = hashlib.sha256(safe_raw.encode("utf-8")).hexdigest()[:16]
            name = f"{query_key}_{digest}.json"
        return self.cache_dir / name

    def _get_json(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            raise YouTubeAPIError("未配置 YOUTUBE_API_KEY，请在 .env 或环境变量中设置。")
        req_params = {**params, "key": self.api_key}
        url = f"{YOUTUBE_API_BASE}/{endpoint}"

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = self.session.get(url, params=req_params, timeout=self.timeout)
            except requests.RequestException as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise YouTubeAPIError(f"请求 YouTube API 网络异常: {exc}") from exc

            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.2 * (attempt + 1))
                continue

            if resp.status_code != 200:
                detail = resp.text[:400]
                try:
                    err_obj = resp.json().get("error", {})
                    reasons = [e.get("reason", "") for e in err_obj.get("errors", []) if isinstance(e, dict)]
                    msg = err_obj.get("message", detail)
                    if "quotaExceeded" in reasons or "dailyLimitExceeded" in reasons:
                        raise YouTubeAPIError(f"YouTube API Quota 已耗尽: {msg}")
                    if "keyInvalid" in reasons or resp.status_code == 400 and "API key not valid" in msg:
                        raise YouTubeAPIError(f"YOUTUBE_API_KEY 无效: {msg}")
                    detail = f"{msg} (reasons={reasons})"
                except YouTubeAPIError:
                    raise
                except Exception:
                    pass
                raise YouTubeAPIError(f"YouTube API 返回 HTTP {resp.status_code}: {detail}")

            return resp.json()

        raise YouTubeAPIError(f"请求 YouTube API 失败: {last_err}")

    def fetch_channel_bundle(self, url: str, max_videos: int = 15) -> dict[str, Any]:
        """拉取频道基础信息及最近 max_videos 条视频详情。"""
        query_key, query_val = parse_youtube_url(url)
        cache_file = self._cache_path(query_key, query_val)
        if cache_file is not None and cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                cached["from_cache"] = True
                return cached
            except Exception:
                pass

        ch_data = self._get_json(
            "channels",
            {
                "part": "snippet,statistics,contentDetails",
                query_key: query_val,
            },
        )
        items = ch_data.get("items") or []
        if not items:
            raise YouTubeAPIError(f"未找到对应的 YouTube 频道 ({query_key}={query_val})")

        ch = items[0]
        snippet = ch.get("snippet") or {}
        stats = ch.get("statistics") or {}
        content_details = ch.get("contentDetails") or {}
        related = content_details.get("relatedPlaylists") or {}
        uploads_id = (related.get("uploads") or "").strip()

        channel_info = {
            "channel_id": ch.get("id") or "",
            "title": (snippet.get("title") or "").strip(),
            "description": (snippet.get("description") or "")[:1500],
            "country": (snippet.get("country") or "").strip(),
            "default_language": (snippet.get("defaultLanguage") or "").strip(),
            "published_at": snippet.get("publishedAt") or "",
            "subscriber_count": _to_int(stats.get("subscriberCount"), 0),
            "video_count": _to_int(stats.get("videoCount"), 0),
            "view_count": _to_int(stats.get("viewCount"), 0),
            "uploads_playlist_id": uploads_id,
        }

        video_ids: list[str] = []
        if uploads_id and max_videos > 0:
            try:
                pl_data = self._get_json(
                    "playlistItems",
                    {
                        "part": "contentDetails",
                        "playlistId": uploads_id,
                        "maxResults": min(max(1, max_videos), 50),
                    },
                )
                for it in pl_data.get("items") or []:
                    vid = ((it.get("contentDetails") or {}).get("videoId") or "").strip()
                    if vid and vid not in video_ids:
                        video_ids.append(vid)
            except YouTubeAPIError as exc:
                # 若 uploads 列表为空或 404 playlistNotFound，容错返回空视频列表
                if "playlistNotFound" not in str(exc) and "404" not in str(exc):
                    raise

        videos: list[dict[str, Any]] = []
        if video_ids:
            v_data = self._get_json(
                "videos",
                {
                    "part": "snippet,statistics,contentDetails",
                    "id": ",".join(video_ids[:50]),
                },
            )
            for v in v_data.get("items") or []:
                vs = v.get("snippet") or {}
                vst = v.get("statistics") or {}
                vc = v.get("contentDetails") or {}
                dur_iso = vc.get("duration") or ""
                videos.append(
                    {
                        "video_id": v.get("id") or "",
                        "title": (vs.get("title") or "").strip(),
                        "description": (vs.get("description") or "")[:500],
                        "published_at": vs.get("publishedAt") or "",
                        "view_count": _to_int(vst.get("viewCount"), 0),
                        "like_count": _to_int(vst.get("likeCount"), 0),
                        "comment_count": _to_int(vst.get("commentCount"), 0),
                        "duration_iso": dur_iso,
                        "duration_seconds": parse_iso8601_duration(dur_iso),
                    }
                )

        bundle = {
            "channel": channel_info,
            "videos": videos,
            "from_cache": False,
        }

        if cache_file is not None:
            try:
                cache_file.write_text(
                    json.dumps(bundle, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

        return bundle
