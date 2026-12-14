"""Terminal-only account management. Never read credentials from MCP stdin."""

import argparse
import getpass
import json
import shutil
import sys
import warnings
from dataclasses import replace

from . import __version__
from .client import WikiClient
from .config import Config
from .credentials import CredentialStore
from .errors import WikiError
from .parsers import parse_courses
from .runtime import Runtime
from .urls import page_url


def login(config: Config, store: CredentialStore) -> None:
    if not sys.stdin.isatty():
        raise WikiError("AUTH_REQUIRED", "Přihlášení vyžaduje interaktivní terminál.")
    store.check_available()
    print("Po ověření se jméno a heslo k FIT Wiki uloží do systémové klíčenky.", file=sys.stderr)
    user = input("Jméno účtu FIT Wiki: ").strip()
    if not user:
        raise WikiError("AUTH_REQUIRED", "Chybí jméno účtu FIT Wiki.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("Heslo k FIT Wiki: ")
        except getpass.GetPassWarning:
            raise WikiError("AUTH_REQUIRED", "Terminál neumožňuje bezpečně skrýt heslo.") from None
    if not password:
        raise WikiError("AUTH_REQUIRED", "Chybí heslo k FIT Wiki.")
    client = WikiClient(replace(config, username=user, password=password, password_provider=None))
    try:
        url = page_url("škola:předměty")
        parse_courses(client.get(url).text, url)
    finally:
        client.close()
    store.save(user, password)
    print("Přístup ověřen. Údaje účtu FIT Wiki jsou v systémové klíčence.")


def run(argv=None, *, store=None) -> int:
    parser = argparse.ArgumentParser(description="FIT Wiki MCP server (stdio)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--doctor", action="store_true", help="Ověřit místní konfiguraci a závislosti"
    )
    group.add_argument("command", nargs="?", choices=("login", "status", "logout"))
    args = parser.parse_args(argv)
    if not args.command and not args.doctor:
        from .server import create_server

        create_server().run(transport="stdio")
        return 0
    store = store or CredentialStore()
    try:
        if args.command == "logout":
            removed = store.clear()
            print("Uložené přihlášení bylo odstraněno." if removed else "Žádné uložené přihlášení.")
            print("Odhlášení nemění přihlašovací údaje v prostředí ani v .env.", file=sys.stderr)
            return 0
        config = Config.from_env()
        if args.command == "login":
            login(config, store)
            if config.source != "none":
                print(
                    "Pozor, nastavení prostředí nebo .env má přednost před klíčenkou. "
                    "Pro přechod na klíčenku odstraňte přihlašovací proměnné a restartujte server.",
                    file=sys.stderr,
                )
            return 0
        status = Runtime(config, store=store).status()
        status["saved_login"] = bool(store.revision())
        if args.doctor:
            try:
                store.check_available()
                status["keyring_available"] = True
            except WikiError:
                status["keyring_available"] = False
            status.update(
                version=__version__,
                credentials_configured=status["configured_source"] not in {"none", "disabled"},
                data_dir=str(config.data_dir),
                tools={
                    name: shutil.which(name)
                    for name in ("pdfinfo", "pdftotext", "pdfimages", "pdftoppm", "tesseract")
                },
            )
        print(json.dumps(status, indent=2))
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Přerušeno.", file=sys.stderr)
        return 130
    except WikiError as exc:
        print(str(exc), file=sys.stderr)
    except OSError:
        print("STORAGE_ERROR: Nelze otevřít soukromé úložiště nebo terminál.", file=sys.stderr)
    if args.command == "logout":
        print(
            "Odstranění údajů nelze potvrdit. Zkontrolujte klíčenku a opakujte logout.",
            file=sys.stderr,
        )
    return 1
