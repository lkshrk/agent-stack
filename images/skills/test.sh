#!/usr/bin/env bash
# Starts the given image without internet access and checks the MCP skills and the Claude marketplace.
set -euo pipefail
image=$1
tmp=$(mktemp -d)
net=skills-test-$$
cleanup() { docker rm -f "$net" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
trap cleanup EXIT
docker network create --internal "$net" >/dev/null
docker run -d --name "$net" --network "$net" --read-only --cap-drop ALL -e PUBLIC_URL=https://skills.test/ "$image" >/dev/null
base=http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$net"):8080
curl -fsS --retry 20 --retry-delay 1 --retry-all-errors "$base/healthz" >/dev/null 2>&1 || { docker logs "$net"; exit 1; }

rpc() {
  local meta='{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"test","version":"1"},"io.modelcontextprotocol/clientCapabilities":{"extensions":{"io.modelcontextprotocol/skills":{}}}}'
  local name=()
  [ -z "${2:-}" ] || name=(-H "mcp-name: $2")
  curl -fsS "$base/mcp" -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
    -H 'mcp-protocol-version: 2026-07-28' -H "mcp-method: $1" "${name[@]}" \
    -d "$(jq -nc --arg m "$1" --arg uri "${2:-}" --argjson meta "$meta" \
      '{jsonrpc: "2.0", id: 1, method: $m, params: ({_meta: $meta} + if $uri == "" then {} else {uri: $uri} end)}')" \
    | sed 's/^data: //' | grep '^{'
}
rpc skills/list | jq -r '.result.skills[].uri' | sort > "$tmp/mcp"
rpc resources/read skill://upgrade-deps/SKILL.md | jq -e '.result.contents[0].text | test("name: upgrade-deps")' >/dev/null

curl -fsS "$base/marketplace.json" > "$tmp/marketplace.json"
jq -r '.plugins[] | "\(.source.sha256) \(.source.url)"' "$tmp/marketplace.json" | while read -r sha url; do
  curl -fsS "${url/https:\/\/skills.test/$base}" -o "$tmp/p.zip"
  echo "$sha  $tmp/p.zip" | sha256sum -c --quiet
  unzip -p "$tmp/p.zip" .claude-plugin/plugin.json | jq -e '.name and .version' >/dev/null
  unzip -Z1 "$tmp/p.zip" | sed -n 's|^skills/\([^/]*\)/SKILL.md$|skill://\1/SKILL.md|p'
done | sort > "$tmp/plugins"
[ -s "$tmp/mcp" ]
[ "$(curl -s -o /dev/null -w '%{http_code}' --request-target // "$base")" = 404 ]
curl -fsS "$base/healthz" >/dev/null
diff "$tmp/mcp" "$tmp/plugins"
echo "PASS: $(wc -l < "$tmp/mcp") skills over MCP and in $(jq '.plugins | length' "$tmp/marketplace.json") Claude plugins"
