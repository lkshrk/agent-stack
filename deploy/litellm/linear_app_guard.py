import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Issue:
    id: str
    identifier: str
    parent_id: str | None
    creator_id: str | None
    child_count: int


@dataclass(frozen=True)
class Policy:
    owner_id: str
    app_user_id: str
    max_depth: int = 2
    max_children: int = 8
    walk_cap: int = 10

    def __post_init__(self):
        if not self.owner_id or not self.app_user_id or self.owner_id == self.app_user_id:
            raise ValueError("owner_id and app_user_id must be non-empty and different")


class Lookup(Protocol):
    async def issue(self, ref: str) -> Issue | None: ...


READ_TOOLS = frozenset(
    {
        "get_issue",
        "list_issues",
        "list_comments",
        "get_project",
        "list_projects",
        "list_teams",
        "get_team",
        "list_issue_labels",
        "list_issue_statuses",
        "get_issue_status",
        "list_users",
        "get_user",
        "list_milestones",
        "get_milestone",
        "list_cycles",
        "get_document",
        "list_documents",
        "DescribeEntityTypes",
        "QueryIssueActivity",
    }
)
LIST_TOOLS = frozenset(
    {"ListCycles", "ListDocuments", "ListIssueLabels", "ListIssues", "ListProjects", "ListTeams", "ListUsers"}
)
LIST_KEYS = frozenset(
    """archiveMode filter filters includeGroups includeRetired limit name orderBy orderDirection owners parent query
    select selector skip team view workspace""".split()
)
VIEW_TYPES = frozenset(
    "All Cycle Initiative IssueLabel Project ProjectLabel ProjectMilestone Team User Workspace".split()
)
RETRIEVE_TYPES = frozenset({"Issue", "Document", "Project", "ProjectMilestone", "Team", "User", "WorkflowState"})
MAX_ENTITIES = 10
# Linear adds fields without notice, and some lead to private entities, so only these may be selected.
SELECT_FIELDS = frozenset(
    """addedToProjectAt archivedAt assignee attachments author authorName body botActor canceledAt children color
    comments completedAt completedIssueCountHistory completedScopeHistory content createdAt creator cycle cycleId
    delegate description displayName documents dueDate endsAt estimate estimateScale gitBranchName group groupType
    headings health icon id identifier inheritedFrom isCurrent isGroup isNext isPrevious isResolved isResolvingComment
    issueCountHistory issueStates key labels lead leadTeam links members milestones name number owners parent
    parentDocument parentIssue parentTeam position priority private progress progressRatio project projectMilestone
    quotedText relations replies resolvedAt resolvedBy retired retiredAt role scopeHistory sortOrder startDate
    startedAt startsAt stateHistory stateType statistics status statusType subDocuments subIssues subTeams targetDate
    team teams timezone title trashed triageEnabled updatedAt updatedBy url visibility workspaceLevel""".split()
)
SELECT_OPERATIONS = frozenset({"select", "offset", "limit", "grep"})
NESTED_SELECT_FIELDS = frozenset({"comments", "replies"})

logger = logging.getLogger("LiteLLM Proxy")

LOOKUP_TIMEOUT = 5.0
OWNER_ISSUE_KEYS = frozenset({"id", "links", "blocks", "blockedBy", "relatedTo"})
FORBIDDEN_UPDATE_KEYS = ("state", "team", "duplicateOf", "template", "labels")
ASSIGN_KEYS = ("delegate", "delegateId", "assignee", "assigneeId")
RELATION_KEYS = ("blocks", "blockedBy", "relatedTo", "removeBlocks", "removeBlockedBy", "removeRelatedTo")
MAX_RELATIONS = 10
UPLOAD_EXTENSIONS = {"image/png": (".png",), "image/jpeg": (".jpg", ".jpeg"), "image/webp": (".webp",)}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_FILENAME = 200
UPLOAD_KEYS = frozenset({"filename", "contentType", "size"})
PLAIN_ISSUE_KEYS = frozenset(
    {"title", "description", "priority", "estimate", "dueDate", "project", "milestone", "cycle", "links"}
)
CREATE_KEYS = PLAIN_ISSUE_KEYS | {"parent", "team", "labels", "relationships"}
UPDATE_KEYS = PLAIN_ISSUE_KEYS | {"issue", "parent", "labels", "issueRelations"}
RELATIONSHIPS = {"isBlocking": "blocks", "isBlockedBy": "blockedBy", "isRelatedTo": "relatedTo"}
EPIC = re.compile(r"(?<![^\W_])epic(?![^\W_])")
CALLER_KEYS = {"parentId": "parent", "addLabels": "labels"}


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _norm(name: str) -> str:
    return name.strip().casefold()


def _label_names(key: str, value) -> tuple[list[str] | None, str | None]:
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        return None, f"{key} must be a list of names"
    names = [_norm(name) for name in value]
    if any(UUID.fullmatch(name) for name in names):
        return None, "label ids not allowed, use names"
    return names, None


def _label_error(args: dict, keys: tuple[str, ...]) -> str | None:
    if "removeLabels" in args:
        return "label removal not allowed"
    for key in keys:
        if key not in args:
            continue
        names, error = _label_names(key, args[key])
        if error:
            return error
        if any(EPIC.search(name) for name in names):
            return "label epic not allowed"
    return None


def _upload_error(args: dict) -> str | None:
    content_type = args.get("contentType")
    if not isinstance(content_type, str) or content_type not in UPLOAD_EXTENSIONS:
        return "content type not allowed"
    size = args.get("size")
    if type(size) is not int or not 1 <= size <= MAX_UPLOAD_BYTES:
        return "upload size not allowed"
    name = args.get("filename")
    if (
        not isinstance(name, str)
        or len(name) > MAX_UPLOAD_FILENAME
        or not name.isprintable()
        or any(c in name for c in "/\\")
        or os.path.splitext(name)[1].lower() not in UPLOAD_EXTENSIONS[content_type]
    ):
        return "filename not allowed"
    return None


def _unknown_key(args: dict, allowed: frozenset[str]) -> str | None:
    extra = sorted(set(args) - allowed)
    return f"{extra[0]} not allowed" if extra else None


def _selection_error(selection) -> str | None:
    if not isinstance(selection, dict):
        return "selection must be an object of fields"
    for field, value in selection.items():
        if field not in SELECT_FIELDS:
            return f"field {field} not allowed"
        if value is True:
            continue
        if not isinstance(value, dict) or not set(value) <= SELECT_OPERATIONS:
            return f"field {field}: unknown selection"
        if "select" in value:
            if field not in NESTED_SELECT_FIELDS:
                return f"select in {field} not allowed"
            error = _selection_error(value["select"])
            if error:
                return error
    return None


def _list_error(args: dict) -> str | None:
    error = _unknown_key(args, LIST_KEYS)
    if error:
        return error
    if "view" in args:
        view = args["view"]
        kind = view.get("type") if isinstance(view, dict) else None
        if not isinstance(kind, str) or kind not in VIEW_TYPES:
            return "view not allowed"
    return _selection_error(args["select"]) if "select" in args else None


# Linear resolves a link to whatever it points at and ignores the type given.
ENTITY_ID = re.compile(r"[A-Za-z0-9_-]+")
ENTITY_LINKS = {
    kind: re.compile(r"https://linear\.app/[A-Za-z0-9_-]+/" + path)
    for kind, path in {
        "Issue": r"issue/[A-Za-z][A-Za-z0-9]*-[0-9]+(?:/[A-Za-z0-9_-]+)?",
        "Project": r"project/[A-Za-z0-9_-]+(?:/(?:overview|activity|issues|updates))?",
        "Document": r"document/[A-Za-z0-9_-]+",
    }.items()
}
ENTITY_ID_ERROR = (
    "entity id not allowed: pass the plain id, such as ABC-123, or a linear.app link of the requested type "
    "(Issue, Project or Document) without query or fragment"
)


def _entity_id_allowed(kind: str, ref: str) -> bool:
    link = ENTITY_LINKS.get(kind)
    return bool(ENTITY_ID.fullmatch(ref) or link and link.fullmatch(ref))


def _retrieve_error(args: dict) -> str | None:
    error = _unknown_key(args, frozenset({"entities", "selectByType"}))
    if error:
        return error
    entities = args.get("entities")
    if not isinstance(entities, list) or not all(
        isinstance(entity, dict) and set(entity) == {"type", "id"} and isinstance(entity["id"], str) and entity["id"]
        for entity in entities
    ):
        return "entities must be a list of types and ids"
    if not 1 <= len(entities) <= MAX_ENTITIES:
        return f"entities must name 1 to {MAX_ENTITIES}"
    selections = args.get("selectByType", {})
    if not isinstance(selections, dict):
        return "selectByType must be an object"
    for kind in [entity["type"] for entity in entities] + list(selections):
        if not isinstance(kind, str) or kind not in RETRIEVE_TYPES:
            return f"entity type {kind} not allowed"
    if not all(_entity_id_allowed(entity["type"], entity["id"]) for entity in entities):
        return ENTITY_ID_ERROR
    return next(filter(None, map(_selection_error, selections.values())), None)


OWNER_READ_LISTS = frozenset({"ListIssues", "ListProjects"})
DOCUMENT_FIELDS = frozenset({"documents", "parentDocument", "subDocuments"})


def _document_field(selection: dict) -> str | None:
    for field, value in selection.items():
        if field in DOCUMENT_FIELDS:
            return field
        nested = _document_field(value.get("select", {})) if isinstance(value, dict) else None
        if nested:
            return nested
    return None


def decide_owner_read(tool: str, args: dict) -> str | None:
    if tool == "DescribeEntityTypes" or (tool == "RetrieveEntities" and not args):
        return None
    if tool in OWNER_READ_LISTS:
        error = _list_error(args)
        selections = [args.get("select", {})]
    elif tool == "RetrieveEntities":
        error = _retrieve_error(args)
        selections = args.get("selectByType", {})
        if not error:
            if "Document" in selections or any(entity["type"] == "Document" for entity in args["entities"]):
                return "entity type Document not allowed"
            if not all(ENTITY_ID.fullmatch(entity["id"]) for entity in args["entities"]):
                return "entity id not allowed: pass the plain id, such as ABC-123, not a link"
            selections = selections.values()
    else:
        return f"tool {tool} not allowed"
    if error:
        return error
    field = next(filter(None, map(_document_field, selections)), None)
    return f"field {field} not allowed" if field else None


class _Denied(Exception):
    pass


class _MemoLookup:
    def __init__(self, lookup: Lookup):
        self._lookup = lookup
        self._tasks: dict[str, asyncio.Task] = {}

    async def issue(self, ref: str) -> Issue | None:
        task = self._tasks.get(ref)
        if task is None:
            task = self._tasks[ref] = asyncio.ensure_future(self._lookup.issue(ref))
        found = await asyncio.shield(task)
        if found is not None:
            self._tasks.setdefault(found.id, task)
            self._tasks.setdefault(found.identifier, task)
        return found

    def close(self) -> None:
        for task in self._tasks.values():
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()


async def _walk(
    start: Issue, lookup: Lookup, policy: Policy, moving: str | None = None
) -> tuple[Issue | None, int, str | None]:
    seen = {start.id}
    node = start
    while node.parent_id:
        if len(seen) >= policy.walk_cap:
            return None, len(seen), "parent chain too long"
        node = await lookup.issue(node.parent_id)
        if node is None:
            return None, len(seen), "parent chain broken"
        if node.id in seen or node.id == moving:
            return None, len(seen), "parent chain loops"
        seen.add(node.id)
    return node, len(seen), None


async def _check_parent(
    parent: Issue, lookup: Lookup, policy: Policy, moving: str | None = None
) -> tuple[str | None, Issue | None]:
    root, depth, error = await _walk(parent, lookup, policy, moving)
    if error:
        return error, None
    if root.creator_id != policy.owner_id:
        return "root issue is not owner-created", None
    if depth > policy.max_depth:
        return "sub-issue depth exceeds limit", None
    if parent.child_count >= policy.max_children:
        return "parent has too many children", None
    return None, root


def _relation_refs(args: dict) -> tuple[set[str], str | None]:
    refs: set[str] = set()
    for key in RELATION_KEYS:
        if key not in args:
            continue
        value = args[key]
        if not isinstance(value, list) or not all(isinstance(ref, str) and ref for ref in value):
            return refs, f"{key} must be a list of issue ids"
        refs.update(value)
    if len(refs) > MAX_RELATIONS:
        return refs, "too many relations"
    return refs, None


async def _relations_error(refs: set[str], root: Issue, lookup: Lookup, policy: Policy) -> str | None:
    async def check(ref: str) -> None:
        found = await lookup.issue(ref)
        if found is None:
            raise _Denied("relation target not found")
        target_root, _, error = await _walk(found, lookup, policy)
        if error:
            raise _Denied(f"relation target: {error}")
        if target_root.id != root.id:
            raise _Denied("relation target outside the issue's root")

    try:
        async with asyncio.TaskGroup() as group:
            for ref in sorted(refs):
                group.create_task(check(ref))
    except ExceptionGroup as group:
        denied = group.subgroup(_Denied)
        if denied is None:
            raise
        return str(denied.exceptions[0])
    return None


async def _create(args: dict, lookup: Lookup, policy: Policy) -> str | None:
    ref = args.get("parentId")
    if not isinstance(ref, str) or not ref:
        return "parent required"
    for key in ("template", "state", "duplicateOf"):
        if key in args:
            return f"{key} not allowed"
    error = _label_error(args, ("labels", "addLabels"))
    if error:
        return error
    refs, error = _relation_refs(args)
    if error:
        return error
    parent = await lookup.issue(ref)
    if parent is None:
        return "parent not found"
    error, root = await _check_parent(parent, lookup, policy)
    if error or not refs:
        return error
    return await _relations_error(refs, root, lookup, policy)


async def _update(args: dict, lookup: Lookup, policy: Policy) -> str | None:
    target = await lookup.issue(args["id"])
    if target is None:
        return "target issue not found"
    owner_issue = target.creator_id != policy.app_user_id
    if owner_issue:
        extra = set(args) - OWNER_ISSUE_KEYS
        if extra:
            return f"owner issue: {sorted(extra)[0]} not allowed"
    for key in FORBIDDEN_UPDATE_KEYS:
        if key in args:
            return f"{key} not allowed"
    error = _label_error(args, ("addLabels",))
    if error:
        return error
    refs, error = _relation_refs(args)
    if error:
        return error
    root = None
    if "parentId" in args:
        ref = args["parentId"]
        if not isinstance(ref, str) or not ref:
            return "detaching parent not allowed"
        parent = await lookup.issue(ref)
        if parent is None:
            return "parent not found"
        if parent.id == target.id:
            return "parent chain loops"
        if parent.id != target.parent_id:
            if target.child_count > 0:
                return "moving an issue with children not allowed"
            error, root = await _check_parent(parent, lookup, policy, moving=target.id)
            if error:
                return error
    if not refs:
        return None
    if root is None:
        root, _, error = await _walk(target, lookup, policy)
        if error:
            return error
        if root.creator_id != policy.owner_id:
            return "root issue is not owner-created"
    return await _relations_error(refs, root, lookup, policy)


async def _save_issue(args: dict, lookup: Lookup, policy: Policy) -> str | None:
    for key in ASSIGN_KEYS:
        if key in args:
            return f"{key} not allowed"
    if "id" in args and (not isinstance(args["id"], str) or not args["id"]):
        return "invalid id"
    memo = _MemoLookup(lookup)
    try:
        return await (_update if "id" in args else _create)(args, memo, policy)
    finally:
        memo.close()


def _id_of(key: str, value) -> str:
    if not isinstance(value, dict) or set(value) != {"id"} or not isinstance(value["id"], str) or not value["id"]:
        raise _Denied(f"{key} must be an object with only an id")
    return value["id"]


def _names_of(labels) -> list[str]:
    if not isinstance(labels, list) or not all(isinstance(label, dict) and set(label) == {"name"} for label in labels):
        raise _Denied('labels must be a list of {"name": "..."} objects')
    return [label["name"] for label in labels]


def _added_names(operations) -> list[str]:
    if not isinstance(operations, list) or not all(isinstance(operation, dict) for operation in operations):
        raise _Denied("labels must be a list of operations")
    names = []
    for operation in operations:
        if operation.get("type") != "add":
            raise _Denied("label removal not allowed")
        if set(operation) != {"type", "labels"}:
            raise _Denied("label ids not allowed, use names")
        names += _names_of(operation["labels"])
    return names


def _relations_of(key: str, value) -> dict[str, list[str]]:
    if not isinstance(value, list) or not all(isinstance(relation, dict) and len(relation) == 1 for relation in value):
        raise _Denied(f"{key} must be a list of single relations")
    relations: dict[str, list[str]] = {}
    for relation in value:
        ((kind, ref),) = relation.items()
        if kind not in RELATIONSHIPS:
            raise _Denied(f"{key}: {kind} not allowed")
        if not isinstance(ref, str) or not ref:
            raise _Denied(f"{key}: {kind} must be an issue id")
        relations.setdefault(RELATIONSHIPS[kind], []).append(ref)
    return relations


def _as_save_issue(tool: str, args: dict) -> dict:
    creating = tool == "CreateIssue"
    error = _unknown_key(args, CREATE_KEYS if creating else UPDATE_KEYS)
    if error:
        raise _Denied(error)
    saved = {key: value for key, value in args.items() if key in PLAIN_ISSUE_KEYS or key == "team"}
    if not creating:
        if "issue" not in args:
            raise _Denied("issue required")
        saved["id"] = _id_of("issue", args["issue"])
    if "parent" in args:
        detaching = args["parent"] is None and not creating
        saved["parentId"] = None if detaching else _id_of("parent", args["parent"])
    if "labels" in args:
        if creating:
            saved["labels"] = _names_of(args["labels"])
        else:
            saved["addLabels"] = _added_names(args["labels"])
    relations = "relationships" if creating else "issueRelations"
    if relations in args:
        saved.update(_relations_of(relations, args[relations]))
    return saved


def _comment_error(args: dict) -> str | None:
    error = _unknown_key(args, frozenset({"body", "target"}))
    if error:
        return error
    target = args.get("target")
    if (
        not isinstance(target, dict)
        or set(target) != {"type", "id"}
        or target["type"] != "Issue"
        or not isinstance(target["id"], str)
    ):
        return "comment target must be an issue"
    if not UUID.fullmatch(target["id"]):
        return "comment target needs the UUID of the issue"
    return None


async def decide(tool: str, args: dict, lookup: Lookup, policy: Policy, timeout: float = LOOKUP_TIMEOUT) -> str | None:
    if tool in READ_TOOLS or tool == "save_comment":
        return None
    if tool == "prepare_file_upload":
        return _upload_error(args) if args else None
    if tool == "PrepareFileUpload":
        return _unknown_key(args, UPLOAD_KEYS) or _upload_error(args) if args else None
    if tool in LIST_TOOLS:
        return _list_error(args)
    if tool == "RetrieveEntities":
        return _retrieve_error(args) if args else None
    if tool == "PostComment":
        return _comment_error(args) if args else None
    if tool not in ("save_issue", "CreateIssue", "UpdateIssue"):
        return f"tool {tool} not allowed"
    # LiteLLM's tools/list scan sends no arguments; Linear rejects an argumentless write.
    if not args:
        return None
    if tool != "save_issue":
        try:
            args = _as_save_issue(tool, args)
        except _Denied as denied:
            return str(denied)
    try:
        error = await asyncio.wait_for(_save_issue(args, lookup, policy), timeout)
    except Exception:
        logger.warning("linear-app guard: lookup failed", exc_info=True)
        return "lookup failed"
    if error and tool != "save_issue":
        return " ".join(CALLER_KEYS.get(word, word) for word in error.split(" "))
    return error


try:
    import httpx
    from fastapi import HTTPException
    from litellm.integrations.custom_guardrail import CustomGuardrail
except ImportError:
    CustomGuardrail = None

GRAPHQL_URL = "https://api.linear.app/graphql"
GRAPHQL_TIMEOUT = 4.0
ISSUE_QUERY = (
    "query($id:String!){ issue(id:$id){ id identifier parent{ id } creator{ id } "
    "children(first:50){ nodes{ id } } } }"
)
SERVER_NAME = "linear_app"
OWNER_READ_SERVER = "linear_read"


class GraphQLLookup:
    def __init__(self, token: str, client: "httpx.AsyncClient"):
        self._token = token
        self._client = client

    async def issue(self, ref: str) -> Issue | None:
        response = await self._client.post(
            GRAPHQL_URL,
            json={"query": ISSUE_QUERY, "variables": {"id": ref}},
            headers={"Authorization": self._token},
            timeout=GRAPHQL_TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        if body.get("errors"):
            raise RuntimeError(f"linear graphql errors: {body['errors']}")
        node = body["data"]["issue"]
        if node is None:
            return None
        return Issue(
            id=node["id"],
            identifier=node["identifier"],
            parent_id=(node["parent"] or {}).get("id"),
            creator_id=(node["creator"] or {}).get("id"),
            child_count=len(node["children"]["nodes"]),
        )


if CustomGuardrail is not None:

    class LinearAppGuard(CustomGuardrail):
        def __init__(self, lookup: Lookup | None = None, policy: Policy | None = None, **kwargs):
            super().__init__(**kwargs)
            self._lookup = lookup
            self._policy = policy

        def _resolve(self) -> tuple[Lookup, Policy]:
            if self._policy is None:
                self._policy = Policy(os.environ["LINEAR_OWNER_ID"], os.environ["LINEAR_APP_USER_ID"])
            if self._lookup is None:
                self._lookup = GraphQLLookup(os.environ["LINEAR_API_KEY"], httpx.AsyncClient())
            return self._lookup, self._policy

        async def apply_guardrail(self, inputs, request_data: dict, input_type, logging_obj=None):
            server = request_data.get("mcp_server_name")
            if not server:
                raise HTTPException(status_code=403, detail="linear-app guard: server unknown")
            tool, arguments = request_data.get("mcp_tool_name") or "", request_data.get("mcp_arguments") or {}
            if server == OWNER_READ_SERVER:
                reason = decide_owner_read(tool, arguments)
                if reason:
                    raise HTTPException(status_code=403, detail=f"linear-app guard: {reason}")
                return inputs
            if server != SERVER_NAME:
                return inputs
            try:
                lookup, policy = self._resolve()
            except Exception:
                logger.warning("linear-app guard: not configured", exc_info=True)
                raise HTTPException(status_code=403, detail="linear-app guard: not configured")
            reason = await decide(tool, arguments, lookup, policy)
            if reason:
                raise HTTPException(status_code=403, detail=f"linear-app guard: {reason}")
            return inputs
