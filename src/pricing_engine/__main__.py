"""Allow execution via `python -m pricing_engine`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
