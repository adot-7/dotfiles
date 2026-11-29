"""App themers for theme-hook.py: Firefox (Pywalfox), VS Code and Obsidian follow the wallpaper.

Each takes the palette dict built by theme-hook.py:
  bg (terminal / title-bar colour), deep (darkest surface), alt (raised surface), fg, dim, accent,
  on_accent (text on accent), pal (16 ANSI colours, as in Ghostty), mix() and hx() helpers.
Every themer is optional: a missing app is skipped, and a failure in one never stops the others.
"""
import colorsys, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HOME = Path.home()


def atomic_write(path: Path, text: str):
    """Write only when the content changed, atomically, keeping the file's permissions."""
    path = Path(path)
    if path.exists() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    if path.exists():
        os.chmod(tmp, path.stat().st_mode & 0o777)
    os.replace(tmp, path)
    return True


def rgba(P, c, a):
    r, g, b = (max(0, min(255, round(v))) for v in c)
    return f"rgba({r}, {g}, {b}, {a})"


# ---------------------------------------------------------------- Firefox (Pywalfox)
def firefox(P):
    """Pywalfox reads pywal's colours file; write one (no pywal needed) and ask the extension to refresh."""
    hx, pal = P["hx"], P["pal"]
    colors = {f"color{i}": hx(pal[i]) for i in range(16)}
    colors["color0"] = hx(P["bg"])               # Pywalfox: color0 = background
    colors["color1"] = hx(P["accent"])           # Pywalfox picks its accent from the first colours
    colors["color2"] = hx(P["mix"](P["accent"], P["fg"], 0.25))
    colors["color15"] = hx(P["fg"])
    data = {"wallpaper": "", "alpha": "100",
            "special": {"background": hx(P["bg"]), "foreground": hx(P["fg"]), "cursor": hx(P["accent"])},
            "colors": colors}
    atomic_write(HOME / ".cache/wal/colors.json", json.dumps(data, indent=2) + "\n")
    exe = shutil.which("pywalfox") or str(HOME / ".local/bin/pywalfox")
    if Path(exe).exists():
        subprocess.run([exe, "update"], capture_output=True, timeout=10)


# ---------------------------------------------------------------- VS Code
VSCODE_SETTINGS = HOME / ".config/Code/User/settings.json"
VSCODE_BASE = "Dark Modern"                       # the wallpaper colours are scoped to this theme
VSCODE_SCOPE = "[Dark Modern][Default Dark Modern]"   # VS Code renamed the theme; match both names


def jsonc_set(text, key, value):
    """Set a top-level key in a JSONC document (comments and trailing commas allowed), keeping the rest."""
    val = json.dumps(value, indent=2).replace("\n", "\n  ")
    i, n, depth, start = 0, len(text), 0, None

    def skip_string(j):
        j += 1
        while j < n and text[j] != '"':
            j += 2 if text[j] == "\\" else 1
        return j + 1

    def skip_ws(j):
        while j < n:
            if text[j].isspace():
                j += 1
            elif text.startswith("//", j):
                j = text.find("\n", j); j = n if j < 0 else j
            elif text.startswith("/*", j):
                j = text.find("*/", j) + 2; j = n if j < 2 else j
            else:
                return j
        return j

    expect_key = False
    while i < n:
        c = text[i]
        if c == '"':
            end = skip_string(i)
            if depth == 1 and expect_key and json.loads(text[i:end]) == key:
                j = skip_ws(end)
                if j < n and text[j] == ":":
                    vs = skip_ws(j + 1)
                    ve, d = vs, 0
                    while ve < n:                      # find the end of the value
                        ch = text[ve]
                        if ch == '"':
                            ve = skip_string(ve); continue
                        if text.startswith("//", ve) or text.startswith("/*", ve):
                            ve = skip_ws(ve); continue
                        if ch in "{[":
                            d += 1
                        elif ch in "}]":
                            if d == 0:
                                break
                            d -= 1
                            if d == 0:
                                ve += 1; break
                        elif ch == "," and d == 0:
                            break
                        ve += 1
                    return text[:vs] + val + text[ve:]
            expect_key = False
            i = end; continue
        if text.startswith("//", i) or text.startswith("/*", i):
            i = skip_ws(i); continue
        if c in "{[":
            depth += 1
            if depth == 1 and c == "{" and start is None:
                start = i
            expect_key = depth == 1 and c == "{"
        elif c in "}]":
            depth -= 1
        elif c == "," and depth == 1:
            expect_key = True
        i += 1
    if start is None:
        return "{\n  " + json.dumps(key) + ": " + val + "\n}\n"
    return text[:start + 1] + "\n  " + json.dumps(key) + ": " + val + "," + text[start + 1:]


def vscode(P):
    if not VSCODE_SETTINGS.exists():
        return
    hx, mix, pal = P["hx"], P["mix"], P["pal"]
    bg, deep, alt, fg, accent, on = P["bg"], P["deep"], P["alt"], P["fg"], P["accent"], P["on_accent"]
    side = mix(bg, deep, 0.45)
    border = mix(bg, fg, 0.10)
    muted = mix(fg, bg, 0.35)
    a = lambda c, alpha: hx(c) + alpha           # hex with alpha suffix
    colors = {
        "foreground": hx(fg), "descriptionForeground": hx(muted), "focusBorder": a(accent, "99"),
        "widget.shadow": "#00000066", "sash.hoverBorder": hx(accent), "selection.background": a(accent, "55"),
        "textLink.foreground": hx(accent), "textLink.activeForeground": hx(mix(accent, fg, 0.3)),
        "titleBar.activeBackground": hx(bg), "titleBar.inactiveBackground": hx(bg),
        "titleBar.activeForeground": hx(fg), "titleBar.inactiveForeground": hx(muted), "titleBar.border": hx(bg),
        "menu.background": hx(alt), "menu.foreground": hx(fg), "menu.selectionBackground": hx(mix(alt, accent, 0.30)),
        "menu.selectionForeground": hx(fg), "menu.separatorBackground": hx(border), "menu.border": hx(border),
        "activityBar.background": hx(side), "activityBar.foreground": hx(fg), "activityBar.inactiveForeground": hx(muted),
        "activityBar.activeBorder": hx(accent), "activityBar.border": hx(side),
        "activityBarBadge.background": hx(accent), "activityBarBadge.foreground": hx(on),
        "sideBar.background": hx(side), "sideBar.foreground": hx(mix(fg, bg, 0.12)), "sideBar.border": hx(side),
        "sideBarTitle.foreground": hx(muted), "sideBarSectionHeader.background": hx(side),
        "sideBarSectionHeader.border": hx(border),
        "list.activeSelectionBackground": hx(mix(bg, accent, 0.28)), "list.activeSelectionForeground": hx(fg),
        "list.inactiveSelectionBackground": hx(mix(bg, accent, 0.14)), "list.hoverBackground": a(fg, "10"),
        "list.focusOutline": a(accent, "aa"), "list.highlightForeground": hx(accent),
        "list.dropBackground": a(accent, "33"), "tree.indentGuidesStroke": hx(mix(bg, fg, 0.18)),
        "editorGroupHeader.tabsBackground": hx(side), "editorGroupHeader.tabsBorder": hx(side),
        "editorGroup.border": hx(border), "tab.activeBackground": hx(bg), "tab.inactiveBackground": hx(side),
        "tab.activeForeground": hx(fg), "tab.inactiveForeground": hx(muted), "tab.border": hx(side),
        "tab.activeBorderTop": hx(accent), "tab.hoverBackground": hx(mix(side, fg, 0.05)),
        "tab.unfocusedActiveBorderTop": a(accent, "55"),
        "breadcrumb.background": hx(bg), "breadcrumb.foreground": hx(muted), "breadcrumb.focusForeground": hx(fg),
        "editor.background": hx(bg), "editor.foreground": hx(fg),
        "editorLineNumber.foreground": hx(mix(bg, fg, 0.28)), "editorLineNumber.activeForeground": hx(accent),
        "editorCursor.foreground": hx(accent), "editor.lineHighlightBackground": a(fg, "0b"),
        "editor.lineHighlightBorder": "#00000000",
        "editor.selectionBackground": hx(mix(bg, accent, 0.30)), "editor.inactiveSelectionBackground": hx(mix(bg, accent, 0.15)),
        "editor.selectionHighlightBackground": a(accent, "26"), "editor.wordHighlightBackground": a(accent, "1f"),
        "editor.findMatchBackground": a(pal[3], "66"), "editor.findMatchHighlightBackground": a(pal[3], "2e"),
        "editorBracketMatch.background": a(accent, "33"), "editorBracketMatch.border": a(accent, "88"),
        "editorIndentGuide.background1": hx(mix(bg, fg, 0.07)), "editorIndentGuide.activeBackground1": hx(mix(bg, fg, 0.22)),
        "editorWhitespace.foreground": hx(mix(bg, fg, 0.14)), "editorRuler.foreground": hx(mix(bg, fg, 0.08)),
        "editorGutter.background": hx(bg), "editorGutter.addedBackground": hx(pal[2]),
        "editorGutter.modifiedBackground": hx(pal[4]), "editorGutter.deletedBackground": hx(pal[1]),
        "editorError.foreground": hx(pal[1]), "editorWarning.foreground": hx(pal[3]), "editorInfo.foreground": hx(pal[4]),
        "editorWidget.background": hx(alt), "editorWidget.border": hx(border), "editorHoverWidget.background": hx(alt),
        "editorHoverWidget.border": hx(border), "editorSuggestWidget.background": hx(alt),
        "editorSuggestWidget.border": hx(border), "editorSuggestWidget.selectedBackground": hx(mix(alt, accent, 0.25)),
        "editorSuggestWidget.highlightForeground": hx(accent), "editorStickyScroll.background": hx(bg),
        "peekView.border": hx(accent), "peekViewEditor.background": hx(mix(bg, deep, 0.5)),
        "peekViewResult.background": hx(alt), "peekViewTitle.background": hx(alt),
        "minimap.background": hx(bg), "scrollbar.shadow": "#00000000",
        "scrollbarSlider.background": a(fg, "1a"), "scrollbarSlider.hoverBackground": a(fg, "2e"),
        "scrollbarSlider.activeBackground": a(accent, "66"),
        "panel.background": hx(bg), "panel.border": hx(border), "panelTitle.activeBorder": hx(accent),
        "panelTitle.activeForeground": hx(fg), "panelTitle.inactiveForeground": hx(muted),
        "statusBar.background": hx(side), "statusBar.foreground": hx(muted), "statusBar.border": hx(side),
        "statusBar.noFolderBackground": hx(side), "statusBar.debuggingBackground": hx(accent),
        "statusBar.debuggingForeground": hx(on), "statusBarItem.remoteBackground": hx(accent),
        "statusBarItem.remoteForeground": hx(on),
        "button.background": hx(accent), "button.foreground": hx(on), "button.hoverBackground": hx(mix(accent, fg, 0.2)),
        "button.secondaryBackground": hx(alt), "button.secondaryForeground": hx(fg),
        "badge.background": hx(accent), "badge.foreground": hx(on), "progressBar.background": hx(accent),
        "input.background": hx(mix(bg, deep, 0.6)), "input.border": hx(border), "input.foreground": hx(fg),
        "input.placeholderForeground": hx(mix(fg, bg, 0.5)), "inputOption.activeBorder": hx(accent),
        "inputOption.activeBackground": a(accent, "33"), "dropdown.background": hx(alt), "dropdown.border": hx(border),
        "checkbox.background": hx(alt), "checkbox.border": hx(border),
        "quickInput.background": hx(alt), "quickInputList.focusBackground": hx(mix(alt, accent, 0.28)),
        "quickInputList.focusForeground": hx(fg), "pickerGroup.foreground": hx(accent), "pickerGroup.border": hx(border),
        "notifications.background": hx(alt), "notifications.border": hx(border), "notificationCenterHeader.background": hx(alt),
        "gitDecoration.modifiedResourceForeground": hx(pal[3]), "gitDecoration.untrackedResourceForeground": hx(pal[2]),
        "gitDecoration.addedResourceForeground": hx(pal[2]), "gitDecoration.deletedResourceForeground": hx(pal[1]),
        "gitDecoration.ignoredResourceForeground": hx(mix(fg, bg, 0.55)), "gitDecoration.conflictingResourceForeground": hx(pal[5]),
        "terminal.background": hx(bg), "terminal.foreground": hx(fg), "terminalCursor.foreground": hx(accent),
        "terminal.selectionBackground": hx(mix(bg, accent, 0.35)),
    }
    names = ["Black", "Red", "Green", "Yellow", "Blue", "Magenta", "Cyan", "White"]
    for i, nm in enumerate(names):
        colors[f"terminal.ansi{nm}"] = hx(pal[i])
        colors[f"terminal.ansiBright{nm}"] = hx(pal[i + 8])

    def rule(scope, c, style=None):
        s = {"foreground": hx(c)}
        if style:
            s["fontStyle"] = style
        return {"scope": scope, "settings": s}
    punct = mix(fg, bg, 0.28)
    rules = [
        rule(["comment", "punctuation.definition.comment", "string.comment"], mix(fg, bg, 0.48), "italic"),
        rule(["keyword", "storage", "storage.type", "storage.modifier", "keyword.control"], pal[5]),
        rule(["keyword.operator", "punctuation", "meta.brace", "punctuation.separator", "punctuation.terminator"], punct),
        rule(["string", "string.quoted", "string.template", "punctuation.definition.string"], pal[2]),
        rule(["string.regexp", "constant.character.escape"], pal[6]),
        rule(["constant.numeric", "constant.language", "constant.character", "support.constant", "constant.other"], pal[3]),
        rule(["entity.name.function", "support.function", "meta.function-call entity.name.function",
              "variable.function"], pal[4]),
        rule(["entity.name.type", "entity.name.class", "support.type", "support.class", "entity.other.inherited-class",
              "entity.name.namespace", "storage.type.class"], accent),
        rule(["variable.parameter", "meta.parameter"], pal[9], "italic"),
        rule(["variable.language", "variable.language.this", "variable.language.self"], pal[1], "italic"),
        rule(["variable.other.property", "support.variable.property", "meta.object-literal.key",
              "variable.other.object.property", "entity.name.variable.field"], pal[14]),
        rule(["variable", "variable.other", "meta.definition.variable"], fg),
        rule(["entity.name.tag", "meta.tag.sgml"], pal[1]),
        rule(["entity.other.attribute-name"], pal[3], "italic"),
        rule(["meta.decorator", "entity.name.function.decorator", "punctuation.decorator"], pal[6]),
        rule(["markup.heading", "entity.name.section"], accent, "bold"),
        rule(["markup.bold"], fg, "bold"), rule(["markup.italic"], fg, "italic"),
        rule(["markup.inline.raw", "markup.fenced_code", "markup.raw"], pal[2]),
        rule(["markup.underline.link", "string.other.link"], pal[4]),
        rule(["markup.quote"], muted, "italic"), rule(["markup.list punctuation.definition.list"], accent),
        rule(["markup.inserted"], pal[2]), rule(["markup.deleted"], pal[1]), rule(["markup.changed"], pal[3]),
        rule(["invalid", "invalid.illegal"], pal[1]),
    ]
    text = VSCODE_SETTINGS.read_text()
    new = jsonc_set(text, "workbench.colorCustomizations", {VSCODE_SCOPE: colors})
    new = jsonc_set(new, "editor.tokenColorCustomizations", {VSCODE_SCOPE: {"textMateRules": rules}})
    atomic_write(VSCODE_SETTINGS, new)        # VS Code applies settings.json changes live


def vscode_adopt():
    """One-time: switch VS Code to the theme the wallpaper colours are scoped to (install.sh calls this)."""
    if VSCODE_SETTINGS.exists():
        atomic_write(VSCODE_SETTINGS, jsonc_set(VSCODE_SETTINGS.read_text(), "workbench.colorTheme", VSCODE_BASE))


# ---------------------------------------------------------------- Obsidian
SNIPPET = "wallpaper-colours"


def obsidian_vaults():
    try:
        vaults = json.loads((HOME / ".config/obsidian/obsidian.json").read_text()).get("vaults", {})
    except (OSError, ValueError):
        return []
    return [Path(v["path"]) for v in vaults.values() if v.get("path") and Path(v["path"], ".obsidian").is_dir()]


def obsidian(P):
    hx, mix, pal = P["hx"], P["mix"], P["pal"]
    bg, deep, alt, fg, accent, on = P["bg"], P["deep"], P["alt"], P["fg"], P["accent"], P["on_accent"]
    h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in accent))
    side = mix(bg, deep, 0.45)
    v = {
        "--accent-h": f"{h * 360:.0f}", "--accent-s": f"{s * 100:.0f}%", "--accent-l": f"{l * 100:.0f}%",
        "--background-primary": hx(bg), "--background-primary-alt": hx(mix(bg, fg, 0.04)),
        "--background-secondary": hx(side), "--background-secondary-alt": hx(deep),
        "--background-modifier-border": hx(mix(bg, fg, 0.10)), "--background-modifier-border-hover": hx(mix(bg, fg, 0.18)),
        "--background-modifier-border-focus": hx(accent),
        "--background-modifier-hover": rgba(P, fg, 0.06), "--background-modifier-active-hover": rgba(P, accent, 0.15),
        "--background-modifier-form-field": hx(mix(bg, deep, 0.6)),
        "--titlebar-background": hx(bg), "--titlebar-background-focused": hx(bg), "--ribbon-background": hx(side),
        "--ribbon-background-collapsed": hx(side), "--tab-container-background": hx(side),
        "--text-normal": hx(fg), "--text-muted": hx(mix(fg, bg, 0.30)), "--text-faint": hx(mix(fg, bg, 0.52)),
        "--text-accent": hx(accent), "--text-accent-hover": hx(mix(accent, fg, 0.3)), "--text-on-accent": hx(on),
        "--text-selection": rgba(P, accent, 0.30), "--text-highlight-bg": rgba(P, pal[3], 0.30),
        "--interactive-accent": hx(accent), "--interactive-accent-hover": hx(mix(accent, fg, 0.2)),
        "--h1-color": hx(accent), "--h2-color": hx(pal[4]), "--h3-color": hx(pal[6]),
        "--h4-color": hx(pal[3]), "--h5-color": hx(pal[2]), "--h6-color": hx(pal[5]),
        "--link-color": hx(pal[4]), "--link-color-hover": hx(pal[12]), "--link-external-color": hx(pal[6]),
        "--link-external-color-hover": hx(pal[14]), "--link-unresolved-color": hx(mix(pal[4], bg, 0.35)),
        "--tag-color": hx(accent), "--tag-color-hover": hx(mix(accent, fg, 0.3)),
        "--tag-background": rgba(P, accent, 0.12), "--tag-background-hover": rgba(P, accent, 0.20),
        "--blockquote-border-color": hx(accent), "--checkbox-color": hx(accent), "--checkbox-color-hover": hx(mix(accent, fg, 0.2)),
        "--checkbox-border-color": hx(mix(fg, bg, 0.45)), "--checklist-done-color": hx(mix(fg, bg, 0.45)),
        "--code-background": hx(mix(bg, deep, 0.55)), "--code-normal": hx(fg),
        "--code-comment": hx(mix(fg, bg, 0.48)), "--code-keyword": hx(pal[5]), "--code-string": hx(pal[2]),
        "--code-function": hx(pal[4]), "--code-value": hx(pal[3]), "--code-property": hx(pal[14]),
        "--code-tag": hx(pal[1]), "--code-important": hx(pal[1]), "--code-operator": hx(mix(fg, bg, 0.28)),
        "--code-punctuation": hx(mix(fg, bg, 0.28)),
        "--color-red": hx(pal[1]), "--color-green": hx(pal[2]), "--color-yellow": hx(pal[3]), "--color-blue": hx(pal[4]),
        "--color-purple": hx(pal[5]), "--color-cyan": hx(pal[6]), "--color-pink": hx(pal[13]),
        "--color-orange": hx(mix(pal[1], pal[3], 0.5)),
        "--graph-node": hx(mix(fg, bg, 0.3)), "--graph-node-focused": hx(accent), "--graph-line": hx(mix(bg, fg, 0.18)),
    }
    css = ("/* Wallpaper colours: generated by today-hub/theme-hook.py whenever the wallpaper changes.\n"
           "   Edits here are overwritten; switch it off in Settings > Appearance > CSS snippets. */\n"
           ".theme-dark {\n" + "".join(f"  {k}: {val};\n" for k, val in v.items()) + "}\n"
           ".theme-light {\n" + "".join(f"  {k}: {v[k]};\n" for k in ("--accent-h", "--accent-s", "--accent-l")) + "}\n")
    for vault in obsidian_vaults():
        cfg = vault / ".obsidian"
        atomic_write(cfg / "snippets" / f"{SNIPPET}.css", css)     # Obsidian reloads snippets live
        ap = cfg / "appearance.json"
        try:
            a = json.loads(ap.read_text()) if ap.exists() else {}
        except ValueError:
            continue
        # enable it once per vault; if you switch it off later, it stays off
        seen_file = HOME / ".local/state/today-hub/obsidian-snippet-vaults"
        seen = seen_file.read_text().splitlines() if seen_file.exists() else []
        if str(vault) in seen:
            continue
        if SNIPPET not in a.get("enabledCssSnippets", []):
            a.setdefault("enabledCssSnippets", []).append(SNIPPET)
            atomic_write(ap, json.dumps(a, indent=2))
        atomic_write(seen_file, "\n".join(seen + [str(vault)]) + "\n")


# ---------------------------------------------------------------- shell tools
def shell_tools(P):
    """fzf and lazygit get the wallpaper accent; bat, eza and yazi already use the terminal's
    (wallpaper-derived) 16 colours. New shells pick this up; lazygit on its next start."""
    hx, mix, pal = P["hx"], P["mix"], P["pal"]
    bg, fg, accent = P["bg"], P["fg"], P["accent"]
    sel, border, dim = mix(bg, accent, 0.28), mix(bg, fg, 0.22), mix(fg, bg, 0.40)
    fzf = ",".join([f"bg+:{hx(sel)}", f"fg+:{hx(fg)}", f"hl:{hx(accent)}", f"hl+:{hx(accent)}",
                    f"pointer:{hx(accent)}", f"marker:{hx(pal[2])}", f"prompt:{hx(accent)}",
                    f"spinner:{hx(accent)}", f"info:{hx(dim)}", f"header:{hx(dim)}",
                    f"border:{hx(border)}", f"separator:{hx(border)}", f"scrollbar:{hx(border)}",
                    "bg:-1", "gutter:-1"])
    atomic_write(HOME / ".config/today-hub/shell-colors.zsh",
                 "# generated by theme-hook.py from the wallpaper: do not edit\n"
                 f"export FZF_DEFAULT_OPTS='--color={fzf} --border=rounded --info=inline-right'\n"
                 "export BAT_THEME=ansi\n")
    atomic_write(HOME / ".config/lazygit/theme.yml",
                 "# generated by theme-hook.py from the wallpaper: do not edit (settings go in config.yml)\n"
                 "gui:\n  nerdFontsVersion: \"3\"\n  theme:\n"
                 f"    activeBorderColor: ['{hx(accent)}', bold]\n"
                 f"    inactiveBorderColor: ['{hx(border)}']\n"
                 f"    searchingActiveBorderColor: ['{hx(pal[3])}', bold]\n"
                 f"    optionsTextColor: ['{hx(accent)}']\n"
                 f"    selectedLineBgColor: ['{hx(sel)}']\n"
                 f"    inactiveViewSelectedLineBgColor: ['{hx(mix(bg, accent, 0.14))}']\n"
                 f"    cherryPickedCommitFgColor: ['{hx(bg)}']\n"
                 f"    cherryPickedCommitBgColor: ['{hx(pal[6])}']\n"
                 f"    markedBaseCommitFgColor: ['{hx(bg)}']\n"
                 f"    markedBaseCommitBgColor: ['{hx(pal[3])}']\n"
                 f"    unstagedChangesColor: ['{hx(pal[1])}']\n"
                 "    defaultFgColor: [default]\n")


# Chrome isn't in the list: with Google account theme sync on, a colour written here is replaced at startup.
# Chrome's own Settings > Appearance > Theme > QT follows the KDE colours live instead.
THEMERS = {"firefox": firefox, "vscode": vscode, "obsidian": obsidian, "shell": shell_tools}


def apply_all(P):
    done = []
    for name, fn in THEMERS.items():
        try:
            fn(P)
            done.append(name)
        except Exception as e:                     # one app failing never blocks the others
            print(f"theme-apps: {name}: {e.__class__.__name__}: {e}", file=sys.stderr)
    return done


if __name__ == "__main__":
    if sys.argv[1:2] == ["vscode-adopt"]:
        vscode_adopt()
