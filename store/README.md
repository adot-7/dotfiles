# Publishing the widgets on the KDE Store

Five Plasma 6 widgets: **Today**, **Agents**, **GitHub**, **Focus** and **Now Playing**. Each one is a self-contained `.plasmoid` with its Python helpers inside, so people can install it from Plasma's **Get New Widgets** without these dotfiles.

The store listing text for each widget is in this folder: `today.md`, `agents.md`, `github.md`, `focus.md` and `nowplaying.md`.

## 1. Build the packages

```bash
./build-plasmoids.sh
```

This writes `dist/<id>-<version>.plasmoid`:

| Widget | File |
|---|---|
| Today | `dist/com.adot.today-1.0.0.plasmoid` |
| Agents | `dist/com.adot.agents-1.0.0.plasmoid` |
| GitHub | `dist/com.adot.github-1.0.0.plasmoid` |
| Focus | `dist/com.adot.focus-1.0.0.plasmoid` |
| Now Playing | `dist/com.adot.nowplaying-1.0.0.plasmoid` |

The build fails if a package contains your home path or an `@HOME@` placeholder. Before uploading, optionally test a package the way store users get it:

```bash
kpackagetool6 -t Plasma/Applet -u dist/com.adot.focus-1.0.0.plasmoid   # use -i if it isn't installed yet
```

## 2. Upload on store.kde.org (one product per widget)

You have to do this part yourself in the browser.

1. Sign in at https://store.kde.org with your KDE Store account (create one if you need to).
2. Open your avatar menu and choose **Add Product**.
3. Fill in the form for one widget:
   - **Category:** **Plasma 6 Widgets**. If it asks for a sub-category, use the one at the top of that widget's `.md`.
   - **Title:** the `# heading` from the widget's `.md`, for example "Today".
   - **Summary / short description:** the "Short description" section.
   - **Description:** the "Long description" plus the "Setup" section. The store's description field takes BBCode or plain text, not Markdown, so remove the `**` and backticks or convert them.
   - **License:** MIT.
   - **Link / homepage:** https://github.com/adot-7/dotfiles
   - **Tags:** for example `plasma6`, `widget`, `fedora`, plus topic tags such as `calendar`, `obsidian`, `pomodoro`, `github`, `ai`, `mpris`.
4. **Files:** upload that widget's `dist/*.plasmoid`. Leave the package type at its default (the store detects a Plasma widget). Version: `1.0.0`.
5. **Screenshots (gallery):** add 1 to 3 images per widget (see below). The first one becomes the thumbnail in Get New Widgets.
6. Save and publish. Repeat for the other four widgets.

A product shows up in Plasma's **Get New Widgets → Download New Plasma Widgets** once it is published, usually within minutes. Search for it by title to check.

## 3. Screenshots

Don't upload the full `screenshots/after.png` or `before.png`. They show private session and ticket names in the Agents widget, personal desktop folders, and someone else's album art.

Ready to use, cropped from `screenshots/after.png`:

- `store/screenshots/focus.png`: the Focus widget.
- `store/screenshots/today-calendar.png`: Today's clock and month column.

Still to capture, each with demo data only:

- **Today:** the open panel with a few made-up events and tasks.
- **Agents:** a demo herdr session in a throwaway folder, with no real project or ticket names.
- **GitHub:** the widget, ideally on a public or demo account.
- **Now Playing:** a track with your own or Creative Commons cover art.

Spectacle's **Rectangular Region** mode (Meta+Shift+Print) crops one widget neatly.

## 4. Updating later

1. Bump `"Version"` in the widget's `plasma/plasmoids/<id>/metadata.json`, for example to `1.0.1`.
2. Run `./build-plasmoids.sh`.
3. On the product page, choose **Edit** → **Files**, upload the new `.plasmoid`, and set the version. Users get the update through Discover or Get New Widgets.

## How the packages work

- **Helpers are bundled.** Each widget's QML finds its helper next to itself (`Qt.resolvedUrl("../code/hub.py")`, turned into a local path), so the widget works wherever Plasma installed it. `today-hub/` stays the only copy of the helpers in the repo, and `build-plasmoids.sh` copies them in. `install.sh` installs the same built packages.
- **Settings.** Today, Focus and Agents each have a settings page. Today and Focus send their settings to `hub.py configure`, which keeps them in `~/.config/today-hub/widgets.json` (permissions 600). This keeps the commands the widgets run short and fixed, and keeps the iCal address and Sheet token off the command line apart from that one call. When a field is empty, the widget falls back to the other widget's settings and then to `~/.config/today-hub/config.json`.
- **Plain system Python.** The widgets run helpers with `/usr/bin/python3 -I`. The calendar needs `icalendar` and `recurring-ical-events`: `hub.py` looks for them in your `pip install --user` packages and, failing that, re-runs itself with `~/.local/share/today-hub/.venv` if that venv exists. Without either, the agenda shows a one-line install hint.
