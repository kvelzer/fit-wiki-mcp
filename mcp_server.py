#!/usr/bin/env python3
"""Checkout launcher; credentials are resolved relative to this file, not the client's cwd."""

import os
from pathlib import Path

checkout_env = Path(__file__).resolve().with_name(".env")
if checkout_env.is_file():
    os.environ.setdefault("FITWIKI_ENV_FILE", str(checkout_env))

from fitwiki_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
