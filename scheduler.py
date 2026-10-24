#!/usr/bin/env python3
"""Sends the queued cold emails at a good local time for each professor (no LLM calls).

With SEND_MODE=schedule, run.py puts every finished email in data/outbox/queue/<country>/ and this
script, running in its own terminal, sends each one inside the professor's local send window.

  python3 scheduler.py                    keep running; each email goes out in its slot (Ctrl+C stops)
  python3 scheduler.py --plan             show when every queued email will be sent, then exit
  python3 scheduler.py --once             send whatever is due right now, then exit
  python3 scheduler.py --cancel EMAIL     take one email out of the queue
  python3 scheduler.py --to-drafts EMAIL  move one email to your IITD Drafts folder instead
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 or newer is needed.")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from coldmail.config import ConfigError, load_config  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Send queued emails at a good local time for each professor.")
    ap.add_argument("--plan", action="store_true", help="show the send time of every queued email, then exit")
    ap.add_argument("--once", action="store_true", help="send what is due now, then exit")
    ap.add_argument("--cancel", metavar="EMAIL", help="take this email out of the queue (address or ID)")
    ap.add_argument("--to-drafts", metavar="EMAIL", help="move this email to your Drafts folder instead")
    ap.add_argument("--env", type=Path, help="path to a different .env file")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.env)
    except ConfigError as err:
        print(f"Config error: {err}")
        return 2

    from coldmail import scheduler

    if args.plan:
        return scheduler.show_plan(cfg)
    if args.cancel:
        return scheduler.cancel(cfg, args.cancel)
    password = cfg.smtp_password or cfg.imap_password
    if args.to_drafts:
        return scheduler.to_drafts(cfg, args.to_drafts,
                                   cfg.imap_password or getpass.getpass(f"IITD mail password for {cfg.imap_username}: "))

    found = scheduler.problems(cfg)
    if found:
        print("Fix these in .env first:\n  - " + "\n  - ".join(found))
        return 2
    if cfg.send_mode != "schedule":
        print(f"Note: SEND_MODE={cfg.send_mode}, so run.py is not adding emails to the outbox right now. "
              "Emails already queued are still sent.")
    password = password or getpass.getpass(f"IITD mail password for {cfg.smtp_username}: ")
    scheduler.setup_logging(cfg)
    return scheduler.Scheduler(cfg, password).run(once=args.once)


if __name__ == "__main__":
    sys.exit(main())
