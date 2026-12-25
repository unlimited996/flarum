#!/usr/bin/env python3
"""XHS story importer: MediaCrawler library API -> Flarum JSON:API.

Creates a Flarum user per XHS author (with avatar upload) and publishes each
ready story as an XHS card post under that user's API token.

State (authors/stories mapping) is kept in a JSON file on the cache volume.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import random
import re
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import app as bridge

clean_text = bridge.clean_text

STATE_LOCK = threading.Lock()
TOPIC_RE = re.compile(r"#([^#\]\n]{1,120}?)\[话题\]#")
BARE_TAG_RE = re.compile(r"(^|[\s　])#([A-Za-z0-9_\-一-龥]{1,30})(?=\s|$)")


class FlarumError(Exception):
    def __init__(self, status: int, body: str, method: str = "", path: str = ""):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:400]}")
        self.status = status
        self.body = body


def is_token_error(exc: FlarumError) -> bool:
    """Flarum only bypasses CSRF for a *valid* access token: an expired session
    token gets HTTP 400 csrf_token_mismatch (not 401) on POST/PATCH."""
    if exc.status in (401, 403):
        return True
    return exc.status == 400 and "csrf_token_mismatch" in (exc.body or "")


class FlarumClient:
    def __init__(self, conf: dict[str, Any]):
        self.api_base = str(conf.get("flarum_api_base") or "http://flarum/api").rstrip("/")
        self.admin_user = str(conf.get("flarum_admin_user") or "")
        self.admin_password = str(conf.get("flarum_admin_password") or "")
        self.admin_token = str(conf.get("flarum_admin_token") or "")
        self._token_lock = threading.Lock()

    def request(
        self,
        method: str,
        path: str,
        token: str | None = None,
        json_body: Any | None = None,
        raw_body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, Any]:
        headers = {"Accept": "application/vnd.api+json, application/json", "User-Agent": "flarum-xhs-importer/1.0"}
        if token:
            headers["Authorization"] = "Token " + token
        body = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            body = raw_body
            if content_type:
                headers["Content-Type"] = content_type
        req = urllib.request.Request(self.api_base + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            data = exc.read()
            raise FlarumError(exc.code, data.decode("utf-8", "replace"), method, path) from None
        if not data:
            return status, None
        try:
            return status, json.loads(data.decode("utf-8"))
        except Exception:
            return status, data.decode("utf-8", "replace")

    def admin_request(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any]:
        """Admin request that re-logs in once when the cached admin token is rejected."""
        token = self.get_admin_token()
        try:
            return self.request(method, path, token=token, **kwargs)
        except FlarumError as exc:
            if not is_token_error(exc):
                raise
            token = self.get_admin_token(force=True)
            return self.request(method, path, token=token, **kwargs)

    def get_admin_token(self, force: bool = False) -> str:
        with self._token_lock:
            if self.admin_token and not force:
                return self.admin_token
            if not self.admin_user or not self.admin_password:
                raise RuntimeError("flarum_admin_user / flarum_admin_password not configured")
            _, payload = self.request(
                "POST",
                "/token",
                json_body={"identification": self.admin_user, "password": self.admin_password},
            )
            token = str((payload or {}).get("token") or "")
            if not token:
                raise RuntimeError("admin login returned no token")
            self.admin_token = token
            return token

    def login_user(self, username: str, password: str) -> str:
        _, payload = self.request(
            "POST",
            "/token",
            json_body={"identification": username, "password": password},
        )
        token = str((payload or {}).get("token") or "")
        if not token:
            raise RuntimeError("user login returned no token")
        return token

    def create_user(self, username: str, email: str, password: str, nickname: str | None = None) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            "username": username,
            "email": email,
            "password": password,
            "isEmailConfirmed": True,
        }
        if nickname:
            attributes["nickname"] = nickname
        body = {"data": {"type": "users", "attributes": attributes}}
        _, payload = self.admin_request("POST", "/users", json_body=body)
        return (payload or {}).get("data") or {}

    def upload_avatar(self, user_id: int | str, image: bytes, filename: str, mime: str, token: str) -> dict[str, Any]:
        boundary = "----flarum-xhs-" + hashlib.md5(image[:64] + str(time.time()).encode()).hexdigest()
        parts = [
            ("--" + boundary + "\r\n").encode(),
            f'Content-Disposition: form-data; name="avatar"; filename="{filename}"\r\n'.encode(),
            f"Content-Type: {mime}\r\n\r\n".encode(),
            image,
            ("\r\n--" + boundary + "--\r\n").encode(),
        ]
        body = b"".join(parts)
        _, payload = self.request(
            "POST",
            f"/users/{user_id}/avatar",
            token=token,
            raw_body=body,
            content_type="multipart/form-data; boundary=" + boundary,
            timeout=60.0,
        )
        return (payload or {}).get("data") or {}

    def get_user(self, user_id: int | str, token: str) -> dict[str, Any]:
        _, payload = self.request("GET", f"/users/{user_id}", token=token)
        return (payload or {}).get("data") or {}

    def list_groups(self, token: str) -> list[dict[str, Any]]:
        _, payload = self.request("GET", "/groups", token=token)
        return (payload or {}).get("data") or []

    def create_group(self, name: str) -> dict[str, Any]:
        _, payload = self.admin_request(
            "POST",
            "/groups",
            json_body={
                "data": {
                    "type": "groups",
                    "attributes": {
                        "nameSingular": name,
                        "namePlural": name,
                        "color": "#7c3aed",
                        "icon": "fas fa-robot",
                        "isHidden": True,
                    },
                }
            },
        )
        return (payload or {}).get("data") or {}

    def set_permission(self, permission: str, group_ids: list[int]) -> None:
        self.admin_request(
            "POST",
            "/permission",
            json_body={"permission": permission, "groupIds": [int(g) for g in group_ids]},
        )

    def set_settings(self, values: dict[str, Any]) -> None:
        self.admin_request("POST", "/settings", json_body=values)

    def list_tag_ids(self) -> list[int]:
        _, payload = self.request("GET", "/tags")
        ids: list[int] = []
        for item in (payload or {}).get("data") or []:
            try:
                ids.append(int(item.get("id")))
            except Exception:
                pass
        return ids

    def list_tags(self) -> list[dict[str, Any]]:
        _, payload = self.request("GET", "/tags")
        tags: list[dict[str, Any]] = []
        for item in (payload or {}).get("data") or []:
            attrs = (item or {}).get("attributes") or {}
            parent_rel = (((item or {}).get("relationships") or {}).get("parent") or {}).get("data")
            parent_id = None
            if isinstance(parent_rel, dict) and parent_rel.get("id") is not None:
                parent_id = str(parent_rel.get("id"))
            tags.append({
                "id": str(item.get("id")),
                "name": str(attrs.get("name") or ""),
                "slug": str(attrs.get("slug") or ""),
                "parent_id": parent_id,
                "is_child": bool(attrs.get("isChild")) or parent_id is not None,
            })
        return tags

    def create_tag(self, name: str, slug: str, parent_id: int | str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "type": "tags",
            "attributes": {
                "name": name,
                "slug": slug,
                "isPrimary": True,
                "isHidden": False,
            },
        }
        if parent_id is not None:
            data["relationships"] = {
                "parent": {"data": {"type": "tags", "id": str(parent_id)}}
            }
        _, payload = self.admin_request("POST", "/tags", json_body={"data": data})
        return (payload or {}).get("data") or {}

    def list_discussion_index(self, include_titles: bool = True, max_discussions: int = 5000) -> tuple[set[str], set[str]]:
        """Existing discussion titles and source URLs (from first post HTML)."""
        titles: set[str] = set()
        sources: set[str] = set()
        source_re = re.compile(r'<a[^>]*class="[^"]*\bpost-source\b[^"]*"[^>]*href="([^"]+)"')
        offset = 0
        limit = 50
        while offset < max_discussions:
            q = urllib.parse.urlencode([
                ("page[limit]", limit),
                ("page[offset]", offset),
                ("sort", "-createdAt"),
                ("include", "firstPost"),
            ])
            _, payload = self.request("GET", "/discussions?" + q)
            items = (payload or {}).get("data") or []
            posts_html: dict[str, str] = {}
            for inc in (payload or {}).get("included") or []:
                if (inc or {}).get("type") == "posts":
                    posts_html[str(inc.get("id"))] = str(
                        ((inc.get("attributes") or {}).get("contentHtml") or "")
                    )
            for item in items:
                attrs = (item or {}).get("attributes") or {}
                if include_titles:
                    title = attrs.get("title")
                    if title:
                        titles.add(normalize_title(title))
                first_rel = (((item or {}).get("relationships") or {}).get("firstPost") or {}).get("data") or {}
                pid = str(first_rel.get("id") or "") if isinstance(first_rel, dict) else ""
                for m in source_re.finditer(posts_html.get(pid, "")):
                    src = html.unescape(m.group(1)).strip()
                    if src:
                        sources.add(src)
            if len(items) < limit:
                break
            offset += limit
        return titles, sources

    def add_user_to_groups(self, user_id: int | str, group_ids: list[int]) -> None:
        q = urllib.parse.urlencode([("include", "groups")])
        _, payload = self.admin_request("GET", f"/users/{user_id}?{q}")
        data = (payload or {}).get("data") or {}
        rel = ((data.get("relationships") or {}).get("groups") or {}).get("data") or []
        current = {str(g.get("id")) for g in rel if isinstance(g, dict)}
        for gid in group_ids:
            current.add(str(gid))
        self.admin_request(
            "PATCH",
            f"/users/{user_id}",
            json_body={
                "data": {
                    "type": "users",
                    "id": str(user_id),
                    "relationships": {
                        "groups": {"data": [{"type": "groups", "id": gid} for gid in sorted(current)]}
                    },
                }
            },
        )

    def find_user_by_username(self, username: str) -> dict[str, Any] | None:
        q = urllib.parse.urlencode({"filter[q]": username, "page[limit]": 20})
        _, payload = self.admin_request("GET", f"/users?{q}")
        for item in (payload or {}).get("data") or []:
            attrs = (item or {}).get("attributes") or {}
            if str(attrs.get("username") or "") == username:
                return item
        return None

    def reset_user_password(self, user_id: int | str, password: str) -> dict[str, Any]:
        body = {"data": {"type": "users", "id": str(user_id), "attributes": {"password": password}}}
        _, payload = self.admin_request("PATCH", f"/users/{user_id}", json_body=body)
        return (payload or {}).get("data") or {}

    def set_nickname(self, user_id: int | str, nickname: str) -> dict[str, Any]:
        body = {"data": {"type": "users", "id": str(user_id), "attributes": {"nickname": nickname}}}
        _, payload = self.admin_request("PATCH", f"/users/{user_id}", json_body=body)
        return (payload or {}).get("data") or {}

    def backdate_discussion(self, discussion_id: int | str, created_at: str) -> None:
        body = {"discussionId": int(discussion_id), "createdAt": created_at}
        self.admin_request("POST", "/xhs/backdate", json_body=body)

    def create_discussion(self, token: str, title: str, content: str, tag_ids: list[int]) -> dict[str, Any]:
        data: dict[str, Any] = {
            "type": "discussions",
            "attributes": {"title": title, "content": content},
        }
        if tag_ids:
            data["relationships"] = {
                "tags": {"data": [{"type": "tags", "id": str(t)} for t in tag_ids]}
            }
        _, payload = self.request(
            "POST",
            "/discussions",
            token=token,
            json_body={"data": data},
            timeout=60.0,
        )
        return (payload or {}).get("data") or {}

    def list_discussion_titles(self) -> set[str]:
        titles: set[str] = set()
        offset = 0
        limit = 50
        while offset < 5000:
            q = urllib.parse.urlencode([
                ("page[limit]", limit),
                ("page[offset]", offset),
                ("sort", "-createdAt"),
            ])
            _, payload = self.request("GET", "/discussions?" + q)
            items = (payload or {}).get("data") or []
            for item in items:
                title = ((item or {}).get("attributes") or {}).get("title")
                if title:
                    titles.add(normalize_title(title))
            if len(items) < limit:
                break
            offset += limit
        return titles


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", bridge.clean_text(title))


def strip_topics(text: str) -> tuple[str, list[str]]:
    topics: list[str] = []
    seen: set[str] = set()

    def push(name: str) -> None:
        v = clean_tag(name)
        if not v or len(v) > 40 or v in seen:
            return
        seen.add(v)
        topics.append(v)

    def on_topic(m: re.Match[str]) -> str:
        push(m.group(1))
        return " "

    clean = TOPIC_RE.sub(on_topic, text or "")
    clean = BARE_TAG_RE.sub(lambda m: m.group(1), clean)
    clean = re.sub(r"[ \t]{2,}", " ", clean).strip()
    return clean, topics


def clean_tag(name: Any) -> str:
    s = bridge.clean_text(name).lstrip("#").strip()
    s = s.replace("[话题]#", "").strip()
    return s


NICKNAME_MAX = 50
NICKNAME_STRIP_RE = re.compile(r"[\[\]()<>]")


def clean_nickname(name: Any) -> str:
    s = NICKNAME_STRIP_RE.sub("", bridge.clean_text(name))
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > NICKNAME_MAX:
        s = s[:NICKNAME_MAX].rstrip()
    return s


PLATFORM_PRIMARY_TAG_NAMES = {
    "xhs": "小红书",
    "haijiao": "海角社区",
    "t66y": "草榴社区",
}


def source_author_name(detail: dict[str, Any], platform: str = "xhs") -> str:
    """Author nickname shown on the forum: prefer the Chinese name column."""
    candidates: list[Any] = [detail.get("author")]
    if platform == "haijiao":
        raw = detail.get("raw_json") if isinstance(detail.get("raw_json"), dict) else {}
        user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
        candidates.append(user.get("nickname"))
    for candidate in candidates:
        name = clean_nickname(candidate)
        if name:
            return name
    return ""


class FlarumTagSync:
    """Sync Flarum tags: ensure primary category exists, create missing child tags."""

    def __init__(self, client: FlarumClient, platform: str, xcfg: dict[str, Any]):
        self.client = client
        self.platform = platform
        self.xcfg = xcfg or {}
        self.tags: list[dict[str, Any]] = []
        self.slugs: set[str] = set()
        self.failed_children: set[str] = set()
        self.category_id: str | None = None
        self.loaded = False

    def load(self) -> None:
        self.tags = self.client.list_tags()
        self.slugs = {str(t.get("slug") or "") for t in self.tags if t.get("slug")}
        self.loaded = True

    def _unique_slug(self, name: str) -> str:
        base = re.sub(r"[\s/\\]+", "-", name).strip("-") or "tag"
        base = base[:80]
        slug = base
        if slug in self.slugs:
            suffix = hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]
            slug = f"{base}-{suffix}"
            i = 2
            while slug in self.slugs:
                slug = f"{base}-{suffix}{i}"
                i += 1
        self.slugs.add(slug)
        return slug

    def _register(self, created: dict[str, Any], parent_id: str | None) -> dict[str, Any]:
        attrs = created.get("attributes") or {}
        tag = {
            "id": str(created.get("id") or ""),
            "name": str(attrs.get("name") or ""),
            "slug": str(attrs.get("slug") or ""),
            "parent_id": parent_id,
            "is_child": parent_id is not None,
        }
        if tag["id"]:
            self.tags.append(tag)
        if tag["slug"]:
            self.slugs.add(tag["slug"])
        return tag

    def ensure_category(self) -> str:
        if self.category_id:
            return self.category_id
        if not self.loaded:
            self.load()
        configured_name = clean_tag(
            self.xcfg.get("flarum_tag_name") or PLATFORM_PRIMARY_TAG_NAMES.get(self.platform, "")
        )
        if configured_name:
            for tag in self.tags:
                if tag.get("name") == configured_name and not tag.get("parent_id"):
                    self.category_id = str(tag["id"])
                    return self.category_id
            created = self.client.create_tag(configured_name, self._unique_slug(configured_name), None)
            cid = str(created.get("id") or "")
            if not cid:
                raise RuntimeError(f"create tag {configured_name!r} returned no id")
            self._register(created, None)
            self.category_id = cid
            bridge.log(f"tag-sync: created primary tag {configured_name} (id={cid})")
            return cid

        fallback_ids = [str(int(t)) for t in (self.xcfg.get("flarum_tag_ids") or []) if str(t).isdigit()]
        if fallback_ids and any(str(t["id"]) == fallback_ids[0] for t in self.tags):
            self.category_id = fallback_ids[0]
            return self.category_id
        roots = [t for t in self.tags if not t.get("parent_id")]
        if roots:
            self.category_id = str(roots[0]["id"])
            return self.category_id
        raise RuntimeError("no Flarum primary tag available")

    def ensure_child(self, parent_id: str, raw_name: Any) -> str | None:
        name = clean_tag(raw_name)
        if not name:
            return None
        key = f"{parent_id}:{name}"
        if key in self.failed_children:
            return None
        for tag in self.tags:
            if tag.get("name") == name and str(tag.get("parent_id") or "") == str(parent_id):
                return str(tag["id"])
        try:
            created = self.client.create_tag(name, self._unique_slug(name), parent_id)
            cid = str(created.get("id") or "")
            if not cid:
                raise RuntimeError("create tag returned no id")
            self._register(created, str(parent_id))
            bridge.log(f"tag-sync: created child tag {name} (id={cid}, parent={parent_id})")
            return cid
        except Exception as exc:
            self.failed_children.add(key)
            bridge.log(f"tag-sync: create child tag {name!r} failed: {exc}")
            return None

    def discussion_tag_ids(self, detail: dict[str, Any]) -> list[int]:
        try:
            category_id = self.ensure_category()
        except Exception as exc:
            bridge.log(f"tag-sync: ensure category failed: {exc}")
            fallback = [int(t) for t in (self.xcfg.get("flarum_tag_ids") or []) if str(t).isdigit()]
            if fallback:
                return fallback[:1]
            raise
        ids = [int(category_id)]
        if self.platform == "haijiao":
            for raw in detail.get("tags") or []:
                cid = self.ensure_child(category_id, raw)
                if cid:
                    value = int(cid)
                    if value not in ids:
                        ids.append(value)
        return ids


def apply_author_nickname(client: FlarumClient, state: dict[str, Any], rec: dict[str, Any], detail: dict[str, Any], state_path: Path, platform: str = "xhs") -> None:
    if rec.get("nickname_set") or not rec.get("id"):
        return
    nickname = source_author_name(detail, platform)
    if not nickname:
        return
    try:
        client.set_nickname(rec["id"], nickname)
        rec["nickname"] = nickname
        rec["nickname_set"] = True
        save_state(state_path, state)
        bridge.log(f"xhs-api: set nickname of {rec.get('username')} to {nickname}")
    except FlarumError as exc:
        if not is_token_error(exc) and 400 <= exc.status < 500:
            # 校验失败（重名/非法字符）重试也不会成功，记下原因后不再重复尝试；
            # 认证失效不算昵称本身的问题，保留 nickname_set 下轮重试
            rec["nickname_set"] = True
            rec["nickname_skipped"] = str(exc)[:200]
            save_state(state_path, state)
        bridge.log(f"xhs-api: set nickname failed for {rec.get('username')}: {exc}")
    except Exception as exc:
        bridge.log(f"xhs-api: set nickname failed for {rec.get('username')}: {exc}")


def bbcode_text(value: Any) -> str:
    text = bridge.clean_text(value)
    # Avoid accidental BBCode parsing inside plain text fields.
    return text.replace("[", "［").replace("]", "］")


def format_source_time(ts_value: Any) -> str:
    try:
        num = float(ts_value)
        if num > 1e12:
            num = num / 1000.0
        dt = datetime.fromtimestamp(num, tz=timezone(timedelta(hours=8)))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def author_key(detail: dict[str, Any], platform: str = "xhs") -> str:
    if platform == "haijiao" and detail.get("author_id"):
        return "haijiao:author:" + str(detail.get("author_id"))
    url = str(detail.get("author_url") or "").strip()
    if platform == "xhs" and url:
        return "url:" + url
    name = bridge.clean_text(detail.get("author"))
    return f"{platform}:name:{name}"



def markdown_image(url: str) -> str:
    return f"![]({url})"


def video_markup(video_url: str, poster_url: str) -> str:
    # [xplayer] 复用 xgplayer 扩展容器结构，但带空内容占位符：XML 文本内容为空，不会把原始标记带进列表摘要
    if poster_url:
        return f"[xplayer url={video_url} poster={poster_url}][/xplayer]"
    return f"[xplayer url={video_url}][/xplayer]"


def source_markup(url: str) -> str:
    url = str(url or "").strip()
    if not url or re.search(r"[\s\[\]]", url):
        return ""
    # URL 放属性、内容留空：帖子 XML 文本内容不含 URL，列表/卡片摘要（纯文本）不会出现原文链接
    return f"[source url={url}][/source]"


def tags_markup(tags: list[Any]) -> str:
    cleaned: list[str] = []
    for raw in tags or []:
        t = clean_tag(raw)
        if t and t not in cleaned:
            cleaned.append(t)
    if not cleaned:
        return ""
    # 标签文字放属性、内容留空，避免进入纯文本摘要
    return "[tags]" + "".join(f"[tag name={bbcode_text(t)}][/tag]" for t in cleaned[:30]) + "[/tags]"


def likes_markup(value: Any) -> str:
    try:
        n = int(float(value or 0))
    except Exception:
        return ""
    if n <= 0:
        return ""
    return f"[likes count={n}][/likes]"


def magnets_markup(magnets: list[Any]) -> str:
    cleaned: list[str] = []
    for raw in magnets or []:
        m = clean_text(raw)
        if m and m not in cleaned:
            cleaned.append(m)
    if not cleaned:
        return ""
    # 磁力链接放属性、内容留空，避免进入纯文本摘要
    return "[magnets]" + "".join(f"[magnet url={bbcode_text(m)}][/magnet]" for m in cleaned) + "[/magnets]"


def source_publish_iso(detail: dict[str, Any], platform: str) -> str:
    """Source publish time as an ISO-8601 UTC timestamp ("" if unknown)."""
    try:
        if platform == "xhs":
            num = float(detail.get("publish_ts") or 0)
            if num > 1e12:
                num /= 1000.0
            if num > 0:
                return datetime.fromtimestamp(num, tz=timezone.utc).isoformat()
        raw = detail.get("published_at")
        if raw:
            dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
            return dt.astimezone(timezone.utc).isoformat()
        num = float(detail.get("published_ts") or 0)
        if num > 1e12:
            num /= 1000.0
        if num > 0:
            return datetime.fromtimestamp(num, tz=timezone(timedelta(hours=8))).astimezone(timezone.utc).isoformat()
    except Exception:
        pass
    return ""


def source_url_for(detail: dict[str, Any], platform: str, author_fallback: bool = True) -> str:
    """Canonical source URL used for [source] markup and duplicate detection."""
    if platform == "xhs":
        for ch in detail.get("chapters") or []:
            url = str((ch or {}).get("source_url") or "").strip()
            if url:
                return url
        return str(detail.get("author_url") or "").strip() if author_fallback else ""
    return str(detail.get("source_url") or "").strip()


def build_xhs_card(detail: dict[str, Any], videos: list[dict[str, Any]], conf: dict[str, Any], platform: str, avatar_url: str = "") -> tuple[str, str]:
    media_base = str(conf.get("media_route_base_url") or bridge.DEFAULTS["media_route_base_url"]).rstrip("/")
    chapters = sorted(detail.get("chapters") or [], key=lambda c: (int(c.get("seq_no") or 0), int(c.get("id") or 0)))

    raw_title = str(detail.get("title") or "")
    clean_title, topics = strip_topics(raw_title)
    all_topics: list[str] = []

    def add_topics(items: list[str]) -> None:
        for item in items:
            name = clean_tag(item)
            if name and name not in all_topics:
                all_topics.append(name)

    add_topics(topics)

    content_parts: list[str] = []
    for ch in chapters:
        ch_title, topics_t = strip_topics(bridge.clean_text(ch.get("title")))
        add_topics(topics_t)
        ch_content, topics_c = strip_topics(bridge.clean_text(ch.get("content")))
        add_topics(topics_c)
        part = "\n".join(p for p in (ch_title, ch_content) if p).strip()
        if part:
            content_parts.append(part)
    body_text = "\n\n".join(content_parts).strip()
    for t in detail.get("tags") or []:
        add_topics([t])

    uploaded_videos = [v for v in videos if v.get("status") == "uploaded" and v.get("object_url")]
    images: list[str] = []
    video_fallback_images: list[str] = []
    seen_images: set[str] = set()
    for m in sorted(detail.get("media") or [], key=lambda m: (int(m.get("sort_order") or 0), int(m.get("id") or 0))):
        mtype = (m.get("type") or "").lower()
        if mtype == "video" and uploaded_videos:
            continue
        url = bridge.stable_media_url(m.get("backup_url"), media_base)
        if not url or url in seen_images:
            continue
        if mtype in ("image", "photo"):
            seen_images.add(url)
            images.append(url)
        elif mtype == "video":
            seen_images.add(url)
            video_fallback_images.append(url)
    # XHS 视频帖的 image_list 首图就是视频封面：用作 poster，不再单独放进图集
    media_cover = ""
    if uploaded_videos and images:
        media_cover = images.pop(0)
    elif not uploaded_videos:
        images.extend(video_fallback_images)

    video_items: list[tuple[str, str]] = []
    for idx, v in enumerate(uploaded_videos):
        vurl = bridge.stable_media_url(v.get("object_url"), media_base)
        if not vurl:
            continue
        poster = media_cover if (idx == 0 and media_cover) else bridge.stable_media_url(v.get("cover_url"), media_base)
        if poster and re.search(r"[\s\[\]]", poster):
            poster = ""
        video_items.append((vurl, poster))

    source_url = source_url_for(detail, platform)

    parts: list[str] = []
    src_markup = source_markup(source_url)
    if src_markup:
        parts.append(src_markup)
    if body_text:
        parts.append(bbcode_text(body_text))
    for u in images:
        parts.append(markdown_image(u))
    for vurl, poster in video_items:
        parts.append(video_markup(vurl, poster))
    tag_markup = tags_markup(all_topics)
    if tag_markup:
        parts.append(tag_markup)
    likes_m = likes_markup(detail.get("like_count"))
    if likes_m:
        parts.append(likes_m)

    title = bbcode_text(clean_title or raw_title)[:80]
    return "\n\n".join(parts), title



def load_state(path: Path) -> dict[str, Any]:
    with STATE_LOCK:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("authors", {})
                    data.setdefault("stories", {})
                    data.setdefault("sources", {})
                    return data
            except Exception as exc:
                bridge.log(f"xhs-api: state load failed: {exc}")
        return {"authors": {}, "stories": {}, "sources": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    with STATE_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:
            bridge.log(f"xhs-api: state save failed: {exc}")


def download_bytes(url: str, timeout: float = 20.0, max_bytes: int = 8 * 1024 * 1024, extra_headers: dict[str, str] | None = None) -> tuple[bytes, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://www.xiaohongshu.com/",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise RuntimeError("avatar image too large")
        ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
        return data, ctype


def ensure_exempt_group(client: FlarumClient, state: dict[str, Any], xcfg: dict[str, Any], state_path: Path) -> int | None:
    if not xcfg.get("ensure_exempt_group", True):
        return None
    name = str(xcfg.get("exempt_group_name") or "导入用户")
    token = client.get_admin_token()
    gid: int | None = None
    for group in client.list_groups(token):
        attrs = group.get("attributes") or {}
        if attrs.get("nameSingular") == name or attrs.get("namePlural") == name:
            try:
                gid = int(group.get("id"))
            except Exception:
                gid = None
            break
    if gid is None:
        created = client.create_group(name)
        try:
            gid = int(created.get("id"))
        except Exception:
            gid = None
        if gid is None:
            raise RuntimeError("could not create exempt group")
        bridge.log(f"xhs-api: created exempt group {name} (id={gid})")
    existing_ids = [int(x) for x in (xcfg.get("exempt_existing_group_ids") or [4])]
    hide_groups = sorted(set(existing_ids + [gid]))
    client.set_permission("discussion.hide", hide_groups)
    try:
        exempt_setting_ids = sorted(set(int(x) for x in (xcfg.get("moderation_exempt_existing_group_ids") or [1]) + [gid]))
        client.set_settings({"moderationai.exempt_groups": json.dumps(exempt_setting_ids)})
    except Exception as exc:
        bridge.log(f"xhs-api: set moderationai.exempt_groups failed: {exc}")
    if state.get("exempt_group_id") != gid:
        state["exempt_group_id"] = gid
        save_state(state_path, state)
    return gid


def ensure_author(client: FlarumClient, state: dict[str, Any], detail: dict[str, Any], conf: dict[str, Any], state_path: Path, exempt_gid: int | None, platform: str = "xhs", username_prefix: str | None = None, library_base: str = "") -> dict[str, Any] | None:
    key = author_key(detail, platform)
    authors = state["authors"]
    rec = authors.get(key)
    if rec and rec.get("username") and rec.get("password"):
        if not rec.get("token"):
            try:
                rec["token"] = client.login_user(rec["username"], rec["password"])
                save_state(state_path, state)
            except Exception as exc:
                bridge.log(f"xhs-api: login existing author {rec.get('username')} failed: {exc}")
                return None
        if not rec.get("avatar_url") and rec.get("id") and conf.get("upload_avatar", True) and avatar_source_urls(detail, platform, library_base):
            upload_author_avatar(client, state, rec, detail, state_path, platform=platform, library_base=library_base)
        apply_author_nickname(client, state, rec, detail, state_path, platform)
        if exempt_gid and not rec.get("exempt_group_added") and rec.get("id"):
            try:
                seed_groups = [int(x) for x in (conf.get("default_user_group_ids") or [3])]
                client.add_user_to_groups(rec["id"], seed_groups + [exempt_gid])
                rec["exempt_group_added"] = True
                save_state(state_path, state)
            except Exception as exc:
                bridge.log(f"xhs-api: add exempt group to {rec.get('username')} failed: {exc}")
                return None
        return rec

    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    prefix = username_prefix or {"xhs": "xhs_", "haijiao": "hj_", "t66y": "t66y_"}.get(platform, "imp_")
    username = prefix + digest
    email = f"{username}@import.local"
    password = "".join(random.SystemRandom().choice(string.ascii_letters + string.digits) for _ in range(24))
    nickname = source_author_name(detail, platform)
    adopted = False
    try:
        nickname_applied = bool(nickname)
        try:
            data = client.create_user(username, email, password, nickname or None)
        except FlarumError as exc:
            existing = client.find_user_by_username(username) if exc.status == 422 else None
            if existing and existing.get("id") is not None:
                # 用户名/邮箱被占用：认领之前中途失败留下的 Flarum 账号（重置密码后继续）
                uid_existing = existing.get("id")
                client.reset_user_password(uid_existing, password)
                data = existing
                adopted = True
                nickname_applied = False
                bridge.log(f"xhs-api: adopting existing Flarum user {username} (id={uid_existing}) for {key}")
            elif nickname and exc.status == 422:
                bridge.log(f"xhs-api: nickname rejected for {key} ({nickname!r}): {exc}")
                data = client.create_user(username, email, password)
                nickname_applied = False
            else:
                raise
        uid = data.get("id")
        if not uid:
            bridge.log(f"xhs-api: create user returned no id for {key}")
            return None
        rec = {
            "id": str(uid),
            "username": username,
            "email": email,
            "password": password,
            "token": "",
            "avatar_url": str(((data.get("attributes") or {}).get("avatarUrl") or "")),
            "nickname": nickname if nickname_applied else "",
            "nickname_set": nickname_applied,
            "source_name": bridge.clean_text(detail.get("author")) or nickname,
        }
        if exempt_gid:
            seed_groups = [int(x) for x in (conf.get("default_user_group_ids") or [3])]
            client.add_user_to_groups(rec["id"], seed_groups + [exempt_gid])
            rec["exempt_group_added"] = True
        rec["token"] = client.login_user(username, password)
        authors[key] = rec
        save_state(state_path, state)
        if adopted:
            bridge.log(f"xhs-api: adopted existing user {username} (id={uid}) for {rec['source_name']}")
        else:
            bridge.log(f"xhs-api: created user {username} (id={uid}) for {rec['source_name']}")
    except Exception as exc:
        bridge.log(f"xhs-api: create user failed for {key}: {exc}")
        return None

    if adopted:
        apply_author_nickname(client, state, rec, detail, state_path, platform)
    if conf.get("upload_avatar", True) and avatar_source_urls(detail, platform, library_base):
        upload_author_avatar(client, state, rec, detail, state_path, platform=platform, library_base=library_base)
    return rec


def haijiao_avatar_keys(detail: dict[str, Any]) -> list[str]:
    """Candidate S3 object keys for a haijiao author avatar (haijiao_user.avatar_url):
    default -> default.jpg, preset -> preset_<raw>.png|jpg, custom -> <author_id>.png|jpg."""
    raw = detail.get("raw_json") if isinstance(detail.get("raw_json"), dict) else {}
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    uid = str(user.get("id") or detail.get("author_id") or "").strip()
    if not uid:
        return []
    avatar = str(user.get("avatar") or "").strip()
    if avatar in ("", "-1"):
        return ["haijiao/avatar/default.jpg"]
    if avatar.isdigit():
        return [f"haijiao/avatar/preset_{avatar}.png", f"haijiao/avatar/preset_{avatar}.jpg"]
    if avatar.lower().split("?")[0].endswith((".jpg", ".jpeg")):
        return [f"haijiao/avatar/{uid}.jpg", f"haijiao/avatar/{uid}.png"]
    return [f"haijiao/avatar/{uid}.png", f"haijiao/avatar/{uid}.jpg"]


def avatar_source_urls(detail: dict[str, Any], platform: str, library_base: str = "") -> list[str]:
    src = str(detail.get("author_avatar") or "").strip()
    if src:
        return [src]
    if platform == "haijiao":
        base = str(library_base or "").rstrip("/")
        if not base:
            return []
        return [f"{base}/library/api/s3-backup/object/{key}" for key in haijiao_avatar_keys(detail)]
    return []


def library_presign_headers(url: str) -> dict[str, str]:
    """库服务 /library/api/s3-backup/object/ 会按请求 Host 选择预签名 S3 端点。

    bridge 通过容器名（无点）访问库服务时会被判为“浏览器不可达”而签发公网 S3 地址，
    随后带小红书 Referer 跟随重定向又被防盗链 403；透传私网 X-Forwarded-Host 让库服务
    改用内网 S3 endpoint（http://<nas>:3900）重定向。"""
    path = urllib.parse.urlsplit(url).path
    if path.startswith("/library/api/s3-backup/object/"):
        return {"X-Forwarded-Host": "127.0.0.1"}
    return {}


def upload_author_avatar(client: FlarumClient, state: dict[str, Any], rec: dict[str, Any], detail: dict[str, Any], state_path: Path, platform: str = "xhs", library_base: str = "") -> None:
    if rec.get("avatar_url"):
        return
    urls = avatar_source_urls(detail, platform, library_base)
    if not urls:
        return
    image = b""
    mime = ""
    last_exc: Exception | None = None
    for url in urls:
        try:
            image, mime = download_bytes(url, extra_headers=library_presign_headers(url))
            if image:
                break
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 404:
                continue
            break
        except Exception as exc:
            last_exc = exc
            break
    if not image:
        if last_exc is not None:
            bridge.log(f"xhs-api: avatar download failed for {rec.get('username')}: {last_exc}")
        return
    try:
        ext = "webp" if "webp" in mime else ("png" if "png" in mime else "jpg")
        filename = f"avatar-{rec.get('id')}.{ext}"
        token = client.get_admin_token()
        try:
            data = client.upload_avatar(rec["id"], image, filename, mime, token)
        except FlarumError as exc:
            if is_token_error(exc):
                token = client.login_user(rec["username"], rec["password"])
                rec["token"] = token
                data = client.upload_avatar(rec["id"], image, filename, mime, token)
            else:
                raise
        avatar_url = str(((data.get("attributes") or {}).get("avatarUrl") or ""))
        if not avatar_url:
            user = client.get_user(rec["id"], client.get_admin_token())
            avatar_url = str(((user.get("attributes") or {}).get("avatarUrl") or ""))
        if avatar_url:
            rec["avatar_url"] = avatar_url
            save_state(state_path, state)
            bridge.log(f"xhs-api: uploaded avatar for {rec['username']}: {avatar_url}")
        else:
            bridge.log(f"xhs-api: avatar upload returned no avatarUrl for {rec['username']}")
    except Exception as exc:
        bridge.log(f"xhs-api: avatar upload failed for {rec.get('username')}: {exc}")


def find_haijiao_author_detail(library_base: str, name: str, author_id: str, timeout: float) -> dict[str, Any] | None:
    """Locate one haijiao item of the author (by display name + author_id) to read the raw avatar id."""
    name = str(name or "").strip()
    if not name or not author_id:
        return None
    base = library_base.rstrip("/")
    for page in range(1, 6):
        q = urllib.parse.urlencode({"author": name, "page": page, "size": 200, "sort": "publish"})
        payload = bridge.http_json(f"{base}/library/api/haijiao/items?{q}", timeout)
        items = payload.get("items") or []
        for it in items:
            if str(it.get("author_id") or "") == str(author_id):
                sid = it.get("id")
                if sid is not None:
                    return bridge.http_json(f"{base}/library/api/haijiao/items/{sid}", timeout)
        if len(items) < 200:
            break
    return None


def backfill_haijiao_avatars(client: FlarumClient, state: dict[str, Any], state_path: Path, xcfg: dict[str, Any], library_base: str, timeout: float, limit: int = 200) -> None:
    """已导入但还没有头像的海角作者按轮次补传头像（每个用户只成功上传一次）。"""
    if limit <= 0 or not xcfg.get("upload_avatar", True):
        return
    reset_token = str(xcfg.get("avatar_reset_token") or "").strip()
    if reset_token and state.get("avatar_reset_token") != reset_token:
        for rec in (state.get("authors") or {}).values():
            if isinstance(rec, dict):
                rec.pop("avatar_miss_count", None)
        state["avatar_reset_token"] = reset_token
        save_state(state_path, state)
        bridge.log(f"haijiao-api: cleared avatar miss counters (token={reset_token})")
    done = 0
    for key, rec in list((state.get("authors") or {}).items()):
        if done >= limit:
            break
        if not str(key).startswith("haijiao:author:"):
            continue
        if not isinstance(rec, dict) or rec.get("avatar_url") or not rec.get("id"):
            continue
        author_id = str(key).split(":", 2)[2]
        name = str(rec.get("source_name") or "")
        misses = int(rec.get("avatar_miss_count") or 0)
        if misses >= 3:
            continue
        detail = None
        try:
            detail = find_haijiao_author_detail(library_base, name, author_id, timeout)
        except Exception as exc:
            bridge.log(f"xhs-api: avatar backfill lookup failed for {rec.get('username')}: {exc}")
        if not detail:
            rec["avatar_miss_count"] = misses + 1
            save_state(state_path, state)
            continue
        upload_author_avatar(client, state, rec, detail, state_path, platform="haijiao", library_base=library_base)
        if rec.get("avatar_url"):
            done += 1
        else:
            rec["avatar_miss_count"] = misses + 1
            save_state(state_path, state)
    if done:
        bridge.log(f"haijiao-api: backfilled {done} author avatars")


def format_pub_time(raw: Any, ts: Any = None) -> str:
    if raw:
        s = str(raw).strip().replace("T", " ")
        if len(s) >= 16:
            return s[:16]
        return s
    try:
        num = float(ts or 0)
        if num > 1e12:
            num /= 1000.0
        if num > 0:
            return datetime.fromtimestamp(num, tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    return ""


def build_community_card(platform: str, detail: dict[str, Any], xcfg: dict[str, Any], conf_root: dict[str, Any], avatar_url: str = "") -> tuple[str, str, str]:
    media_base = str(conf_root.get("media_route_base_url") or bridge.DEFAULTS["media_route_base_url"]).rstrip("/")
    blocks = detail.get("content_blocks") or []
    if not blocks and detail.get("content_text"):
        blocks = [{"type": "text", "text": detail.get("content_text")}]
    if not blocks:
        return "", "", "empty-content"

    require_image_backup = bool(xcfg.get("require_image_backup", True))
    require_video_backup = bool(xcfg.get("require_video_backup", True))
    video_map = {str(v.get("source_url") or ""): v for v in (detail.get("videos") or []) if isinstance(v, dict)}

    parts: list[str] = []
    src_markup = source_markup(source_url_for(detail, platform))
    if src_markup:
        parts.append(src_markup)
    seen_videos: set[str] = set()
    seen_external: set[str] = set()
    for b in blocks:
        btype = str(b.get("type") or "")
        if btype == "text":
            text = clean_text(b.get("text"))
            if text:
                parts.append(bbcode_text(text))
        elif btype == "images":
            urls = [str(u).strip() for u in (b.get("urls") or []) if str(u or "").strip()]
            rendered: list[str] = []
            for raw_url in urls:
                if require_image_backup and not (raw_url.startswith("/library/api/") or raw_url.startswith(media_base + "/library/api/")):
                    return "", "", "image-backup-incomplete"
                url = bridge.stable_media_url(raw_url, media_base)
                if url:
                    rendered.append(url)
            for u in rendered:
                parts.append(markdown_image(u))
        elif btype == "video":
            src_url = str(b.get("url") or "").strip()
            if not src_url or src_url in seen_videos:
                continue
            seen_videos.add(src_url)
            v = video_map.get(src_url) or {}
            object_url = str(v.get("object_url") or "").strip()
            uploaded = (v.get("status") == "uploaded") and bool(object_url)
            if require_video_backup and not uploaded:
                return "", "", "video-not-uploaded"
            if uploaded:
                vurl = bridge.stable_media_url(object_url, media_base)
            elif xcfg.get("allow_source_video", False):
                vurl = bridge.stable_media_url(src_url, media_base)
            else:
                return "", "", "video-not-uploaded"
            poster = ""
            cover_raw = str(v.get("cover_url") or "").strip()
            if cover_raw:
                poster = bridge.stable_media_url(cover_raw, media_base)
                if poster and re.search(r"[\s\[\]]", poster):
                    poster = ""
            parts.append(video_markup(vurl, poster))
        elif btype == "external":
            ext_url = str(b.get("url") or "").strip()
            if not ext_url or ext_url in seen_external:
                continue
            seen_external.add(ext_url)
            parts.append(ext_url)

    # haijiao 的话题标签已同步为 Flarum 子标签，帖子正文不再输出 BBCode [tags]
    if platform != "haijiao":
        tag_markup = tags_markup(list(detail.get("tags") or []))
        if tag_markup:
            parts.append(tag_markup)

    likes_m = likes_markup(detail.get("like_count"))
    if likes_m:
        parts.append(likes_m)

    if platform == "t66y":
        raw_meta = detail.get("raw_json") if isinstance(detail.get("raw_json"), dict) else {}
        magnet_markup = magnets_markup(list(raw_meta.get("magnet_links") or []))
        if magnet_markup:
            parts.append(magnet_markup)

    if not parts:
        return "", "", "empty-content"

    title = bbcode_text(clean_text(detail.get("title")))[:80]
    if not title:
        title = bridge.truncate_title(clean_text(detail.get("title")) or f"{platform} 帖子")
    return "\n\n".join(parts), title, ""



def publish_discussion(
    client: FlarumClient,
    state: dict[str, Any],
    state_path: Path,
    xcfg: dict[str, Any],
    author: dict[str, Any],
    title: str,
    content: str,
    tag_ids: list[int],
    created_iso: str,
    prefix: str,
    sid: Any,
    source_url: str = "",
    item_kind: str = "item",
    existing_titles: set[str] | None = None,
    existing_sources: set[str] | None = None,
) -> str | None:
    """Shared publish pipeline for XHS stories and community items."""
    token = str(author.get("token") or "")
    if not token:
        token = client.login_user(author["username"], author["password"])
        author["token"] = token
    try:
        data = client.create_discussion(token, title, content, tag_ids)
    except FlarumError as exc:
        if is_token_error(exc):
            token = client.login_user(author["username"], author["password"])
            author["token"] = token
            data = client.create_discussion(token, title, content, tag_ids)
        else:
            raise
    did = data.get("id")
    if not did:
        bridge.log(f"{prefix}: {item_kind} {sid} create discussion returned no id")
        return None
    if created_iso:
        try:
            client.backdate_discussion(did, created_iso)
        except Exception as exc:
            bridge.log(f"{prefix}: backdate discussion {did} failed: {exc}")
    record: dict[str, Any] = {
        "discussion_id": str(did),
        "user_id": str(author.get("id")),
        "title": title,
        "imported_at": datetime.now(timezone.utc).isoformat(),
    }
    if source_url:
        record["source_url"] = source_url
    state["stories"][str(sid)] = record
    if source_url:
        state.setdefault("sources", {})[source_url] = str(did)
    if existing_titles is not None:
        existing_titles.add(normalize_title(title))
    if existing_sources is not None and source_url:
        existing_sources.add(source_url)
    save_state(state_path, state)
    bridge.log(f"{prefix}: published {item_kind} {sid} as discussion {did} under {author.get('username')} ({title})")
    return str(did)


def next_day_str(day: str) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def haijiao_earliest_day(library_base: str, api_path: str, timeout: float) -> str:
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    try:
        q = urllib.parse.urlencode({"page": 1, "size": 1})
        payload = bridge.http_json(f"{library_base}/library/api/{api_path}?{q}", timeout)
        total = int(payload.get("total") or 0)
        if total <= 0:
            return today
        last_page = max(1, (total + 99) // 100)
        q = urllib.parse.urlencode({"page": last_page, "size": 100})
        payload = bridge.http_json(f"{library_base}/library/api/{api_path}?{q}", timeout)
        dates = [str(it.get("published_at") or "")[:10] for it in (payload.get("items") or [])]
        dates = [d for d in dates if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
        return min(dates) if dates else today
    except Exception:
        return today


def fetch_haijiao_day(library_base: str, api_path: str, day: str, timeout: float) -> list[dict[str, Any]]:
    end_day = next_day_str(day)
    items: list[dict[str, Any]] = []
    page = 1
    size = 200
    while True:
        q = urllib.parse.urlencode({
            "start_time": day,
            "end_time": end_day,
            "sort": "publish",
            "page": page,
            "size": size,
        })
        payload = bridge.http_json(f"{library_base}/library/api/{api_path}?{q}", timeout)
        batch = payload.get("items") or []
        items.extend(batch)
        total = int(payload.get("total") or 0)
        if len(batch) < size or len(items) >= total or not batch:
            break
        page += 1
    items.reverse()
    return items


def sync_community_once(store: Any, cfg_key: str) -> None:
    conf_root, _ = store.snapshot()
    xcfg = conf_root.get(cfg_key) or {}
    if not isinstance(xcfg, dict) or not xcfg.get("enabled", False):
        return
    platform = str(xcfg.get("platform") or cfg_key.replace("_api", ""))
    prefix = f"{platform}-api"
    state_path = Path(str(xcfg.get("state_file") or (bridge.CACHE_DIR / f"{platform}-api-state.json")))
    state = load_state(state_path)
    client = FlarumClient(xcfg)

    library_base = str(conf_root.get("library_base_url") or bridge.DEFAULTS["library_base_url"]).rstrip("/")
    timeout = float(conf_root.get("http_timeout_seconds", bridge.DEFAULTS["http_timeout_seconds"]))
    max_items = max(1, int(xcfg.get("max_items_per_run", 10)))
    scan_limit = max(max_items, int(xcfg.get("scan_limit", 100)))
    fallback_tag_ids = [int(t) for t in (xcfg.get("flarum_tag_ids") or []) if str(t).isdigit()]
    tag_sync = FlarumTagSync(client, platform, xcfg)
    try:
        tag_sync.load()
    except Exception as exc:
        bridge.log(f"{prefix}: cannot load Flarum tags: {exc}")
        tag_sync = None
        if not fallback_tag_ids:
            return
    skip_existing = bool(xcfg.get("skip_existing_titles", True))
    skip_existing_sources = bool(xcfg.get("skip_existing_sources", True))
    delay = float(xcfg.get("post_delay_seconds", 2.0))
    api_path = "haijiao/items" if platform == "haijiao" else "t66y/cdp/items"

    try:
        exempt_gid = ensure_exempt_group(client, state, xcfg, state_path)
    except Exception as exc:
        bridge.log(f"{prefix}: exempt group setup failed, aborting this run: {exc}")
        return

    existing_titles: set[str] = set()
    existing_sources: set[str] = set()
    if skip_existing or skip_existing_sources:
        index_limit = int(xcfg.get("existing_index_limit", 1000 if platform == "haijiao" else 5000))
        try:
            existing_titles, existing_sources = client.list_discussion_index(
                include_titles=skip_existing, max_discussions=max(50, index_limit)
            )
        except Exception as exc:
            bridge.log(f"{prefix}: cannot load existing discussions, aborting this run: {exc}")
            return
    for rec in (state.get("stories") or {}).values():
        title = (rec or {}).get("title")
        if title:
            existing_titles.add(normalize_title(title))
    known_sources = set(existing_sources)
    known_sources.update(str(s) for s in (state.get("sources") or {}).keys() if s)

    list_items: list[dict[str, Any]] = []
    use_generic_fetch = True
    hj_scan: dict[str, Any] | None = None
    hj_day_active = False
    hj_last_fetched_day = ""
    if platform == "haijiao":
        hj_scan = state.setdefault("scan", {})
        reset = xcfg.get("scan_reset")
        if isinstance(reset, dict):
            reset_token = str(reset.get("token") or "").strip()
            reset_day = str(reset.get("from_day") or "").strip()
            if reset_token and re.fullmatch(r"\d{4}-\d{2}-\d{2}", reset_day) and hj_scan.get("reset_token") != reset_token:
                hj_scan["mode"] = "day"
                hj_scan["day"] = reset_day
                hj_scan["reset_token"] = reset_token
                save_state(state_path, state)
                bridge.log(f"{prefix}: scan cursor reset to {reset_day} by config (token={reset_token})")
        hj_scan.setdefault("mode", "day")
        if hj_scan.get("mode") == "day":
            today_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
            day = str(hj_scan.get("day") or "")
            if not day:
                day = haijiao_earliest_day(library_base, api_path, timeout)
                hj_scan["day"] = day
                save_state(state_path, state)
            start_day = day
            candidates = 0
            for _ in range(500):
                if day > today_str:
                    break
                day_items = fetch_haijiao_day(library_base, api_path, day, timeout)
                if day_items:
                    for it in day_items:
                        it["_scan_day"] = day
                    list_items.extend(day_items)
                    candidates += sum(1 for it in day_items if str(it.get("id")) not in state["stories"])
                day = next_day_str(day)
                if candidates >= max_items:
                    break
            hj_last_fetched_day = day
            use_generic_fetch = False
            if day > today_str and not list_items:
                hj_scan["mode"] = "latest"
                hj_scan.pop("day", None)
                save_state(state_path, state)
            else:
                hj_day_active = True
            bridge.log(
                f"{prefix}: day prefetch {start_day}..{hj_last_fetched_day} items={len(list_items)} candidates={candidates}"
            )
        if hj_scan.get("mode") == "latest":
            scan_limit = min(scan_limit, max(max_items, int(xcfg.get("latest_scan_limit", 200))))

    if use_generic_fetch:
        page = 1
        page_size = min(100, scan_limit)
        while len(list_items) < scan_limit:
            q = urllib.parse.urlencode({"page": page, "size": page_size})
            payload = bridge.http_json(f"{library_base}/library/api/{api_path}?{q}", timeout)
            batch = payload.get("items") or []
            list_items.extend(batch)
            total = int(payload.get("total") or 0)
            if len(batch) < page_size or len(list_items) >= total or not batch:
                break
            page += 1
        list_items.reverse()

    processed = 0
    stopped_early = False
    hj_resume_day = ""
    hj_unresolved_day = ""
    for item in list_items:
        if processed >= max_items:
            stopped_early = True
            hj_resume_day = str(item.get("_scan_day") or "")
            break
        try:
            sid = int(item.get("id"))
        except Exception:
            continue
        if str(sid) in state["stories"]:
            continue
        try:
            detail = bridge.http_json(f"{library_base}/library/api/{api_path}/{sid}", timeout)
        except Exception as exc:
            bridge.log(f"{prefix}: item {sid} detail failed: {exc}")
            hj_unresolved_day = hj_unresolved_day or str(item.get("_scan_day") or "")
            continue
        if detail.get("is_deleted"):
            state["stories"][str(sid)] = {"skipped": "deleted", "at": datetime.now(timezone.utc).isoformat()}
            save_state(state_path, state)
            continue
        title_raw = normalize_title(str(detail.get("title") or ""))
        if skip_existing and title_raw and normalize_title(title_raw) in existing_titles:
            state["stories"][str(sid)] = {"skipped": "existing-title", "at": datetime.now(timezone.utc).isoformat()}
            save_state(state_path, state)
            continue
        source_url = source_url_for(detail, platform, author_fallback=False)
        if skip_existing_sources and source_url and source_url in known_sources:
            state["stories"][str(sid)] = {
                "skipped": "existing-source",
                "source_url": source_url,
                "at": datetime.now(timezone.utc).isoformat(),
            }
            save_state(state_path, state)
            continue
        card_check, card_title, reason = build_community_card(platform, detail, xcfg, conf_root, "")
        if reason:
            bridge.log(f"{prefix}: item {sid} not ready ({reason})")
            if hj_day_active:
                state["stories"][str(sid)] = {
                    "skipped": f"not-ready:{reason}",
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                save_state(state_path, state)
            continue
        author = ensure_author(client, state, detail, xcfg, state_path, exempt_gid, platform=platform, library_base=library_base)
        if not author:
            hj_unresolved_day = hj_unresolved_day or str(item.get("_scan_day") or "")
            continue
        avatar_url = str(author.get("avatar_url") or "")
        card_content, card_title, reason = build_community_card(platform, detail, xcfg, conf_root, avatar_url)
        if reason or not card_title:
            bridge.log(f"{prefix}: item {sid} card build failed ({reason})")
            if hj_day_active:
                state["stories"][str(sid)] = {
                    "skipped": f"not-ready:{reason or 'no-title'}",
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                save_state(state_path, state)
            continue
        card_title = card_title[:80]
        while len(card_title) < 3:
            card_title += " x"
        try:
            item_tag_ids = tag_sync.discussion_tag_ids(detail) if tag_sync else fallback_tag_ids
        except Exception as exc:
            bridge.log(f"{prefix}: item {sid} tag sync failed: {exc}")
            item_tag_ids = fallback_tag_ids
        if not item_tag_ids:
            bridge.log(f"{prefix}: item {sid} has no Flarum tag")
            hj_unresolved_day = hj_unresolved_day or str(item.get("_scan_day") or "")
            continue
        created_iso = source_publish_iso(detail, platform)
        try:
            did = publish_discussion(
                client, state, state_path, xcfg, author, card_title, card_content,
                item_tag_ids, created_iso, prefix, sid, source_url=source_url,
                item_kind="item",
                existing_titles=existing_titles if skip_existing else None,
                existing_sources=existing_sources if skip_existing_sources else None,
            )
            if not did:
                hj_unresolved_day = hj_unresolved_day or str(item.get("_scan_day") or "")
                continue
            if source_url:
                known_sources.add(source_url)
            processed += 1
            if delay > 0:
                time.sleep(delay)
        except Exception as exc:
            bridge.log(f"{prefix}: item {sid} publish failed: {exc}")
            hj_unresolved_day = hj_unresolved_day or str(item.get("_scan_day") or "")

    if hj_day_active and hj_scan is not None and hj_scan.get("mode") == "day":
        # 游标不能越过尚未写入 state 的条目（发布失败等），否则这些条目会被永久跳过
        resume_candidates = [d for d in ((hj_resume_day if stopped_early else ""), hj_unresolved_day) if d]
        resume_day = min(resume_candidates) if resume_candidates else hj_last_fetched_day
        if resume_day and hj_scan.get("day") != resume_day:
            hj_scan["day"] = resume_day
            save_state(state_path, state)
            bridge.log(f"{prefix}: advanced day cursor to {resume_day}")

    if platform == "haijiao" and xcfg.get("upload_avatar", True):
        try:
            backfill_haijiao_avatars(
                client, state, state_path, xcfg, library_base, timeout,
                limit=int(xcfg.get("avatar_backfill_limit", 200)),
            )
        except Exception as exc:
            bridge.log(f"{prefix}: avatar backfill failed: {exc}")


def sync_once(store: Any, cfg_key: str = "xhs_api") -> None:
    conf_root, _ = store.snapshot()
    xcfg = conf_root.get(cfg_key) or {}
    if not isinstance(xcfg, dict) or not xcfg.get("enabled", False):
        return
    platform = str(xcfg.get("platform") or cfg_key.replace("_api", ""))
    if platform == "xhs":
        sync_xhs_once(store)
    else:
        sync_community_once(store, cfg_key)


def sync_xhs_once(store: Any) -> None:
    conf_root, _ = store.snapshot()
    xcfg = conf_root.get("xhs_api") or {}
    if not isinstance(xcfg, dict) or not xcfg.get("enabled", False):
        return
    platform = str(xcfg.get("platform") or "xhs")
    state_path = Path(str(xcfg.get("state_file") or (bridge.CACHE_DIR / "xhs-api-state.json")))
    state = load_state(state_path)
    client = FlarumClient(xcfg)

    library_base = str(conf_root.get("library_base_url") or bridge.DEFAULTS["library_base_url"])
    media_base = str(conf_root.get("media_route_base_url") or bridge.DEFAULTS["media_route_base_url"])
    timeout = float(conf_root.get("http_timeout_seconds", bridge.DEFAULTS["http_timeout_seconds"]))
    cache_ttl = int(conf_root.get("detail_cache_seconds", bridge.DEFAULTS["detail_cache_seconds"]))
    workers = max(1, int(conf_root.get("max_workers", bridge.DEFAULTS["max_workers"])))
    max_items = max(1, int(xcfg.get("max_items_per_run", 20)))
    scan_limit = max(max_items, int(xcfg.get("scan_limit", 200)))
    fallback_tag_ids = [int(t) for t in (xcfg.get("flarum_tag_ids") or []) if str(t).isdigit()]
    tag_sync = FlarumTagSync(client, platform, xcfg)
    try:
        tag_sync.load()
    except Exception as exc:
        bridge.log(f"xhs-api: cannot load Flarum tags: {exc}")
        tag_sync = None
        if not fallback_tag_ids:
            return
    skip_existing = bool(xcfg.get("skip_existing_titles", True))
    skip_existing_sources = bool(xcfg.get("skip_existing_sources", True))
    delay = float(xcfg.get("post_delay_seconds", 2.0))

    try:
        exempt_gid = ensure_exempt_group(client, state, xcfg, state_path)
    except Exception as exc:
        bridge.log(f"xhs-api: exempt group setup failed, aborting this run: {exc}")
        return

    existing_titles: set[str] = set()
    existing_sources: set[str] = set()
    if skip_existing or skip_existing_sources:
        try:
            existing_titles, existing_sources = client.list_discussion_index(include_titles=skip_existing)
        except Exception as exc:
            bridge.log(f"xhs-api: cannot load existing discussions, aborting this run: {exc}")
            return
    known_sources = set(existing_sources)
    known_sources.update(str(s) for s in (state.get("sources") or {}).keys() if s)

    list_items: list[dict[str, Any]] = []
    page = 1
    page_size = min(100, scan_limit)
    while len(list_items) < scan_limit:
        q = urllib.parse.urlencode({"platform": platform, "page": page, "page_size": page_size, "sort": "publish"})
        payload = bridge.http_json(f"{library_base.rstrip('/')}/library/api/stories?{q}", timeout)
        batch = payload.get("items") or []
        list_items.extend(batch)
        total = int(payload.get("total") or 0)
        if len(batch) < page_size or len(list_items) >= total or not batch:
            break
        page += 1

    # Process oldest -> newest among the scanned window.
    list_items.reverse()
    processed = 0
    for item in list_items:
        if processed >= max_items:
            break
        try:
            sid = int(item.get("id"))
        except Exception:
            continue
        if str(sid) in state["stories"]:
            continue
        try:
            detail = bridge.fetch_story_detail(library_base, sid, timeout, cache_ttl)
        except Exception as exc:
            bridge.log(f"xhs-api: story {sid} detail failed: {exc}")
            continue
        title = normalize_title(str(detail.get("title") or ""))
        if skip_existing and title and normalize_title(title) in existing_titles:
            state["stories"][str(sid)] = {"skipped": "existing-title", "at": datetime.now(timezone.utc).isoformat()}
            save_state(state_path, state)
            continue
        source_url = source_url_for(detail, platform, author_fallback=False)
        if skip_existing_sources and source_url and source_url in known_sources:
            state["stories"][str(sid)] = {
                "skipped": "existing-source",
                "source_url": source_url,
                "at": datetime.now(timezone.utc).isoformat(),
            }
            save_state(state_path, state)
            continue
        videos: list[dict[str, Any]] = []
        if bridge.story_has_video(detail):
            try:
                videos = bridge.fetch_story_videos(library_base, sid, timeout, cache_ttl)
            except Exception as exc:
                bridge.log(f"xhs-api: story {sid} videos failed: {exc}")
                continue
        ok, reason = bridge.story_readiness(detail, videos, {"require_media_complete": True, "allowed_statuses": ["active"]})
        if not ok:
            bridge.log(f"xhs-api: story {sid} not ready ({reason})")
            continue
        author = ensure_author(client, state, detail, xcfg, state_path, exempt_gid)
        if not author:
            continue
        avatar_url = str(author.get("avatar_url") or "")
        if not avatar_url and detail.get("author_avatar"):
            avatar_url = str(detail.get("author_avatar"))
        card_content, card_title = build_xhs_card(detail, videos, conf_root, platform, avatar_url)
        if not card_title:
            card_title = bridge.truncate_title(str(detail.get("title") or ""))
        card_title = card_title[:80]
        while len(card_title) < 3:
            card_title += " x"
        try:
            item_tag_ids = tag_sync.discussion_tag_ids(detail) if tag_sync else fallback_tag_ids
        except Exception as exc:
            bridge.log(f"xhs-api: story {sid} tag sync failed: {exc}")
            item_tag_ids = fallback_tag_ids
        if not item_tag_ids:
            bridge.log(f"xhs-api: story {sid} has no Flarum tag")
            continue
        created_iso = source_publish_iso(detail, platform)
        try:
            did = publish_discussion(
                client, state, state_path, xcfg, author, card_title, card_content,
                item_tag_ids, created_iso, "xhs-api", sid, source_url=source_url,
                item_kind="story",
                existing_titles=existing_titles if skip_existing else None,
                existing_sources=existing_sources if skip_existing_sources else None,
            )
            if not did:
                continue
            if source_url:
                known_sources.add(source_url)
            processed += 1
            if delay > 0:
                time.sleep(delay)
        except Exception as exc:
            bridge.log(f"xhs-api: story {sid} publish failed: {exc}")


def run_loop(store: Any) -> None:
    keys = ("xhs_api", "haijiao_api", "t66y_api")
    while True:
        try:
            conf, _ = store.snapshot()
            enabled = [k for k in keys if isinstance(conf.get(k), dict) and conf[k].get("enabled", False)]
            if not enabled:
                time.sleep(60)
                continue
            time.sleep(max(5, float(conf.get(enabled[0], {}).get("initial_delay_seconds", 15))))
            interval = 300.0
            for key in enabled:
                cfg = conf.get(key) or {}
                try:
                    sync_once(store, key)
                except Exception as exc:
                    bridge.log(f"{key}: sync error: {exc}")
                interval = max(30.0, float(cfg.get("interval_seconds", 300)))
            time.sleep(interval)
        except Exception as exc:
            bridge.log(f"api importer loop error: {exc}")
            time.sleep(60)