"""Pin each tool or resource call to one account and one set of private data."""

import threading
from collections.abc import Callable
from dataclasses import replace

from .config import Config
from .credentials import CredentialStore
from .errors import WikiError
from .service import Service


class Runtime:
    def __init__(
        self,
        config: Config | None = None,
        service: Service | None = None,
        store: CredentialStore | None = None,
    ):
        self.config = service.config if service else config
        self.service = service
        self.store = store or CredentialStore()
        self.lock = threading.RLock()
        self.revision = ""
        self.keyring_error = False

    def close(self):
        with self.lock:
            if self.service is not None:
                self.service.close()
                self.service = None

    def _sync(self) -> str:
        if self.config is None:
            self.config = Config.from_env()
        if self.config.source != "none" or self.config.username:
            return self.config.source if self.config.source != "none" else "environment"
        try:
            revision = self.store.revision()
        except (WikiError, OSError):
            self.close()
            raise
        if revision != self.revision:
            self.close()
            self.revision = revision
            self.keyring_error = False
        return "keyring" if revision else "none"

    def status(self) -> dict:
        with self.lock:
            source = self._sync()
            outcome = (
                getattr(self.service.client, "outcome", "untested") if self.service else "untested"
            )
            if source in {"none", "disabled"}:
                outcome = "required"
            if self.keyring_error:
                outcome = "error"
                action = "Check the system keyring and retry. If the record is missing, run fitwiki-mcp login."
            elif source == "disabled":
                action = "Remove the empty credential override and restart the server."
            elif outcome == "error":
                action = "Check the last error and retry after the problem is resolved."
            elif source == "none" or (source == "keyring" and outcome in {"failed", "required"}):
                action = "Run fitwiki-mcp login in a terminal and retry."
            elif outcome in {"failed", "required"}:
                action = "Check your wiki configuration and restart the server."
            elif outcome == "authenticated":
                action = "Continue reading. Access to individual materials may vary."
            else:
                action = "Read a protected wiki page to verify access."
            return {"configured_source": source, "last_outcome": outcome, "next_step": action}

    def _create(self, source: str) -> Service:
        config = self.config
        if source == "keyring":
            revision = self.revision
            try:
                username, _ = self.store.load(revision)
            except WikiError as exc:
                self.keyring_error = exc.code == "KEYRING_ERROR"
                raise
            self.keyring_error = False

            def password() -> str:
                user, secret = self.store.load(revision)
                if username != user:
                    raise WikiError(
                        "IDENTITY_CHANGED", "Wiki account changed. Retry.", retryable=True
                    )
                return secret

            config = replace(config, username=username, password_provider=password, source=source)
        if not config.username:
            raise WikiError("AUTH_REQUIRED", self.status()["next_step"])
        return Service(config)

    def call(self, operation: Callable[[Service], object]):
        with self.lock:
            source = self._sync()
            if self.service is None:
                self.service = self._create(source)
            service = self.service
        # Do not hold the lifecycle lock during HTTP or OCR. Never rebind an in-flight call.
        value = operation(service)
        with self.lock:
            self._sync()
            if self.service is not service:
                raise WikiError(
                    "IDENTITY_CHANGED",
                    "Wiki account changed. Retry without cursor.",
                    retryable=True,
                )
        return value
