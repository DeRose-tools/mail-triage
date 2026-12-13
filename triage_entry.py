#!/usr/bin/env python3
"""Single entry point for the standalone app, source setup and stdio MCP."""
import argparse
import os
import sys
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=['setup','mcp','cli','report'], default='setup')
    parser.add_argument('--home', help='Setup destination (primarily for isolated testing)')
    parser.add_argument('--bridge', help='Mail bridge executable for setup')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--worker', action='store_true')
    args, remainder = parser.parse_known_args(argv)
    if args.mode in ('mcp','cli','report'):
        workspace = Path(args.home or Path.home())/'Library/Application Support/MailTriage/Workspace'
        os.environ.setdefault('MAIL_TRIAGE_CONFIG', str(workspace/'configuration.json'))
        os.environ.setdefault('MAIL_TRIAGE_DB', str(workspace/'data/mail.db'))
        if getattr(sys, 'frozen', False):
            resources = Path(sys.executable).parents[1]
            os.environ.setdefault('MAIL_BRIDGE_BIN', str(resources/'bin/mail-bridge'))
    if args.mode == 'mcp':
        from triage_mcp import serve
        serve(worker_mode=args.worker)
    elif args.mode == 'report':
        import json
        from mail_triage.api import Application
        application = Application()
        try:
            result = application.call('report', {'open_browser': not args.no_browser})
            print(json.dumps(result))
            if not args.no_browser and not result['browser_opened']:
                print('Could not open the default browser. Report saved at '+result['path'], file=sys.stderr)
                return 1
        finally:
            application.close()
    elif args.mode == 'cli':
        from triage import main as cli
        return cli(remainder)
    else:
        from mail_triage.setup_gui import serve_setup
        from mail_triage.bridge import MailBridge
        serve_setup(args.home, MailBridge(args.bridge) if args.bridge else None, not args.no_browser, args.port)
    return 0


if __name__ == '__main__':
    sys.exit(main())
