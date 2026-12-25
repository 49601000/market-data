"""Print only the JSON snapshot to stdout, even when a provider logs diagnostics."""

import argparse
from contextlib import redirect_stdout
import json
import sys

from . import snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch completed daily prices as JSON")
    parser.add_argument("symbols", nargs="+", help="e.g. 7203 SPY USD/JPY BTC-JPY")
    parser.add_argument("--previous", type=argparse.FileType("r", encoding="utf-8"),
                        help="Read an earlier snapshot and retain failed or regressed prices")
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):
        try:
            old = json.load(args.previous) if args.previous else None
            result = snapshot(args.symbols, previous=old)
        except ValueError as error:
            parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
