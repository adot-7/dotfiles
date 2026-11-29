# Focus

**Package:** `com.adot.focus-1.0.0.plasmoid` · **Category on store.kde.org:** Plasma 6 Widgets → Utilities · **License:** MIT

## Short description

A Pomodoro timer tied to your Obsidian tasks, with Do Not Disturb during focus and one shared countdown on every screen.

## Long description

**Features**

- **Pomodoro presets.** Choose 25/5, 50/10 or 90/15, then start, pause, reset or end a session early. A progress ring shows the time left.
- **Work on a task.** Pick an open task from your Markdown tasks file; Today tasks come first. When the session ends, the widget offers to tick the task.
- **Session log.** Finished sessions go to `Focus.md` next to your tasks file, and the header shows your focus minutes today.
- **Do Not Disturb.** Notifications are paused while a focus session runs and come back at the break.
- **One timer everywhere.** The timer state is a single shared file, so a Focus widget on every screen shows the same countdown and only one of them notifies you.
- Works with the **Today** widget (same tasks file) and the **Agents** widget, which holds agent alerts until your break.

**Requirements**

- Plasma 6 and Python 3, which Fedora ships by default.
- Optional: `inotify-tools` (`sudo dnf install inotify-tools`) for instant updates between screens.
- Optional: `python3-dbus` for Do Not Disturb. It's installed by default on Fedora KDE.

## Setup

1. Install the widget from **Get New Widgets** (search for "Focus") and add it to your desktop.
2. If you use the Today widget, you're done: Focus uses the same vault and tasks file.
3. Otherwise, right-click → **Configure Focus…** and set the vault folder and tasks file. Without a tasks file the timer still works, just with no task list.

## Screenshots

- `store/screenshots/focus.png`: a running 25/5 session on a task. Rendered with demo data only (made-up events, tasks, sessions, PRs and a generated cover) in an isolated headless Plasma session, at 2× scale.
- `store/screenshots/overview.png`: all five widgets together.

## Links

Source: https://github.com/adot-7/dotfiles · Issues: https://github.com/adot-7/dotfiles/issues
