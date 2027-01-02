# images

Built from the repository root (`docker build -f images/<name>/Dockerfile .`) and published as `ghcr.io/lkshrk/agent-stack/<name>` by `.github/workflows/images.yml`.

| Image | Contents |
| --- | --- |
| `hermes/` | Hermes with its managed configuration and profile from `config/hermes/`, git, the vault tooling and the h-cloud update tools |
| `hermes-webui/` | Hermes web UI; pins the same Hermes image as `hermes/` (checked in CI) and ships the same tools, since it runs the agent in-process |
| `skills/` | The agent skills from `catalog.json`, served over MCP at `/mcp` and as a Claude Code marketplace at `/marketplace.json` |

## Skills

`images/skills/catalog.json` is the one list of shared skills: each entry pins a repository to a commit and names the skills to take, or `*` for all. Skill names must be unique across entries. Only add repositories whose licence allows redistribution, because the image is public. Each entry becomes one Claude plugin.

`PUBLIC_URL` is the `https://` address clients download the plugins from. `images/skills/test.sh <image>` tests a built image.

## Tools

`images/hermes/install-tools` installs the tools pinned in `images/hermes/mise.toml` (`kubectl`, `flux`, `helm`, `yq`, `crane`, `flate`, `just`, `gh`, `rg`) into `/usr/local/bin`, plus `skopeo` from Debian. mise is not left on `PATH`, so a project `.mise.toml` (h-cloud pins `flate`) can't swap them.

The pod gets no Kubernetes credentials, so `kubectl`, `flux` and `helm` only work offline (rendering, `flate`); Hermes reads the cluster through the LiteLLM MCP servers.

## GitHub token

h-cloud mounts the `agent-npa` token (Secret `hermes-github-token`) at `/var/run/agent/github/token` (`GH_TOKEN_FILE`). The git credential helper `git-credential-agent` answers github.com requests from it, and the `gh` wrapper sets `GH_TOKEN` only for the `gh` process it starts, reading the file on every call.
