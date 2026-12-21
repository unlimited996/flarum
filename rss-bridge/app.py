#!/usr/bin/env python3
"""Lightweight RSS bridge for MediaCrawler stories -> Flarum Feed2Forum.

No third-party dependencies. Reads only MediaCrawler's library HTTP API and
serves one independent RSS 2.0 feed per platform.

Environment:
  BRIDGE_CONFIG  path to JSON config (default: /config/bridge.json)
"""

from __future__ import annotations

import email.utils
import hashlib
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(os.environ.get("BRIDGE_CONFIG", "/config/bridge.json"))
CACHE_DIR = Path(os.environ.get("BRIDGE_CACHE_DIR", "/cache"))

DEFAULTS: dict[str, Any] = {
    "library_base_url": "http://library:8081",
    "media_route_base_url": "http://www.joyeuse.cn:18081",
    "forum_url": "http://192.168.10.38:1080",
    "listen_host": "0.0.0.0",
    "listen_port": 8080,
    "refresh_seconds": 300,
    "retry_seconds": 30,
    "detail_cache_seconds": 86400,
    "http_timeout_seconds": 20,
    "max_workers": 4,
    "platforms": {},
}

DETAIL_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}
DETAIL_CACHE_LOCK = threading.Lock()
VIDEO_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}
VIDEO_CACHE_LOCK = threading.Lock()


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [rss-bridge] {msg}", flush=True)


def clean_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text.strip()


def truncate_title(title: str, limit: int = 80) -> str:
    title = re.sub(r"\s+", " ", clean_text(title))
    if len(title) > limit:
        title = title[: limit - 1].rstrip() + "…"
    return title or "未命名帖子"


def text_to_html(text: str) -> str:
    text = clean_text(text)
    if not text:
        return ""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    out = []
    for block in blocks:
        escaped = html.escape(block, quote=False)
        escaped = escaped.replace("\n", "<br>")
        out.append(f"<p>{escaped}</p>")
    return "".join(out)


def stable_media_url(backup_url: Any, media_base: str) -> str:
    if not backup_url:
        return ""
    raw = str(backup_url).strip()
    if not raw:
        return ""
    base = media_base.rstrip("/")
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urllib.parse.urlsplit(raw)
        if parsed.path.startswith("/library/api/"):
            return base + parsed.path
        return raw
    if not raw.startswith("/"):
        raw = "/" + raw
    return base + raw


def http_json(url: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "flarum-rss-bridge/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    payload = json.loads(data.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("unexpected JSON payload")
    return payload


def fetch_story_detail(library_base: str, story_id: int, timeout: float, cache_ttl: int) -> dict[str, Any]:
    now = time.time()
    with DETAIL_CACHE_LOCK:
        cached = DETAIL_CACHE.get(story_id)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]
    url = f"{library_base.rstrip('/')}/library/api/stories/{story_id}"
    try:
        detail = http_json(url, timeout)
    except Exception:
        with DETAIL_CACHE_LOCK:
            stale = DETAIL_CACHE.get(story_id)
        if stale:
            return stale[1]
        raise
    with DETAIL_CACHE_LOCK:
        DETAIL_CACHE[story_id] = (now, detail)
    return detail


def fetch_story_videos(library_base: str, story_id: int, timeout: float, cache_ttl: int) -> list[dict[str, Any]]:
    now = time.time()
    with VIDEO_CACHE_LOCK:
        cached = VIDEO_CACHE.get(story_id)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]
    q = urllib.parse.urlencode({"story_id": story_id, "page": 1, "page_size": 100})
    url = f"{library_base.rstrip('/')}/library/api/videos?{q}"
    try:
        payload = http_json(url, timeout)
        items = [v for v in (payload.get("items") or []) if isinstance(v, dict)]
    except Exception:
        with VIDEO_CACHE_LOCK:
            stale = VIDEO_CACHE.get(story_id)
        if stale:
            return stale[1]
        raise
    with VIDEO_CACHE_LOCK:
        VIDEO_CACHE[story_id] = (now, items)
    return items


def story_has_video(detail: dict[str, Any]) -> bool:
    chapters = detail.get("chapters") or []
    if any(c.get("has_video_source") for c in chapters):
        return True
    return any((m.get("type") or "").lower() == "video" for m in (detail.get("media") or []))


def story_readiness(detail: dict[str, Any], videos: list[dict[str, Any]], pconf: dict[str, Any]) -> tuple[bool, str]:
    statuses = pconf.get("allowed_statuses", ["active"])
    status = detail.get("status")
    if statuses and status is not None and status not in statuses:
        return False, f"status={status}"

    require_media = bool(pconf.get("require_media_complete", True))
    media = detail.get("media") or []
    chapters = detail.get("chapters") or []

    if not media and not any(clean_text(c.get("content")) for c in chapters):
        return False, "empty"

    if require_media:
        if detail.get("backup_complete") is False:
            return False, "backup-incomplete"
        if int(detail.get("backup_total") or 0) > 0 and not detail.get("backup_complete"):
            return False, "backup-incomplete"
        for m in media:
            if (m.get("type") or "").lower() == "video":
                continue
            if not m.get("backup_url"):
                return False, f"media-backup-missing:{m.get('type') or 'unknown'}"

    if story_has_video(detail):
        uploaded = [v for v in videos if v.get("status") == "uploaded" and v.get("object_url")]
        if not uploaded:
            return False, "video-not-uploaded"

    return True, ""


def build_story_html(detail: dict[str, Any], videos: list[dict[str, Any]], pconf: dict[str, Any], media_base: str, platform: str) -> tuple[str, str]:
    chapters = sorted(detail.get("chapters") or [], key=lambda c: (int(c.get("seq_no") or 0), int(c.get("id") or 0)))
    multi = len(chapters) > 1
    parts: list[str] = []

    if pconf.get("include_author", True) and detail.get("author"):
        parts.append(f"<p>原作者：{html.escape(clean_text(detail.get('author')), quote=False)}</p>")

    strip_inline_tags = bool(pconf.get("strip_inline_tags", True))
    for ch in chapters:
        content = clean_text(ch.get("content"))
        if strip_inline_tags and content:
            content = re.sub(r"#[^#\n]{1,120}?\[话题\]#", " ", content)
            content = re.sub(r"[ \t]{2,}", " ", content).strip()
        if not content:
            continue
        if multi and ch.get("title"):
            parts.append(f"<h3>{html.escape(clean_text(ch.get('title')), quote=False)}</h3>")
        parts.append(text_to_html(content))

    uploaded_videos = [v for v in videos if v.get("status") == "uploaded" and v.get("object_url")]
    has_video_media = any((m.get("type") or "").lower() == "video" for m in (detail.get("media") or []))

    media = sorted(detail.get("media") or [], key=lambda m: (int(m.get("sort_order") or 0), int(m.get("id") or 0)))
    for m in media:
        mtype = (m.get("type") or "").lower()
        if mtype == "video" and uploaded_videos:
            continue
        url = stable_media_url(m.get("backup_url"), media_base)
        if not url:
            continue
        safe_url = html.escape(url, quote=True)
        if mtype in ("image", "photo"):
            parts.append(f'<p><img src="{safe_url}" alt="图片"></p>')
        elif mtype == "video":
            parts.append(f"<p>[video]{html.escape(url, quote=False)}[/video]</p>")
        else:
            parts.append(f'<p><a href="{safe_url}">附件</a></p>')

    if uploaded_videos:
        if not any((m.get("type") or "").lower() in ("image", "photo") for m in media):
            cover = stable_media_url(uploaded_videos[0].get("cover_url"), media_base)
            if cover:
                parts.append(f'<p><img src="{html.escape(cover, quote=True)}" alt="视频封面"></p>')
        for v in uploaded_videos:
            vurl = stable_media_url(v.get("object_url"), media_base)
            if not vurl:
                continue
            parts.append(f"<p>[video]{html.escape(vurl, quote=False)}[/video]</p>")
    elif has_video_media:
        for m in media:
            if (m.get("type") or "").lower() == "video":
                url = stable_media_url(m.get("backup_url"), media_base)
                if url:
                    parts.append(f"<p>[video]{html.escape(url, quote=False)}[/video]</p>")

    tags = detail.get("tags") or []
    if pconf.get("include_tags", True) and tags:
        tag_items = []
        for t in tags:
            s = clean_text(t).lstrip("#").strip()
            if s:
                if platform == "xhs" and pconf.get("xhs_tag_style", True):
                    tag_items.append(f"#{s}[话题]#")
                else:
                    tag_items.append("#" + s)
        if tag_items:
            parts.append(f"<p>{html.escape(' '.join(tag_items), quote=False)}</p>")

    source_url = ""
    for ch in chapters:
        if ch.get("source_url"):
            source_url = str(ch["source_url"]).strip()
            break
    if not source_url and detail.get("author_url"):
        source_url = str(detail["author_url"]).strip()

    if pconf.get("include_source_link", True) and source_url:
        safe_src = html.escape(source_url, quote=True)
        parts.append(f'<p><a href="{safe_src}">原文链接</a></p>')

    return "".join(parts), source_url


def cdata(value: str) -> str:
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def rfc2822_date(ts_value: Any, fallback_ts: float | None = None) -> str:
    dt: datetime | None = None
    try:
        if ts_value is not None:
            num = float(ts_value)
            if num > 1e12:
                num = num / 1000.0
            dt = datetime.fromtimestamp(num, tz=timezone.utc)
    except Exception:
        dt = None
    if dt is None:
        dt = datetime.fromtimestamp(fallback_ts if fallback_ts is not None else time.time(), tz=timezone.utc)
    return email.utils.format_datetime(dt)


def build_feed(platform: str, pconf: dict[str, Any], conf: dict[str, Any]) -> tuple[str, dict[str, int]]:
    timeout = float(conf.get("http_timeout_seconds", DEFAULTS["http_timeout_seconds"]))
    cache_ttl = int(conf.get("detail_cache_seconds", DEFAULTS["detail_cache_seconds"]))
    library_base = str(conf.get("library_base_url", DEFAULTS["library_base_url"]))
    media_base = str(conf.get("media_route_base_url", DEFAULTS["media_route_base_url"]))
    max_items = max(1, int(pconf.get("max_items", 500)))
    page_size = min(100, max_items)

    list_items: list[dict[str, Any]] = []
    page = 1
    total = 0
    while len(list_items) < max_items:
        q = urllib.parse.urlencode({
            "platform": platform,
            "page": page,
            "page_size": page_size,
            "sort": "publish",
        })
        data = http_json(f"{library_base.rstrip('/')}/library/api/stories?{q}", timeout)
        batch = data.get("items") or []
        total = int(data.get("total") or 0)
        list_items.extend(batch)
        if len(batch) < page_size or len(list_items) >= total or len(batch) == 0:
            break
        page += 1
    list_items = list_items[:max_items]

    detail_map: dict[int, dict[str, Any]] = {}
    fetch_errors = 0
    workers = max(1, int(conf.get("max_workers", DEFAULTS["max_workers"])))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for it in list_items:
            sid = it.get("id")
            if sid is None:
                continue
            try:
                sid_int = int(sid)
            except Exception:
                continue
            futures[pool.submit(fetch_story_detail, library_base, sid_int, timeout, cache_ttl)] = sid_int
        for fut in as_completed(futures):
            sid_int = futures[fut]
            try:
                detail_map[sid_int] = fut.result()
            except Exception as exc:
                fetch_errors += 1
                log(f"{platform}: detail {sid_int} failed: {exc}")

    video_map: dict[int, list[dict[str, Any]]] = {}
    video_fetch_errors = 0
    video_story_ids = [sid for sid, detail in detail_map.items() if story_has_video(detail)]
    if video_story_ids:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            vfutures = {
                pool.submit(fetch_story_videos, library_base, sid_int, timeout, cache_ttl): sid_int
                for sid_int in video_story_ids
            }
            for vfut in as_completed(vfutures):
                sid_int = vfutures[vfut]
                try:
                    video_map[sid_int] = vfut.result()
                except Exception as exc:
                    video_fetch_errors += 1
                    log(f"{platform}: videos for story {sid_int} failed: {exc}")

    ready_count = 0
    skipped = 0
    item_xml: list[str] = []
    for it in list_items:
        try:
            sid_int = int(it.get("id"))
        except Exception:
            continue
        detail = detail_map.get(sid_int)
        if detail is None:
            skipped += 1
            continue
        videos = video_map.get(sid_int, [])
        ok, reason = story_readiness(detail, videos, pconf)
        if not ok:
            skipped += 1
            continue
        body_html, source_url = build_story_html(detail, videos, pconf, media_base, platform)
        if not clean_text(re.sub(r"<[^>]+>", "", body_html)):
            skipped += 1
            continue
        ready_count += 1
        title = truncate_title(detail.get("title") or (detail.get("chapters") or [{}])[0].get("title") or "")
        item_link = source_url or str(detail.get("author_url") or "")
        guid = f"{platform}-story-{sid_int}"
        pub_date = rfc2822_date(detail.get("publish_ts") or it.get("publish_ts"))
        parts = ["<item>", f"<title>{html.escape(title, quote=False)}</title>", f'<guid isPermaLink="false">{html.escape(guid)}</guid>']
        if item_link:
            parts.append(f"<link>{html.escape(item_link, quote=False)}</link>")
        parts.append(f"<pubDate>{html.escape(pub_date)}</pubDate>")
        parts.append(f"<description>{cdata(body_html)}</description>")
        parts.append(f"<content:encoded>{cdata(body_html)}</content:encoded>")
        parts.append("</item>")
        item_xml.append("".join(parts))

    feed_title = clean_text(pconf.get("feed_title") or f"Ideal Forum - {platform}")
    feed_desc = clean_text(pconf.get("feed_description") or f"MediaCrawler {platform} feed")
    forum_url = clean_text(conf.get("forum_url") or DEFAULTS["forum_url"])
    now = rfc2822_date(None)
    channel = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        f"<title>{html.escape(feed_title, quote=False)}</title>",
        f"<link>{html.escape(forum_url, quote=False)}</link>",
        f"<description>{html.escape(feed_desc, quote=False)}</description>",
        "<language>zh-CN</language>",
        f"<lastBuildDate>{html.escape(now)}</lastBuildDate>",
        f'<atom:link href="{html.escape(f"/feeds/{platform}.xml", quote=True)}" rel="self" type="application/rss+xml"/>',
        *item_xml,
        "</channel>",
        "</rss>",
    ]
    stats = {
        "listed": len(list_items),
        "ready": ready_count,
        "skipped": skipped,
        "fetch_errors": fetch_errors,
        "video_fetch_errors": video_fetch_errors,
        "total": total,
    }
    return "".join(channel), stats


class FeedStore:
    def __init__(self, config_path: Path, cache_dir: Path | None = None):
        self.config_path = config_path
        self.cache_dir = cache_dir
        self.lock = threading.Lock()
        self.config: dict[str, Any] = dict(DEFAULTS)
        self.platforms: dict[str, dict[str, Any]] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self.last_config_error: str = ""

    def _cache_files(self, platform: str) -> tuple[Path, Path] | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / f"{platform}.xml", self.cache_dir / f"{platform}.meta.json"

    def save_cached_feed(self, platform: str, state: dict[str, Any]) -> None:
        files = self._cache_files(platform)
        if files is None or not state.get("xml"):
            return
        xml_path, meta_path = files
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_xml = xml_path.with_suffix(".xml.tmp")
            tmp_meta = meta_path.with_suffix(".json.tmp")
            tmp_xml.write_text(state["xml"], encoding="utf-8")
            meta = {k: v for k, v in state.items() if k != "xml"}
            tmp_meta.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_xml, xml_path)
            os.replace(tmp_meta, meta_path)
        except Exception as exc:
            log(f"{platform}: cache write failed: {exc}")

    def load_cached_feeds(self) -> None:
        if self.cache_dir is None or not self.cache_dir.exists():
            return
        with self.lock:
            platforms = dict(self.platforms)
        for platform in platforms:
            files = self._cache_files(platform)
            if files is None:
                continue
            xml_path, meta_path = files
            try:
                if not xml_path.exists() or not meta_path.exists():
                    continue
                xml = xml_path.read_text(encoding="utf-8")
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta["xml"] = xml
                meta["enabled"] = True
                with self.lock:
                    self.states[platform] = meta
                log(f"{platform}: loaded cached feed ({meta.get('item_count', 0)} items, built_at={meta.get('built_at')})")
            except Exception as exc:
                log(f"{platform}: cached feed load failed: {exc}")

    def load_config(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        with open(self.config_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError("config must be a JSON object")
        conf = dict(DEFAULTS)
        conf.update({k: v for k, v in raw.items() if k != "platforms"})
        platforms = raw.get("platforms") or {}
        if not isinstance(platforms, dict):
            raise ValueError("platforms must be an object")
        clean_platforms: dict[str, dict[str, Any]] = {}
        for key, pconf in platforms.items():
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", str(key)):
                raise ValueError(f"invalid platform key: {key}")
            clean_platforms[str(key)] = pconf if isinstance(pconf, dict) else {}
        return conf, clean_platforms

    def refresh(self) -> None:
        try:
            conf, platforms = self.load_config()
        except Exception as exc:
            self.last_config_error = str(exc)
            log(f"config load failed: {exc}")
            return
        self.last_config_error = ""
        with self.lock:
            self.config = conf
            self.platforms = platforms
            for key in list(self.states.keys()):
                if key not in platforms:
                    self.states.pop(key, None)
        for platform, pconf in platforms.items():
            if not pconf.get("enabled", True):
                with self.lock:
                    self.states[platform] = {
                        "enabled": False,
                        "ready": False,
                        "error": "",
                        "item_count": 0,
                        "stats": {},
                        "built_at": None,
                    }
                continue
            started = time.time()
            try:
                xml, stats = build_feed(platform, pconf, conf)
                etag = hashlib.sha256(xml.encode("utf-8")).hexdigest()
                state = {
                    "enabled": True,
                    "ready": True,
                    "error": "",
                    "xml": xml,
                    "etag": etag,
                    "item_count": stats.get("ready", 0),
                    "stats": stats,
                    "built_at": datetime.now(timezone.utc).isoformat(),
                    "build_seconds": round(time.time() - started, 2),
                }
                with self.lock:
                    self.states[platform] = state
                self.save_cached_feed(platform, state)
                log(f"{platform}: built {state['item_count']}/{stats.get('listed')} items in {state['build_seconds']}s (skipped={stats.get('skipped')}, fetch_errors={stats.get('fetch_errors')})")
            except Exception as exc:
                log(f"{platform}: build failed: {exc}")
                with self.lock:
                    prev = self.states.get(platform) or {}
                    self.states[platform] = {
                        "enabled": True,
                        "ready": bool(prev.get("ready")),
                        "error": str(exc),
                        "xml": prev.get("xml", ""),
                        "etag": prev.get("etag", ""),
                        "item_count": prev.get("item_count", 0),
                        "stats": prev.get("stats", {}),
                        "built_at": prev.get("built_at"),
                    }

    def snapshot(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        with self.lock:
            return dict(self.config), {k: dict(v) for k, v in self.states.items()}

    def get_feed(self, platform: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        with self.lock:
            pconf = self.platforms.get(platform)
            state = self.states.get(platform)
            return (None if pconf is None else dict(pconf)), (None if state is None else dict(state))


def make_handler(store: FeedStore):
    class Handler(BaseHTTPRequestHandler):
        server_version = "FlarumRssBridge/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            log(f"http {self.address_string()} {fmt % args}")

        def send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                conf, states = store.snapshot()
                out_states = {}
                for key, state in states.items():
                    out_states[key] = {
                        "enabled": state.get("enabled"),
                        "ready": state.get("ready"),
                        "item_count": state.get("item_count"),
                        "stats": state.get("stats"),
                        "built_at": state.get("built_at"),
                        "build_seconds": state.get("build_seconds"),
                        "error": state.get("error"),
                    }
                payload = {
                    "ok": not store.last_config_error,
                    "config_error": store.last_config_error,
                    "refresh_seconds": conf.get("refresh_seconds"),
                    "platforms": out_states,
                }
                self.send_bytes(200, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"), "application/json; charset=utf-8")
                return

            m = re.fullmatch(r"/feeds/([a-zA-Z0-9_-]+)(?:\.xml)?", path)
            if not m:
                self.send_bytes(404, b"not found\n", "text/plain; charset=utf-8")
                return
            platform = m.group(1)
            pconf, state = store.get_feed(platform)
            if pconf is None or not pconf.get("enabled", True):
                self.send_bytes(404, b"feed not found or disabled\n", "text/plain; charset=utf-8")
                return
            if state is None or not state.get("xml"):
                msg = (state or {}).get("error") or "feed is still building, retry shortly"
                self.send_bytes(503, (msg + "\n").encode("utf-8"), "text/plain; charset=utf-8", {"Retry-After": "30"})
                return
            xml = state["xml"]
            etag = '"' + str(state.get("etag") or "") + '"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self.send_bytes(200, xml.encode("utf-8"), "application/rss+xml; charset=utf-8", {"ETag": etag})

    return Handler


def main() -> int:
    store = FeedStore(CONFIG_PATH, CACHE_DIR)
    log(f"loading config from {CONFIG_PATH}")
    try:
        conf, platforms = store.load_config()
        with store.lock:
            store.config = conf
            store.platforms = platforms
    except Exception as exc:
        store.last_config_error = str(exc)
        log(f"config load failed: {exc}")
        conf = dict(DEFAULTS)
    store.load_cached_feeds()
    host = str(conf.get("listen_host", DEFAULTS["listen_host"]))
    port = int(conf.get("listen_port", DEFAULTS["listen_port"]))
    server = ThreadingHTTPServer((host, port), make_handler(store))
    threading.Thread(target=server.serve_forever, name="http-server", daemon=True).start()
    log(f"listening on {host}:{port}")

    def loop() -> None:
        store.refresh()
        while True:
            with store.lock:
                conf_now = dict(store.config)
                states = {k: dict(v) for k, v in store.states.items()}
            any_error = bool(store.last_config_error) or any(s.get("error") for s in states.values()) or not states
            key = "retry_seconds" if any_error else "refresh_seconds"
            wait_seconds = int(conf_now.get(key, DEFAULTS[key]))
            time.sleep(max(5, wait_seconds))
            store.refresh()

    threading.Thread(target=loop, name="feed-refresh", daemon=True).start()
    try:
        import xhs_importer
        threading.Thread(target=xhs_importer.run_loop, args=(store,), name="xhs-api-import", daemon=True).start()
    except Exception as exc:
        log(f"xhs-api importer disabled: {exc}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())