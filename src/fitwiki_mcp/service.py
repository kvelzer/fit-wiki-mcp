"""Shared use cases for MCP tools/resources; no protocol code or credentials in outputs."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime

from .cache import Cache, private_dir
from .client import WikiClient
from .config import Config
from .errors import WikiError
from .parsers import (
    parse_comments,
    parse_courses,
    parse_namespace,
    parse_page,
    parse_search,
    section_markdown,
)
from .urls import namespace_url, page_id, page_url


def folded(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )


def search_terms(query: str) -> list[str]:
    terms = []
    for match in re.finditer(r'"([^"]+)"|(\S+)', query):
        token = folded(match[1] if match[1] is not None else match[2])
        if token:
            terms.append(token)
    return terms


def extract_snippet(text: str, terms: list[str], *, before: int = 100, after: int = 400) -> str:
    if not text or not terms:
        return text[: before + after]
    folded_parts: list[str] = []
    char_map: list[int] = []
    for orig_idx, ch in enumerate(text):
        piece = folded(ch)
        if piece:
            folded_parts.append(piece)
            char_map.extend([orig_idx] * len(piece))
    haystack = "".join(folded_parts)
    pos = haystack.find(terms[0])
    if pos < 0:
        return text[: before + after]
    orig_pos = char_map[pos]
    return text[max(0, orig_pos - before) : orig_pos + after]


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


class Service:
    def __init__(self, config: Config, client: WikiClient | None = None):
        self.config = config
        private_dir(config.data_dir)
        private_dir(config.account_dir)
        self.client = client or WikiClient(config)
        self.cache = Cache(config.account_dir / "cache")
        self.lock = threading.RLock()
        self.cursor_secret = secrets.token_bytes(32)
        # Imported here to keep PDF and OCR dependencies out of navigation-only imports.
        from .attachments import Attachments

        self.attachments = Attachments(self)

    def close(self) -> None:
        self.client.close()

    @staticmethod
    def _page_source(key: str) -> str | None:
        if key == "courses":
            return "škola:předměty"
        if key.startswith(("page:", "comments:v1:")):
            return key.removeprefix("comments:v1:").removeprefix("page:")
        return None

    def _replace_refs(self, key: str, value: dict) -> None:
        # Record the full source snapshot, regardless of filters or pagination.
        ident = self._page_source(key)
        if not ident or key == "courses":
            return
        if key.startswith("page:"):
            kind = "page"
            ids = {link["id"] for link in value.get("links", []) if link["kind"] == "attachment"}
        else:
            kind = "comments"
            ids = {a["attachment_id"] for c in value.get("items", []) for a in c["attachments"]}
        forward = "linked_media:" + key
        old = self.cache.get(forward)
        previous = set(old["value"]["ids"]) if old else set()
        for aid in previous ^ ids:
            reverse = "media_refs:" + aid
            entry = self.cache.get(reverse)
            refs = entry["value"] if entry else {}
            pages = set(refs.get(kind, []))
            if aid in ids:
                pages.add(ident)
            else:
                pages.discard(ident)
            refs[kind] = sorted(pages)
            refs["pages"] = sorted(set(refs.get("page", [])) | set(refs.get("comments", [])))
            self.cache.put(reverse, refs)
        if previous != ids:
            self.cache.put(forward, {"ids": sorted(ids)})

    def _forget_denied(self, key: str, code: str) -> None:
        keys = {key}
        ident = self._page_source(key)
        if ident:
            self.cache.put("blocked:" + ident, {"code": code})
            keys.update({"page:" + ident, "comments:v1:" + ident})
            if ident == "škola:předměty":
                keys.add("courses")
        for entry in keys:
            self.cache.discard(entry)
            self._replace_refs(entry, {})

    def page_blocked(self, ident: str) -> bool:
        # A damaged marker still means the page needs to be revalidated.
        return self.cache.path("blocked:" + ident).exists()

    def cached(
        self, key: str, ttl: int, loader: Callable[[], dict], refresh: bool = False
    ) -> tuple[dict, dict]:
        with self.lock:
            # A username-derived cache directory is not proof of identity.
            self.client.ensure_authenticated()
            ident = self._page_source(key)
            marker = "blocked:" + ident if ident else None
            blocked = self.cache.get(marker) if marker else None
            old = None if ident and self.page_blocked(ident) else self.cache.get(key)
            hit = old and not refresh and time.time() - old["stored_at"] < ttl
            stale, warning = False, []
            if hit:
                entry, status = old, "hit"
            else:
                try:
                    value = loader()
                    with self.cache.updating():
                        current = self.cache.get(marker) if marker else None
                        if current and current != blocked:
                            raise WikiError(
                                current["value"]["code"], "Access changed during the read."
                            )
                        self._replace_refs(key, value)
                        entry = self.cache.put(key, value)
                        if marker:
                            self.cache.discard(marker)
                    status = "refreshed" if old else "miss"
                except WikiError as exc:
                    if exc.code in {"ACCESS_DENIED", "NOT_FOUND"}:
                        with self.cache.updating():
                            self._forget_denied(key, exc.code)
                    if (
                        not old
                        or exc.code not in {"UPSTREAM_UNAVAILABLE", "RATE_LIMITED"}
                        or not self.client.authenticated
                        or self.cache.get(key) != old
                    ):
                        raise
                    entry, status, stale = old, "stale", True
                    warning = [
                        f"Serving an older copy because {exc.code}; use refresh when the wiki is available."
                    ]
            if ident and self.page_blocked(ident):
                raise WikiError("ACCESS_DENIED", "Access changed during the read.")
            meta = {
                "fetched_at": datetime.fromtimestamp(entry["stored_at"], UTC).isoformat(),
                "cache_status": status,
                "stale": stale,
                "partial": False,
                "warnings": warning,
            }
            return entry["value"], meta

    def paginate(
        self, values, key: str, cursor: str | None, limit: int
    ) -> tuple[object, str | None]:
        window, next_cursor = self._window(len(values), fingerprint(values), key, cursor, limit)
        return values[window], next_cursor

    def paginate_text(
        self, text: str, key: str, cursor: str | None, max_chars: int
    ) -> tuple[str, str | None]:
        # Hash incrementally without building and JSON-encoding every text chunk.
        digest = hashlib.sha256()
        for start in range(0, len(text), 65536):
            digest.update(text[start : start + 65536].encode())
        count = (len(text) + max_chars - 1) // max_chars
        window, next_cursor = self._window(count, digest.hexdigest(), key, cursor, 1)
        return text[window.start * max_chars : window.stop * max_chars], next_cursor

    def _window(
        self, total: int, snapshot: str, key: str, cursor: str | None, limit: int
    ) -> tuple[slice, str | None]:
        if not 1 <= limit <= 50:
            raise WikiError("INVALID_ARGUMENT", "limit must be between 1 and 50.")
        offset = 0
        if cursor:
            try:
                encoded, signature = cursor.split(".")
                if not hmac.compare_digest(
                    hmac.new(self.cursor_secret, encoded.encode(), "sha256").hexdigest(), signature
                ):
                    raise ValueError
                payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
                if payload["key"] != fingerprint(key) or payload["snapshot"] != snapshot:
                    raise ValueError
                offset = payload["offset"]
                if type(offset) is not int or offset < 0 or offset > total:
                    raise ValueError
            except (ValueError, KeyError, TypeError, UnicodeError):
                raise WikiError(
                    "INVALID_CURSOR",
                    "Cursor is invalid, expired after server restart, or its source changed. Start again without cursor.",
                ) from None
        output = slice(offset, min(offset + limit, total))
        next_cursor = None
        if offset + limit < total:
            payload = {"key": fingerprint(key), "snapshot": snapshot, "offset": offset + limit}
            encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
            next_cursor = (
                encoded + "." + hmac.new(self.cursor_secret, encoded.encode(), "sha256").hexdigest()
            )
        return output, next_cursor

    def catalog(self, refresh: bool = False) -> tuple[list[dict], dict]:
        url = page_url("škola:předměty")
        value, meta = self.cached(
            "courses",
            self.config.index_ttl,
            lambda: {"items": parse_courses(self.client.get(url).text, url)},
            refresh,
        )
        return value["items"], meta

    def list_courses(
        self, query: str = "", cursor: str | None = None, limit: int = 30, refresh: bool = False
    ) -> dict:
        if len(query) > 200:
            raise WikiError("INVALID_ARGUMENT", "Catalog query is too long.")
        courses, meta = self.catalog(refresh)
        if query:
            courses = [c for c in courses if folded(query) in folded(c["code"] + " " + c["title"])]
        items, next_cursor = self.paginate(courses, "courses:" + query, cursor, limit)
        return {
            "items": items,
            "total": len(courses),
            "next_cursor": next_cursor,
            "source_url": page_url("škola:předměty"),
            "metadata": meta,
        }

    def resolve_course(self, value: str) -> tuple[dict, dict]:
        courses, meta = self.catalog()
        matches = [
            c
            for c in courses
            if c["code"].casefold() == value.casefold() or c["course_id"] == value
        ]
        if not matches and value.startswith(("https://", "/")):
            ident = page_id(value)
            matches = [c for c in courses if c["course_id"] == ident]
        if len(matches) > 1:
            raise WikiError(
                "AMBIGUOUS_COURSE",
                "Multiple course variants match. Use an exact course_id returned by list_courses.",
            )
        if not matches:
            raise WikiError(
                "NOT_FOUND",
                "Course not found in the wiki catalog; use list_courses to discover its exact identifier.",
            )
        return matches[0], meta

    @staticmethod
    def _merge_meta(meta: dict, dependency: dict) -> None:
        if dependency["stale"]:
            meta.update(stale=True, cache_status="stale")
        meta["fetched_at"] = min(meta["fetched_at"], dependency["fetched_at"])
        meta["warnings"].extend(dependency["warnings"])

    def full_page(
        self, ident: str, refresh: bool = False, ttl: int | None = None
    ) -> tuple[dict, dict]:
        ident = page_id(ident)
        source = page_url(ident)
        value, meta = self.cached(
            "page:" + ident,
            self.config.page_ttl if ttl is None else ttl,
            lambda: parse_page(self.client.get(page_url(ident, True)).text, source, ident),
            refresh,
        )
        return value, meta

    def get_page(
        self,
        ident: str,
        section: str | None = None,
        cursor: str | None = None,
        max_chars: int = 20000,
        refresh: bool = False,
        links_cursor: str | None = None,
    ) -> dict:
        if not 100 <= max_chars <= 30000:
            raise WikiError("INVALID_ARGUMENT", "max_chars must be between 100 and 30000.")
        page, meta = self.full_page(ident, refresh)
        text = (
            section_markdown(page["markdown"], page["sections"], section)
            if section
            else page["markdown"]
        )
        selected, next_cursor = self.paginate_text(
            text, fingerprint(["page", page["page_id"], section, max_chars]), cursor, max_chars
        )
        result = {k: v for k, v in page.items() if k != "markdown"}
        result.update(
            {
                "markdown": selected,
                "total_chars": len(text),
                "comments_tool": "get_comments",
                "next_cursor": next_cursor,
                "metadata": meta,
            }
        )
        meta["warnings"] += page["warnings"]
        result["links"], result["next_links_cursor"] = self.paginate(
            page["links"], f"links:{page['page_id']}", links_cursor, 50
        )
        result["links_total"] = len(page["links"])
        if result["next_links_cursor"]:
            meta["warnings"].append(
                "Pass next_links_cursor as links_cursor to get_page for remaining links."
            )
        return result

    def get_namespace_index(
        self,
        namespace: str = "škola",
        cursor: str | None = None,
        limit: int = 30,
        refresh: bool = False,
    ) -> dict:
        namespace = page_id(namespace)
        result, meta = self.cached(
            "namespace:" + namespace,
            self.config.index_ttl,
            lambda: {
                "items": parse_namespace(self.client.get_namespace_html(namespace).text, namespace)
            },
            refresh,
        )
        items, next_cursor = self.paginate(result["items"], "namespace:" + namespace, cursor, limit)
        meta["warnings"].append(
            "Lists direct children visible to the current account, without recursive crawling. An empty index does not prove namespace existence or access to hidden pages."
        )
        return {
            "namespace_id": namespace,
            "items": items,
            "total": len(result["items"]),
            "next_cursor": next_cursor,
            "source_url": namespace_url(namespace),
            "namespace_exists": True if result["items"] else None,
            "metadata": meta,
        }

    def get_comments(
        self,
        ident: str,
        author: str | None = None,
        comment_id: str | None = None,
        cursor: str | None = None,
        limit: int = 10,
        max_chars: int = 5000,
        refresh: bool = False,
    ) -> dict:
        ident = page_id(ident)
        if not 1 <= limit <= 20 or not 100 <= max_chars <= 10000:
            raise WikiError(
                "INVALID_ARGUMENT", "Comments limit must be 1..20; max_chars must be 100..10000."
            )
        if author is not None and (not author.strip() or len(author) > 200):
            raise WikiError("INVALID_ARGUMENT", "Author filter must contain 1..200 characters.")
        source = page_url(ident)
        value, meta = self.cached(
            "comments:v1:" + ident,
            min(self.config.page_ttl, 300),
            lambda: parse_comments(self.client.get(source).text, source, ident),
            refresh,
        )
        comments = value["items"]
        page_total = len(comments)
        if author:
            comments = [c for c in comments if folded(author.strip()) in folded(c["author"] or "")]
        if comment_id:
            comments = [c for c in comments if c["comment_id"] == comment_id]
            if not comments:
                raise WikiError("NOT_FOUND", "Comment not found for this page/filter.")
        counts = [max(1, (len(c["markdown"]) + max_chars - 1) // max_chars) for c in comments]
        total_parts = sum(counts)
        window, next_cursor = self._window(
            total_parts,
            fingerprint(comments),
            fingerprint(["comments", ident, author, comment_id, max_chars]),
            cursor,
            limit,
        )
        items = []
        start = 0
        for comment, count in zip(comments, counts, strict=True):
            if start >= window.stop:
                break
            text = comment["markdown"]
            for part in range(max(0, window.start - start), min(count, window.stop - start)):
                items.append(
                    {
                        **comment,
                        "markdown": text[part * max_chars : (part + 1) * max_chars],
                        "part": part + 1,
                        "parts": count,
                        "total_chars": len(text),
                    }
                )
            start += count
        if any(c["attachments"] for c in comments):
            meta["warnings"].append(
                "Comments include attachments; their images/text are not automatically transcribed. Use read_attachment/get_material_image with attachment_id."
            )
        return {
            "page_id": ident,
            "source_url": source + "#discussion__section",
            "discussion_available": value["discussion_available"],
            "items": items,
            "total": len(comments),
            "page_total": page_total,
            "total_parts": total_parts,
            "next_cursor": next_cursor,
            "metadata": meta,
        }

    def get_course_index(
        self, course_id: str, cursor: str | None = None, limit: int = 30, refresh: bool = False
    ) -> dict:
        course, catalog_meta = self.resolve_course(course_id)
        page, meta = self.full_page(course["course_id"], refresh, self.config.index_ttl)
        self._merge_meta(meta, catalog_meta)
        items, next_cursor = self.paginate(
            page["links"], "index:" + course["course_id"], cursor, limit
        )
        return {
            "course": course,
            "sections": page["sections"],
            "items": items,
            "total": len(page["links"]),
            "next_cursor": next_cursor,
            "metadata": meta,
        }

    def list_pages(
        self,
        course_id: str,
        section_id: str | None = None,
        cursor: str | None = None,
        limit: int = 30,
        refresh: bool = False,
    ) -> dict:
        course, catalog_meta = self.resolve_course(course_id)
        page, meta = self.full_page(course["course_id"], refresh, self.config.index_ttl)
        self._merge_meta(meta, catalog_meta)
        allowed = None
        if section_id:
            if not any(s["section_id"] == section_id for s in page["sections"]):
                raise WikiError("NOT_FOUND", "Course section not found.")
            allowed = {section_id}
            for section in page["sections"]:
                if section["parent"] in allowed:
                    allowed.add(section["section_id"])
        values = [
            link for link in page["links"] if allowed is None or link["section_id"] in allowed
        ]
        items, next_cursor = self.paginate(
            values, f"pages:{course['course_id']}:{section_id}", cursor, limit
        )
        return {
            "course_id": course["course_id"],
            "items": items,
            "total": len(values),
            "next_cursor": next_cursor,
            "metadata": meta,
        }

    def search(
        self,
        query: str,
        course_id: str | None = None,
        cursor: str | None = None,
        limit: int = 20,
        refresh: bool = False,
    ) -> dict:
        query = query.strip()
        # Keep namespace operators server-owned; support plain terms and quoted phrases only.
        if (
            not query
            or len(query) > 200
            or re.search(r"[@^:*|()<>\x00-\x1f]", query)
            or re.search(r"\bns\s*:", query, re.I)
        ):
            raise WikiError(
                "INVALID_ARGUMENT",
                "Use plain search terms or quoted phrases, without namespace/query operators.",
            )
        course, catalog_meta = self.resolve_course(course_id) if course_id else (None, None)
        scope = course["course_id"].removesuffix(":obsah") if course else "škola"
        upstream_url = self.config.base_url + "/doku.php"
        query_key = f"search:{scope}:{query}"
        result, meta = self.cached(
            query_key,
            self.config.search_ttl,
            lambda: {
                "items": parse_search(
                    self.client.get(
                        upstream_url, params={"do": "search", "q": f"{query} @{scope}"}
                    ).text,
                    upstream_url,
                    scope,
                )
            },
            refresh,
        )
        values = [item for item in result["items"] if not self.page_blocked(item["page_id"])]
        if course:
            # DokuWiki namespace filters exclude the namespace's own root page.
            page, page_meta = self.full_page(course["course_id"], refresh)
            terms = search_terms(query)
            haystack = folded(page["markdown"])
            if (
                terms
                and all(term in haystack for term in terms)
                and not any(v["page_id"] == page["page_id"] for v in values)
            ):
                values.insert(
                    0,
                    {
                        "page_id": page["page_id"],
                        "title": page["title"],
                        "source_url": page["source_url"],
                        "snippet": extract_snippet(page["markdown"], terms, before=100, after=400),
                        "origin": "course_index",
                    },
                )
            self._merge_meta(meta, catalog_meta)
            self._merge_meta(meta, page_meta)
        ocr, count = self.attachments.search_transcriptions(query, scope)
        values.extend(ocr)
        items, next_cursor = self.paginate(values, query_key, cursor, limit)
        meta["partial"] = True
        meta["warnings"] += [
            "Wiki results depend on the upstream fulltext index. OCR search covers only materials already processed; unopened scans are not searched."
        ]
        return {
            "items": items,
            "total": len(values),
            "next_cursor": next_cursor,
            "scope": scope,
            "ocr_indexed_pages": count,
            "source_url": upstream_url,
            "metadata": meta,
        }
