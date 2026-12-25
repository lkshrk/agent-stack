"""Check the LiteLLM MCP server catalogue and skills seed list that h-cloud deploys."""

import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest

import yaml

try:
    from litellm.repositories.plugin_publication import PluginPublicationError, resolve_plugin_version
except ImportError:
    resolve_plugin_version = None

LITELLM = Path(__file__).resolve().parents[1] / "litellm"
CREDENTIAL_KEYS = {"auth_value", "client_id", "client_secret", "api_key", "token"}
SHA = re.compile(r"^[0-9a-f]{40}$")


def load_guard():
    spec = importlib.util.spec_from_file_location("linear_app_guard", LITELLM / "linear_app_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard


class McpServersTest(unittest.TestCase):
    def setUp(self):
        self.document = yaml.safe_load((LITELLM / "mcp-servers.yaml").read_text())
        self.values = self.document["gateway"]["config"]

    def test_only_mcp_keys_are_merged_into_the_release(self):
        self.assertEqual(set(self.document), {"gateway"})
        self.assertEqual(set(self.document["gateway"]), {"config"})
        self.assertEqual(set(self.values), {"proxy_config"})
        self.assertEqual(set(self.values["proxy_config"]), {"mcp_servers", "litellm_settings"})
        self.assertEqual(set(self.values["proxy_config"]["litellm_settings"]), {"mcp_aliases"})

    def test_credentials_are_environment_references(self):
        for name, server in self.values["proxy_config"]["mcp_servers"].items():
            for key in CREDENTIAL_KEYS & set(server):
                with self.subTest(server=name, key=key):
                    self.assertRegex(server[key], r"^os\.environ/[A-Z0-9_]+$")

    def test_servers_have_url_and_transport(self):
        for name, server in self.values["proxy_config"]["mcp_servers"].items():
            with self.subTest(server=name):
                self.assertTrue(server["url"].startswith(("https://", "http://")))
                self.assertIn(server["transport"], ("http", "sse"))

    def test_only_the_linear_app_server_lists_its_guard(self):
        servers = self.values["proxy_config"]["mcp_servers"]
        listed = {name: server["guardrails"] for name, server in servers.items() if "guardrails" in server}
        self.assertEqual(listed, {"linear_app": ["linear-app-guard"]})

    def test_guard_shows_every_tool_the_linear_app_server_allows(self):
        guard = load_guard()
        for tool in self.values["proxy_config"]["mcp_servers"]["linear_app"]["allowed_tools"]:
            with self.subTest(tool=tool):
                self.assertIsNone(asyncio.run(guard.decide(tool, {}, None, None)))

    def test_linear_read_lists_only_reads_that_need_no_guard(self):
        servers = self.values["proxy_config"]["mcp_servers"]
        unguarded = set(servers["linear_read"]["allowed_tools"])
        extra = set(servers["linear_app"]["allowed_tools"]) - unguarded
        guard = load_guard()
        for tool in unguarded:
            for args in (
                {"personal": True},
                {"view": {"type": "MyActivity"}},
                {"select": {"memories": True}},
                {"entities": [{"type": "Notification", "id": "x"}]},
            ):
                with self.subTest(tool=tool, args=args):
                    self.assertIsNone(asyncio.run(guard.decide(tool, args, None, None)), "needs the guard linear_read lacks")
        self.assertLessEqual(unguarded, set(servers["linear_app"]["allowed_tools"]))
        self.assertEqual(
            extra,
            {
                "save_issue",
                "save_comment",
                "prepare_file_upload",
                "CreateIssue",
                "UpdateIssue",
                "PostComment",
                "PrepareFileUpload",
                "RetrieveEntities",
            }
            | guard.LIST_TOOLS,
        )

    def test_aliases_point_at_servers(self):
        servers = self.values["proxy_config"]["mcp_servers"]
        for alias, target in self.values["proxy_config"]["litellm_settings"]["mcp_aliases"].items():
            with self.subTest(alias=alias):
                self.assertIn(target, servers)


class SkillsSeedTest(unittest.TestCase):
    def setUp(self):
        self.seed = json.loads((LITELLM / "skills-seed.json").read_text())

    def test_names_are_unique(self):
        names = [s["name"] for s in self.seed]
        self.assertEqual(len(names), len(set(names)))

    def test_active_entries_are_pinned(self):
        for s in self.seed:
            if s.get("retired"):
                continue
            with self.subTest(plugin=s["name"]):
                source = s["source"]
                self.assertIn(source["source"], {"github", "git-subdir"})
                self.assertTrue(source.get("repo") or source.get("url", "").startswith("https://github.com/"))
                self.assertTrue(source["ref"])
                self.assertRegex(source["sha"], SHA)
                self.assertTrue(s["description"])

    def test_seed_script_compiles(self):
        compile((LITELLM / "skills-seed.py").read_text(), "skills-seed.py", "exec")


@unittest.skipIf(resolve_plugin_version is None, "needs litellm")
class SkillsSeedUpdateTest(unittest.TestCase):
    def setUp(self):
        source = lambda sha: {"source": "github", "repo": "o/r", "ref": "main", "sha": sha}
        self.plugins = {
            "legacy": {"name": "legacy", "source": source("a"), "version": None, "description": "d"},
            "versioned": {"name": "versioned", "source": source("a"), "version": "1.0.2", "description": "d"},
            "unchanged": {"name": "unchanged", "source": source("b"), "version": "1.0.0", "description": "d"},
        }
        plugins = self.plugins

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, {"plugins": list(plugins.values())})

            def do_POST(self):
                self.reply(200, {})

            def do_PUT(self):
                name = self.path.rsplit("/", 1)[1]
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                version = resolve_plugin_version(body.get("version"), plugins[name]["version"], updating=True)
                if isinstance(version, PluginPublicationError):
                    self.reply(409, {"detail": {"error": str(version)}})
                    return
                plugins[name] = {**body, "name": name, "version": version}
                self.reply(200, {})

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        seed = [
            {"name": "legacy", "source": source("c"), "description": "d"},
            {"name": "versioned", "source": source("c"), "description": "d"},
            {"name": "unchanged", "source": source("b"), "description": "d"},
        ]
        self.seed_file = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(seed, self.seed_file)
        self.seed_file.close()

    def tearDown(self):
        self.server.shutdown()
        os.unlink(self.seed_file.name)

    def run_seed(self):
        env = {
            **os.environ,
            "LITELLM_MASTER_KEY": "test",
            "LITELLM_BASE": f"http://127.0.0.1:{self.server.server_port}",
            "SKILLS_SEED": self.seed_file.name,
        }
        return subprocess.run(
            [sys.executable, str(LITELLM / "skills-seed.py")], env=env, capture_output=True, text=True, timeout=60
        )

    def test_updates_legacy_and_versioned_plugins_once(self):
        first = self.run_seed()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(self.plugins["legacy"]["version"], "1.0.0")
        self.assertEqual(self.plugins["versioned"]["version"], "1.0.3")
        self.assertEqual(self.plugins["unchanged"]["version"], "1.0.0")
        second = self.run_seed()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertNotIn("update", second.stdout)


if __name__ == "__main__":
    unittest.main()
