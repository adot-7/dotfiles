# Agents

**Package:** `com.adot.agents-1.0.0.plasmoid` · **Category on store.kde.org:** Plasma 6 Widgets → Development Tools · **License:** MIT

## Short description

A desktop board for your AI coding agents: herdr sessions, Claude Code and Codex status, context usage, rate limits and one-click resume.

## Long description

Agents shows what your coding agents are doing without switching terminals.

**Features**

- **herdr sessions.** Every [herdr](https://herdr.dev) session, attached or running in the background. Open or stop one with a click, or start a new session in a project folder with Claude Code, Codex or a plain shell.
- **Agent status.** Each agent shows as working, needs you, done or idle, with its model, context-window usage and token totals read from its local session log.
- **Agents outside herdr.** Claude Code and Codex running in any other terminal show up too.
- **Usage limits.** Claude and Codex 5-hour and weekly limits for every account, with reset times and spare reset credits. This needs the CodexBar CLI and is optional; the card stays hidden without it.
- **Recent conversations.** Your latest Claude Code and Codex conversations, with a button that resumes one in your terminal.
- **Notifications.** A desktop notification when an agent needs you or finishes. During a Focus session (from the Focus widget) they are held and delivered as one summary at the break.
- Terminals open in their own systemd scope, so they survive a Plasma restart.

**Requirements**

- Plasma 6 and Python 3, which Fedora ships by default.
- [herdr](https://herdr.dev) for sessions. It is optional: agents outside herdr and recent conversations work without it.
- Claude Code and/or Codex CLI.
- A terminal: Ghostty, Konsole, kitty, Alacritty or WezTerm. By default the widget uses the first one it finds; you can choose one in the settings.
- Optional, for usage limits: the CodexBar CLI. https://github.com/Lucenx9/codexbar-plasma installs it on Linux.

## Setup

1. Install the widget from **Get New Widgets** (search for "Agents") and add it to your desktop.
2. Usually that's all. If herdr or CodexBar live somewhere unusual, or you want a specific terminal, right-click the widget → **Configure Agents…**.

## Screenshots

- `store/screenshots/agents.png`: herdr sessions, an agent outside herdr, usage limits and recent conversations. Rendered with demo data only (made-up events, tasks, sessions, PRs and a generated cover) in an isolated headless Plasma session, at 2× scale.
- `store/screenshots/overview.png`: all five widgets together.

## Links

Source: https://github.com/adot-7/dotfiles · Issues: https://github.com/adot-7/dotfiles/issues
