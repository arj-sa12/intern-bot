"""Run report: report.md (human summary), candidates.json (every candidate and why it was kept or dropped)."""

from __future__ import annotations

import json
from pathlib import Path

from . import geo

STATUS_TEXT = {
    "drafted": "draft saved",
    "rejected": "screened out",
    "fit": "good fit, not reached",
    "no_email": "no email found",
    "duplicate": "already mailed",
    "do_not_contact": "asks not to be contacted",
    "not_professor": "not a professor (the programme needs one)",
    "writer_skipped": "no honest hook",
    "failed_checks": "failed style or fact checks",
    "mailbox_error": "mailbox error",
    "skipped": "not needed",
    "error": "error",
}


def _cell(text) -> str:
    return str(text or "").replace("|", "/").replace("\n", " ").strip()


def write_report(pipe) -> Path:
    run_dir: Path = pipe.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = pipe.dump_candidates()
    (run_dir / "candidates.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")

    lines = [f"# Cold-mail run {pipe.run_id}", ""]
    where = "local files only (dry run)" if pipe.dry_run else (
        f"IITD webmail folder '{pipe.mailer.folder}'" if pipe.mailer else "local files only")
    sent = sum(1 for c in pipe.state.drafted if c.delivery == "sent")
    queued = sum(1 for c in pipe.state.drafted if c.delivery == "queued")
    if queued:
        lines += [f"**{queued} queued** for the scheduler in `{pipe.outbox.root / 'queue'}` (one folder per country), "
                  f"{pipe.state.saved - queued - sent} saved as draft(s), of {pipe.n} wanted.", ""]
        lines += ["`python3 scheduler.py` sends each one in the professor's local send window "
                  "(`--plan` shows when). To stop one before it goes: `python3 scheduler.py --cancel EMAIL`, "
                  "or `--to-drafts EMAIL` to edit it in webmail first.", ""]
    elif sent:
        lines += [f"**{sent} sent** and {pipe.state.saved - sent} saved as draft(s) in {where}, of {pipe.n} wanted.", ""]
        lines += ["Sent emails cannot be recalled. Read them in your Sent folder and note any replies.", ""]
    else:
        lines += [f"Drafts saved: **{pipe.state.saved} of {pipe.n}**, to {where}.", ""]
        lines += ["Check every draft before sending: the paper detail, the email address (see its source), "
                  "and that it sounds like you.", ""]

    if pipe.state.drafted:
        lines += ["## Emails", "", "| # | Delivery | Professor | Institution | Country | Paper | Fit | Email (source) | Subject |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for i, c in enumerate(pipe.state.drafted, 1):
            email = c.contact.email if c.contact else ""
            src = c.contact.source if c.contact else ""
            lines.append(
                f"| {i} | {c.delivery or 'draft'} | {_cell(c.pi.name)} (h {c.pi.h_index}) | {_cell(c.pi.institution.name)} | "
                f"{_cell(geo.country_name(c.pi.country_code))} | [{_cell(c.paper.title[:80])}]({c.paper.link()}) "
                f"({c.paper.publication_date}) | {c.screen.get('fit_score')}/10 {c.screen.get('difficulty')} | "
                f"{_cell(email)} ({_cell(src)}) | {_cell(c.subject)} |")
        lines.append("")
        for i, c in enumerate(pipe.state.drafted, 1):
            lines += [f"### {i}. {c.pi.name}", "",
                      f"Why it fits: {c.screen.get('reason', '')}", "",
                      f"CV attached: {c.cv_version} version (sent as {pipe.cfg.cv_attachment_name})", "",
                      f"Email evidence: {c.contact.evidence_url if c.contact else ''}", ""]
            if c.lint_notes:
                lines += ["Style notes: " + "; ".join(c.lint_notes), ""]
            lines += ["```", f"Subject: {c.subject}", "", pipe.full_text(c).rstrip(), "```", ""]

    lines += ["## Everything considered", "", "| Outcome | Professor | Country | Paper | Note |", "|---|---|---|---|---|"]
    for r in rows:
        if r["status"] == "drafted":
            continue
        lines.append(f"| {STATUS_TEXT.get(r['status'], r['status'])} | {_cell(r['pi'])} | {_cell(r['country'])} | "
                     f"{_cell(r['paper'][:70])} | {_cell(r['note'])[:160]} |")
    lines.append("")
    stats = pipe.scout.stats
    lines += ["## Scout filters", "", ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in stats.items()), ""]
    path = run_dir / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
