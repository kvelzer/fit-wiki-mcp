"""Synthetic account management. No native keyring, actual account or network is used."""

import getpass
import json
import stat
import sys
from pathlib import Path

import anyio
import pytest
from mcp import Client
from test_client import LOGGED_IN, LOGIN, Response, Session

from fitwiki_mcp.cli import run
from fitwiki_mcp.config import Config
from fitwiki_mcp.credentials import CredentialStore
from fitwiki_mcp.errors import WikiError
from fitwiki_mcp.runtime import Runtime
from fitwiki_mcp.server import create_server

CATALOG = (Path(__file__).parent / "fixtures" / "catalog.html").read_text()


class FakeKeyring:
    value = None
    locked = False

    def get_password(self, service, slot):
        if self.locked:
            raise RuntimeError("sensitive backend details")
        assert service == "fitwiki-mcp"
        return self.value

    def set_password(self, service, slot, value):
        if self.locked:
            raise RuntimeError(value)
        self.value = value

    def delete_password(self, service, slot):
        self.value = None


@pytest.fixture
def store(tmp_path, monkeypatch):
    for prefix in ("COURSES", "FITWIKI"):
        for key in ("USERNAME", "PASSWORD"):
            monkeypatch.delenv(f"{prefix}_{key}", raising=False)
    (tmp_path / "empty.env").touch(mode=0o600)
    monkeypatch.setenv("FITWIKI_ENV_FILE", str(tmp_path / "empty.env"))
    monkeypatch.setenv("FITWIKI_REQUEST_INTERVAL", "0")
    monkeypatch.setenv("FITWIKI_DATA_DIR", str(tmp_path / "data"))
    return CredentialStore(tmp_path / "config", FakeKeyring())


def test_revision_is_private_and_contains_no_credentials(store):
    store.save("synthetic-one", "password-one")
    old = store.revision()
    assert store.load(old) == ("synthetic-one", "password-one")
    assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
    for p in store.root.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
        assert "synthetic" not in p.read_text() and "password" not in p.read_text()
    store.save("synthetic-two", "password-two")
    assert store.revision() != old
    with pytest.raises(WikiError, match="IDENTITY_CHANGED"):
        store.load(old)
    assert store.clear() and not store.clear()
    assert not store.revision() and store._backend.value is None


def test_keyring_failure_does_not_log_secrets_or_fall_back(store, monkeypatch):
    store._backend.locked = True
    with pytest.raises(WikiError, match="KEYRING_ERROR") as error:
        store.save("synthetic-user", "secret-value")
    assert "secret-value" not in str(error.value)
    assert not store.revision()
    assert not any(b"secret-value" in p.read_bytes() for p in store.root.iterdir())
    store._backend.locked = False
    store.save("synthetic-user", "secret-value")
    store._backend.locked = True
    with pytest.raises(WikiError, match="KEYRING_ERROR"):
        store.clear()
    assert not store.revision()
    assert Runtime(Config(), store=store).status()["configured_source"] == "none"
    store._backend.locked = False
    assert store.clear() and store._backend.value is None


def test_interrupted_save_revokes_old_revision(store, monkeypatch):
    store.save("old-account", "dummy-old")
    old = store.revision()

    def fail_read(*args):
        raise RuntimeError("backend error")

    monkeypatch.setattr(store._backend, "get_password", fail_read)
    with pytest.raises(WikiError, match="KEYRING_ERROR"):
        store.save("next-account", "dummy-next")
    assert not store.revision()
    with pytest.raises(WikiError, match="IDENTITY_CHANGED"):
        store.load(old)


def test_refuse_unsafe_state_and_concurrent_writers(store, tmp_path):
    with store._writer(), pytest.raises(WikiError, match="BUSY"):
        CredentialStore(store.root, store._backend).save("synthetic", "synthetic")
    outside = tmp_path / "external"
    outside.write_text("unchanged")
    store.path.symlink_to(outside)
    with pytest.raises(WikiError, match="STORAGE_ERROR"):
        store.save("synthetic", "synthetic")
    assert outside.read_text() == "unchanged"
    store.path.unlink()
    store.path.write_text("bad state")
    store.path.chmod(0o600)
    with pytest.raises(WikiError, match="STORAGE_ERROR"):
        store.revision()


def test_explicit_config_precedence_and_no_mixed_aliases(store, monkeypatch, tmp_path):
    store.save("synthetic", "unused")
    env = tmp_path / "settings"
    env.write_text(
        "FITWIKI_USERNAME=one\nFITWIKI_PASSWORD=literal${SOMETHING}\nCOURSES_USERNAME=two\nCOURSES_PASSWORD=unused\n"
    )
    cfg = Config.from_env(env)
    assert cfg.password == "literal${SOMETHING}" and cfg.username == "one"
    assert Runtime(cfg, store=store).status()["configured_source"] == "dotenv"
    monkeypatch.setenv("COURSES_USERNAME", "alias")
    monkeypatch.setenv("COURSES_PASSWORD", "secret")
    monkeypatch.setenv("FITWIKI_USERNAME", "primary")
    with pytest.raises(WikiError, match="CONFIG_ERROR"):
        Config.from_env(env)
    monkeypatch.setenv("FITWIKI_PASSWORD", "primary-secret")
    assert Config.from_env(env).username == "primary"
    monkeypatch.setenv("FITWIKI_USERNAME", "")
    monkeypatch.setenv("FITWIKI_PASSWORD", "")
    assert Runtime(Config.from_env(env), store=store).status()["configured_source"] == "disabled"


def test_installed_config_does_not_pick_up_cwd(store, monkeypatch, tmp_path):
    monkeypatch.delenv("FITWIKI_ENV_FILE")
    monkeypatch.setattr(
        "fitwiki_mcp.config.__file__", str(tmp_path / "lib" / "fitwiki_mcp" / "config.py")
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("COURSES_USERNAME=foreign\nCOURSES_PASSWORD=foreign\n")
    assert Config.from_env().source == "none"


def test_cli_validates_before_saving_and_redacts(store, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "synthetic-name")
    monkeypatch.setattr(getpass, "getpass", lambda _: "synthetic-pass")
    session = Session([Response(LOGIN), Response(LOGGED_IN), Response(CATALOG)])
    monkeypatch.setattr("fitwiki_mcp.client.requests.Session", lambda: session)
    assert run(["login"], store=store) == 0
    revision = store.revision()
    assert store.load(revision) == ("synthetic-name", "synthetic-pass")
    assert len(session.calls) == 3
    assert run(["status"], store=store) == 0
    assert run(["--doctor"], store=store) == 0
    session.responses = [Response(LOGIN), Response(LOGIN)]
    assert run(["login"], store=store) == 1
    assert store.revision() == revision
    session.responses = [Response(LOGIN), Response(LOGGED_IN), Response(status=403)]
    assert run(["login"], store=store) == 1
    assert store.revision() == revision
    assert run(["logout"], store=store) == 0
    assert not store.revision()
    out, err = capsys.readouterr()
    assert "keyring" in out and "AUTH_FAILED" in err
    assert "synthetic-" not in out + err and revision not in out + err


def test_cli_refuses_non_tty_or_echo_and_unavailable_backend(store, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert run(["login"], store=store) == 1
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "synthetic-name")

    def echo(*args):
        raise getpass.GetPassWarning

    monkeypatch.setattr(getpass, "getpass", echo)
    assert run(["login"], store=store) == 1

    def unavailable():
        raise RuntimeError("backend-secret")

    monkeypatch.setattr("fitwiki_mcp.credentials._native_keyring", unavailable)
    assert run(["login"], store=CredentialStore(store.root)) == 1
    assert not store.root.exists()
    assert "backend-secret" not in capsys.readouterr().err


def test_runtime_rejects_result_if_account_changed_mid_call(store):
    store.save("first", "synthetic-one")
    runtime = Runtime(Config.from_env(), store=store)

    def switch(service):
        assert service.config.password == ""
        assert service.config.password_provider() == "synthetic-one"
        store.save("second", "synthetic-two")
        return "private material"

    with pytest.raises(WikiError, match="IDENTITY_CHANGED"):
        runtime.call(switch)
    assert runtime.service is None
    assert runtime.call(lambda service: service.config.username) == "second"
    runtime.close()


def test_mcp_login_switch_and_logout_without_restart(store, monkeypatch):
    sessions = []

    def session():
        s = Session([Response(LOGIN), Response(LOGGED_IN), Response(CATALOG)])
        sessions.append(s)
        return s

    monkeypatch.setattr("fitwiki_mcp.client.requests.Session", session)

    async def scenario():
        async with Client(create_server(config=Config.from_env(), store=store)) as c:

            async def status():
                tool = await c.call_tool("auth_status")
                resource = await c.read_resource("fitwiki://auth/status")
                assert not tool.is_error and tool.structured_content == json.loads(
                    resource.contents[0].text
                )
                assert "synthetic" not in tool.content[0].text
                return tool.structured_content

            assert (await status())["configured_source"] == "none"
            assert (await c.call_tool("list_courses")).is_error
            store.save("synthetic-user-one", "synthetic-pass-one")
            assert (await status())["last_outcome"] == "untested" and not sessions
            first = await c.call_tool("list_courses", {"limit": 1})
            assert not first.is_error and len(sessions) == 1
            assert (await status())["last_outcome"] == "authenticated"
            cursor = first.structured_content["next_cursor"]
            store.save("synthetic-user-two", "synthetic-pass-two")
            result = await c.call_tool("list_courses", {"cursor": cursor, "limit": 1})
            assert result.is_error and "INVALID_CURSOR" in result.content[0].text
            assert [s.calls[1][2]["data"]["p"] for s in sessions] == [
                "synthetic-pass-one",
                "synthetic-pass-two",
            ]
            assert await c.read_resource("fitwiki://courses")
            store.clear()
            assert (await c.call_tool("list_courses")).is_error
            assert (await status())["last_outcome"] == "required"
            assert len(sessions) == 2

    anyio.run(scenario)


def test_keyring_unavailable_after_login_is_diagnosed_without_using_cache(store):
    store.save("synthetic-user", "secret-value")
    runtime = Runtime(Config.from_env(), store=store)
    store._backend.locked = True
    with pytest.raises(WikiError, match="KEYRING_ERROR"):
        runtime.call(lambda service: service.list_courses())
    status = runtime.status()
    assert status["last_outcome"] == "error" and "keyring" in status["next_step"]
    assert "secret-value" not in repr(status)
    store._backend.locked = False
    assert runtime.call(lambda service: service.config.source) == "keyring"
    assert runtime.status()["last_outcome"] == "untested"
    runtime.close()


def test_logout_works_even_with_broken_override(store, monkeypatch, capsys):
    store.save("synthetic-user", "secret-value")
    monkeypatch.setenv("FITWIKI_USERNAME", "incomplete")
    assert run(["logout"], store=store) == 0
    assert not store.revision() and store._backend.value is None
    assert ".env" in capsys.readouterr().err


@pytest.mark.parametrize("damaged", [None, "invalid json", "x" * 257])
def test_logout_removes_orphaned_credential(store, damaged):
    store.save("synthetic", "example")
    if damaged:
        store.path.write_text(damaged)
    else:
        store.path.unlink()
    assert store.clear()
    assert store._backend.value is None and not store.revision()
    store._backend.locked = True
    with pytest.raises(WikiError, match="KEYRING_ERROR"):
        store.clear()


def test_explicit_missing_file_never_falls_through_to_keyring(store, tmp_path, monkeypatch):
    store.save("synthetic", "dummy")
    monkeypatch.setenv("FITWIKI_ENV_FILE", str(tmp_path / "missing.env"))
    with pytest.raises(WikiError, match="CONFIG_ERROR"):
        Runtime(store=store).status()
    monkeypatch.setenv("FITWIKI_USERNAME", "synthetic")
    monkeypatch.setenv("FITWIKI_PASSWORD", "dummy")
    assert Config.from_env().source == "environment"


def test_reject_data_root_symlinks_and_nonfinite_pacing(store, tmp_path, monkeypatch):
    for bad in ["nan", "inf", "-inf"]:
        monkeypatch.setenv("FITWIKI_REQUEST_INTERVAL", bad)
        with pytest.raises(WikiError, match="CONFIG_ERROR"):
            Config.from_env()
    monkeypatch.delenv("FITWIKI_REQUEST_INTERVAL")
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    for path in (link, link / "data"):
        monkeypatch.setenv("FITWIKI_DATA_DIR", str(path))
        with pytest.raises(WikiError, match="STORAGE_ERROR"):
            Config.from_env()
