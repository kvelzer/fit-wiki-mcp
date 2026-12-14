"""Serialized, rate-limited HTTP session and bounded DokuWiki authentication."""

import re
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import __version__
from .config import Config
from .errors import WikiError
from .urls import page_id, same_origin


@dataclass
class Response:
    body: bytes
    content_type: str
    url: str

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def html_state(text: str) -> str:
    # Match template state, not words quoted in wiki content or code examples.
    soup = BeautifulSoup(text, "html.parser")
    if soup.select_one("form#dw__login"):
        return "login"
    root = soup.body or soup.find(True)
    classes = set(root.get("class", [])) if root else set()
    if classes & {"mode_notfound", "notFound"}:
        return "missing"
    if "mode_denied" in classes:
        return "denied"
    for script in soup.select("script"):
        data = script.string or ""
        if re.search(r"\bJSINFO\s*=", data):
            match = re.search(r"""\bACT["']?\s*[:=]\s*["'](notFound|denied)["']""", data)
            if match:
                return "missing" if match[1] == "notFound" else "denied"
    return "ok"


def _skip_redirect_body(response: requests.Response, **kwargs) -> None:
    # Requests builds Response.next even with allow_redirects=False. Its redirect
    # resolver would read the entire intermediate body before _send sees it.
    if response.is_redirect:
        response.close()
        response._content = b""


def _retry_delay(header: str) -> float:
    try:
        if header.strip().isdigit():
            return max(1, int(header))
        return max(1, parsedate_to_datetime(header).timestamp() - time.time())
    except (ValueError, TypeError, OSError, OverflowError):
        return 1


def validate_request(
    method: str, url: str, params: dict | None = None, data: dict | None = None
) -> None:
    if not same_origin(url):
        raise WikiError("INVALID_URL", "Refused request or redirect outside FIT Wiki.")
    parsed = urlsplit(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    for key, value in (params or {}).items():
        values = value if isinstance(value, (list, tuple)) else [value]
        query.setdefault(key, []).extend(str(item) for item in values)
    actions = query.get("do", [])
    if any(action not in {"login", "show", "search", "index"} for action in actions):
        raise WikiError("INVALID_URL", "Refused a non-reading wiki action.")
    if method == "POST":
        payload = data or {}
        index = (
            parsed.path == "/lib/exe/ajax.php"
            and set(payload) == {"call", "idx"}
            and payload.get("call") == "index"
            and not actions
            and not query.get("call")
        )
        if index:
            page_id(payload["idx"])  # The only non-login POST is the study namespace index.
        login = (
            parsed.path in {"/", "/doku.php", "/obsah"}
            and payload.get("do") == "login"
            and "u" in payload
            and "p" in payload
            and set(payload) <= {"u", "p", "do", "sectok", "id"}
            and set(query) <= {"id", "do"}
            and all(action == "login" for action in actions)
        )
        if not (index or login):
            raise WikiError(
                "INVALID_URL", "Only login and the read-only namespace index may use POST."
            )
    elif method != "GET":
        raise WikiError("INVALID_URL", "Unsupported wiki HTTP method.")
    if method == "GET" and parsed.path == "/lib/exe/ajax.php":
        if query.get("call") != ["suggestions"]:
            raise WikiError("INVALID_URL", "Refused an unapproved AJAX operation.")


class WikiClient:
    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": f"fitwiki-mcp/{__version__}"})
        self.lock = threading.RLock()
        self.authenticated = False
        self._last_request = float("-inf")
        self._retry_at = 0.0
        self.outcome = "untested"
        self.closed = False

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.authenticated = False
            if hasattr(self.session, "cookies"):
                self.session.cookies.clear()
            self.session.close()

    def _send(
        self,
        method: str,
        url: str,
        *,
        data: dict | None = None,
        params: dict | None = None,
        limit: int | None = None,
    ) -> Response:
        limit = limit or self.config.html_limit
        deadline = time.monotonic() + 45
        for attempt in range(3):
            current, verb, payload = url, method, data
            try:
                for redirect in range(6):
                    validate_request(verb, current, params if redirect == 0 else None, payload)
                    now = time.monotonic()
                    if now < self._retry_at:
                        raise WikiError(
                            "RATE_LIMITED",
                            "Waiting for the FIT Wiki retry interval.",
                            retryable=True,
                        )
                    pause = self.config.request_interval - (now - self._last_request)
                    if now + pause >= deadline:
                        raise WikiError(
                            "UPSTREAM_UNAVAILABLE", "Request time budget exceeded.", retryable=True
                        )
                    if pause > 0:
                        time.sleep(pause)
                    if time.monotonic() >= deadline:
                        raise WikiError(
                            "UPSTREAM_UNAVAILABLE", "Request time budget exceeded.", retryable=True
                        )
                    self._last_request = time.monotonic()
                    with self.session.request(
                        verb,
                        current,
                        data=payload,
                        params=params if redirect == 0 else None,
                        hooks={"response": _skip_redirect_body},
                        timeout=(
                            min(10, deadline - self._last_request),
                            min(20, deadline - self._last_request),
                        ),
                        stream=True,
                        allow_redirects=False,
                    ) as response:
                        if response.is_redirect:
                            current = urljoin(response.url, response.headers.get("Location", ""))
                            if response.status_code in (301, 302, 303):
                                verb, payload = "GET", None
                            continue
                        if response.status_code == 429:
                            delay = _retry_delay(response.headers.get("Retry-After", ""))
                            self._retry_at = time.monotonic() + min(delay, 1e15)
                            raise WikiError(
                                "RATE_LIMITED", "FIT Wiki rate limit; retry later.", retryable=True
                            )
                        if response.status_code >= 500:
                            raise requests.ConnectionError("upstream server failure")
                        if response.status_code == 404:
                            raise WikiError("NOT_FOUND", "Wiki page or attachment does not exist.")
                        if response.status_code == 401:
                            raise WikiError("AUTH_REQUIRED", "Wiki session needs authentication.")
                        if response.status_code == 403:
                            raise WikiError("ACCESS_DENIED", "FIT Wiki refused this request.")
                        if response.status_code >= 400:
                            raise WikiError("UPSTREAM_ERROR", "FIT Wiki rejected this request.")
                        length = response.headers.get("Content-Length", "")
                        if length.isdigit() and int(length) > limit:
                            raise WikiError(
                                "TOO_LARGE", "Upstream response exceeds the configured size limit."
                            )
                        chunks, size = [], 0
                        for chunk in response.iter_content(65536):
                            size += len(chunk)
                            if size > limit:
                                raise WikiError(
                                    "TOO_LARGE",
                                    "Upstream response exceeds the configured size limit.",
                                )
                            if time.monotonic() >= deadline:
                                raise WikiError(
                                    "UPSTREAM_UNAVAILABLE",
                                    "Request time budget exceeded.",
                                    retryable=True,
                                )
                            chunks.append(chunk)
                        return Response(
                            b"".join(chunks),
                            response.headers.get("Content-Type", "").split(";")[0].strip().lower(),
                            response.url,
                        )
                raise WikiError("UPSTREAM_ERROR", "Too many wiki redirects.")
            except requests.RequestException:
                # Do not include exception strings: these can contain submitted URLs or credentials.
                read_operation = method == "GET" or (
                    method == "POST"
                    and urlsplit(url).path == "/lib/exe/ajax.php"
                    and data is not None
                    and data.get("call") == "index"
                )
                if not read_operation or attempt == 2 or time.monotonic() + 2**attempt >= deadline:
                    raise WikiError(
                        "UPSTREAM_UNAVAILABLE", "Cannot reach FIT Wiki.", retryable=True
                    ) from None
                time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def ensure_authenticated(self) -> None:
        with self.lock:
            if not self.authenticated:
                self.login()

    def login(self) -> None:
        with self.lock:
            if self.closed:
                raise WikiError("IDENTITY_CHANGED", "Wiki account changed. Retry.", retryable=True)
            if self.outcome == "failed":
                raise WikiError(
                    "AUTH_FAILED",
                    "Correct the configured account or run fitwiki-mcp login before retrying.",
                )
            self.authenticated = False
            try:
                self._login()
            except WikiError as exc:
                if exc.code == "AUTH_FAILED":
                    self.outcome = "failed"
                elif exc.code == "AUTH_REQUIRED":
                    self.outcome = "required"
                else:
                    self.outcome = "error"
                raise
            self.authenticated = True
            self.outcome = "authenticated"

    def _login(self) -> None:
        password = (
            self.config.password_provider()
            if self.config.password_provider
            else self.config.password
        )
        if not self.config.username or not password:
            raise WikiError(
                "AUTH_REQUIRED",
                "Run fitwiki-mcp login in a terminal or set both FITWIKI_USERNAME and FITWIKI_PASSWORD.",
            )
        if hasattr(self.session, "cookies"):
            self.session.cookies.clear()
        response = self._send("GET", self.config.base_url + "/obsah?do=login")
        soup = BeautifulSoup(response.text, "html.parser")
        form = soup.select_one("form#dw__login")
        if form is None:
            raise WikiError("PARSE_ERROR", "Wiki login form could not be found.")
        action = urljoin(response.url, form.get("action", ""))
        fields = {
            el["name"]: el.get("value", "") for el in form.select('input[type="hidden"][name]')
        }
        if fields.get("do") != "login" or "sectok" not in fields:
            raise WikiError("PARSE_ERROR", "The wiki login form has changed.")
        fields.update({"u": self.config.username, "p": password})
        try:
            result = self._send("POST", action, data=fields)
        except WikiError as exc:
            if exc.code == "AUTH_REQUIRED":
                raise WikiError("AUTH_FAILED", "Wiki credentials rejected.") from None
            raise
        state = html_state(result.text)
        if state == "login":
            raise WikiError(
                "AUTH_FAILED", "Wiki login failed. Check the wiki account and its activation."
            )
        if state == "denied":
            raise WikiError("ACCESS_DENIED", "Wiki denied access after sign-in.")
        page = BeautifulSoup(result.text, "html.parser")
        if state != "ok" or not any(
            same_origin(urljoin(result.url, link["href"]))
            and parse_qs(urlsplit(link["href"]).query).get("do") == ["logout"]
            for link in page.select("a[href]")
        ):
            raise WikiError("PARSE_ERROR", "Could not verify the wiki sign-in response.")

    def get(self, url: str, *, params: dict | None = None, attachment: bool = False) -> Response:
        return self._read("GET", url, params=params, attachment=attachment)

    def get_namespace_html(self, namespace: str) -> Response:
        namespace = page_id(namespace)
        return self._read(
            "POST",
            self.config.base_url + "/lib/exe/ajax.php",
            data={"call": "index", "idx": namespace},
        )

    def _read(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        data: dict | None = None,
        attachment: bool = False,
    ) -> Response:
        with self.lock:
            self.ensure_authenticated()
            for attempt in range(2):
                try:
                    response = self._send(
                        method,
                        url,
                        params=params,
                        data=data,
                        limit=self.config.attachment_limit
                        if attachment
                        else self.config.html_limit,
                    )
                except WikiError as exc:
                    if exc.code == "AUTH_REQUIRED":
                        self.authenticated = False
                        self.outcome = "required"
                        if attempt == 0:
                            self.login()
                            continue
                    raise
                if "html" in response.content_type or response.body.lstrip().lower().startswith(
                    (b"<!doctype html", b"<html")
                ):
                    state = html_state(response.text)
                    if state == "login":
                        self.authenticated = False
                        self.outcome = "required"
                        if attempt == 0:
                            self.login()
                            continue
                        raise WikiError(
                            "AUTH_REQUIRED", "Wiki returned a login page after session renewal."
                        )
                    if state == "denied":
                        raise WikiError(
                            "ACCESS_DENIED", "Your wiki account cannot read this material."
                        )
                    if state == "missing":
                        raise WikiError("NOT_FOUND", "This wiki page does not exist.")
                    if attachment:
                        raise WikiError(
                            "INVALID_MEDIA", "Wiki returned HTML instead of an attachment."
                        )
                return response
            raise WikiError("AUTH_REQUIRED", "Wiki authentication required.")
