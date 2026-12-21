"""Allow ``python -m home_credit_analytics`` to reach the CLI."""

from __future__ import annotations

import sys

from . import cli


def main() -> None:
    sys.exit(cli.main())


if __name__ == "__main__":
    main()
