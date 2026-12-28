# Internship Tracker

Checks bulge bracket, elite boutique/middle market, asset management, and
wealth management career pages hourly (40 firms; private equity was dropped;
firms on Workday take turns, about every 4 hours, to avoid being rate-limited)
for new sophomore- and junior-eligible internship postings, with equity
research roles tagged "Equity Research" on the dashboard and in alert emails, emails an alert when something new shows up, and publishes a
dashboard via GitHub Pages. Also sends a daily "markets brief" email —
an interview-prep-focused rundown of what's moving in markets and why, built
for answering the classic "walk me through the markets" interview question.

## How it works

- `scripts/check_postings.py` runs on a schedule (GitHub Actions, hourly).
- For each firm in `config/firms.json`, it loads the careers page in headless
  Chromium (via Playwright) and pulls out links whose text looks like an
  internship/program posting.
- Each candidate is classified as **open_now** (sophomore-eligible),
  **not_yet_eligible** (Summer Analyst postings for other class years, e.g. 2027),
  or **unknown**. A "2028 Summer Analyst" posting counts as open_now, since that
  is this user's own class. Classification uses
  keyword rules in `scripts/classify.py`.
- Results are diffed against `data/state.json` (committed to the repo, so
  state persists between runs). Anything new triggers an email via Resend
  and gets added to `docs/dashboard.json`, which `docs/index.html` renders.
- `config/tracked_programs.json` is a manually curated list of programs we
  know these firms run but that aren't posted yet — shown in the "Opens
  soon" section until the real posting is detected.

### Markets brief

- `scripts/market_brief.py` runs *hourly* on weekdays (GitHub Actions,
  `.github/workflows/market_brief.yml`), but only actually sends once a day:
  each run checks whether it's after market close (4pm ET) and whether
  today's brief has already been sent (tracked in
  `data/market_brief_state.json`), skipping otherwise. It runs hourly rather
  than at one fixed time because GitHub Actions noticeably delays infrequent
  scheduled workflows (a once-a-day cron here drifted 2-3.5 hours late) but
  keeps hourly ones on time within a couple minutes — so whichever hourly
  check is first to run after close is the one that sends it, bounding the
  worst-case delay to about an hour. Run manually any time from the Actions
  tab ("Markets brief" → Run workflow) to test — manual runs always send
  immediately, ignoring the after-close/already-sent gate.
- `scripts/market_data.py` pulls index/yield/commodity levels (S&P 500, Dow,
  Nasdaq, VIX, 10-year Treasury yield, crude, gold, dollar index) from
  Yahoo Finance's public chart endpoint — free, no API key.
- `scripts/market_news.py` pulls headlines from a handful of public RSS
  feeds (CNBC, MarketWatch, WSJ Markets, the Federal Reserve's own press
  releases) — also free, no key. Each headline carries its publish time so
  the brief can tell stale speculation apart from confirmed news. FOMC
  statements are expanded to the official statement text (the Fed's RSS item
  is only a title), and the Fed feed is "pinned" so recent releases can't age
  out of the window. Feed health is checked every run (feedparser silently
  returns nothing on HTTP errors): problems are logged as `WARNING source
  problem`, and the email gets a "source coverage was reduced" note.
- `scripts/brief_writer.py` sends that data to Claude (Anthropic API), which
  writes the actual brief: an interview-ready talking point, an interpreted
  (not just restated) market snapshot, a handful of stories tied to sectors
  and deal activity relevant to the firms in `config/firms.json`, and a
  "jargon of the day" explainer. This LLM step is what makes it a genuine
  explainer instead of a reformatted headline list.
- After writing, `audit_brief_html` runs a second pass that checks every
  factual claim (Fed decisions, earnings, economic data, causes of moves,
  numbers) against only the source material the writer had, and fixes or
  removes anything contradicted or unsupported; a footer in the email lists
  what it corrected. Snapshot figures are also checked deterministically
  against the fetched data. It can only check against the feeds, not the
  outside world, so it reduces errors rather than eliminating them. If the
  audit itself fails, the email is still sent but with a visible "NOT
  fact-checked" warning. Both calls use the Anthropic API (the model's
  "thinking" step adds output tokens): roughly 14 cents per brief, about $3/month.
- Add/edit tracked tickers or RSS feeds in `config/market_brief.json`.

## One-time setup

1. **Push this repo to GitHub** (public, so Actions minutes and Pages are free).
2. **Add repo secrets** (Settings → Secrets and variables → Actions):
   - `RESEND_API_KEY` — from resend.com
   - `ALERT_EMAIL` — the address to send alerts to (used for both internship
     alerts and the markets brief)
   - `ALERT_FROM_EMAIL` — optional, defaults to `onboarding@resend.dev`
   - `ANTHROPIC_API_KEY` — from console.anthropic.com, only needed for the
     markets brief
3. **Enable GitHub Pages**: Settings → Pages → Source = "GitHub Actions".
4. Push a commit (or run either workflow manually from the Actions tab) to
   trigger the first run.

## Running locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/check_postings.py
```

Open `docs/index.html` in a browser (or `python3 -m http.server -d docs`) to
view the dashboard against local data.

## Adjusting what's tracked

- Add/edit firms in `config/firms.json`.
- Add/edit "opens soon" seed programs in `config/tracked_programs.json`.
- Tune keyword matching in `scripts/classify.py` if a firm's postings are
  landing in the wrong bucket, or not being picked up at all.
- Check the "Firm check status" row on the dashboard — firms flagged
  `error` or `low_confidence` mean the scraper couldn't reliably read that
  page and the config may need adjusting (e.g. a changed URL, or a page
  that needs a different extraction approach).

## Mac checker for Workday firms

Workday rate-limits GitHub's servers, so `scripts/local_workday.py` also reads
the Workday firms from a Mac at 9:30 and 17:30 (or on the next wake), emails
anything new and pushes `data/local_reads.json`, which the hourly job merges in.

- Set up (or repair): `bash mac/setup.sh`
- Log: `~/.internship-tracker-mac/log.txt`
- Remove: `bash mac/uninstall.sh`
