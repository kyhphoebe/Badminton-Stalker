# BadmintonStalker

Discord bot that **watches** University of Toronto Recreation program pages (InnoSoft Fusion) for bookable badminton slots and posts alerts. It does **not** reserve courts automatically.

## Requirements

- Python 3.10+
- Windows: `tzdata` is listed in `requirements.txt` so `zoneinfo` uses `America/Toronto` for the sleep window (12:00 AM–7:00 AM local).

## Setup

1. Create a virtual environment and install dependencies:

   ```text
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   .venv\Scripts\python -m playwright install chromium
   ```

2. Copy `.env.example` to `.env` and set at least `DISCORD_TOKEN`, `NOTIFY_CHANNEL_ID`, and optionally `ADMIN_USER_ID`.

3. Generate a logged-in browser session (UTORid + Duo in a headed window):

   ```text
   .venv\Scripts\python auth_manager.py
   ```

   After you finish logging in, focus the **terminal** and **press Enter**; the script saves `state.json` and closes the browser. Re-run if the session expires.

4. Invite the bot with **applications.commands** and **Send Messages** (and **Mention Everyone** only if you use `@everyone` pings).

5. Run the bot:

   ```text
   .venv\Scripts\python bot.py
   ```

## Slash commands

- `/track booking_uuid label` — add or update a booking page to monitor. Use the **UUID** from `https://recreation.utoronto.ca/booking/{uuid}` or paste the **full booking URL**.
- `/watchlist` — list tracked programs.
- `/clear` — remove all trackers and stored snapshots.

## Behaviour

- The scraper tries to **expand** common Fusion UI (accordions, tabs, table rows) before reading **Reserve** / **Enroll Now** buttons, because many booking pages hide slots until you click. It cannot guarantee every custom widget is opened (e.g. a date picker you never navigate).
- Poll interval defaults to 120 seconds with ±15 seconds jitter; effective sleep is never below 60 seconds.
- No scraping during **00:00–07:00** in `TZ` (default `America/Toronto`).
- On HTTP **403** or **429**, scraping stops until you restart the bot after fixing the issue; `ADMIN_USER_ID` / `NOTIFY_CHANNEL_ID` receive an alert when possible.

## Data files

- `state.json` — Playwright storage state (session cookies).
- `badminton_stalker.db` — SQLite watchlist and last scrape snapshots (path override: `DATA_DB_PATH`).

See `agent.md` for product constraints and reference URLs.
