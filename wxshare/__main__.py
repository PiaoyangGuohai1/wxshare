"""Allow invoking `python3 -m wxshare ...` directly."""

from __future__ import annotations

from wxshare.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
