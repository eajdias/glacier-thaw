"""Package entry point for the local UI server and internal child commands."""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

from .server import existing_instance_url, serve

_CLI_COMMANDS = frozenset(
    {"perms", "plan", "restore", "status", "copy", "verify", "parity", "download", "auto", "batch"}
)


def _serve_or_reuse(appdata_dir: Path | None) -> int:
    """Reuse a healthy running instance instead of piling up servers/ports."""
    existing = existing_instance_url(appdata_dir)
    if existing:
        webbrowser.open(existing)
        print(f"UI: {existing}")
        return 0
    return serve(appdata_dir=appdata_dir)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and (args[0] == "__child" or args[0] in _CLI_COMMANDS):
        # The frozen exe has no console parser of its own; reuse the CLI router.
        # A real directory keeps precedence so the server can still receive appdata.
        if args[0] != "__child" and Path(args[0]).is_dir():
            return _serve_or_reuse(Path(args[0]))
        from ..cli import main as cli_main

        return cli_main(args)
    appdata_dir = Path(args[0]) if args else None
    return _serve_or_reuse(appdata_dir)


if __name__ == "__main__":
    raise SystemExit(main())
