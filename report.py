"""Compatibility entry point for source checkouts."""

from stellar_payment_net import (
    URL,
    analyze,
    fetch,
    fetch_pages,
    main,
    reconcile,
    records,
    unique,
    units,
)

__all__ = [
    "URL",
    "analyze",
    "fetch",
    "fetch_pages",
    "main",
    "reconcile",
    "records",
    "unique",
    "units",
]
if __name__ == "__main__":
    raise SystemExit(main())
