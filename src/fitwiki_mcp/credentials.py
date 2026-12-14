"""One wiki account in the native keyring. Only a random revision is stored on disk."""

import hashlib
import json
import os
import re
import secrets
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

from .cache import atomic_json, private_dir
from .errors import WikiError


def _native_keyring():
    # Do not let an installed third-party plaintext or chaining backend handle wiki passwords.
    if sys.platform == "linux":
        from keyring.backends.SecretService import Keyring
    elif sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    else:
        raise RuntimeError
    if Keyring.priority <= 0:
        raise RuntimeError
    return Keyring()


def _unavailable():
    return WikiError(
        "KEYRING_ERROR",
        "Unlock the system keyring (Linux Secret Service or macOS Keychain) or configure "
        "FITWIKI_USERNAME and FITWIKI_PASSWORD explicitly. No plaintext fallback is used.",
    )


class CredentialStore:
    def __init__(self, root: Path | None = None, backend=None):
        config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
        if not config.is_absolute():
            config = Path.home() / ".config"
        self.root = root or config / "fitwiki-mcp"
        self.path = self.root / "auth.json"
        self.slot = hashlib.sha256(os.fsencode(self.root)).hexdigest()[:24]
        self._backend = backend

    def check_available(self):
        try:
            if self._backend is None:
                self._backend = _native_keyring()
        except Exception:
            raise _unavailable() from None

    def _invoke(self, operation, *args):
        self.check_available()
        try:
            return getattr(self._backend, operation)("fitwiki-mcp", self.slot, *args)
        except Exception:
            # Backends can include arbitrary secret values in exceptions.
            raise _unavailable() from None

    def _has_state_file(self) -> bool:
        if not self.root.exists() and not self.root.is_symlink():
            return False
        private_dir(self.root)
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise WikiError("STORAGE_ERROR", "Unsafe keyring state file.")
        return True

    def _state(self) -> str:
        if not self._has_state_file():
            return ""
        try:
            with self.path.open("rb") as file:
                data = file.read(257)
            if len(data) > 256:
                raise ValueError
            value = json.loads(data)["revision"]
            if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}|pending", value):
                return value
        except FileNotFoundError:
            return ""
        except (ValueError, KeyError, TypeError):
            pass
        raise WikiError("STORAGE_ERROR", "Invalid keyring state file.")

    def revision(self) -> str:
        value = self._state()
        return "" if value == "pending" else value

    @contextmanager
    def _writer(self):
        if sys.platform not in ("linux", "darwin"):
            raise _unavailable()
        import fcntl

        private_dir(self.root)
        fd = os.open(self.root / "auth.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise WikiError("STORAGE_ERROR", "Unsafe keyring lock.")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WikiError(
                    "BUSY", "Another login or logout is in progress.", retryable=True
                ) from None
            yield
        finally:
            os.close(fd)

    def load(self, revision: str) -> tuple[str, str]:
        if not revision or self.revision() != revision:
            raise WikiError("IDENTITY_CHANGED", "Wiki account changed. Retry.", retryable=True)
        raw = self._invoke("get_password")
        try:
            record = json.loads(raw)
            user, password = record["username"], record["password"]
            if not all(isinstance(s, str) and s for s in (user, password)):
                raise ValueError
            if record["revision"] != revision or self.revision() != revision:
                raise WikiError("IDENTITY_CHANGED", "Wiki account changed. Retry.", retryable=True)
            return user, password
        except (ValueError, TypeError, KeyError):
            raise WikiError(
                "KEYRING_ERROR", "Missing or invalid wiki credential. Run fitwiki-mcp login."
            ) from None

    def save(self, username: str, password: str) -> None:
        with self._writer():
            self._state()  # Validate the existing file before replacing it.
            revision = secrets.token_hex(16)
            raw = json.dumps({"username": username, "password": password, "revision": revision})
            # An interrupted replacement must not leave the old session active.
            atomic_json(self.path, {"revision": "pending"})
            self._invoke("set_password", raw)
            if self._invoke("get_password") != raw:
                raise _unavailable()
            atomic_json(self.path, {"revision": revision})

    def clear(self) -> bool:
        with self._writer():
            # A missing/damaged marker does not prove that the OS credential is gone.
            # Still reject symlinks, non-regular files and unsafe permissions.
            self._has_state_file()
            # Revoke first, even if the keyring is locked. Another logout retries deletion.
            atomic_json(self.path, {"revision": "pending"})
            present = self._invoke("get_password") is not None
            if present:
                self._invoke("delete_password")
                if self._invoke("get_password") is not None:
                    raise _unavailable()
            self.path.unlink()
            return present
