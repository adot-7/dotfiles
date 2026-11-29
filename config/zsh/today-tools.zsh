# Terminal helpers (sourced from ~/.zshrc)
#
#   ?? <what you want>   ask Claude Haiku for one shell command; it lands on your prompt to check/edit, never runs by itself
#   p [query]            jump to a project: fuzzy-pick a repo, then open (or reattach) its herdr session there

# ---------- ?? : natural language -> command ----------
_ask_cmd() {
  emulate -L zsh
  if (( ! $# )); then print -u2 "usage: ?? <what you want to do>"; return 1; fi
  if (( ! $+commands[claude] )); then print -u2 "?? needs the claude CLI"; return 1; fi
  local sys="You turn a request into ONE shell command for zsh on Fedora Linux (dnf, systemd, KDE Plasma, Wayland).
Current directory: ${PWD/#$HOME/~}. Reply with only the command (use && or pipes if needed): no explanation, no code fences.
If the request is destructive, still give the command; the user reviews it before running."
  local out spin='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏' i=0 tmp=$(mktemp)
  # tool-less, no MCP/settings, nothing saved: one cheap call, ~3 s
  ( cd /tmp && claude -p --model haiku --no-session-persistence --tools "" --strict-mcp-config \
      --setting-sources "" --system-prompt "$sys" "$*" >"$tmp" 2>/dev/null ) &!
  local pid=$!
  while kill -0 $pid 2>/dev/null; do
    printf '\r\e[2m%s asking Haiku…\e[0m' "${spin:$((i++ % 10)):1}"; sleep 0.08
  done
  printf '\r\e[K'
  out=$(<"$tmp"); rm -f "$tmp"
  out=${out##[[:space:]]#}; out=${out%%[[:space:]]#}
  out=${out#\`\`\`(bash|zsh|sh|)}; out=${out%\`\`\`}; out=${out##[[:space:]]#}; out=${out%%[[:space:]]#}
  out=${out#\`}; out=${out%\`}
  if [[ -z $out ]]; then print -u2 "?? got no answer (check: claude -p hi)"; return 1; fi
  print -z -- "$out"            # put it on the next prompt, ready to edit or run with Enter
}
alias '??'='noglob _ask_cmd'

# ---------- p : project jump ----------
p() {
  emulate -L zsh
  setopt extended_glob null_glob
  if (( ! $+commands[fzf] )); then print -u2 "p needs fzf"; return 1; fi
  local roots=(~/projects ~/Desktop/projects) r dirs=()
  # most-used first (zoxide), then every git repo up to 3 levels down
  if (( $+commands[zoxide] )); then
    for r in ${(f)"$(zoxide query -l 2>/dev/null)"}; do
      [[ -d $r/.git ]] && [[ $r == (${(j:|:)~roots})/* ]] && dirs+=$r
    done
  fi
  for r in $roots; do
    [[ -d $r ]] && dirs+=(${(f)"$(find $r -maxdepth 4 -name .git -prune -printf '%h\n' 2>/dev/null)"})
  done
  dirs=(${(u)dirs})
  (( ${#dirs} )) || { print -u2 "no git projects under ${roots[*]}"; return 1; }
  local pick
  pick=$(print -l -- ${dirs/#$HOME/\~} | fzf --height=50% --reverse --prompt='project › ' --query="$*" --select-1 --exit-0 \
          --preview 'd={}; d=${d/#\~/$HOME}; git -C "$d" log --oneline --color -8 2>/dev/null; echo; ls --color -A "$d" | head -30' \
          --preview-window=right,55%) || return
  pick=${pick/#\~/$HOME}
  cd -- "$pick" || return
  (( $+commands[zoxide] )) && zoxide add -- "$pick"
  if [[ -n $HERDR_PANE_ID ]] || (( ! $+commands[herdr] )); then
    return                       # already inside herdr (or no herdr): just change directory
  fi
  local name=${${pick:t}//[^A-Za-z0-9_-]/-}
  herdr --session "$name"        # attaches if it exists, otherwise starts it here
}

# ---------- keys / Ctrl+/ : every shortcut in one searchable list ----------
keys() {
  emulate -L zsh
  local f=~/.config/zsh/keys.txt
  [[ -r $f ]] || { print -u2 "no $f"; return 1; }
  if (( $+commands[fzf] )) && [[ -t 1 ]]; then
    fzf --height=60% --reverse --no-sort --prompt='shortcut › ' --query="$*" \
        --header='type to filter · Esc to close' --color='header:italic' < $f >/dev/null
  else
    grep -i -- "${*:-.}" $f
  fi
}
_keys_widget() { zle -I; keys </dev/tty; zle reset-prompt }
zle -N _keys_widget
bindkey '^_' _keys_widget          # Ctrl+/ sends ^_ in terminals

# ---------- y : yazi, and the shell follows you to wherever you quit ----------
y() {
  local tmp cwd
  tmp=$(mktemp -t yazi-cwd.XXXXXX)
  yazi "$@" --cwd-file="$tmp"
  if cwd=$(<"$tmp") && [[ -n $cwd && $cwd != $PWD ]]; then builtin cd -- "$cwd"; fi
  rm -f -- "$tmp"
}

# ---------- reopened after a restart (window memory sets WM_RESTORED) ----------
# Ghostty can't save a window's scrollback on Linux, so show what you last ran in this folder instead
# (atuin keeps all of it: Ctrl+R). Once per reopened window, not in every new tab or split.
if [[ -n $WM_RESTORED ]]; then
  () {
    local mark="${XDG_RUNTIME_DIR:-/tmp}/wm-restored-$PPID"
    [[ -e $mark ]] && return
    : > "$mark"
    print -P "%F{8}↺ reopened in %~ after a restart%f"
    if (( $+commands[atuin] )); then
      local h; h=$(atuin search --cwd "$PWD" --limit 6 --format '{relativetime} ago  {command}' 2>/dev/null)
      [[ -n $h ]] && { print -P "%F{8}last here:%f"; print -r -- "$h" | sed 's/^/  /'; print -P "%F{8}(Ctrl+R for everything)%f"; }
    fi
  }
fi
