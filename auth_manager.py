"""
One-time manual login: opens a headed browser so you can complete UTORid + Duo MFA,
then saves Playwright storage state for headless scraping.
"""

from __future__ import annotations

import asyncio
import sys

from playwright.async_api import async_playwright

from config import BASE_URL, STORAGE_STATE_PATH


async def _press_enter_to_finish() -> None:
    """Wait for user confirmation in the terminal (reliable on Windows; DOM auto-detect may miss)."""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        None,
        lambda: input(
            "\nWhen you are fully logged in (UTORid + Duo) and you see the recreation site,\n"
            "click this terminal and press Enter to save the session and close the browser: "
        ),
    )


async def main() -> None:
    out_path = STORAGE_STATE_PATH.resolve()
    print(f"Saving session to: {out_path}")
    print(f"Opening {BASE_URL} — log in manually (including Duo). Press Ctrl+C to abort.")

    browser = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False)
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(BASE_URL, wait_until="domcontentloaded")

            await _press_enter_to_finish()

            await context.storage_state(path=str(out_path))
            print(f"Saved storage state to {out_path}")
    finally:
        if browser is not None:
            await browser.close()
            print("Browser closed.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Aborted.", file=sys.stderr)
        sys.exit(1)
