#!/usr/bin/env bash
# Build self-contained Plasma 6 widget packages (what the KDE Store and "Get New Widgets" install).
#
# Helpers have one source of truth, today-hub/. This copies each widget from plasma/plasmoids/ to
# build/plasmoids/<id>/, puts the helpers it needs in contents/code/ (the QML finds them relative to
# itself), checks that nothing personal slipped in, and zips dist/<id>-<version>.plasmoid.
#
#   ./build-plasmoids.sh            build build/plasmoids/* and dist/*.plasmoid
#   ./build-plasmoids.sh --install  also install the built widgets into ~/.local/share/plasma/plasmoids
#                                   (restart plasmashell, or log out and in, to load new QML)
set -euo pipefail
cd "$(dirname "$0")"
INSTALL=false; [[ "${1:-}" == "--install" ]] && INSTALL=true

# helpers bundled into each widget (from today-hub/)
declare -A HELPERS=(
  [com.adot.today]="hub.py"
  [com.adot.focus]="hub.py focus-dnd.py"
  [com.adot.agents]="agents.py"
  [com.adot.github]="github.py"
  [com.adot.nowplaying]=""
)

BUILD=build/plasmoids
rm -rf "$BUILD"; mkdir -p "$BUILD" dist
for src in plasma/plasmoids/*/; do
  id=$(basename "$src")
  [[ -v "HELPERS[$id]" ]] || { echo "build-plasmoids: no helper list for $id (add it to HELPERS)" >&2; exit 1; }
  out="$BUILD/$id"
  cp -a "$src" "$out"
  rm -rf "$out/contents/code"
  if [[ -n "${HELPERS[$id]}" ]]; then
    mkdir -p "$out/contents/code"
    for h in ${HELPERS[$id]}; do install -m 755 "today-hub/$h" "$out/contents/code/$h"; done
  fi
  find "$out" \( -name __pycache__ -o -name '*.pyc' -o -name '.*.swp' \) -prune -exec rm -rf {} +

  # nothing personal in a package: no home paths, no unfilled @HOME@ placeholders
  if grep -rIl -e "$HOME" -e "/home/$(id -un)" -e "@HOME@" "$out" >/dev/null; then
    echo "build-plasmoids: personal path found in $id:" >&2
    grep -rIn -e "$HOME" -e "/home/$(id -un)" -e "@HOME@" "$out" >&2
    exit 1
  fi

  version=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["KPlugin"]["Version"])' "$out/metadata.json")
  pkg="dist/$id-$version.plasmoid"
  rm -f "$pkg"
  (cd "$out" && find . -type f | LC_ALL=C sort | zip -q -X "../../../$pkg" -@)
  printf '  %-36s %s\n' "$pkg" "$(du -h "$pkg" | cut -f1)"

  if $INSTALL; then
    dst="$HOME/.local/share/plasma/plasmoids/$id"
    rm -rf "$dst"; mkdir -p "$(dirname "$dst")"; cp -a "$out" "$dst"
  fi
done
$INSTALL && echo "Installed into ~/.local/share/plasma/plasmoids (restart plasmashell to load the new QML)."
exit 0
