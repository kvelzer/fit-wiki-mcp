"""Explicit configuration; importing this module never logs or rewrites credentials."""

import hashlib
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from .errors import WikiError


@dataclass(frozen=True)
class Config:
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    data_dir: Path = field(default_factory=lambda: Path.home() / ".cache" / "fitwiki-mcp")
    request_interval: float = 1.0
    page_ttl: int = 3600
    index_ttl: int = 86400
    search_ttl: int = 300
    html_limit: int = 5 * 1024 * 1024
    attachment_limit: int = 50 * 1024 * 1024
    ocr_languages: str = "ces+eng"
    ocr_timeout: int = 40
    max_pixels: int = 20_000_000
    base_url: str = "https://fit-wiki.cz"

    source: str = "none"
    password_provider: Callable[[], str] | None = field(default=None, repr=False)

    @property
    def account_key(self) -> str:
        return hashlib.sha256(f"{self.base_url}\0{self.username}".encode()).hexdigest()[:24]

    @property
    def account_dir(self) -> Path:
        return self.data_dir / self.account_key

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Config":
        required = env_file is not None or bool(os.environ.get("FITWIKI_ENV_FILE"))
        if env_file is None:
            explicit = os.environ.get("FITWIKI_ENV_FILE")
            checkout = Path(__file__).resolve().parents[2]
            if explicit:
                env_file = Path(explicit)
            elif (checkout / "mcp_server.py").is_file() and (
                checkout / "src" / "fitwiki_mcp"
            ).is_dir():
                env_file = checkout / ".env"
        # A password may contain literal ${...}. Never expand process secrets into other settings.
        try:
            values = (
                dotenv_values(env_file, interpolate=False)
                if env_file and env_file.is_file()
                else {}
            )
        except (OSError, UnicodeError):
            raise WikiError(
                "CONFIG_ERROR", "Could not read the configured UTF-8 environment file."
            ) from None

        def get(name: str, default: str) -> str:
            return os.environ.get(name, values.get(name) or default)

        def credentials() -> tuple[str, str, str]:
            for label, source in (("environment", os.environ), ("dotenv", values)):
                for prefix in ("FITWIKI", "COURSES"):
                    user, password = prefix + "_USERNAME", prefix + "_PASSWORD"
                    if user not in source and password not in source:
                        continue
                    u, p = source.get(user) or "", source.get(password) or ""
                    if not u and not p:
                        if label == "environment":
                            return "disabled", "", ""
                        continue
                    if not u.strip() or not p:
                        raise WikiError(
                            "CONFIG_ERROR", f"Set both {user} and {password} in the same source."
                        )
                    return label, u, p
            return "none", "", ""

        source, username, password = credentials()
        if required and source == "none" and (env_file is None or not env_file.is_file()):
            raise WikiError(
                "CONFIG_ERROR", "Explicit environment file not found. Check FITWIKI_ENV_FILE."
            )
        try:
            data_dir = (
                Path(get("FITWIKI_DATA_DIR", str(Path.home() / ".cache" / "fitwiki-mcp")))
                .expanduser()
                .absolute()
            )
            if ".." in data_dir.parts or any(p.is_symlink() for p in (data_dir, *data_dir.parents)):
                raise WikiError(
                    "STORAGE_ERROR",
                    "Refusing parent traversal or symbolic links in FITWIKI_DATA_DIR.",
                )
            result = cls(
                source=source,
                username=username,
                password=password,
                data_dir=data_dir,
                request_interval=float(get("FITWIKI_REQUEST_INTERVAL", "1")),
                page_ttl=int(get("FITWIKI_PAGE_TTL", "3600")),
                index_ttl=int(get("FITWIKI_INDEX_TTL", "86400")),
                search_ttl=int(get("FITWIKI_SEARCH_TTL", "300")),
                ocr_languages=get("FITWIKI_OCR_LANGUAGES", "ces+eng"),
            )
            if (
                not math.isfinite(result.request_interval)
                or result.request_interval < 0
                or min(result.page_ttl, result.index_ttl, result.search_ttl) < 0
            ):
                raise ValueError
            if not result.ocr_languages or any(
                c not in "abcdefghijklmnopqrstuvwxyz_+" for c in result.ocr_languages
            ):
                raise ValueError
            return result
        except (ValueError, OSError) as exc:
            raise WikiError(
                "CONFIG_ERROR",
                "Invalid FITWIKI configuration (interval, TTL, path or OCR language).",
            ) from exc
