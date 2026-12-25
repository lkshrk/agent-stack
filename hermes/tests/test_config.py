import os
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    try:
        import hermes_yaml as yaml
    except ImportError:
        yaml = None

IN_IMAGE = os.environ.get("AGENT_STACK_IN_IMAGE") == "1"
REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "config" / "hermes"
USEFUL_SKILLS = Path("/opt/useful-skills/skills")
HERMES_SKILLS = ["upgrade-flux-cluster", "upgrade-deps", "wow-help", "wow-spec"]

POLICY_KEYS = ("web.backend", "web.keyless_fallback", "web.keyless_rescue", "tools.connectors.enabled", "nous.guest",
               "agent.disabled_toolsets", "compression.threshold_tokens", "kanban.dispatch_in_gateway")

# Maps whose entries are ours, and pinned keys Hermes reads without declaring a default.
FREE_FORM_KEYS = ("custom_providers", "mcp_servers", "platform_toolsets", "model")
UNDECLARED_KEYS = {"agent.verbose", "agent.reasoning_effort", "skills.creation_nudge_interval", "terminal.lifetime_seconds",
                   "group_sessions_per_user", "code_execution.timeout", "code_execution.max_tool_calls",
                   "display.cleanup_progress"}


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def managed() -> dict:
    return load(CONFIG / "config.yaml")


class ConfigTest(unittest.TestCase):
    def setUp(self):
        if yaml is None:
            self.skipTest("needs PyYAML or hermes_yaml")

    def test_one_gateway_without_kanban_dispatch(self):
        cfg = managed()
        self.assertNotIn("multiplex_profiles", cfg.get("gateway") or {})
        self.assertEqual(cfg["kanban"], {"dispatch_in_gateway": False})

    def test_reads_only_the_chosen_useful_skills(self):
        self.assertEqual(managed()["skills"]["external_dirs"], [str(USEFUL_SKILLS / s) for s in HERMES_SKILLS])

    @unittest.skipUnless((REPO / "images").is_dir(), "needs the repository checkout")
    def test_useful_skills_pin_matches_in_both_images(self):
        pins = {(REPO / "images" / i / "Dockerfile").read_text().split("ARG USEFUL_SKILLS_VERSION=")[1].split()[0]
                for i in ("hermes", "hermes-webui")}
        self.assertEqual(len(pins), 1, pins)
        pin = pins.pop()
        self.assertRegex(pin, r"^v\d+\.\d+\.\d+@[0-9a-f]{40}$")
        self.assertNotRegex(pin, r"@0{40}$")

    def test_litellm_mcp_include_uses_litellm_tool_names(self):
        servers = managed()["mcp_servers"]
        self.assertTrue(servers["linear_read"]["tools"]["include"])
        for server, spec in servers.items():
            include = (spec.get("tools") or {}).get("include")
            if include is None or "litellm-proxy" not in spec["url"]:
                continue
            self.assertTrue(spec["url"].endswith(f"/mcp/{server}"), server)
            for name in include:
                self.assertRegex(name, rf"^{server}-[A-Za-z_]+$", server)

    @unittest.skipIf(IN_IMAGE, "the image does not contain deploy/")
    def test_linear_include_matches_the_gateway_allowlist(self):
        catalogue = load(REPO / "deploy" / "litellm" / "mcp-servers.yaml")
        allowed = catalogue["gateway"]["config"]["proxy_config"]["mcp_servers"]["linear_read"]["allowed_tools"]
        include = managed()["mcp_servers"]["linear_read"]["tools"]["include"]
        self.assertEqual(include, [f"linear_read-{tool}" for tool in allowed])

    def test_no_nous_tool_routes(self):
        cfg = managed()
        self.assertEqual(cfg["web"], {"backend": "searxng", "keyless_fallback": False, "keyless_rescue": False})
        self.assertIn("image_gen", cfg["agent"]["disabled_toolsets"])
        self.assertFalse(cfg["tools"]["connectors"]["enabled"])
        self.assertFalse(cfg["nous"]["guest"])
        self.assertNotIn("base_url", cfg["model"])

    def test_compression_fits_the_compression_model(self):
        cfg = managed()
        self.assertEqual(cfg["auxiliary"]["compression"]["model"], "anthropic/claude-haiku")
        self.assertLess(cfg["compression"]["threshold_tokens"], 200_000)

    def test_mcp_secrets_are_env_references(self):
        for server, spec in (managed().get("mcp_servers") or {}).items():
            for header, value in (spec.get("headers") or {}).items():
                self.assertRegex(value, r"^\$\{[A-Z][A-Z0-9_]*\}$", f"{server}:{header}")


@unittest.skipUnless(IN_IMAGE, "needs the Hermes image (AGENT_STACK_IN_IMAGE=1)")
class ConfigInImageTest(unittest.TestCase):
    def test_managed_config_installed(self):
        self.assertEqual(Path("/etc/hermes/config.yaml").read_bytes(), (CONFIG / "config.yaml").read_bytes())

    def test_pinned_keys_are_hermes_keys(self):
        from hermes_cli.config_defaults import DEFAULT_CONFIG

        def leaves(node, prefix=""):
            for key, value in node.items():
                path = f"{prefix}{key}"
                if path in FREE_FORM_KEYS:
                    continue
                if isinstance(value, dict) and value:
                    yield from leaves(value, f"{path}.")
                else:
                    yield path

        for path in leaves(managed()):
            if path in UNDECLARED_KEYS:
                continue
            node = DEFAULT_CONFIG
            for part in path.split("."):
                self.assertIn(part, node, f"{path}: Hermes no longer declares it; drop or rename the pin")
                node = node[part]

    def test_policy_keys_are_hermes_keys(self):
        from hermes_cli.config_defaults import DEFAULT_CONFIG

        for path in POLICY_KEYS:
            node = DEFAULT_CONFIG
            for part in path.split("."):
                self.assertIn(part, node, path)
                node = node[part]

    def test_web_search_resolves_to_searxng(self):
        import tempfile

        from hermes_cli import config as hermes_config
        from tools import web_tools

        saved = {k: os.environ.get(k) for k in ("HERMES_HOME", "SEARXNG_URL")}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config.yaml").write_text("")
            os.environ.update(HERMES_HOME=tmp, SEARXNG_URL="http://searxng.invalid:8080")
            try:
                self.assertEqual(hermes_config.load_config()["web"]["backend"], "searxng")
                web_tools._ensure_web_plugins_loaded()
                provider = web_tools._registered_web_provider("searxng")
                self.assertIsNotNone(provider)
                self.assertTrue(provider.is_available())
                self.assertEqual(web_tools._get_search_backend(), "searxng")
                self.assertFalse(web_tools._managed_web_search())
            finally:
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_useful_skills_installed_read_only(self):
        for skill in HERMES_SKILLS:
            text = (USEFUL_SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith(f"---\nname: {skill}\n"), skill)
        self.assertFalse(Path("/opt/useful-skills/.git").exists())
        for path in [USEFUL_SKILLS, *USEFUL_SKILLS.rglob("*")]:
            self.assertFalse(path.lstat().st_mode & 0o222 and not path.is_symlink(), path)

    def test_shipped_skill_resolves(self):
        import json
        import tempfile

        from agent import skill_utils
        from tools.skills_tool import skill_view

        saved = os.environ.get("HERMES_HOME")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config.yaml").write_text(yaml.safe_dump({"skills": managed()["skills"]}))
            os.environ["HERMES_HOME"] = tmp
            try:
                skill_utils._external_dirs_cache_clear()
                shipped = json.loads(skill_view("upgrade-flux-cluster"))
                self.assertTrue(shipped.get("success"), shipped)
                self.assertIn("## Repository specifics", shipped["content"])
                for name in HERMES_SKILLS:
                    self.assertTrue(json.loads(skill_view(name)).get("success"), name)
                hidden = json.loads(skill_view("mac-disk-reclaim"))
                self.assertFalse(hidden.get("success"), hidden)
            finally:
                skill_utils._external_dirs_cache_clear()
                if saved is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = saved
