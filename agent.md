# agent.md

## Context & Objective
The goal is to build a Discord bot that monitors badminton court availability at the University of Toronto (Athletic Centre and Goldring) via the `recreation.utoronto.ca` portal. 

**The Challenge:** 
1. The site is a Single Page Application (SPA) powered by InnoSoft Fusion. 
2. It requires UTORid authentication with Duo MFA.
3. Fully automated booking bots are strictly prohibited and can result in account bans. This tool must strictly be a **Watcher/Notifier**, not an automated booker.

## Technical Stack
*   **Language:** Python 3.10+
*   **Automation:** Playwright (Python)
*   **Discord API:** `discord.py`
*   **Data Persistence:** JSON or SQLite for session states and watchlists.

---

## Project Structure & Requirements

### 1. Authentication Module (`auth_manager.py`)
Because of Duo MFA, the agent must implement a "Manual Capture" flow:
*   Create a script that launches a **headed** Chromium instance.
*   Wait for the user to manually log in and complete MFA.
*   Once a successful login is detected (e.g., presence of `.user-profile-name`), export the session using `browser_context.storage_state(path="state.json")`.
*   The main scraper must load this `state.json` to bypass login screens.

### 2. Scraper Engine (`scraper.py`)
*   **Input:** A UofT `courseId` (found in the program URL).
*   **Execution:** 
    *   Use Playwright in **headless** mode (with an option to toggle for debugging).
    *   Navigate to the Program Details page.
    *   Implement logic to scan the "Schedule" table.
    *   **Logic:** Identify slots where the text "Reserve" or "Enroll Now" is present and clickable.
    *   **Stealth:** Implement random "human-like" delays between clicks/navigation and rotate User-Agents.

### 3. Discord Bot (`bot.py`)
*   Use `discord.ext.tasks` to run a background loop (default interval: 2-5 minutes).
*   **Commands (Slash Commands preferred):**
    *   `/track [course_id] [label]`: Add a specific program page to the monitoring list.
    *   `/watchlist`: List all currently monitored programs.
    *   `/clear`: Remove all trackers.
*   **Notification:** When a state change is detected (Slot goes from 'Full' to 'Reserve'), send an `@everyone` or `@user` ping with a direct link to the booking page.

---

## Stealth & Safety Constraints (CRITICAL)
To avoid detection by UofT's InnoSoft Fusion security:
1.  **No High-Frequency Polling:** The agent must not allow intervals shorter than 60 seconds.
2.  **Jitter:** Add a random variance of ±15 seconds to every poll cycle.
3.  **Active Hours:** Implement a "Sleep Mode" where the bot stops polling between 12:00 AM and 7:00 AM.
4.  **Error Handling:** If a `403 Forbidden` or `429 Too Many Requests` is encountered, the bot must immediately shut down the scraper and alert the admin.

## Implementation Steps for Agent
1.  Initialize a Python environment and install `playwright`, `discord.py`, and `python-dotenv`.
2.  Build the `auth_manager.py` to generate `state.json`.
3.  Build a prototype `scraper.py` that can parse the `recreation.utoronto.ca` HTML structure.
4.  Integrate the scraper into the `discord.py` event loop.
5.  Add a `config.yaml` or `.env` for the Discord Token and target Channel IDs.

---

### Reference Data for Agent
*   **Base URL:** `https://recreation.utoronto.ca/`
*   **Example Program URL:** `https://recreation.utoronto.ca/Program/GetProgramDetails?courseId=[ID_HERE]`
*   **Search Context:** "InnoSoft Fusion portal court booking HTML structure", "Playwright storage_state for MFA bypass".