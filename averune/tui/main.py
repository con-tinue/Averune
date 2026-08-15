from __future__ import annotations

import sys

from averune.cli import build_agent, build_arg_parser
from averune.tui.app import AveruneTuiApp


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.prompt:
        print("averune-tui does not accept one-shot prompts; start the TUI and type there.", file=sys.stderr)
        return 2
    agent = build_agent(args)
    AveruneTuiApp(agent).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
