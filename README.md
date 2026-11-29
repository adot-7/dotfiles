# Fedora KDE: glass desktop

My KDE Plasma 6 setup on Fedora 43: frosted-glass panels, colours generated from the wallpaper, Adwaita-style window buttons on every app, and custom desktop widgets for calendar/tasks, coding agents, GitHub, focus sessions and music.

| Before | After |
|---|---|
| ![Before](screenshots/before.png) | ![After](screenshots/after.png) |

*(Personal details in the "after" shot are blurred.)*

> **Just want the widgets?** All five (Today, Agents, GitHub, Focus, Now Playing) are on the **[KDE Store](https://store.kde.org/u/adot-7)**. In Plasma: right-click the desktop → **Add Widgets** → **Get New Widgets** → **Download New Plasma Widgets**, then search for the name. Or download the `.plasmoid` files from the **[latest release](https://github.com/adot-7/dotfiles/releases/latest)**. [Screenshots ↓](#widgets)

## What's in here

| Piece | What it does | Where it goes |
|---|---|---|
| **Clear Glass** Plasma style | Breeze with near-transparent frosted panels and no edge line | `plasma/desktoptheme/clear-glass` |
| **Adwaita Glass** Klassy preset | Chevron buttons in soft circles, 12 px rounded corners, tiny borders so bottom corners round too | `config/klassy` |
| **Wallpaper colours** | [kde-material-you-colors](https://github.com/luisbocanegra/kde-material-you-colors) regenerates the colour scheme on wallpaper change; `theme-hook.py` re-themes Ghostty, Starship, Firefox (via Pywalfox), VS Code and Obsidian (Chrome: Settings → Appearance → Theme → QT follows it live) to match | `config/material-you`, `today-hub/theme-hook.py`, `today-hub/theme-apps.py` |
| **GNOME apps follow KDE colours** | Maps libadwaita colour names (Ptyxis, GNOME apps) onto KDE's generated `colors.css`; Dolphin is the file manager | `config/gtk-4.0/libadwaita-kde.css` |
| **Maximize with gaps** (KWin script) | Maximize and quick-tile leave a 10 px gap, so rounded corners stay visible and the top bar keeps floating; maximizing again restores. Fullscreen untouched. | `plasma/kwin-scripts/maximize-gaps` |
| **Window memory** (KWin script) | On Wayland, session-restored apps all open on the current desktop and screen; this puts each window back on its virtual desktop and screen, with its size and position (same app first, then the closest title). Meta+Ctrl+Alt+R restores the layout now, e.g. for apps that came back late or after docking. A tiny D-Bus service keeps the layout in `~/.local/state/window-memory/` and, 20 s after login, relaunches what Plasma didn't bring back: Dolphin in its folder, every Ghostty window as a plain terminal in its folder (nothing that ran in it is restarted; the shell lists the last commands run there, from atuin), other apps once each (never KDE system windows, Handy or Spectacle). Set `herdr = true` to reattach herdr sessions instead. Off switch and deny list: `~/.config/window-memory/relaunch.conf`; preview with `python3 ~/.local/share/today-hub/window-memory.py plan`. | `plasma/kwin-scripts/window-memory`, `today-hub/window-memory.py` |
| **Ghostty** | Frosted background with the title bar in the same colour and opacity, wallpaper palette, Meta+` drop-down terminal, notifications for long commands | `config/ghostty` |
| **Breeze Bold** icons | Breeze, but the top-bar status icons use GNOME's filled symbolic glyphs and macOS-style horizontal batteries, so they hold up next to a semibold clock | `today-hub/build-icons.py` |
| **Shell** | zsh without oh-my-zsh (~0.1 s startup), colourful Starship prompt, fzf, zoxide, atuin, mise, uv |
| **herdr / opencode** | herdr's `terminal` theme and opencode's `system` theme use Ghostty's colours and background; herdr resumes agents after a restart (`resume_agents_on_restore`, needs `herdr integration install claude codex opencode`) | `config/herdr`, `config/opencode` | `config/zsh`, `config/starship` |

### Desktop widgets (QML plasmoids)

All widgets use theme colours, so they follow the wallpaper. Each one is also published on its own on the [KDE Store](https://store.kde.org/u/adot-7).

- **Today**: clock in the top bar; panel with month calendar, Google Calendar agenda (private iCal link, read-only), Obsidian tasks split into **Today** and **Later** (a Today task left undone for 2 days drops to Later; finished tasks move to `Tasks Archive.md` the next day; ↑/↓ on hover moves a task; Obsidian-Tasks-style `➕ ⏳ ✅` dates), and a quick-capture box (Enter → Inbox, Ctrl+Enter → task). **Meta+N** (or Shift+Enter in the box) opens a sticky-note window for longer thoughts: pick a type (log / win / learning / idea / video idea), write, add links; Ctrl+Enter saves to the Inbox and, optionally, appends a row to a Google Sheet (`today-hub/sheet-log.gs`; rows that fail offline are retried).
- **Agents**: herdr sessions (attached / in background, open / stop, create a new session in a project folder with Claude or Codex started in it), Claude Code and Codex agents with model, context-window usage and token totals from their session logs, Claude/Codex **usage limits** for every account (e.g. two Codex logins) with reset times and spare full-reset credits (via [CodexBar](https://github.com/steipete/CodexBar)'s CLI, optional), **recent conversations** with one-click resume, and desktop notifications when an agent needs you or finishes.
- **GitHub**: streak, contribution heatmap, your open PRs with CI status, review requests (uses your `gh` login).
- **Focus**: Pomodoro timer tied to your Obsidian tasks; logs sessions to `Focus.md` and offers to tick the task. The timer state is one shared file, so a Focus widget on every screen shows the same countdown and only one of them notifies.

**Deep focus**: while a Focus session runs, Do Not Disturb is on (`focus-dnd.py` holds the inhibition) and the Agents widget saves its alerts for one summary at the break.

**Voice notes**: Meta+Shift+N (or Meta+N) opens the sticky note; dictate into it with [Handy](https://handy.computer)'s own shortcut, fix anything it got wrong, pick the type, add links, Ctrl+Enter to save.

**Widget layouts** (`desk-layout`): Plasma keeps one layout per desktop and screen resolution, so the external monitor, the docked laptop screen and the laptop on its own each have their own; only rearranging in that same setup changes it. `desk-layout save NAME` snapshots them all, `desk-layout restore NAME` puts them back (briefly restarts plasmashell, and refuses if widget-launched apps would close with it).

**Terminal helpers** (`config/zsh/today-tools.zsh`): `?? <what you want>` asks Claude Haiku for one command and puts it on your prompt to check before running (about 3 s, tool-less, nothing saved); `p [query]` fuzzy-picks a git project and opens or reattaches its herdr session.

**Phone bridge** (`phone.py`, Telegram bot, off until you add a token): alerts when an agent needs you or finishes, with the last lines of its terminal; reply to an alert (or tap Continue/Yes/No) to type into that agent through herdr; `/agents`, `/limits`; limit and free-reset reminders; alerts wait during focus sessions.

**Daily digest** (`digest.py`, 22:30 timer): commits, PRs, agent sessions, notes, focus time and finished tasks go into a private Obsidian note, plus X/LinkedIn drafts written by `claude -p` from scrubbed facts (no private repo names, ticket IDs or URLs).

Widgets watch `Tasks.md` and the timer state with `inotifywait` and refresh the moment they change, so copies on different screens stay in step.
- **Now Playing**: MPRIS card with blurred album art.

Helpers live in `today-hub/` (Python, no secrets in the repo). `./build-plasmoids.sh` bundles each widget with the helpers it needs (`contents/code/`) into `dist/<id>-<version>.plasmoid`, the same self-contained packages that are on the KDE Store; `install.sh` installs those too.

## Widgets

Install them on their own from Plasma: **Add Widgets → Get New Widgets → Download New Plasma Widgets** and search for the name ([all five on the KDE Store](https://store.kde.org/u/adot-7)), or grab the `.plasmoid` files from the [latest release](https://github.com/adot-7/dotfiles/releases/latest).

Screenshots with demo data.

![All five widgets](screenshots/widgets/overview.png)

| Today | Agents |
|---|---|
| ![Today](screenshots/widgets/today.png) | ![Agents](screenshots/widgets/agents.png) |

| GitHub | Focus | Now Playing |
|---|---|---|
| ![GitHub](screenshots/widgets/github.png) | ![Focus](screenshots/widgets/focus.png) | ![Now Playing](screenshots/widgets/nowplaying.png) |

## Install

**Only the widgets:** install them from Plasma's **Get New Widgets** ([KDE Store](https://store.kde.org/u/adot-7)) or with `kpackagetool6 -t Plasma/Applet -i <file>.plasmoid` from the [latest release](https://github.com/adot-7/dotfiles/releases/latest). Each widget's settings page takes your vault, calendar and so on.

**The whole desktop:** read `install.sh` first. It backs up anything it replaces.

```bash
# packages (Fedora): see packages.txt for the extra repos
sudo dnf install $(grep -v '^#' packages.txt | xargs)

./install.sh --dry-run   # see what goes where
./install.sh
```

Then:
1. Right-click the Today widget → Configure: your vault, tasks and inbox files, and your calendar's **private iCal address** (Focus uses the same vault). Or, as before, put them in `~/.config/today-hub/config.json` and `~/.config/today-hub/ical-url` (`chmod 600`); the settings page wins where both are set.
2. Create the helper venv: `uv venv ~/.local/share/today-hub/.venv && uv pip install --python ~/.local/share/today-hub/.venv/bin/python icalendar recurring-ical-events`
3. Install kde-material-you-colors in a venv that can see Fedora's `python3-dbus`/`python3-gobject` (`uv venv --system-site-packages`, then `uv pip install --no-deps kde-material-you-colors materialyoucolor python-magic`). Point the service file at it.
4. Optional Google Sheet log: in your sheet open Extensions → Apps Script, paste `today-hub/sheet-log.gs`, and follow the comment at its top. Enter the web app URL and token in Today's settings, or put `{"url": "<web app /exec URL>", "token": "<random string>"}` in `~/.config/today-hub/sheet.json` (`chmod 600`).
5. Right-click the desktop → **Enter Edit Mode** → **Add Widgets**. For Meta+N, right-click the Today widget → Configure → Keyboard Shortcuts.
6. Log out and back in.

## Notes and gotchas

- **Ghostty uses a KWin title bar:** with Ghostty's own header bar (`window-decoration = client`), KWin places the blur 12 px off (it ignores GTK's resize-border offset for client-decorated windows), leaving an unblurred strip on the left. With `window-decoration = server` the blur lines up exactly. See [ghostty#15379](https://github.com/ghostty-org/ghostty/discussions/15379).
- **Plasma's light/dark quick toggle** re-applies the Breeze global theme, which switches the window decoration back to Breeze. Re-apply the Klassy preset afterwards (or avoid the toggle).
- Plasma gives desktops to screens by order, not by monitor: unplug the external screen and the laptop shows the external's desktop. Its widget layout is stored per resolution (`ItemGeometries-1440x900`), so give that desktop a proper laptop layout once.
- Panels only float while no window touches them; the gaps script keeps maximized and snapped windows clear of the bar.
- Paths are written as `@HOME@` in this repo; `install.sh` fills in your home directory.

## Credits

[Klassy](https://github.com/paulmcauley/klassy) · [kde-material-you-colors](https://github.com/luisbocanegra/kde-material-you-colors) · [Ghostty](https://ghostty.org) · [Starship](https://starship.rs) · KDE Breeze · Inter & JetBrains Mono

## License

MIT. See `LICENSE`.
