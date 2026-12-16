# Cold-mail pipeline

Finds active research groups that fit your profile and drafts a personalised email to each group
leader. By default the drafts go to your IITD webmail **Drafts** folder and nothing is sent: you
review each one and press send yourself. `SEND_MODE` can also send at once, or queue the emails for
`scheduler.py`, which sends each one at a good local time for the professor (see below).

Plain Python 3.10+ standard library, plus `pypdf` (already installed here) for reading paper PDFs.

## How it works (one run)

| Agent | Job | Uses |
|---|---|---|
| scout | searches your topics in recent papers (last `PAPER_MAX_AGE_MONTHS`), picks the group leader (last or corresponding author), keeps one paper per person, applies location, seniority, institution-type and draftbin filters | OpenAlex, arXiv, Europe PMC, Crossref, Semantic Scholar |
| screener | judges each paper: fit with your profile (1 to 10), difficulty for you (easy, medium, hard), theory-heavy or not, picks an exact quote to hook on and what you could realistically contribute | Azure LLM |
| contact | finds the leader's email and homepage and accepts an address only if it matches their name | paper affiliations, ORCID, Europe PMC full text, paper PDF, their own papers, web search, homepage |
| profiler | short brief: title (Professor or Dr.), current directions, openings, any "do not contact" notice | Azure LLM + OpenAlex |
| writer | the email itself, from `../about_me.txt` + paper + brief | Azure LLM |
| editor | checks facts against the abstract and your profile, removes flattery, weak points and AI-style writing, loops until the rule checker passes | Azure LLM + `style.py` rules |
| mailer | saves the email (with your CV attached) as a draft over IMAP | imap.iitd.ac.in |

Everyone who gets a draft goes into `data/draftbin.json` and is **never drafted again**, even if
a later search finds another of their papers.

## First-time setup

1. Copy the template (`cp .env.example .env`; `.env` is git-ignored because it holds your passwords and
   keys), then fill in at least:
   - the LLM, one of three:
     - `LLM_PROVIDER=azure` with `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY` and `AZURE_OPENAI_DEPLOYMENT`
     - `LLM_PROVIDER=openai` with just `OPENAI_API_KEY` and `OPENAI_MODEL` (no URL needed)
     - **Amazon Bedrock**: fill in `BEDROCK_API_KEY` and nothing else. A key in the file is taken as a
       decision, so it wins over `LLM_PROVIDER` and you do not have to change that line. `BEDROCK_MODEL`
       defaults to `in.moonshotai.kimi-k3.1` and `BEDROCK_REGION` to `ap-south-1`; the endpoint is built
       from the region, so there is no URL to paste. To go back to Azure or OpenAI, comment the key out.

     Switch between all three any time; every set of settings can stay in the file.
   - `SENDER_EMAIL` (your IITD address) and `IMAP_USERNAME` (the one that worked in your login test)
   - Add GitHub or LinkedIn to `SIGNATURE` if you like.
2. Recommended (both free): `OPENALEX_API_KEY` (the keyless OpenAlex budget is shared by the whole
   IITD network) and `TAVILY_API_KEY` with `WEB_SEARCH_PROVIDER=tavily` (finds more emails).
3. Check everything:
   ```
   python3 run.py --check
   ```

## Everyday use

```
python3 run.py -n 3 --dry-run   # first time: drafts only go to output/runs/<run>/drafts/*.eml
python3 run.py -n 5             # real run: 5 drafts in your IITD webmail Drafts folder
python3 run.py                  # asks how many
python3 run.py --draftbin       # who has already been drafted
python3 run.py --list-countries # accepted country and continent names
```

You need the IITD network or the IITD VPN for the mailbox step. The password is asked at the
start of each run unless you set `IMAP_PASSWORD` (or export `IITD_PASS`).

After each run open `output/runs/<run>/report.md`. It lists every draft with the paper, the
fit score, **where the email address came from**, and every professor that was skipped and why.

## Draft, auto-send or schedule (`SEND_MODE` in `.env`)

- `SEND_MODE=draft` (default): every email goes to your Drafts folder and nothing is sent.
- `SEND_MODE=schedule`: finished emails wait in `data/outbox/queue/<country>/` (one bucket per
  country, each email as a readable `.eml` plus a `.json` with its time zone and priority). A
  separate program sends them, with no LLM calls. Start it in a second terminal and leave it running:
  ```
  python3 scheduler.py                    # sends each email in its slot; Ctrl+C stops it
  python3 scheduler.py --plan             # when every queued email will go out (theirs and your time)
  python3 scheduler.py --cancel EMAIL     # take one out of the queue
  python3 scheduler.py --to-drafts EMAIL  # move one to your Drafts folder to edit and send by hand
  python3 scheduler.py --once             # send what is due right now, then exit (for cron)
  ```
  How it picks the time:
  - Each email gets the professor's local **best window** from `send_times.txt` (mid-morning, after
    the inbox clean-up and before the local lunch, e.g. Germany 09:30-11:00, Spain 10:00-12:30). The
    after-lunch **second window** is used when the best one is full, already over, or outside
    `SCHEDULER_ONLINE_HOURS` (the hours your laptop is on and on the IITD network or VPN).
  - Weekends (by country), public holidays and the Christmas break are skipped. There are no Friday
    afternoons, and each email gets its own minute inside the window.
  - Higher priority (fit x `LOCATION_WEIGHTS`) goes first when `MAX_SENDS_PER_DAY` is reached. Sends are
    `SEND_DELAY_SECONDS` apart, and a new email waits `SCHEDULE_HOLD_MINUTES` before it can go out.
  - A missed slot (laptop asleep, VPN off) rolls over to the next window; nothing goes out at night
    their time. If the CV was rebuilt after queueing, the new one is attached (still `arjun_cv.pdf`).
  - An email written by another bot can carry its own window and days (the target-institutes and TIIP bots use
    Tuesday to Friday 10:00-11:00 in the professor's time) and its own account (`personal`): if one account cannot
    send, the other's emails still go out. After updating the code, restart the scheduler; the bots check that.
  - The time zone comes from the institution (region or coordinates for Canada, Australia, Russia,
    Spain's Canaries, ...). Sent copies go to your Sent folder; a refused address becomes a draft.
  - `run.py` composes even when the mailbox is unreachable in this mode: the queue does not need it.
- `SEND_MODE=send`: every email that passes all checks is sent over IITD SMTP (`smtp.iitd.ac.in:465`)
  and a copy is filed in your Sent folder. Safeguards:
  - `SEND_CONFIRM=true`: you type `SEND` at the start of each run; anything else means drafts for that run.
  - `MAX_SENDS_PER_DAY=15`: once reached, the rest of the run becomes drafts.
  - `SEND_DELAY_SECONDS=90`: randomised gap between sends.
  - If a send fails it is saved as a draft instead. If the SMTP login fails at the start, the whole run uses drafts.
- `python3 run.py --check` tests the SMTP login when send mode is on.
- Sent emails cannot be recalled. Run a few batches in draft mode first.

## Before you press send

- Read the paper's abstract and check that the detail mentioned is right.
- Check the address and its source in the report (paper PDF or ORCID are the most reliable).
- Change anything that does not sound like you.

## Useful settings in `.env`

- Location: `COUNTRIES_INCLUDED`, `CONTINENTS_INCLUDED`, `COUNTRIES_EXCLUDED`, `CONTINENTS_EXCLUDED`,
  all lowercase full names (`united kingdom`, `north america`). Inclusions combine (a country passes if
  it or its continent is listed), exclusions always win, and empty lists mean everywhere.
  India is excluded by default.
- `INSTITUTIONS_EXCLUDED`: parts of institution names, or OpenAlex ids (an id also covers everything under it), this
  bot never writes to: `purdue` (SURF emails come from `../purdue_surf`) and `I84653119`, Academia Sinica (TIIP
  emails come from `../tiip`). `INSTITUTIONS_EXCLUDED_FILES` adds every id in another bot's list: the institutes in
  `../target_institutes/institutes.txt` get that bot's emails. All bots queue into this outbox and share this draftbin.
- `PERSONAL_SENDER_EMAIL`, `PERSONAL_SMTP_PASSWORD` (and `PERSONAL_SMTP_HOST`, default Gmail): a second account the
  campaign bots can send from (`SEND_FROM=personal` in their settings.env). For Gmail use an app password.
- Level: `PI_MIN_H_INDEX` / `PI_MAX_H_INDEX` (skips students and superstar labs), `MIN_FIT_SCORE`,
  `MAX_DIFFICULTY`.
- Topics: edit `topics.txt` (`tag | query` per line). `TOPICS_PER_RUN` of them rotate per run.
- Speed and cost: `PARALLEL_WORKERS`, `SCREEN_MULTIPLIER` (papers screened per email wanted),
  `AZURE_OPENAI_DEPLOYMENT_FAST` (a cheaper model for screening and profiling).
- Memory: `SEEN_TTL_DAYS` (rejected papers are not re-screened), `NO_EMAIL_RETRY_DAYS`.
  To write to someone again, delete their entry from `data/draftbin.json`.

## Files

- `data/draftbin.json`: everyone drafted, with paper, email and its source
- `data/seen.json`: rejected papers, professors with no findable email, topic rotation
- `data/outbox/`: the scheduler's buckets: `queue/<country>/`, then `sent/`, `failed/`, `cancelled/`, `drafted/`
  (`queue/purdue_surf/`, `queue/target_institutes/` and `queue/tiip/` hold the other bots' emails; the same scheduler
  sends them. An email may carry its own send window, like Tuesday to Friday 10:00-11:00 their time, and its own
  sending account; `--plan` shows both)
- `send_times.txt`: send windows, weekends and holidays per country (the scheduler reloads it on change)
- `output/runs/<run>/`: `report.md`, `candidates.json`, `drafts/*.eml` (local copies), `pipeline.log`
- `output/scheduler.log`: everything the scheduler did

## Troubleshooting

- Azure 404: check the endpoint, the deployment name and `AZURE_OPENAI_API_VERSION`. Azure 401: the key.
- IMAP login failed: are you on the IITD network or VPN, and is `IMAP_USERNAME` right?
  SSL error: get the Entrust CA file from CSC and set `IMAP_CA_FILE`.
- "OpenAlex daily budget used up": add `OPENALEX_API_KEY` or wait until midnight UTC.
- Fewer drafts than asked: run again (it goes deeper and skips everyone already handled), add
  topics, or relax `MIN_FIT_SCORE`, `PI_MAX_H_INDEX` or the location filters.
