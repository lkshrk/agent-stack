#!/bin/sh
# Writes /out/skills/<skill> for MCP and /out/plugins/<source>.zip for the Claude marketplace, from catalog.json.
set -eu
catalog=$1 out=$2
mkdir -p "$out/skills" "$out/plugins"
jq -c '.[]' "$catalog" | while read -r entry; do
  get() { printf '%s' "$entry" | jq -r "$1"; }
  name=$(get .name) path=$(get .path) sha=$(get .sha)
  src=$(mktemp -d)
  git -C "$src" init -q
  git -C "$src" remote add origin "https://github.com/$(get .repo).git"
  git -C "$src" sparse-checkout set --no-cone "/$path/" '/LICENSE*'
  git -C "$src" fetch -q --depth 1 --filter=blob:none origin "$sha"
  git -C "$src" -c advice.detachedHead=false checkout -q "$sha"
  plugin=$(mktemp -d)
  mkdir -p "$plugin/.claude-plugin" "$plugin/skills"
  cp "$src"/LICENSE* "$plugin/"
  get '.skills[]' | while read -r skill; do
    if [ "$skill" = '*' ]; then set -- "$src/$path"/*/; else set -- "$src/$path/$skill/"; fi
    for dir in "$@"; do
      id=$(basename "$dir")
      test -f "$dir/SKILL.md"
      test ! -e "$out/skills/$id" || { echo "duplicate skill: $id" >&2; exit 1; }
      cp -R "$dir" "$out/skills/$id"
      cp -R "$dir" "$plugin/skills/$id"
    done
  done
  get '{name, description, version: (if .ref | test("^v[0-9]") then .ref[1:] else "0.0.0-" + .sha[:12] end)}' \
    > "$plugin/.claude-plugin/plugin.json"
  find "$plugin" -exec touch -d '2000-01-01 00:00:00' {} +
  (cd "$plugin" && find . -type f | LC_ALL=C sort | zip -qX "$out/plugins/$name.zip" -@)
  rm -rf "$src" "$plugin"
done
