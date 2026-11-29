# Today

**Package:** `com.adot.today-1.0.0.plasmoid` · **Category on store.kde.org:** Plasma 6 Widgets → Date and Time · **License:** MIT

## Short description

A clock for your panel that opens a day planner: month calendar, your Google Calendar agenda, Obsidian tasks and quick capture.

## Long description

Today replaces the panel clock with a date, time and battery readout. Click it to open one glassy panel with your whole day.

**Features**

- **Clock and month calendar.** A large clock, the date, and a month grid with dots on days that have events. Click a day to see its agenda.
- **Google Calendar agenda.** Upcoming events from your calendar's private iCal address (read-only, nothing to sign in to). Any iCal feed or local `.ics` file works too.
- **Obsidian tasks.** Tasks live in a plain Markdown file in your vault, split into **Today** and **Later**. Tick them in the widget or in Obsidian; both edit the same file and the widget updates the moment it changes. A Today task left undone for two days moves to Later. Done tasks move to `Tasks Archive.md` the next day. Hover a task to move it up or down. Uses Obsidian-Tasks-style dates (`➕ ⏳ ✅`).
- **Quick capture.** Type a thought and press Enter to add a timestamped line to your Inbox note, or Ctrl+Enter to make it a task.
- **Sticky note.** Set a global shortcut (Meta+N works well) to open a small note window for longer thoughts. Pick a type (log, win, learning, idea, video idea), write, add links, and press Ctrl+Enter to save it to the Inbox.
- **Optional Google Sheet log.** Notes can also add a row to a Google Sheet through a small Apps Script web app. Rows that fail offline are retried.
- Follows your colour scheme and accent colour, so it re-themes with the desktop.

**Requirements**

- Plasma 6.
- Python 3, which Fedora ships by default.
- For the calendar: `pip install --user icalendar recurring-ical-events`. On Fedora you can also run `sudo dnf install python3-icalendar` and then `pip install --user recurring-ical-events`. Without these packages the widget shows a one-line hint and everything else keeps working.
- Optional: `inotify-tools` (`sudo dnf install inotify-tools`) for instant refresh when the tasks file changes. Without it the widget re-reads the file every minute.
- An Obsidian vault is optional too. Tasks and Inbox are plain Markdown files, so any folder works.

## Setup

1. Install the widget: right-click the panel or desktop → **Add Widgets** → **Get New Widgets** → **Download New Plasma Widgets** → search for "Today".
2. Add **Today** to your panel. It works best in place of the Digital Clock.
3. Right-click it → **Configure Today…**:
   - **Vault folder:** your Obsidian vault (or any folder).
   - **Tasks file / Inbox file:** paths inside the vault. They default to `Tasks.md` and `Inbox.md` and are created on first use.
   - **iCal URL or file:** in Google Calendar, open Settings → your calendar → **Integrate calendar** → **Secret address in iCal format**. The address is stored in `~/.config/today-hub/widgets.json` with permissions 600.
   - **Google Sheet (optional):** see `today-hub/sheet-log.gs` in the GitHub repo for the Apps Script and the steps.
4. For the sticky note, open **Keyboard Shortcuts** in the same dialog and set a shortcut such as Meta+N.

Empty settings are fine: the widget shows a hint where something still needs setting up.

## Screenshots

- `store/screenshots/today.png`: clock, month calendar, agenda, Today/Later tasks and the capture box. Rendered with demo data only (made-up events, tasks, sessions, PRs and a generated cover) in an isolated headless Plasma session, at 2× scale.
- `store/screenshots/overview.png`: all five widgets together.

## Links

Source: https://github.com/adot-7/dotfiles · Issues: https://github.com/adot-7/dotfiles/issues
