"""
Discord bot: slash commands for watchlist + background polling with jitter and sleep window.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from config import (
    ADMIN_USER_ID,
    DISCORD_GUILD_ID,
    DISCORD_TOKEN,
    MENTION_EVERYONE,
    NOTIFY_CHANNEL_ID,
    POLL_INTERVAL_SECONDS,
    TZ_NAME,
)
from scraper import (
    InvalidBookingIdError,
    MissingStorageStateError,
    ScraperFatalHttpError,
    booking_page_url,
    fetch_program_snapshot,
    format_slot_alert_lines,
    newly_bookable_slots,
    snapshot_bookable_keys,
    snapshot_slot_counts,
)
import storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("badminton_stalker")

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore[misc, assignment]


def _tz():
    if ZoneInfo is None:
        raise RuntimeError("Install tzdata on Windows: pip install tzdata")
    return ZoneInfo(TZ_NAME)


def _in_sleep_window(now: datetime | None = None) -> bool:
    """True during quiet hours 00:00–07:00 local (Toronto by default)."""
    tz = _tz()
    t = now or datetime.now(tz)
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    else:
        t = t.astimezone(tz)
    return 0 <= t.hour < 7


class BadmintonBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix="!", intents=discord.Intents.default())
        self.scraper_halted: bool = False
        self._poll_task: asyncio.Task | None = None
        self._poll_started: bool = False

    async def setup_hook(self) -> None:
        storage.init_db()
        await self.add_cog(WatchCog(self))

        guild = None
        if DISCORD_GUILD_ID:
            guild = discord.Object(id=int(DISCORD_GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced commands to guild %s", DISCORD_GUILD_ID)
        else:
            await self.tree.sync()
            log.info("Synced commands globally (may take up to an hour to appear)")


async def admin_alert(bot: BadmintonBot, message: str) -> None:
    """Best-effort DM or channel alert."""
    text = f"[BadmintonStalker] {message}"
    uid = ADMIN_USER_ID
    if uid:
        try:
            u = await bot.fetch_user(int(uid))
            await u.send(text[:2000])
            log.warning("Admin alert sent via DM: %s", message[:200])
            return
        except Exception as e:
            log.warning("Could not DM admin: %s", e)
    cid = NOTIFY_CHANNEL_ID
    if cid:
        ch = bot.get_channel(int(cid))
        if ch is None:
            try:
                ch = await bot.fetch_channel(int(cid))
            except Exception:
                ch = None
        if isinstance(ch, discord.abc.Messageable):
            try:
                await ch.send(text[:2000])
                return
            except Exception as e:
                log.warning("Could not post admin alert: %s", e)
    log.warning("Admin alert (no channel/user): %s", message)


async def notify_channel(bot: BadmintonBot, content: str) -> None:
    cid = NOTIFY_CHANNEL_ID
    if not cid:
        log.warning("NOTIFY_CHANNEL_ID not set; skipping: %s", content[:100])
        return
    ch = bot.get_channel(int(cid))
    if ch is None:
        ch = await bot.fetch_channel(int(cid))
    if not isinstance(ch, discord.abc.Messageable):
        return
    await ch.send(content[:2000])


def _format_open_message(
    booking_uuid: str,
    label: str,
    new_slots: list,
    page_url: str,
) -> str:
    parts: list[str] = []
    if MENTION_EVERYONE:
        parts.append("@everyone")
    parts.append(f"**Open slots** for **{label}** (`{booking_uuid}`)")
    parts.append(page_url)
    if new_slots:
        parts.append(format_slot_alert_lines(new_slots))
    return "\n".join(parts)


class WatchCog(commands.Cog):
    """Registers slash commands and starts the poll loop."""

    def __init__(self, bot: BadmintonBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        if not self.bot._poll_started:
            self.bot._poll_started = True
            self.bot._poll_task = asyncio.create_task(
                self._poll_loop(), name="badminton_poll"
            )

    async def cog_unload(self) -> None:
        t = self.bot._poll_task
        if t and not t.done():
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        await self.bot.wait_until_ready()
        log.info(
            "Poll loop started (interval base=%ss, jitter ±15s)",
            POLL_INTERVAL_SECONDS,
        )

        while not self.bot.is_closed():
            jittered = max(
                60.0, float(POLL_INTERVAL_SECONDS) + random.uniform(-15.0, 15.0)
            )

            if self.bot.scraper_halted:
                await asyncio.sleep(jittered)
                continue

            if _in_sleep_window():
                log.debug("Sleep window active; skipping scrape")
                await asyncio.sleep(jittered)
                continue

            try:
                await self._run_scrape_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Unexpected error in scrape pass")

            await asyncio.sleep(jittered)

    async def _run_scrape_pass(self) -> None:
        rows = storage.list_watches()
        if not rows:
            log.info("Scrape pass: watchlist is empty (use /track to add a program).")
            return

        for row in rows:
            if self.bot.scraper_halted:
                break
            booking_key = str(row["course_id"])
            label = str(row["label"])

            try:
                snap = await fetch_program_snapshot(booking_key)
            except InvalidBookingIdError as e:
                await admin_alert(
                    self.bot,
                    f"Invalid booking id for watchlist entry `{booking_key}` ({label}): {e}",
                )
                continue
            except MissingStorageStateError as e:
                await admin_alert(self.bot, str(e))
                self.bot.scraper_halted = True
                return
            except ScraperFatalHttpError as e:
                await admin_alert(
                    self.bot,
                    f"Scraper halted: {e}. Stop polling until resolved.",
                )
                self.bot.scraper_halted = True
                return

            prev = storage.get_snapshot(booking_key)
            storage.set_snapshot(booking_key, snap)

            cur_keys = snapshot_bookable_keys(snap)
            new_slots = newly_bookable_slots(prev, snap)

            if prev is not None and new_slots:
                url = booking_page_url(booking_key)
                msg = _format_open_message(booking_key, label, new_slots, url)
                await notify_channel(self.bot, msg)

            cnt = snapshot_slot_counts(snap)
            log.info(
                "scrape ok label=%r booking_id=%s slots_total=%s available=%s "
                "unavailable=%s other=%s unique_open=%s new_open=%s",
                label,
                booking_key,
                cnt["total"],
                cnt["available"],
                cnt["unavailable"],
                cnt["other"],
                len(cur_keys),
                len(new_slots),
            )


async def main() -> None:
    if not DISCORD_TOKEN:
        raise SystemExit("Set DISCORD_TOKEN in .env")

    bot = BadmintonBot()

    @bot.tree.command(
        name="track",
        description="Monitor a program page for open booking slots",
    )
    @app_commands.describe(
        booking_uuid=(
            "Booking page UUID or full URL https://recreation.utoronto.ca/booking/{uuid}"
        ),
        label="Short name shown in notifications (your choice)",
    )
    async def track(
        interaction: discord.Interaction,
        booking_uuid: str,
        label: str,
    ) -> None:
        try:
            booking_page_url(booking_uuid)
        except InvalidBookingIdError as e:
            await interaction.response.send_message(
                f"Invalid booking id: {e}",
                ephemeral=True,
            )
            return
        storage.add_watch(booking_uuid.strip(), label)
        await interaction.response.send_message(
            f"Now tracking booking `{booking_uuid.strip()}` ({label}).",
            ephemeral=True,
        )

    @bot.tree.command(name="watchlist", description="List monitored programs")
    async def watchlist_cmd(interaction: discord.Interaction) -> None:
        rows = storage.list_watches()
        if not rows:
            await interaction.response.send_message("Watchlist is empty.", ephemeral=True)
            return
        lines = [f"- booking `{r['course_id']}` — {r['label']}" for r in rows]
        await interaction.response.send_message(
            "**Watchlist**\n" + "\n".join(lines),
            ephemeral=True,
        )

    @bot.tree.command(name="clear", description="Remove all tracked programs")
    async def clear_cmd(interaction: discord.Interaction) -> None:
        n = storage.clear_all()
        await interaction.response.send_message(
            f"Cleared {n} tracker(s) and snapshots.",
            ephemeral=True,
        )

    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
