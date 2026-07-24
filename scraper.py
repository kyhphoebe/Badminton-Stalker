"""
Headless Playwright scraper for program schedule / booking buttons.
"""

from __future__ import annotations

import asyncio
import random
import re
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse, unquote

from playwright.async_api import Locator, Page, async_playwright

from config import SCRAPER_HEADLESS, STORAGE_STATE_PATH

log = logging.getLogger("badminton_stalker.scraper")

BOOKING_URL_TEMPLATE = "https://recreation.utoronto.ca/booking/{booking_id}"
_BOOKING_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class InvalidBookingIdError(ValueError):
    """Input is not a booking UUID or /booking/{uuid} URL."""


def booking_page_url(raw: str) -> str:
    """
    Build https://recreation.utoronto.ca/booking/{uuid}.

    Accepts:
    - Full booking URL (path must contain /booking/{uuid})
    - Bare UUID
    """
    s = raw.strip()

    if s.lower().startswith("http"):
        parsed = urlparse(s)
        path = unquote(parsed.path)
        if "/booking/" not in path:
            raise InvalidBookingIdError(
                "URL must include /booking/ followed by a UUID "
                "(e.g. https://recreation.utoronto.ca/booking/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)."
            )
        tail = path.split("/booking/")[-1].strip("/").split("/")[0]
        if not _BOOKING_UUID.match(tail):
            raise InvalidBookingIdError(
                "Could not read a booking UUID from the URL path after /booking/."
            )
        return BOOKING_URL_TEMPLATE.format(booking_id=tail)

    if _BOOKING_UUID.match(s):
        return BOOKING_URL_TEMPLATE.format(booking_id=s)

    raise InvalidBookingIdError(
        "Expected a booking UUID (xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx) "
        "or a full recreation.utoronto.ca/booking/... URL."
    )


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:122.0) Gecko/20100101 Firefox/122.0",
]


class ScraperFatalHttpError(RuntimeError):
    """403 or 429 from recreation.utoronto.ca — stop scraping."""

    def __init__(self, status: int, url: str | None = None) -> None:
        self.status = status
        self.url = url
        super().__init__(f"HTTP {status} from UofT recreation{f': {url}' if url else ''}")


class MissingStorageStateError(FileNotFoundError):
    """state.json missing — run auth_manager.py first."""


def _jitter_delay(min_s: float = 0.3, max_s: float = 1.2) -> float:
    return random.uniform(min_s, max_s)


async def _human_pause() -> None:
    await asyncio.sleep(_jitter_delay())


async def _install_http_guard(page: Page, fatal: list[int]) -> None:
    def on_response(response) -> None:
        u = response.url
        if "recreation.utoronto.ca" not in u:
            return
        st = response.status
        if st in (403, 429):
            fatal.append(st)

    page.on("response", on_response)


async def _post_load_settle(page: Page) -> None:
    """Extra wait + scroll so lazy SPA content and grids render."""
    await asyncio.sleep(2.0)
    for _ in range(4):
        try:
            await page.evaluate(
                "() => { window.scrollTo(0, document.body.scrollHeight); }"
            )
        except Exception:
            pass
        await asyncio.sleep(0.35)
    try:
        await page.evaluate("() => { window.scrollTo(0, 0); }")
    except Exception:
        pass
    await asyncio.sleep(0.6)


_SCHEDULE_HINT_RE = re.compile(
    r"\d{1,2}:\d{2}|reserve|enroll|full|waitlist|court|closed|available|book",
    re.I,
)


async def _fallback_harvest_visible_structure(page: Page) -> list[dict[str, Any]]:
    """
    Last resort: grab visible grid cells / rows so logs show non-zero counts when
    the booking UI exists but does not match Reserve/Enroll wording.
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def push(text: str) -> None:
        t = text.strip().replace("\r", " ")
        if len(t) < 2 or len(t) > 650:
            return
        low = t.lower()
        if low in seen:
            return
        if len(t) < 120 and any(
            x in low
            for x in (
                "skip to main",
                "keyboard_arrow",
                "share on facebook",
                "powered by fusion",
                "terms of use",
            )
        ):
            return
        # Prefer rows that look schedule-ish to reduce noise
        if not _SCHEDULE_HINT_RE.search(t):
            return
        seen.add(low)
        out.append({"row_text": t[:500], "bookable": False})

    cells = page.locator('[role="gridcell"]')
    try:
        n = min(await cells.count(), 180)
    except Exception:
        n = 0
    for i in range(n):
        el = cells.nth(i)
        try:
            if await el.is_visible():
                push(await el.inner_text())
        except Exception:
            continue

    trs = page.locator("tr")
    try:
        nt = min(await trs.count(), 120)
    except Exception:
        nt = 0
    for i in range(nt):
        el = trs.nth(i)
        try:
            if await el.is_visible():
                push(await el.inner_text())
        except Exception:
            continue

    # Booking widgets sometimes live in iframes.
    for fr in page.frames[1:]:
        try:
            fc = fr.locator('[role="gridcell"]')
            nf = min(await fc.count(), 80)
            for i in range(nf):
                el = fc.nth(i)
                if await el.is_visible():
                    push(await el.inner_text())
        except Exception:
            continue

    return out


async def _empty_snapshot_debug_line(page: Page) -> str:
    """One-line hint when parsing finds nothing (session error vs wrong page)."""
    parts: list[str] = []
    try:
        title = await page.title()
        parts.append(f"title={title!r}")
    except Exception:
        parts.append("title=?")
    try:
        u = page.url
        parts.append(f"url={u[:120]}")
    except Exception:
        pass
    try:
        n_sign = await page.get_by_role(
            "link", name=re.compile(r"sign\s*in", re.I)
        ).count()
        parts.append(f"sign_in_links={n_sign}")
    except Exception:
        pass
    try:
        body = page.locator("body")
        snippet = (await body.inner_text())[:280].replace("\n", " ").strip()
        parts.append(f"body_preview={snippet!r}")
    except Exception:
        pass
    return " ".join(parts)


# Progressive-disclosure UIs (Fusion): availability only appears after expands/clicks.
_MAX_EXPAND_ROUNDS = 14
_MAX_CLICKS_PER_EXPAND_ROUND = 28
_MAX_TAB_PANELS = 36
_MAX_ROW_EXPAND_CLICKS = 48


async def _expand_collapsible_round(page: Page) -> bool:
    """Click collapsed accordions / details. Returns True if anything was activated."""
    progressed = False

    collapsed = page.locator(
        'button[aria-expanded="false"], [role="button"][aria-expanded="false"]'
    )
    n = min(await collapsed.count(), _MAX_CLICKS_PER_EXPAND_ROUND)
    for i in range(n):
        el = collapsed.nth(i)
        try:
            if not await el.is_visible():
                continue
            await el.scroll_into_view_if_needed(timeout=3000)
            await el.click(timeout=4000)
            progressed = True
            await _human_pause()
        except Exception:
            continue

    summaries = page.locator("details:not([open]) summary")
    ns = min(await summaries.count(), _MAX_CLICKS_PER_EXPAND_ROUND)
    for i in range(ns):
        el = summaries.nth(i)
        try:
            if await el.is_visible():
                await el.scroll_into_view_if_needed(timeout=3000)
                await el.click(timeout=4000)
                progressed = True
                await _human_pause()
        except Exception:
            continue

    return progressed


async def _expand_all_collapsible(page: Page) -> None:
    for _ in range(_MAX_EXPAND_ROUNDS):
        if not await _expand_collapsible_round(page):
            break


async def _click_tab_panels_and_collect(
    page: Page,
    collector: Callable[[Page], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """Many Fusion booking pages put each court or day behind a tab."""
    merged: list[dict[str, Any]] = []
    tabs = page.get_by_role("tab")
    tc = await tabs.count()
    if tc == 0:
        return merged

    limit = min(tc, _MAX_TAB_PANELS)
    for ti in range(limit):
        tab = tabs.nth(ti)
        try:
            if not await tab.is_visible(timeout=2000):
                continue
            await tab.scroll_into_view_if_needed(timeout=3000)
            await tab.click(timeout=5000)
            await _human_pause()
            await _expand_all_collapsible(page)
            merged.extend(await collector(page))
        except Exception:
            continue

    return merged


async def _click_rows_to_reveal(
    page: Page,
    collector: Callable[[Page], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """Some grids reveal Reserve only after row/cell activation."""
    merged: list[dict[str, Any]] = []
    rows = page.locator("tbody tr, [role='row']")
    rc = min(await rows.count(), _MAX_ROW_EXPAND_CLICKS)
    for ri in range(rc):
        row = rows.nth(ri)
        try:
            if not await row.is_visible():
                continue
            await row.scroll_into_view_if_needed(timeout=2000)
            await row.click(timeout=3000)
            await _human_pause()
            merged.extend(await collector(page))
        except Exception:
            continue
    return merged


def _slot_identity_key(s: dict[str, Any]) -> str:
    """Stable id for dedupe + alerts: date + facility + timeslot + time."""
    dt = str(s.get("date_text") or "").strip()
    fid = str(s.get("facility_id") or "").strip()
    tid = str(s.get("timeslot_id") or "").strip()
    tm = str(s.get("time_interval") or s.get("row_text") or "").strip()[:120]
    parts = [p for p in (dt, fid, tid, tm) if p]
    if parts:
        return "|".join(parts)
    if tid:
        return f"ts:{tid}"
    return str(s.get("label") or s.get("row_text") or "")[:400] or repr(sorted(s.items()))


def newly_bookable_slots(
    prev: list[dict[str, Any]] | None, cur: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Slots that are bookable now but were not in the previous snapshot."""
    if not prev:
        return []
    before = snapshot_bookable_keys(prev)
    out: list[dict[str, Any]] = []
    for s in cur:
        if s.get("bookable") and _slot_identity_key(s) not in before:
            out.append(s)
    return out


def format_slot_alert_lines(slots: list[dict[str, Any]], max_lines: int = 20) -> str:
    lines: list[str] = []
    for s in slots[:max_lines]:
        dt = (s.get("date_text") or "").strip() or "?"
        court = (s.get("court_label") or "").strip() or "?"
        tm = (s.get("time_interval") or s.get("row_text") or "").strip() or "?"
        lines.append(f"- **{dt}** — {court} — *{tm}*")
    if len(slots) > max_lines:
        lines.append(f"- … and {len(slots) - max_lines} more")
    return "\n".join(lines)


async def _fusion_slot_book_now_is_real(root: Locator) -> bool:
    """True only for an actionable Book Now (avoids phantom positives)."""
    try:
        if await root.get_by_text(re.compile(r"\bunavailable\b", re.I)).count() > 0:
            vis = root.get_by_text(re.compile(r"\bunavailable\b", re.I)).first
            try:
                if await vis.is_visible():
                    return False
            except Exception:
                return False
    except Exception:
        pass

    book_now = root.locator("button.btn-primary").filter(
        has_text=re.compile(r"book\s*now", re.I)
    )
    if await book_now.count() == 0:
        return False
    b = book_now.first
    try:
        if not await b.is_visible():
            return False
        if not await b.is_enabled():
            return False
        if await b.get_attribute("disabled") is not None:
            return False
        ad = await b.get_attribute("aria-disabled")
        if ad and str(ad).lower() in ("true", "1"):
            return False
        cl = (await b.get_attribute("class")) or ""
        if re.search(r"\bdisabled\b", cl, re.I):
            return False
    except Exception:
        return False
    return True


_MAX_DATE_BUTTONS = 21
_MAX_FACILITY_TABS = 48


async def _scan_dates_facilities_and_slots(page: Page) -> list[dict[str, Any]]:
    """
    Fusion layout: pick each calendar date, then each court/facility tab,
    then read .booking-slot-item rows under that combination.
    """
    date_btns = page.locator("button.single-date-select-button")
    try:
        n_dates = await date_btns.count()
    except Exception:
        n_dates = 0

    if n_dates == 0:
        return []

    collected: list[dict[str, Any]] = []
    limit_d = min(n_dates, _MAX_DATE_BUTTONS)

    for di in range(limit_d):
        btn = date_btns.nth(di)
        try:
            await btn.scroll_into_view_if_needed(timeout=4000)
            await btn.click(timeout=6000)
            await asyncio.sleep(0.55)
            await _human_pause()
        except Exception:
            continue

        date_text = ""
        try:
            date_text = (await btn.get_attribute("data-date-text")) or ""
        except Exception:
            pass
        if not date_text:
            try:
                date_text = (await btn.inner_text()).strip().replace("\n", " ")[:80]
            except Exception:
                date_text = ""

        court_tabs = page.locator('button[role="tab"][data-facility-id]')
        try:
            nc = await court_tabs.count()
        except Exception:
            nc = 0

        limit_c = min(nc, _MAX_FACILITY_TABS)
        for ci in range(limit_c):
            tab = court_tabs.nth(ci)
            try:
                fid = (await tab.get_attribute("data-facility-id")) or ""
                await tab.scroll_into_view_if_needed(timeout=4000)
                await tab.click(timeout=6000)
                await asyncio.sleep(0.5)
                await _human_pause()
            except Exception:
                continue

            court_label = ""
            try:
                court_label = (await tab.inner_text()).strip().replace("\n", " ")[:160]
            except Exception:
                court_label = fid

            ctx = {
                "date_text": date_text,
                "facility_id": fid,
                "court_label": court_label,
            }
            collected.extend(
                await _collect_fusion_booking_slots(page, context=ctx)
            )

    return collected


def _dedupe_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for s in slots:
        key = _slot_identity_key(s)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


async def _collect_fusion_booking_slots(
    page: Page,
    context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    UofT Fusion court booking: each .booking-slot-item has an enabled 'Book Now'
    when open, or 'Unavailable' when not. Prefer data-timeslot-id for stable diffs.
    """
    ctx = context or {}
    out: list[dict[str, Any]] = []
    items = page.locator(".booking-slot-item")
    try:
        n = min(await items.count(), 400)
    except Exception:
        return out

    for i in range(n):
        root = items.nth(i)
        try:
            if not await root.is_visible():
                continue
        except Exception:
            continue

        timeslot_id = ""
        slot_text = ""
        try:
            pbtn = root.locator("button.btn-primary")
            if await pbtn.count() > 0:
                b0 = pbtn.first
                timeslot_id = (await b0.get_attribute("data-timeslot-id")) or ""
                slot_text = (await b0.get_attribute("data-slot-text")) or ""
        except Exception:
            pass

        time_heading = ""
        try:
            if await root.locator("strong").count() > 0:
                time_heading = (await root.locator("strong").first.inner_text()).strip()
        except Exception:
            pass

        time_interval = " | ".join(x for x in (slot_text, time_heading) if x).strip()
        row_label = time_interval
        if not row_label:
            try:
                row_label = (await root.inner_text()).strip()[:400]
            except Exception:
                row_label = ""

        bookable = await _fusion_slot_book_now_is_real(root)

        if not timeslot_id:
            try:
                sn = await root.get_attribute("data-slot-number")
                if sn:
                    timeslot_id = f"{sn}|{slot_text or time_heading}"
            except Exception:
                pass

        out.append(
            {
                "timeslot_id": timeslot_id or None,
                "date_text": ctx.get("date_text"),
                "facility_id": ctx.get("facility_id"),
                "court_label": ctx.get("court_label"),
                "time_interval": time_interval[:200] if time_interval else None,
                "row_text": row_label[:500],
                "label": "Book Now" if bookable else "Unavailable",
                "bookable": bookable,
            }
        )

    return out


async def _collect_visible_slots(page: Page) -> list[dict[str, Any]]:
    """Scan the current DOM for Reserve / Enroll Now (after any expands)."""
    fusion = await _collect_fusion_booking_slots(page)
    await _human_pause()

    # Prefer schedule tab/section if present
    for role in ("tab", "button", "link"):
        for name in ("Schedule", "Schedules", "Book"):
            try:
                loc = page.get_by_role(role, name=name, exact=False)
                if await loc.count() > 0:
                    first = loc.first
                    if await first.is_visible(timeout=2000):
                        await first.click()
                        await _human_pause()
                        break
            except Exception:
                continue

    slots: list[dict[str, Any]] = []
    action_re = re.compile(
        r"Reserve|Enroll\s*Now|Book\s*Now|Book\s+Time|Select(\s+Time|\s+a\s+Time)?|"
        r"Register|Add\s+to\s+Cart|Choose\s+a\s+Time",
        re.I,
    )

    # Prefer controls inside slot cards only (avoids stray "Book" buttons on the page)
    if await page.locator(".booking-slot-item").count() > 0:
        scope = page.locator(".booking-slot-item")
    else:
        scope = page

    # Primary: visible enabled booking-like controls
    candidates = scope.locator("a, button").filter(has_text=action_re)
    n = await candidates.count()
    for i in range(min(n, 80)):
        el = candidates.nth(i)
        try:
            if await el.is_visible() and await el.is_enabled():
                txt = (await el.inner_text()).strip()
                slots.append({"label": txt, "bookable": True})
        except Exception:
            continue

    if slots:
        return _dedupe_slots(fusion + slots)

    # Fallback: table rows mentioning booking status
    tables = page.locator("table")
    n_tables = await tables.count()
    for ti in range(n_tables):
        table = tables.nth(ti)
        rows = table.locator("tr")
        rc = await rows.count()
        for ri in range(rc):
            row = rows.nth(ri)
            try:
                text = (await row.inner_text()).strip()
            except Exception:
                continue
            if not text:
                continue
            low = text.lower()
            looks_like_schedule = _SCHEDULE_HINT_RE.search(text) is not None
            has_action_text = any(
                x in low for x in ("reserve", "enroll now", "enrol now")
            )
            if not looks_like_schedule and not has_action_text:
                continue
            ctrl = row.locator("a, button").filter(has_text=action_re)
            bookable = False
            if await ctrl.count() > 0:
                b = ctrl.first
                try:
                    bookable = await b.is_visible() and await b.is_enabled()
                except Exception:
                    bookable = False
            slots.append({"row_text": text[:500], "bookable": bookable})

    return _dedupe_slots(fusion + slots)


async def _extract_schedule_snapshot(page: Page) -> list[dict[str, Any]]:
    """
    Parse schedule / booking UI. Expands common progressive-disclosure patterns
    (accordions, tabs, row clicks) so hidden Reserve buttons are included.
    """
    try:
        n_cal = await page.locator("button.single-date-select-button").count()
    except Exception:
        n_cal = 0

    # Calendar + facility tabs: scan every date and court (Fusion badminton booking)
    if n_cal > 0:
        return _dedupe_slots(await _scan_dates_facilities_and_slots(page))

    merged: list[dict[str, Any]] = []

    await _expand_all_collapsible(page)
    merged.extend(await _collect_visible_slots(page))
    merged.extend(
        await _click_tab_panels_and_collect(page, _collect_visible_slots)
    )
    merged.extend(await _click_rows_to_reveal(page, _collect_visible_slots))

    # Second full expand after interactions (lazy-loaded slots)
    await _expand_all_collapsible(page)
    merged.extend(await _collect_visible_slots(page))

    merged = _dedupe_slots(merged)
    if not merged:
        merged = await _fallback_harvest_visible_structure(page)

    return _dedupe_slots(merged)


def snapshot_bookable_keys(snapshot: list[dict[str, Any]]) -> set[str]:
    """Stable keys for diffing open slots."""
    keys: set[str] = set()
    for item in snapshot:
        if item.get("bookable"):
            keys.add(_slot_identity_key(item))
    return keys


def snapshot_slot_counts(snapshot: list[dict[str, Any]]) -> dict[str, int]:
    """
    Per-scrape summary for logging: how many slot rows we parsed, and how many
    look bookable (Reserve / Enroll) vs not.
    """
    total = len(snapshot)
    available = sum(1 for s in snapshot if s.get("bookable") is True)
    unavailable = sum(1 for s in snapshot if s.get("bookable") is False)
    other = total - available - unavailable  # missing `bookable` (unusual)
    return {
        "total": total,
        "available": available,
        "unavailable": unavailable,
        "other": other,
    }


async def fetch_program_snapshot(track_key: str) -> list[dict[str, Any]]:
    """
    Load a program or booking page and return a list of slot/action dicts.
    `track_key` is the booking UUID or URL stored from `/track`.
    Raises ScraperFatalHttpError on 403/429, MissingStorageStateError if no state file.
    """
    path = STORAGE_STATE_PATH
    if not path.is_file():
        raise MissingStorageStateError(
            f"Missing {path}. Run: python auth_manager.py"
        )

    fatal_status: list[int] = []

    async with async_playwright() as p:
        ua = random.choice(USER_AGENTS)
        browser = await p.chromium.launch(headless=SCRAPER_HEADLESS)
        context = await browser.new_context(
            user_agent=ua,
            storage_state=str(path.resolve()),
        )
        page = await context.new_page()
        await _install_http_guard(page, fatal_status)

        url = booking_page_url(track_key)
        await _human_pause()
        # "networkidle" often never fires on long-polling SPAs; domcontentloaded + settle is more reliable.
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=90_000)

        if resp is not None:
            st = resp.status
            if st in (403, 429):
                await browser.close()
                raise ScraperFatalHttpError(st, url)

        await asyncio.sleep(_jitter_delay(0.5, 2.0))

        # React/Vue may hydrate after networkidle
        try:
            await page.wait_for_load_state("domcontentloaded")
        except Exception:
            pass
        try:
            await page.wait_for_load_state("load", timeout=45_000)
        except Exception:
            pass

        await _post_load_settle(page)

        if fatal_status:
            last = fatal_status[-1]
            await browser.close()
            raise ScraperFatalHttpError(last, url)

        snapshot = await _extract_schedule_snapshot(page)
        if not snapshot:
            log.warning(
                "No schedule rows or booking buttons found. %s "
                "Try SCRAPER_HEADLESS=false, re-run auth_manager.py if you see a login page, "
                "or confirm the /track URL opens the booking UI when logged in.",
                await _empty_snapshot_debug_line(page),
            )
        await browser.close()

    if fatal_status:
        raise ScraperFatalHttpError(fatal_status[-1], url)

    return snapshot


