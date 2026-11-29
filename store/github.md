# GitHub

**Package:** `com.adot.github-1.0.0.plasmoid` · **Category on store.kde.org:** Plasma 6 Widgets → Online Services · **License:** MIT

## Short description

Your GitHub at a glance: contribution streak, an 18-week heatmap, your open pull requests with CI status, and review requests.

## Long description

**Features**

- **Streak and contributions.** Your avatar, name, total contributions this year, and your current daily streak.
- **Heatmap.** The last 18 weeks of contributions, tinted with your accent colour. Hover a cell for the count on that day.
- **Your open PRs.** Each pull request shows a CI dot (passing, failing or running), and is labelled when it is a draft, approved or has changes requested. Click to open it.
- **Review requests.** Pull requests waiting for your review.
- Data is cached for 10 minutes, and there is a refresh button. The widget uses your existing `gh` login, so it stores no token of its own.

**Requirements**

- Plasma 6 and Python 3, which Fedora ships by default.
- The GitHub CLI. On Fedora run `sudo dnf install gh`, then `gh auth login` once in a terminal.

## Setup

1. Run `sudo dnf install gh && gh auth login`.
2. Install the widget from **Get New Widgets** (search for "GitHub") and add it to your desktop. There are no settings. If `gh` is missing or signed out, the widget says so.

## Screenshots

- `store/screenshots/github.png`: streak, heatmap, review requests and open PRs with CI status. Rendered with demo data only (made-up events, tasks, sessions, PRs and a generated cover) in an isolated headless Plasma session, at 2× scale.
- `store/screenshots/overview.png`: all five widgets together.

## Links

Source: https://github.com/adot-7/dotfiles · Issues: https://github.com/adot-7/dotfiles/issues
