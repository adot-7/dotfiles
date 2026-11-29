# Plasma 6 widgets 1.0.0

Five desktop and panel widgets for KDE Plasma 6, packaged to install on their own: install them from Plasma's **Get New Widgets** ([KDE Store](https://store.kde.org/u/adot-7)) or download the `.plasmoid` files below. Want the whole desktop (glass theme, wallpaper colours, Ghostty, window memory, Telegram agent remote)? Clone the repo and run `./install.sh`.

![All five widgets](https://raw.githubusercontent.com/adot-7/dotfiles/main/screenshots/widgets/overview.png)

| Widget | What it does |
|---|---|
| **Today** | Panel clock that opens a day planner: month calendar, Google Calendar agenda (private iCal link), Obsidian tasks split into Today and Later, quick capture to your Inbox, and a sticky note on a global shortcut |
| **Agents** | herdr sessions plus Claude Code and Codex agents: status, context usage, usage limits (via CodexBar), recent conversations with one-click resume, and alerts when an agent needs you |
| **GitHub** | Contribution streak and heatmap, your open PRs with CI status, and review requests (uses your `gh` login) |
| **Focus** | Pomodoro timer tied to your tasks: Do Not Disturb while focusing, a session log, and one shared countdown on every screen |
| **Now Playing** | MPRIS media card with blurred album art and playback controls |

All five follow your colour scheme and accent colour.

## Install

**From Plasma:** right-click the desktop or panel → **Add Widgets** → **Get New Widgets** → **Download New Plasma Widgets**, then search for the widget's name (or browse [adot-7 on the KDE Store](https://store.kde.org/u/adot-7)).

**From this release:**

```bash
kpackagetool6 -t Plasma/Applet -i com.adot.today-1.0.0.plasmoid   # use -u to upgrade
```

Then add the widget from **Add Widgets**.

## Requirements (Fedora KDE)

- **All widgets:** Plasma 6. The helpers use the system Python 3, which Fedora ships.
- **Today calendar:** `pip install --user icalendar recurring-ical-events`. Without them the widget shows a hint.
- **GitHub:** `sudo dnf install gh`, then `gh auth login`.
- **Agents:** [herdr](https://herdr.dev) for sessions; Claude Code and/or Codex. Optional: the CodexBar CLI ([codexbar-plasma](https://github.com/Lucenx9/codexbar-plasma)) for usage limits.
- **Optional:** `sudo dnf install inotify-tools` makes the Today and Focus widgets update the instant your tasks file changes.

## Setup

- **Today:** right-click → Configure. Set your Obsidian vault folder, tasks and inbox files, your calendar's iCal address and, optionally, a Google Sheet log. Set the sticky-note shortcut under Keyboard Shortcuts.
- **Focus:** uses Today's vault and tasks file automatically, or set them in its own settings.
- **Agents:** finds herdr, CodexBar and your terminal (Ghostty, Konsole, kitty, Alacritty or WezTerm) automatically. Override them in its settings if you need to.
- Empty settings are fine: each widget shows a short hint instead of an error.

## What's new in 1.0.0

- The widgets are self-contained: each one carries its Python helper, and nothing depends on a hardcoded home folder.
- New settings pages for Today, Focus and Agents. Existing `~/.config/today-hub/config.json` setups keep working as a fallback.
- Friendly setup hints for a missing vault, calendar address, Python packages, `gh`, or herdr.
- Agents works with Ghostty, Konsole, kitty, Alacritty or WezTerm, and resumes conversations in your login shell.
- Store metadata: version, homepage and bug tracker.

## Files

- `com.adot.today-1.0.0.plasmoid`
- `com.adot.agents-1.0.0.plasmoid`
- `com.adot.github-1.0.0.plasmoid`
- `com.adot.focus-1.0.0.plasmoid`
- `com.adot.nowplaying-1.0.0.plasmoid`

MIT licensed. Report bugs at https://github.com/adot-7/dotfiles/issues
