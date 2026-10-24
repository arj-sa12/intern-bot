#!/usr/bin/env python3
"""Cold-mail pipeline for research internships.

  python3 run.py                 asks how many emails, then runs
  python3 run.py -n 5            draft 5 emails into your IITD webmail Drafts folder
  python3 run.py -n 3 --dry-run  same, but only write .eml files locally (nothing touches the mailbox)
  python3 run.py --check         test config, Azure, mailbox and research APIs
  python3 run.py --draftbin      list everyone already drafted (they are skipped forever)
  python3 run.py --list-countries

With SEND_MODE=schedule the finished emails wait in data/outbox/ and scheduler.py (run it in a second
terminal) sends each one at a good local time for the professor.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 or newer is needed.")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from coldmail import geo  # noqa: E402
from coldmail.config import ConfigError, load_config, validate  # noqa: E402


def ask_number() -> int:
    while True:
        raw = input("How many emails should I draft? ").strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        print("Please type a whole number, like 5.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Find active research groups and draft personalised internship emails.")
    ap.add_argument("-n", "--mails", type=int, help="number of drafts to create (default: NUM_MAILS in .env, else asks)")
    ap.add_argument("--dry-run", action="store_true", help="write drafts only to output/, not to the mailbox")
    ap.add_argument("--check", action="store_true", help="check config, Azure, mailbox and APIs, then exit")
    ap.add_argument("--draftbin", action="store_true", help="list everyone already drafted")
    ap.add_argument("--list-countries", action="store_true", help="print accepted country and continent names")
    ap.add_argument("--env", type=Path, help="path to a different .env file")
    args = ap.parse_args(argv)

    if args.list_countries:
        for code, (name, continent) in sorted(geo.COUNTRIES.items(), key=lambda kv: kv[1][0]):
            print(f"{name:45s} {continent:14s} {code}")
        print("\ncontinents:", ", ".join(geo.CONTINENTS), "| also: americas")
        return 0

    try:
        cfg = load_config(args.env)
    except ConfigError as err:
        print(f"Config error: {err}")
        return 2

    if args.draftbin:
        from coldmail.outbox import Outbox
        from coldmail.store import Store
        entries = Store(cfg.data_dir).entries()
        outbox = Outbox(cfg.outbox_dir).status_by_message_id()  # what the scheduler did with queued ones
        labels = {"sent": "SENT ", "queue": "queue", "queued": "queue", "failed": "FAIL ", "cancelled": "cancl",
                  "drafted": "draft", "draft": "draft"}
        if not entries:
            print("Draftbin is empty.")
        for e in entries:
            how = labels.get(outbox.get(e.get("message_id") or "") or e.get("delivery") or "draft", "draft")
            print(f"{e.get('drafted_at', '')[:10]}  {how}  {e.get('prof_name', '')} <{e.get('prof_email', '')}>  "
                  f"{e.get('institution', '')}, {e.get('country', '')}\n                   {e.get('paper_title', '')[:100]}")
        print(f"\n{len(entries)} professor(s). Remove an entry from {cfg.data_dir / 'draftbin.json'} to allow mailing them again.")
        return 0

    if args.check:
        from coldmail.checks import run_checks
        return run_checks(cfg)

    dry_run = args.dry_run or cfg.dry_run
    problems = validate(cfg, need_mailbox=not dry_run)
    if problems:
        print("Fix these in .env first:\n  - " + "\n  - ".join(problems))
        return 2

    n = args.mails or cfg.num_mails or ask_number()
    if n <= 0:
        print("Number of emails must be at least 1.")
        return 2

    from coldmail.pipeline import Pipeline
    from coldmail.agents.mailer import MailboxError
    try:
        return Pipeline(cfg, n, dry_run).run()
    except MailboxError as err:
        print(f"Mailbox error: {err}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
