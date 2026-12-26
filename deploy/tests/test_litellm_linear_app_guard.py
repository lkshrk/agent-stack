"""Check the Linear sub-issue guard rules. Full run (LITELLM_VERSION from .github/workflows/ci.yml): uv run --no-project --with "litellm==${LITELLM_VERSION#v}" --with httpx --with fastapi python3 -m unittest discover -s deploy/tests"""

import asyncio
import importlib.util
import os
from pathlib import Path
import unittest

MODULE = Path(__file__).resolve().parents[1] / "litellm" / "linear_app_guard.py"
spec = importlib.util.spec_from_file_location("linear_app_guard", MODULE)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

OWNER = "u-owner"
APP = "u-app"
POLICY = guard.Policy(owner_id=OWNER, app_user_id=APP)

ISSUE_UUID = "01234567-89ab-cdef-0123-456789abcdef"


def issue(n, parent=None, creator=OWNER, children=0):
    return guard.Issue(
        id=f"uuid-{n}",
        identifier=f"ROU-{n}",
        parent_id=f"uuid-{parent}" if parent is not None else None,
        creator_id=creator,
        child_count=children,
    )


class FakeLookup:
    def __init__(self, *issues, error=None, delay=0):
        self.by_ref = {}
        for i in issues:
            self.by_ref[i.id] = i
            self.by_ref[i.identifier] = i
        self.error = error
        self.delay = delay

    async def issue(self, ref):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.by_ref.get(ref)


class GuardTest(unittest.IsolatedAsyncioTestCase):
    async def decide(self, tool, args, *issues, **kwargs):
        return await guard.decide(tool, args, FakeLookup(*issues, **kwargs), POLICY)

    async def assertDenied(self, word, tool, args, *issues, **kwargs):
        reason = await self.decide(tool, args, *issues, **kwargs)
        self.assertIsNotNone(reason)
        self.assertIn(word, reason)

    async def assertAllowed(self, tool, args, *issues, **kwargs):
        self.assertIsNone(await self.decide(tool, args, *issues, **kwargs))

    async def test_read_tool_allowed(self):
        await self.assertAllowed("get_issue", {"id": "ROU-1"})

    async def test_comment_allowed(self):
        await self.assertAllowed("save_comment", {"issueId": "ROU-1", "body": "x"})

    async def test_unknown_write_tool_denied(self):
        await self.assertDenied("tool", "delete_comment", {"id": "c"})

    async def test_save_issue_listing_scan_allowed(self):
        await self.assertAllowed("save_issue", {})

    async def test_unknown_write_tool_denied_on_listing_scan(self):
        await self.assertDenied("tool", "delete_comment", {})

    async def test_image_upload_allowed(self):
        for content_type in ("image/png", "image/jpeg", "image/webp"):
            with self.subTest(content_type=content_type):
                await self.assertAllowed(
                    "prepare_file_upload", {"filename": content_type.replace("image/", "shot."), "contentType": content_type, "size": 2048}
                )

    async def test_upload_size_bounds_allowed(self):
        for size in (1, 10 * 1024 * 1024):
            with self.subTest(size=size):
                await self.assertAllowed(
                    "prepare_file_upload", {"filename": "shot.png", "contentType": "image/png", "size": size}
                )

    async def test_upload_listing_scan_allowed(self):
        await self.assertAllowed("prepare_file_upload", {})

    async def test_upload_wrong_content_type_denied(self):
        for content_type in ("image/svg+xml", "text/html", "application/pdf", "IMAGE/PNG", "", None, ["image/png"]):
            with self.subTest(content_type=content_type):
                reason = await self.decide(
                    "prepare_file_upload", {"filename": "shot.png", "contentType": content_type, "size": 2048}
                )
                self.assertEqual(reason, "content type not allowed")

    async def test_upload_missing_content_type_denied(self):
        await self.assertDenied("content type", "prepare_file_upload", {"filename": "shot.png", "size": 2048})

    async def test_upload_bad_size_denied(self):
        for size in (0, -1, 10 * 1024 * 1024 + 1, 2048.0, "2048", True, None):
            with self.subTest(size=size):
                reason = await self.decide(
                    "prepare_file_upload", {"filename": "shot.png", "contentType": "image/png", "size": size}
                )
                self.assertEqual(reason, "upload size not allowed")

    async def test_upload_bad_filename_denied(self):
        for name in ("", "   ", "a" * 201, "../shot.png", "dir/shot.png", "dir\\shot.png", "shot\0.png", None, 7):
            with self.subTest(name=name):
                reason = await self.decide(
                    "prepare_file_upload", {"filename": name, "contentType": "image/png", "size": 2048}
                )
                self.assertEqual(reason, "filename not allowed")

    async def test_upload_filename_matches_its_content_type(self):
        cases = [
            ("shot.png", "image/png", True),
            ("shot.PNG", "image/png", True),
            ("shot.jpg", "image/jpeg", True),
            ("shot.jpeg", "image/jpeg", True),
            ("shot.webp", "image/webp", True),
            ("shot.html", "image/png", False),
            ("shot.png.svg", "image/png", False),
            ("shot.png", "image/jpeg", False),
            ("shot", "image/png", False),
            ("png", "image/png", False),
            (".png", "image/png", False),
            ("sh\not.png", "image/png", False),
            ("sh\x7fot.png", "image/png", False),
            ("shot\u202egnp.png", "image/png", False),
        ]
        for tool in ("prepare_file_upload", "PrepareFileUpload"):
            for name, content_type, allowed in cases:
                with self.subTest(tool=tool, name=name, content_type=content_type):
                    reason = await self.decide(tool, {"filename": name, "contentType": content_type, "size": 1})
                    self.assertEqual(reason, None if allowed else "filename not allowed")

    async def test_upload_filename_at_limit_allowed(self):
        await self.assertAllowed(
            "prepare_file_upload", {"filename": "a" * 196 + ".png", "contentType": "image/png", "size": 2048}
        )

    async def test_new_upload_name_follows_the_same_rules(self):
        good = {"filename": "shot.png", "contentType": "image/png", "size": 2048}
        await self.assertAllowed("PrepareFileUpload", {})
        await self.assertAllowed("PrepareFileUpload", good)
        cases = [
            ("content type not allowed", {"contentType": "image/svg+xml"}),
            ("content type not allowed", {"contentType": "image/png; charset=utf-8"}),
            ("content type not allowed", {"contentType": None}),
            ("upload size not allowed", {"size": 0}),
            ("upload size not allowed", {"size": 10 * 1024 * 1024 + 1}),
            ("upload size not allowed", {"size": True}),
            ("filename not allowed", {"filename": "../shot.png"}),
            ("filename not allowed", {"filename": "a" * 201}),
            ("filename not allowed", {"filename": None}),
            ("issue not allowed", {"issue": {"id": "uuid-1"}}),
            ("issue not allowed", {"issue": None}),
        ]
        for reason, change in cases:
            with self.subTest(change=change):
                self.assertEqual(await self.decide("PrepareFileUpload", {**good, **change}), reason)

    async def test_new_read_tools_allowed(self):
        for tool, args in (
            ("ListIssues", {"view": {"type": "All"}}),
            ("QueryIssueActivity", {"issues": [{"id": "ROU-1"}], "include": ["comments"]}),
            ("DescribeEntityTypes", {"types": ["Issue"]}),
        ):
            with self.subTest(tool=tool):
                await self.assertAllowed(tool, args)

    async def test_retrieve_covers_the_old_get_tools(self):
        for kind in ("Issue", "Document", "Project", "ProjectMilestone", "Team", "User", "WorkflowState"):
            with self.subTest(kind=kind):
                await self.assertAllowed(
                    "RetrieveEntities", {"entities": [{"type": kind, "id": "x"}], "selectByType": {kind: {"url": True}}}
                )
        await self.assertAllowed("RetrieveEntities", {})
        await self.assertAllowed("RetrieveEntities", {"entities": [{"type": "Issue", "id": "ROU-1"}] * 10})

    async def test_retrieve_takes_links_of_the_type_asked_for(self):
        links = {
            "Issue": ("issue/ROU-1", "issue/ROU-1/fix-the-login-2"),
            "Project": ("project/plan-0123456789ab",)
            + tuple(f"project/plan-0123456789ab/{tab}" for tab in ("overview", "activity", "issues", "updates")),
            "Document": ("document/plan-0123456789ab",),
        }
        for kind in sorted(guard.RETRIEVE_TYPES):
            for target, paths in links.items():
                for path in paths:
                    with self.subTest(kind=kind, path=path):
                        args = {"entities": [{"type": kind, "id": f"https://linear.app/acme/{path}"}]}
                        expected = None if kind == target else guard.ENTITY_ID_ERROR
                        self.assertEqual(await self.decide("RetrieveEntities", args), expected)

    async def test_retrieve_other_links_denied(self):
        base = "https://linear.app/acme"
        issue_link, project, document = f"{base}/issue/ROU-1", f"{base}/project/plan-01", f"{base}/document/plan-01"
        cases = [
            (kind, link + tail)
            for kind, link in (("Issue", issue_link), ("Issue", issue_link + "/fix"), ("Project", project), ("Document", document))
            for tail in ("?x=1", "#comment-1", "/", "/a/b", "/..", "/../../inbox", "%2Fx", "\n", " ", ";x", "/\u00e4")
        ]
        for kind, link in (("Issue", issue_link), ("Project", project), ("Document", document)):
            cases += [
                (kind, link.replace("https", "http")),
                (kind, link.replace("https", "HTTPS")),
                (kind, link.replace("https:", "")),
                (kind, link.removeprefix("https://")),
                (kind, link.removeprefix("https://linear.app")),
                (kind, link.replace("linear.app", "linearXapp")),
                (kind, link.replace("linear.app", "linear.app.example.com")),
                (kind, link.replace("linear.app", "example.com")),
                (kind, link.replace("linear.app", "user@linear.app")),
                (kind, link.replace("linear.app", "linear.app@example.com")),
                (kind, link.replace("linear.app", "linear.app:443")),
                (kind, link.replace("/acme", "")),
                (kind, link.replace("/acme", "/acme/x")),
                (kind, link.replace("/acme", "/..")),
                (kind, link.replace("/acme", "/ac%6De")),
                (kind, "x" + link),
                (kind, "\n" + link),
            ]
        cases += [
            ("Project", project + "/settings"),
            ("Project", project + "/overview/x"),
            ("Document", document + "/overview"),
            ("Issue", f"{base}/issue/ROU"),
            ("Issue", f"{base}/issue/plan-01ab"),
            ("Issue", f"{base}/issue/a1234567-89ab-cdef-0123-456789abcdef"),
            ("Issue", f"{base}/issue/ROU-\u0661"),
            ("Issue", f"{base}/inbox"),
            ("Issue", f"{base}/inbox/issue/ROU-1"),
            ("Issue", f"{base}/review/ROU-1"),
            ("Issue", "ROU-1\n"),
            ("Issue", " ROU-1"),
            ("Issue", "ROU%2D1"),
            ("Issue", "\uff32OU-1"),
        ]
        for kind, ref in cases:
            with self.subTest(kind=kind, ref=ref):
                args = {"entities": [{"type": "Issue", "id": "ROU-1"}, {"type": kind, "id": ref}]}
                self.assertEqual(await self.decide("RetrieveEntities", args), guard.ENTITY_ID_ERROR)

    async def test_refused_entity_id_says_what_to_pass(self):
        args = {"entities": [{"type": "Issue", "id": "https://linear.app/acme/project/plan-01"}]}
        self.assertEqual(
            await self.decide("RetrieveEntities", args),
            "entity id not allowed: pass the plain id, such as ABC-123, or a linear.app link of the requested type "
            "(Issue, Project or Document) without query or fragment",
        )

    async def test_retrieve_other_types_denied(self):
        for kind in ("Notification", "IssueDraft", "AiPromptMemory", "Customer", "PullRequest", "issue", None, ["Issue"]):
            with self.subTest(kind=kind):
                await self.assertDenied(
                    "not allowed",
                    "RetrieveEntities",
                    {"entities": [{"type": "Issue", "id": "ROU-1"}, {"type": kind, "id": "x"}]},
                )

    async def test_split_worker_reads_its_epic(self):
        fields = {"title": True, "description": True, "team": True, "subIssues": True}
        for sub_issues in (True, {"offset": 0, "limit": 50}):
            await self.assertAllowed(
                "RetrieveEntities",
                {
                    "entities": [{"type": "Issue", "id": "ROU-1"}],
                    "selectByType": {"Issue": {**fields, "subIssues": sub_issues}},
                },
            )

    async def test_selections_stay_within_the_entity_read(self):
        comments = {"select": {"body": True, "replies": {"select": {"body": {"grep": "x"}, "author": True}}}}
        cases = [
            (None, {"comments": comments, "description": {"offset": 0, "limit": 20}}),
            ("field memories not allowed", {"memories": True}),
            ("field memories not allowed", {"memories": {"select": {"content": True}}}),
            ("field customerRequests not allowed", {"customerRequests": {"select": {"customer": True}}}),
            ("field pullRequests not allowed", {"pullRequests": True}),
            ("field addedByLinearTomorrow not allowed", {"addedByLinearTomorrow": True}),
            ("select in project not allowed", {"project": {"select": {"name": True}}}),
            ("field memories not allowed", {"comments": {"select": {"replies": {"select": {"memories": True}}}}}),
            ("select in author not allowed", {"comments": {"select": {"author": {"select": {"name": True}}}}}),
            ("field title: unknown selection", {"title": {"expand": True}}),
            ("field title: unknown selection", {"title": "yes"}),
            ("selection must be an object of fields", ["title"]),
            ("selection must be an object of fields", None),
            ("selection must be an object of fields", {"comments": {"select": True}}),
        ]
        for reason, selection in cases:
            with self.subTest(selection=selection):
                retrieve = {"entities": [{"type": "Issue", "id": "ROU-1"}], "selectByType": {"Issue": selection}}
                self.assertEqual(await self.decide("RetrieveEntities", retrieve), reason)
                for tool in sorted(guard.LIST_TOOLS):
                    self.assertEqual(await self.decide(tool, {"select": selection}), reason)

    async def test_list_tools_reach_no_personal_lists(self):
        for tool in sorted(guard.LIST_TOOLS):
            with self.subTest(tool=tool):
                await self.assertAllowed(tool, {})
                self.assertEqual(await self.decide(tool, {"personal": True}), "personal not allowed")
                self.assertEqual(await self.decide(tool, {"includePrivate": True}), "includePrivate not allowed")
                for view in ({"type": "MyActivity"}, {"type": "CustomView", "id": "x"}, {}, {"type": ["All"]}, "MyActivity", None):
                    self.assertEqual(await self.decide(tool, {"view": view}), "view not allowed")
        await self.assertAllowed("ListIssues", {"view": {"type": "Team", "teamId": "x", "facet": "all"}, "limit": 50})

    async def test_retrieve_bad_shapes_denied(self):
        issue_ref = [{"type": "Issue", "id": "ROU-1"}]
        for args in (
            {"entities": issue_ref * 11},
            {"entities": issue_ref, "include": ["memories"]},
            {"entities": [{"type": "Issue", "id": "ROU-1", "select": {"memories": True}}]},
            {"entities": [{"type": "Issue"}]},
            {"entities": [{"type": "Issue", "id": ""}]},
            {"entities": [{"type": "Issue", "id": ["ROU-1"]}]},
            {"entities": None},
            {"entities": []},
            {"entities": {"type": "Issue", "id": "ROU-1"}},
            {"entities": ["ROU-1"]},
            {"selectByType": {"Issue": {"title": True}}},
            {"entities": issue_ref, "selectByType": {"Notification": {"id": True}}},
            {"entities": issue_ref, "selectByType": ["Issue"]},
            {"entities": issue_ref, "selectByType": None},
        ):
            with self.subTest(args=args):
                self.assertIsNotNone(await self.decide("RetrieveEntities", args))

    async def test_unported_linear_tools_denied(self):
        for tool in ("SearchEntities", "ListInboxNotifications", "CreateFile", "BulkUpdateIssue", "DeleteIssue", "listissues"):
            for args in ({}, {"id": "x"}):
                with self.subTest(tool=tool, args=args):
                    self.assertEqual(await self.decide(tool, args), f"tool {tool} not allowed")

    async def test_attachment_tools_denied(self):
        for tool in ("prepare_attachment_upload", "create_attachment", "create_attachment_from_upload"):
            for args in ({}, {"issueId": "ROU-1", "filename": "shot.png", "contentType": "image/png", "size": 2048}):
                with self.subTest(tool=tool, args=args):
                    self.assertEqual(await self.decide(tool, args), f"tool {tool} not allowed")

    async def test_create_without_parent_denied(self):
        for args in ({"title": "t"}, {"title": "t", "parentId": None}, {"title": "t", "parentId": ""}):
            with self.subTest(args=args):
                await self.assertDenied("parent", "save_issue", args)

    async def test_create_with_template_denied(self):
        await self.assertDenied("template", "save_issue", {"title": "t", "parentId": "ROU-1", "template": "x"}, issue(1))

    async def test_create_under_owner_root_allowed(self):
        await self.assertAllowed("save_issue", {"title": "t", "parentId": "ROU-1"}, issue(1))

    async def test_create_by_uuid_allowed(self):
        await self.assertAllowed("save_issue", {"title": "t", "parentId": "uuid-1"}, issue(1))

    async def test_create_under_app_created_root_denied(self):
        await self.assertDenied("owner", "save_issue", {"title": "t", "parentId": "ROU-1"}, issue(1, creator=APP))

    async def test_create_under_unknown_parent_denied(self):
        await self.assertDenied("parent", "save_issue", {"title": "t", "parentId": "ROU-9"})

    async def test_create_one_level_deep_allowed(self):
        await self.assertAllowed(
            "save_issue", {"title": "t", "parentId": "ROU-2"}, issue(1), issue(2, parent=1, creator=APP)
        )

    async def test_create_too_deep_denied(self):
        await self.assertDenied(
            "depth",
            "save_issue",
            {"title": "t", "parentId": "ROU-3"},
            issue(1),
            issue(2, parent=1, creator=APP),
            issue(3, parent=2, creator=APP),
        )

    async def test_create_parent_full_denied(self):
        await self.assertDenied("children", "save_issue", {"title": "t", "parentId": "ROU-1"}, issue(1, children=8))

    async def test_create_parent_with_room_allowed(self):
        await self.assertAllowed("save_issue", {"title": "t", "parentId": "ROU-1"}, issue(1, children=7))

    async def test_parent_cycle_denied(self):
        await self.assertDenied(
            "chain",
            "save_issue",
            {"title": "t", "parentId": "ROU-1"},
            issue(1, parent=2),
            issue(2, parent=1),
        )

    async def test_walk_cap_denied(self):
        chain = [issue(n, parent=n + 1) for n in range(1, 11)] + [issue(11)]
        await self.assertDenied("chain", "save_issue", {"title": "t", "parentId": "ROU-1"}, *chain)

    async def test_broken_chain_denied(self):
        await self.assertDenied("chain", "save_issue", {"title": "t", "parentId": "ROU-2"}, issue(2, parent=1))

    async def test_update_state_denied(self):
        await self.assertDenied("state", "save_issue", {"id": "ROU-2", "state": "Done"}, issue(1), issue(2, 1, APP))

    async def test_update_labels_replace_denied(self):
        await self.assertDenied("labels", "save_issue", {"id": "ROU-2", "labels": ["x"]}, issue(1), issue(2, 1, APP))

    async def test_update_detach_denied(self):
        for value in (None, ""):
            with self.subTest(value=value):
                await self.assertDenied(
                    "parent", "save_issue", {"id": "ROU-2", "parentId": value}, issue(1), issue(2, 1, APP)
                )

    async def test_update_same_parent_by_identifier_allowed(self):
        await self.assertAllowed("save_issue", {"id": "ROU-2", "parentId": "ROU-1"}, issue(1), issue(2, 1, APP))

    async def test_update_same_parent_by_uuid_allowed(self):
        await self.assertAllowed("save_issue", {"id": "ROU-2", "parentId": "uuid-1"}, issue(1), issue(2, 1, APP))

    async def test_update_new_parent_runs_create_checks(self):
        await self.assertDenied(
            "owner",
            "save_issue",
            {"id": "ROU-2", "parentId": "ROU-3"},
            issue(1),
            issue(2, 1, APP),
            issue(3, creator=APP),
        )

    async def test_update_new_parent_under_self_denied(self):
        await self.assertDenied(
            "chain",
            "save_issue",
            {"id": "ROU-2", "parentId": "ROU-3"},
            issue(1),
            issue(2, 1, APP),
            issue(3, 2, APP),
        )

    async def test_update_remove_labels_denied(self):
        for name in ("bug", " Bug ", "epic"):
            with self.subTest(name=name):
                await self.assertDenied(
                    "label removal", "save_issue", {"id": "ROU-2", "removeLabels": [name]}, issue(1), issue(2, 1, APP)
                )

    async def test_update_remove_labels_on_owner_issue_denied(self):
        await self.assertDenied("owner issue", "save_issue", {"id": "ROU-1", "removeLabels": ["bug"]}, issue(1))

    async def test_update_add_label_uuid_denied(self):
        await self.assertDenied(
            "label",
            "save_issue",
            {"id": "ROU-2", "addLabels": ["123E4567-e89b-12d3-a456-426614174000"]},
            issue(1),
            issue(2, 1, APP),
        )

    async def test_update_add_labels_string_denied(self):
        await self.assertDenied(
            "addLabels", "save_issue", {"id": "ROU-2", "addLabels": "bug,feature"}, issue(1), issue(2, 1, APP)
        )

    async def test_update_add_plain_labels_allowed(self):
        await self.assertAllowed("save_issue", {"id": "ROU-2", "addLabels": ["bug"]}, issue(1), issue(2, 1, APP))

    async def test_update_reparent_with_children_denied(self):
        await self.assertDenied(
            "children",
            "save_issue",
            {"id": "ROU-2", "parentId": "ROU-3"},
            issue(1),
            issue(2, 1, APP, children=1),
            issue(3),
        )

    async def test_update_self_parent_denied(self):
        await self.assertDenied(
            "chain", "save_issue", {"id": "ROU-2", "parentId": "ROU-2"}, issue(1), issue(2, 1, APP)
        )

    async def test_bad_argument_shapes_denied(self):
        cases = [
            {"title": "t", "parentId": 5},
            {"title": "t", "parentId": ["ROU-1"]},
            {"id": 5, "description": "x"},
            {"id": "", "description": "x"},
            {"id": "ROU-2", "parentId": 5},
        ]
        for args in cases:
            with self.subTest(args=args):
                self.assertIsNotNone(await self.decide("save_issue", args, issue(1), issue(2, 1, APP)))

    def test_policy_rejects_bad_identities(self):
        for owner, app in (("", "a"), ("o", ""), ("x", "x")):
            with self.subTest(owner=owner, app=app):
                with self.assertRaises(ValueError):
                    guard.Policy(owner_id=owner, app_user_id=app)

    async def test_create_plain_labels_allowed(self):
        await self.assertAllowed("save_issue", {"title": "t", "parentId": "ROU-1", "labels": ["bug"]}, issue(1))

    async def test_create_label_uuid_denied(self):
        await self.assertDenied(
            "label ids",
            "save_issue",
            {"title": "t", "parentId": "ROU-1", "labels": ["86F579DD-3529-498B-B531-56ECE905D2CC"]},
            issue(1),
        )

    async def test_create_malformed_labels_denied(self):
        for value in ("bug", [1], None, {"a": "b"}):
            await self.assertDenied(
                "labels", "save_issue", {"title": "t", "parentId": "ROU-1", "labels": value}, issue(1)
            )

    async def test_create_state_and_duplicate_of_denied(self):
        for key in ("state", "duplicateOf"):
            await self.assertDenied(key, "save_issue", {"title": "t", "parentId": "ROU-1", key: "x"}, issue(1))

    async def test_update_owner_issue_description_denied(self):
        await self.assertDenied("owner issue", "save_issue", {"id": "ROU-1", "description": "x"}, issue(1))

    async def test_update_owner_issue_labels_denied(self):
        for labels in (["bug"], ["epic"]):
            with self.subTest(labels=labels):
                await self.assertDenied("owner issue", "save_issue", {"id": "ROU-1", "addLabels": labels}, issue(1))

    async def test_update_owner_issue_links_allowed(self):
        await self.assertAllowed(
            "save_issue",
            {"id": "ROU-1", "links": [{"url": "u"}], "blockedBy": ["ROU-2"]},
            issue(1),
            issue(2, 1, APP),
        )

    async def test_assignment_keys_denied(self):
        cases = {
            "create": {"title": "t", "parentId": "ROU-1"},
            "app update": {"id": "ROU-2"},
            "owner update": {"id": "ROU-1"},
        }
        for name, base in cases.items():
            for key in guard.ASSIGN_KEYS:
                for value in ("u-someone", None, "", "me"):
                    with self.subTest(case=name, key=key, value=value):
                        await self.assertDenied(
                            f"{key} not allowed", "save_issue", {**base, key: value}, issue(1), issue(2, 1, APP)
                        )

    async def test_assignment_keys_denied_without_lookups(self):
        await self.assertDenied(
            "delegate not allowed",
            "save_issue",
            {"id": "ROU-2", "delegate": None},
            issue(1),
            issue(2, 1, APP),
            error=RuntimeError("boom"),
        )

    async def test_create_reserved_labels_denied(self):
        for key in ("labels", "addLabels"):
            for name in ("epic", "EPIC", " Epic "):
                with self.subTest(key=key, name=name):
                    await self.assertDenied(
                        "not allowed", "save_issue", {"title": "t", "parentId": "ROU-1", key: ["bug", name]}, issue(1)
                    )

    async def test_update_app_issue_reserved_labels_denied(self):
        for name in ("epic", "EPIC", " Epic "):
            with self.subTest(name=name):
                await self.assertDenied(
                    "not allowed", "save_issue", {"id": "ROU-2", "addLabels": [name]}, issue(1), issue(2, 1, APP)
                )

    async def test_create_blocked_by_sibling_allowed(self):
        await self.assertAllowed(
            "save_issue",
            {"title": "t", "parentId": "ROU-1", "blockedBy": ["ROU-2", "uuid-3"], "relatedTo": ["ROU-1"]},
            issue(1),
            issue(2, 1, APP),
            issue(3, 1, APP),
        )

    async def test_create_relation_under_nested_parent_allowed(self):
        await self.assertAllowed(
            "save_issue",
            {"title": "t", "parentId": "ROU-2", "blocks": ["ROU-3"]},
            issue(1),
            issue(2, 1, APP),
            issue(3, 1, APP),
        )

    async def test_update_app_child_blocks_sibling_allowed(self):
        await self.assertAllowed(
            "save_issue", {"id": "ROU-2", "blocks": ["ROU-3"]}, issue(1), issue(2, 1, APP), issue(3, 1, APP)
        )

    async def test_update_app_child_remove_relations_within_root_allowed(self):
        for key in ("removeBlocks", "removeBlockedBy", "removeRelatedTo"):
            with self.subTest(key=key):
                await self.assertAllowed(
                    "save_issue", {"id": "ROU-2", key: ["ROU-3"]}, issue(1), issue(2, 1, APP), issue(3, 1, APP)
                )

    async def test_relation_outside_root_denied(self):
        others = (issue(10), issue(11, 10, APP), issue(20))
        tree = (issue(1), issue(2, 1, APP))
        cases = [
            ("create other tree", {"title": "t", "parentId": "ROU-1", "blockedBy": ["ROU-11"]}),
            ("create other root", {"title": "t", "parentId": "ROU-1", "relatedTo": ["ROU-10"]}),
            ("create top-level", {"title": "t", "parentId": "ROU-1", "blocks": ["ROU-20"]}),
            ("app update other tree", {"id": "ROU-2", "blocks": ["ROU-11"]}),
            ("app update top-level", {"id": "ROU-2", "relatedTo": ["ROU-20"]}),
            ("app update remove", {"id": "ROU-2", "removeBlockedBy": ["ROU-11"]}),
            ("owner update other tree", {"id": "ROU-1", "blockedBy": ["ROU-11"]}),
            ("owner update top-level", {"id": "ROU-1", "relatedTo": ["ROU-20"]}),
            ("mixed", {"id": "ROU-2", "blocks": ["ROU-1"], "blockedBy": ["ROU-20"]}),
        ]
        for name, args in cases:
            with self.subTest(case=name):
                await self.assertDenied("outside", "save_issue", args, *tree, *others)

    async def test_relation_under_third_user_root_denied(self):
        other = "u-other"
        await self.assertDenied(
            "not owner-created",
            "save_issue",
            {"id": "ROU-31", "blocks": ["ROU-32"]},
            issue(30, creator=other),
            issue(31, 30, creator=other),
            issue(32, 30, creator=other),
        )
        await self.assertDenied(
            "not owner-created",
            "save_issue",
            {"id": "ROU-30", "relatedTo": ["ROU-31"]},
            issue(30, creator=other),
            issue(31, 30, creator=other),
        )

    async def test_reparent_checks_relations_against_new_root(self):
        tree = (issue(1), issue(2, 1, APP), issue(3, 1, APP), issue(10), issue(11, 10, APP))
        await self.assertDenied(
            "outside", "save_issue", {"id": "ROU-2", "parentId": "ROU-10", "blocks": ["ROU-3"]}, *tree
        )
        await self.assertAllowed(
            "save_issue", {"id": "ROU-2", "parentId": "ROU-10", "blocks": ["ROU-11"]}, *tree
        )

    async def test_lookups_memoised_per_call(self):
        lookup = FakeLookup(issue(1), *(issue(n, 1, APP) for n in range(2, 7)))
        calls = []
        original = lookup.issue

        async def counting(ref):
            calls.append(ref)
            return await original(ref)

        lookup.issue = counting
        args = {"title": "t", "parentId": "ROU-1", "blockedBy": ["ROU-2", "ROU-3", "ROU-4", "ROU-5", "ROU-6"]}
        self.assertIsNone(await guard.decide("save_issue", args, lookup, POLICY))
        self.assertEqual(calls.count("uuid-1"), 0)
        self.assertEqual(calls.count("ROU-1"), 1)
        self.assertEqual(len(calls), 6)

    async def test_owner_issue_remove_relations_denied(self):
        await self.assertDenied(
            "owner issue", "save_issue", {"id": "ROU-1", "removeBlocks": ["ROU-2"]}, issue(1), issue(2, 1, APP)
        )

    async def test_relation_unknown_target_denied(self):
        await self.assertDenied(
            "not found", "save_issue", {"title": "t", "parentId": "ROU-1", "blockedBy": ["ROU-9"]}, issue(1)
        )
        await self.assertDenied("not found", "save_issue", {"id": "ROU-2", "blocks": ["ROU-9"]}, issue(1), issue(2, 1, APP))

    async def test_relation_target_broken_chain_denied(self):
        await self.assertDenied(
            "relation target: parent chain broken",
            "save_issue",
            {"id": "ROU-2", "blocks": ["ROU-3"]},
            issue(1),
            issue(2, 1, APP),
            issue(3, 7, APP),
        )

    async def test_relation_lookup_failure_denied(self):
        await self.assertDenied(
            "lookup failed",
            "save_issue",
            {"id": "ROU-2", "blocks": ["ROU-3"]},
            issue(1),
            issue(2, 1, APP),
            issue(3, 1, APP),
            error=RuntimeError("boom"),
        )

    async def test_too_many_relations_denied(self):
        siblings = [issue(n, 1, APP) for n in range(2, 14)]
        await self.assertDenied(
            "too many relations",
            "save_issue",
            {"title": "t", "parentId": "ROU-1", "blockedBy": [f"ROU-{n}" for n in range(2, 8)], "relatedTo": [f"ROU-{n}" for n in range(8, 13)]},
            issue(1),
            *siblings,
        )
        await self.assertAllowed(
            "save_issue",
            {"id": "ROU-2", "blocks": [f"ROU-{n}" for n in range(3, 13)]},
            issue(1),
            *siblings,
        )

    async def test_relation_bad_shape_denied(self):
        for value in ("ROU-2", [5], [""], None):
            with self.subTest(value=value):
                await self.assertDenied(
                    "blocks", "save_issue", {"id": "ROU-2", "blocks": value}, issue(1), issue(2, 1, APP)
                )

    async def test_update_own_subissue_description_allowed(self):
        await self.assertAllowed(
            "save_issue", {"id": "ROU-2", "description": "x", "title": "y"}, issue(1), issue(2, 1, APP)
        )

    async def test_update_unknown_target_denied(self):
        await self.assertDenied("not found", "save_issue", {"id": "ROU-9", "description": "x"})

    async def test_lookup_error_denied(self):
        await self.assertDenied(
            "lookup failed", "save_issue", {"title": "t", "parentId": "ROU-1"}, issue(1), error=RuntimeError("boom")
        )

    async def test_slow_lookup_denied_within_budget(self):
        lookup = FakeLookup(issue(1), delay=5)
        loop = asyncio.get_running_loop()
        start = loop.time()
        reason = await guard.decide("save_issue", {"title": "t", "parentId": "ROU-1"}, lookup, POLICY, timeout=0.05)
        self.assertEqual(reason, "lookup failed")
        self.assertLess(loop.time() - start, 1)


def ref(n):
    return {"id": f"uuid-{n}"}


class RenamedWriteToolsTest(unittest.IsolatedAsyncioTestCase):
    TREE = (issue(1), issue(2, 1, APP), issue(3, 1, APP), issue(10), issue(11, 10, APP), issue(20, creator=APP))

    async def decide(self, tool, args, *issues, **kwargs):
        return await guard.decide(tool, args, FakeLookup(*(issues or self.TREE), **kwargs), POLICY)

    async def create(self, *issues, **args):
        return await self.decide("CreateIssue", {"title": "t", "parent": ref(1), **args}, *issues)

    async def update(self, n, *issues, **args):
        return await self.decide("UpdateIssue", {"issue": ref(n), **args}, *issues)

    async def test_listing_scan_allowed(self):
        for tool in ("CreateIssue", "UpdateIssue", "PostComment"):
            with self.subTest(tool=tool):
                self.assertIsNone(await self.decide(tool, {}))

    async def test_create_allowed(self):
        self.assertIsNone(
            await self.create(
                description="d",
                team={"key": "ROU"},
                priority=2,
                labels=[{"name": "bug"}],
                links=[{"url": "u"}],
                relationships=[{"isBlockedBy": "uuid-2"}, {"isBlocking": "uuid-3"}, {"isRelatedTo": "uuid-1"}],
            )
        )

    async def test_create_needs_a_parent(self):
        self.assertEqual(await self.decide("CreateIssue", {"title": "t"}), "parent required")
        for parent in (None, {}, {"id": None}, {"id": ""}, {"id": ["uuid-1"]}, "uuid-1", [ref(1)], {**ref(1), "key": "x"}):
            with self.subTest(parent=parent):
                self.assertEqual(await self.create(parent=parent), "parent must be an object with only an id")

    async def test_create_tree_rules(self):
        self.assertEqual(await self.create(parent=ref(20)), "root issue is not owner-created")
        self.assertEqual(await self.create(parent=ref(99)), "parent not found")
        self.assertIsNone(await self.create(parent=ref(2)))
        deep = (issue(1), issue(2, 1, APP), issue(3, 2, APP))
        self.assertEqual(await self.create(*deep, parent=ref(3)), "sub-issue depth exceeds limit")
        self.assertIsNone(await self.create(issue(1, children=7)))
        self.assertEqual(await self.create(issue(1, children=8)), "parent has too many children")

    async def test_create_other_keys_denied(self):
        for key in (
            "template",
            "formFieldValues",
            "state",
            "assignee",
            "delegate",
            "subscribers",
            "sharedWith",
            "releases",
            "customerRequest",
            "slaBreachDate",
            "slaType",
            "synced",
            "parentId",
            "duplicateOf",
            "addLabels",
            "somethingNew",
        ):
            for value in ({"id": "x"}, None):
                with self.subTest(key=key, value=value):
                    self.assertEqual(await self.create(**{key: value}), f"{key} not allowed")

    async def test_create_labels(self):
        for labels in (
            None,
            "bug",
            ["bug"],
            [None],
            [{"id": "x"}],
            [{"name": "bug", "id": "x"}],
            [{"name": None}],
            [{"name": "86F579DD-3529-498B-B531-56ECE905D2CC"}],
            [{"name": "bug"}, {"name": " Epic "}],
            [{"name": "Type › epic"}],
            [{"name": "type/epic"}],
            [{"name": "Type → Epic"}],
            [{"name": "Type - epic"}],
            [{"name": "Type | epic"}],
            [{"name": "type_epic"}],
        ):
            with self.subTest(labels=labels):
                self.assertIn("label", await self.create(labels=labels) or "")
        self.assertEqual(await self.create(labels=["bug"]), 'labels must be a list of {"name": "..."} objects')
        self.assertIsNone(await self.create(labels=[{"name": "Repo › h-cloud"}, {"name": "epicenter"}, {"name": "tepic"}]))

    async def test_relations(self):
        siblings = (issue(1), *(issue(n, 1, APP) for n in range(2, 15)))
        for key, call in (
            ("relationships", lambda *issues, **args: self.create(*issues, **args)),
            ("issueRelations", lambda *issues, **args: self.update(2, *issues, **args)),
        ):
            for value in (
                None,
                {},
                "uuid-3",
                ["uuid-3"],
                [{}],
                [{"isBlocking": None}],
                [{"isBlocking": ""}],
                [{"isBlocking": ref(3)}],
                [{"isBlocking": "uuid-3", "isDuplicateOf": "uuid-3"}],
                [{"isDuplicateOf": "uuid-3"}],
                [{"isDuplicatedBy": "uuid-3"}],
                [{"unrelatedTo": "uuid-3"}],
                [{"isRelatedTo": "uuid-3"}, {"isDuplicateOf": "uuid-3"}],
            ):
                with self.subTest(key=key, value=value):
                    self.assertIn(key, await call(**{key: value}) or "")
            for name in ("isBlocking", "isBlockedBy", "isRelatedTo"):
                with self.subTest(key=key, name=name):
                    self.assertIsNone(await call(**{key: [{name: "uuid-3"}]}))
                    self.assertEqual(
                        await call(**{key: [{name: "uuid-11"}]}), "relation target outside the issue's root"
                    )
                    self.assertEqual(await call(**{key: [{name: "uuid-99"}]}), "relation target not found")
            many = [{"isBlocking": f"uuid-{n}"} for n in range(3, 14)]
            self.assertIsNone(await call(*siblings, **{key: many[:10]}))
            self.assertEqual(await call(*siblings, **{key: many}), "too many relations")

    async def test_update_own_sub_issue_allowed(self):
        self.assertIsNone(
            await self.update(
                2,
                title="t",
                description=[{"type": "patch", "value": "x"}],
                priority=1,
                labels=[{"type": "add", "labels": [{"name": "bug"}]}],
                links=[{"url": "u", "title": "t"}],
            )
        )

    async def test_update_needs_a_target(self):
        for target in (None, {}, {"id": None}, {"id": ""}, {"id": 5}, "uuid-2", {**ref(2), "key": "x"}):
            with self.subTest(target=target):
                self.assertEqual(
                    await self.decide("UpdateIssue", {"issue": target, "title": "t"}),
                    "issue must be an object with only an id",
                )
        self.assertEqual(await self.decide("UpdateIssue", {"title": "t"}), "issue required")
        self.assertEqual(await self.update(99, title="t"), "target issue not found")

    async def test_update_other_keys_denied(self):
        for key in (
            "state",
            "team",
            "template",
            "assignee",
            "delegate",
            "subscribers",
            "sharedWith",
            "releases",
            "slaBreachDate",
            "slaType",
            "snoozedUntil",
            "shouldSyncSlackThread",
            "shouldUnsyncSlackThread",
            "id",
            "parentId",
            "duplicateOf",
            "removeLabels",
            "somethingNew",
        ):
            for n in (1, 2):
                for value in ({"id": "x"}, None):
                    with self.subTest(key=key, n=n, value=value):
                        self.assertEqual(await self.update(n, **{key: value}), f"{key} not allowed")

    async def test_update_labels(self):
        bug = [{"name": "bug"}]
        for labels in (
            None,
            {},
            bug,
            ["bug"],
            [{"type": "remove", "labels": bug}],
            [{"type": "add", "labels": bug}, {"type": "remove", "labels": bug}],
            [{"type": "add", "ids": ["x"]}],
            [{"type": "add", "labels": bug, "ids": ["x"]}],
            [{"type": "add", "labels": [{"id": "x"}]}],
            [{"type": "add", "labels": None}],
            [{"type": "add"}],
            [{"labels": bug}],
            [{"type": "add", "labels": [{"name": "EPIC"}]}],
            [{"type": "add", "labels": bug}, {"type": "add", "labels": [{"name": "epic"}]}],
        ):
            with self.subTest(labels=labels):
                self.assertIn("label", await self.update(2, labels=labels) or "")

    async def test_update_parent(self):
        self.assertIsNone(await self.update(2, parent=ref(1)))
        self.assertIsNone(await self.update(2, parent=ref(10)))
        self.assertEqual(await self.update(2, parent=None), "detaching parent not allowed")
        for parent in ({}, {"id": None}, {"id": ""}, "uuid-1"):
            with self.subTest(parent=parent):
                self.assertEqual(await self.update(2, parent=parent), "parent must be an object with only an id")
        self.assertEqual(await self.update(2, parent=ref(20)), "root issue is not owner-created")
        self.assertEqual(await self.update(2, parent=ref(2)), "parent chain loops")
        full = (issue(1), issue(2, 1, APP, children=1), issue(10))
        self.assertEqual(
            await self.update(2, *full, parent=ref(10)), "moving an issue with children not allowed"
        )

    async def test_update_owner_issue(self):
        self.assertIsNone(
            await self.update(1, links=[{"url": "u", "title": "t"}], issueRelations=[{"isBlockedBy": "uuid-2"}])
        )
        for args in (
            {"title": "t"},
            {"description": "d"},
            {"priority": 1},
            {"parent": ref(10)},
            {"parent": None},
            {"labels": [{"type": "add", "labels": [{"name": "bug"}]}]},
        ):
            with self.subTest(args=args):
                self.assertEqual(await self.update(1, **args), f"owner issue: {next(iter(args))} not allowed")

    async def test_lookup_failure_denied(self):
        for tool, args in (
            ("CreateIssue", {"title": "t", "parent": ref(1)}),
            ("UpdateIssue", {"issue": ref(2), "title": "t"}),
        ):
            with self.subTest(tool=tool):
                self.assertEqual(await self.decide(tool, args, error=RuntimeError("boom")), "lookup failed")

    async def test_comment_only_on_an_issue(self):
        self.assertIsNone(await self.decide("PostComment", {"body": "x", "target": {"type": "Issue", "id": ISSUE_UUID}}))
        for kind in ("PullRequest", "PullRequestComment", "Comment", "Document", "Project", "Initiative", "issue", None):
            with self.subTest(kind=kind):
                self.assertEqual(
                    await self.decide("PostComment", {"body": "x", "target": {"type": kind, "id": ISSUE_UUID}}),
                    "comment target must be an issue",
                )
        for target in (None, "uuid-1", {}, ref(1), {"type": "Issue"}, {"type": "Issue", "id": None}, {"type": "Issue", "id": ISSUE_UUID, "reviewFindingId": "x"}):
            with self.subTest(target=target):
                self.assertEqual(
                    await self.decide("PostComment", {"body": "x", "target": target}), "comment target must be an issue"
                )
        self.assertEqual(await self.decide("PostComment", {"body": "x"}), "comment target must be an issue")
        self.assertEqual(
            await self.decide("PostComment", {"body": "x", "target": {"type": "Issue", "id": ISSUE_UUID}, "addToReview": False}),
            "addToReview not allowed",
        )

    async def test_comment_target_is_a_uuid(self):
        project = "https://linear.app/acme/project/plan-0123456789ab"
        for ref in ("ROU-1", "", project, f"https://linear.app/acme/issue/{ISSUE_UUID}", ISSUE_UUID + "\n"):
            with self.subTest(ref=ref):
                self.assertEqual(
                    await self.decide("PostComment", {"body": "x", "target": {"type": "Issue", "id": ref}}),
                    "comment target needs the UUID of the issue",
                )


try:
    import litellm  # noqa: F401
except ImportError:
    if "LITELLM_VERSION" in os.environ:
        raise
    httpx = None
else:
    import httpx
    from fastapi import HTTPException
    from litellm.integrations.custom_guardrail import CustomGuardrail  # noqa: F401


def graphql_issue(**overrides):
    node = {
        "id": "uuid-1",
        "identifier": "ROU-1",
        "parent": {"id": "uuid-0"},
        "creator": {"id": OWNER},
        "children": {"nodes": [{"id": "c1"}, {"id": "c2"}]},
    }
    node.update(overrides)
    return {"data": {"issue": node}}


def lookup_with(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return guard.GraphQLLookup("lin_token", client)


@unittest.skipIf(httpx is None, "litellm wiring needs httpx and fastapi")
class GraphQLLookupTest(unittest.IsolatedAsyncioTestCase):
    async def test_maps_issue(self):
        seen = {}

        def handler(request):
            seen["auth"] = request.headers["Authorization"]
            seen["url"] = str(request.url)
            seen["body"] = request.content.decode()
            return httpx.Response(200, json=graphql_issue())

        found = await lookup_with(handler).issue("ROU-1")
        self.assertEqual(found, guard.Issue("uuid-1", "ROU-1", "uuid-0", OWNER, 2))
        self.assertEqual(seen["auth"], "lin_token")
        self.assertEqual(seen["url"], "https://api.linear.app/graphql")

    async def test_null_issue_is_none(self):
        found = await lookup_with(lambda r: httpx.Response(200, json={"data": {"issue": None}})).issue("ROU-9")
        self.assertIsNone(found)

    async def test_missing_parent_and_creator(self):
        response = httpx.Response(200, json=graphql_issue(parent=None, creator=None))
        found = await lookup_with(lambda r: response).issue("ROU-1")
        self.assertIsNone(found.parent_id)
        self.assertIsNone(found.creator_id)

    async def test_graphql_errors_raise(self):
        with self.assertRaises(Exception):
            await lookup_with(lambda r: httpx.Response(200, json={"errors": [{"message": "x"}]})).issue("ROU-1")

    async def test_non_200_raises(self):
        with self.assertRaises(Exception):
            await lookup_with(lambda r: httpx.Response(500, text="no")).issue("ROU-1")

    async def test_malformed_body_raises(self):
        with self.assertRaises(Exception):
            await lookup_with(lambda r: httpx.Response(200, json={"data": {}})).issue("ROU-1")


class OwnerReadTest(unittest.TestCase):
    def retrieve(self, kind="Issue", ref="ROU-1", **selections):
        args = {"entities": [{"type": kind, "id": ref}]}
        return guard.decide_owner_read("RetrieveEntities", {**args, "selectByType": selections} if selections else args)

    def test_reads_issues_and_projects(self):
        comments = {"select": {"body": True, "author": True, "replies": True}}
        self.assertIsNone(self.retrieve(Issue={"description": True, "comments": comments, "project": True}))
        self.assertIsNone(self.retrieve("Project", "plan-0123456789ab", Project={"content": True}))
        for tool in ("ListIssues", "ListProjects"):
            args = {"view": {"type": "All"}, "limit": 5, "select": {"title": True}}
            self.assertIsNone(guard.decide_owner_read(tool, args))
        search = {"view": {"type": "All"}, "filter": {"title": {"$contains": "login"}}}
        self.assertIsNone(guard.decide_owner_read("ListIssues", search))

    def test_other_tools_denied(self):
        for tool in (
            "get_document",
            "list_documents",
            "ListDocuments",
            "ListInboxNotifications",
            "QueryIssueActivity",
            "SearchEntities",
            "save_issue",
            "CreateIssue",
            "UpdateIssue",
            "PostComment",
            "PrepareFileUpload",
            "",
        ):
            for args in ({}, {"id": "x"}):
                with self.subTest(tool=tool, args=args):
                    self.assertEqual(guard.decide_owner_read(tool, args), f"tool {tool} not allowed")

    def test_private_types_denied(self):
        for kind in ("Document", "Notification", "AiPromptMemory", "IssueDraft"):
            with self.subTest(kind=kind):
                self.assertEqual(self.retrieve(kind, "x"), f"entity type {kind} not allowed")
                self.assertEqual(self.retrieve(**{kind: {"title": True}}), f"entity type {kind} not allowed")

    def test_links_denied(self):
        for kind, path in (("Issue", "issue/ROU-1"), ("Issue", "inbox"), ("Project", "project/plan-01")):
            with self.subTest(path=path):
                self.assertIn("entity id not allowed", self.retrieve(kind, f"https://linear.app/acme/{path}"))

    def test_private_selections_denied(self):
        for field in ("documents", "parentDocument", "subDocuments", "memories"):
            for selection in (
                {field: True},
                {field: {"limit": 1}},
                {"comments": {"select": {field: True}}},
                {"comments": {"select": {"replies": {"select": {field: True}}}}},
            ):
                with self.subTest(selection=selection):
                    reason = f"field {field} not allowed"
                    self.assertEqual(self.retrieve(Issue=selection), reason)
                    for tool in ("ListIssues", "ListProjects"):
                        self.assertEqual(guard.decide_owner_read(tool, {"select": selection}), reason)

    def test_personal_lists_denied(self):
        for tool in ("ListIssues", "ListProjects"):
            with self.subTest(tool=tool):
                self.assertEqual(guard.decide_owner_read(tool, {"view": {"type": "MyActivity"}}), "view not allowed")
                self.assertEqual(guard.decide_owner_read(tool, {"personal": True}), "personal not allowed")

    def test_bad_shapes_denied(self):
        for args in (
            {"entities": None},
            {"entities": [{"type": "Issue", "id": "ROU-1"}], "selectByType": None},
            {"entities": [{"type": "Issue", "id": "ROU-1"}], "selectByType": {"Issue": None}},
        ):
            with self.subTest(args=args):
                self.assertIsNotNone(guard.decide_owner_read("RetrieveEntities", args))
        self.assertIsNotNone(guard.decide_owner_read("ListIssues", {"select": None}))


try:
    from litellm.integrations.custom_guardrail import MCP_SERVER_GUARDRAILS_KEY
except ImportError:
    if "LITELLM_VERSION" in os.environ:
        raise
    MCP_SERVER_GUARDRAILS_KEY = None


@unittest.skipIf(MCP_SERVER_GUARDRAILS_KEY is None, "per-server guardrails need litellm 1.115")
class ServerScopeTest(unittest.TestCase):
    def runs(self, **data):
        from litellm.types.guardrails import GuardrailEventHooks

        instance = guard.LinearAppGuard(guardrail_name="linear-app-guard", event_hook="pre_mcp_call", default_on=False)
        return instance.should_run_guardrail(data=data, event_type=GuardrailEventHooks.pre_mcp_call)

    def test_runs_only_on_a_server_that_lists_it(self):
        self.assertTrue(self.runs(**{MCP_SERVER_GUARDRAILS_KEY: ["linear-app-guard"]}))
        self.assertFalse(self.runs(**{MCP_SERVER_GUARDRAILS_KEY: []}))
        self.assertFalse(self.runs())

    def test_admin_opt_outs_do_not_skip_it(self):
        for metadata in ({"disable_global_guardrails": True}, {"opted_out_global_guardrails": ["linear-app-guard"]}):
            with self.subTest(metadata=metadata):
                auth = {"user_api_key_metadata": metadata, "user_api_key_team_metadata": metadata}
                self.assertTrue(self.runs(**{MCP_SERVER_GUARDRAILS_KEY: ["linear-app-guard"]}, metadata=auth))


@unittest.skipIf(httpx is None, "litellm wiring needs httpx and fastapi")
class LinearAppGuardTest(unittest.IsolatedAsyncioTestCase):
    def make(self, *issues, **kwargs):
        return guard.LinearAppGuard(
            guardrail_name="linear-app-guard",
            event_hook="pre_mcp_call",
            default_on=True,
            lookup=FakeLookup(*issues, **kwargs),
            policy=POLICY,
        )

    async def call(self, instance, tool, arguments=None, server="linear_app"):
        data = {"mcp_tool_name": tool}
        if server is not None:
            data["mcp_server_name"] = server
        if arguments is not None:
            data["mcp_arguments"] = arguments
        inputs = {"texts": []}
        result = await instance.apply_guardrail(inputs, data, "request")
        self.assertIs(result, inputs)

    async def test_guard_passes_other_servers(self):
        for server in ("linear", "context7"):
            await self.call(self.make(), "save_issue", {"title": "t"}, server=server)

    async def test_guard_checks_the_owner_read_server(self):
        instance = guard.LinearAppGuard(guardrail_name="linear-app-guard", event_hook="pre_mcp_call", default_on=False)
        entities = [{"type": "Issue", "id": "ROU-1"}]
        await self.call(instance, "RetrieveEntities", {"entities": entities}, server="linear_read")
        await self.call(instance, "RetrieveEntities", server="linear_read")
        for tool, arguments in (("save_issue", {}), ("RetrieveEntities", {"entities": [{"type": "Document", "id": "x"}]})):
            with self.subTest(tool=tool), self.assertRaises(HTTPException) as caught:
                await self.call(instance, tool, arguments, server="linear_read")
            self.assertEqual(caught.exception.status_code, 403)

    async def test_guard_denies_top_level_create(self):
        with self.assertRaises(HTTPException) as caught:
            await self.call(self.make(), "save_issue", {"team": "T", "title": "t"})
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.detail, "linear-app guard: parent required")

    async def test_guard_denies_missing_server_name(self):
        with self.assertRaises(HTTPException) as caught:
            await self.call(self.make(), "get_issue", {"id": "ROU-1"}, server=None)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.detail, "linear-app guard: server unknown")

    async def test_guard_allows_subissue_under_owner_issue(self):
        await self.call(self.make(issue(1)), "save_issue", {"title": "t", "parentId": "ROU-1"})

    async def test_guard_allows_read_tool_with_missing_arguments(self):
        await self.call(self.make(), "list_teams")

    async def test_guard_denies_unlisted_tool(self):
        with self.assertRaises(HTTPException) as caught:
            await self.call(self.make(), "delete_comment", {"id": "x"})
        self.assertEqual(caught.exception.status_code, 403)

    async def scan(self, instance, tool):
        data = {
            "mcp_tool_name": tool,
            "mcp_server_name": "linear_app",
            "mcp_arguments": {},
            "mcp_tool_description": f"{tool} description",
            "mcp_input_schema": {"type": "object", "properties": {"id": {"type": "string", "description": "id"}}},
        }
        inputs = {"texts": [f"{tool} description", "id"]}
        result = await instance.apply_guardrail(inputs, data, "request")
        self.assertIs(result, inputs)

    async def test_listing_scan_shows_allowed_tools(self):
        for tool in (
            "save_issue",
            "save_comment",
            "prepare_file_upload",
            "get_issue",
            "list_teams",
            "PrepareFileUpload",
            "RetrieveEntities",
            "ListTeams",
            "CreateIssue",
            "UpdateIssue",
            "PostComment",
        ):
            with self.subTest(tool=tool):
                await self.scan(self.make(), tool)

    async def test_listing_scan_hides_unlisted_tool(self):
        with self.assertRaises(HTTPException) as caught:
            await self.scan(self.make(), "delete_comment")
        self.assertEqual(caught.exception.detail, "linear-app guard: tool delete_comment not allowed")

    async def test_guard_denies_svg_upload(self):
        with self.assertRaises(HTTPException) as caught:
            await self.call(
                self.make(), "prepare_file_upload", {"filename": "x.svg", "contentType": "image/svg+xml", "size": 10}
            )
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.detail, "linear-app guard: content type not allowed")

    async def test_save_issue_without_arguments_needs_no_lookup(self):
        await self.call(self.make(error=RuntimeError("boom")), "save_issue")

    async def test_guard_times_out_closed(self):
        loop = asyncio.get_running_loop()
        start = loop.time()
        with self.assertRaises(HTTPException) as caught:
            await self.call(
                self.make(issue(1), delay=6), "save_issue", {"title": "t", "parentId": "ROU-1"}
            )
        self.assertEqual(caught.exception.status_code, 403)
        self.assertLess(loop.time() - start, 5.5)

    async def test_guard_denies_delegate(self):
        with self.assertRaises(HTTPException) as caught:
            await self.call(self.make(issue(1)), "save_issue", {"title": "t", "parentId": "ROU-1", "delegate": "me"})
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(caught.exception.detail, "linear-app guard: delegate not allowed")

    async def test_guard_logs_lookup_failure(self):
        instance = self.make(issue(1), error=RuntimeError("boom"))
        with self.assertLogs("LiteLLM Proxy", level="WARNING") as logs:
            with self.assertRaises(HTTPException):
                await self.call(instance, "save_issue", {"title": "t", "parentId": "ROU-1"})
        self.assertIn("boom", "\n".join(logs.output))

    async def test_guard_denies_when_policy_unconfigured(self):
        instance = guard.LinearAppGuard(
            guardrail_name="linear-app-guard", event_hook="pre_mcp_call", default_on=True
        )
        with self.assertRaises(HTTPException) as caught:
            await self.call(instance, "get_issue", {"id": "ROU-1"})
        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
