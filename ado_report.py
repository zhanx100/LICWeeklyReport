"""Azure DevOps data collection for the standalone LIC Testing Report app."""

import base64
import concurrent.futures
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


ORGANIZATION_URL = "https://dev.azure.com/aspentechnology"
PROJECT = "AspenTech SAFe"
API_VERSION = "7.1"
MAX_QUERY_RESULTS = 20000
MAX_WORK_ITEM_ID = 2147483647
REVISION_PAGE_SIZE = 200
REPORT_TZ = timezone(timedelta(hours=8))
TARGET_EMAILS = {
    "lulu.deng@emerson.com": "Lulu Deng",
    "xiaoyang.zhang@emerson.com": "Xiaoyang Zhang",
    "wenjun.xiang@emerson.com": "Wenjun Xiang",
    "diego.gomez@emerson.com": "Diego Gomez",
}
TARGET_DISPLAY_NAMES = {
    "deng, lulu": "lulu.deng@emerson.com",
    "zhang, xiaoyang": "xiaoyang.zhang@emerson.com",
    "xiang, wenjun": "wenjun.xiang@emerson.com",
    "gomez, diego": "diego.gomez@emerson.com",
}
REQUIRED_TAGS = {"InstallQE", "NewFeatureTC", "SHQE", "MXQE"}
TEAM_AREAS = [
    {
        "key": "Nexus",
        "heading": "Nexus (V16.x Licensing)",
        "area": r"AspenTech SAFe\Shared Service ART\Nexus",
    },
    {
        "key": "Foundry",
        "heading": "Foundry (V16.x/V15.x Installataion)",
        "area": r"AspenTech SAFe\Shared Service ART\Foundry",
    },
    {
        "key": "Atlas",
        "heading": "Atlas (V16.x Components)",
        "area": r"AspenTech SAFe\Shared Service ART\Atlas",
    },
]
STORY_FIELDS = [
    "System.Id",
    "System.WorkItemType",
    "System.Title",
    "System.State",
    "System.AreaPath",
    "System.IterationPath",
    "System.Tags",
]
LINKED_FIELDS = [
    "System.Id",
    "System.WorkItemType",
    "System.Title",
    "System.State",
    "System.AssignedTo",
]
BUG_FIELDS = [
    "System.Id",
    "System.WorkItemType",
    "System.Title",
    "System.State",
    "System.AreaPath",
    "System.AssignedTo",
    "System.CreatedBy",
    "System.CreatedDate",
    "System.ChangedBy",
    "System.ChangedDate",
    "Microsoft.VSTS.Common.ClosedBy",
    "Microsoft.VSTS.Common.ClosedDate",
    "Microsoft.VSTS.Common.Priority",
    "Custom.DefectPriority",
]
TESTED_BY_FORWARD = "Microsoft.VSTS.Common.TestedBy-Forward"


class AzureDevOpsError(RuntimeError):
    """A query or work-item request failed."""


class AuthenticationError(AzureDevOpsError):
    """The PAT is invalid or does not have the requested project access."""


def parse_reporting_period(start_text, end_text):
    date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    if not date_pattern.fullmatch(start_text or "") or not date_pattern.fullmatch(end_text or ""):
        raise ValueError("Enter both dates using YYYY-MM-DD.")
    try:
        start_date = datetime.strptime(start_text, "%Y-%m-%d").date()
        end_date = datetime.strptime(end_text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Enter valid calendar dates using YYYY-MM-DD.") from exc
    if start_date > end_date:
        raise ValueError("The start date must not be after the end date.")

    start_local = datetime.combine(start_date, datetime.min.time(), REPORT_TZ)
    end_local = datetime.combine(end_date + timedelta(days=1), datetime.min.time(), REPORT_TZ)
    return (
        start_date,
        end_date,
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
    )


def parse_ado_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_in_interval(value, start_utc, end_utc):
    parsed = parse_ado_datetime(value)
    return parsed is not None and start_utc <= parsed < end_utc


def exact_tags(value):
    if not value:
        return set()
    return {tag.strip() for tag in str(value).split(";") if tag.strip()}


def is_descendant_or_same(path, ancestor):
    if not path or not ancestor:
        return False
    path = str(path).strip("\\").casefold()
    ancestor = str(ancestor).strip("\\").casefold()
    return path == ancestor or path.startswith(ancestor + "\\")


def identity_email(value):
    if isinstance(value, dict):
        candidates = [
            value.get("uniqueName"),
            value.get("mailAddress"),
            value.get("descriptor"),
        ]
        display_name = value.get("displayName", "")
    else:
        candidates = [value]
        display_name = str(value or "").split("<", 1)[0].strip()

    has_email = False
    for candidate in candidates:
        if not candidate:
            continue
        text = str(candidate).strip()
        match = re.search(r"<([^<>]+@[^<>]+)>", text)
        email = match.group(1) if match else text
        email = email.casefold()
        if email in TARGET_EMAILS:
            return email
        if "@" in email:
            has_email = True

    if has_email:
        return None
    normalized_name = str(display_name).split(" EMR ", 1)[0].strip().casefold()
    return TARGET_DISPLAY_NAMES.get(normalized_name)


def display_identity(value):
    if not value:
        return ""
    email = identity_email(value)
    if email:
        return TARGET_EMAILS[email]
    if isinstance(value, dict):
        text = str(value.get("displayName") or value.get("uniqueName") or "")
    else:
        text = str(value).split("<", 1)[0].strip()
    text = re.split(r"\s+EMR\s+", text, maxsplit=1)[0].strip()
    return text


def _field(item, name, default=""):
    return (item.get("fields") or {}).get(name, default)


def _escape_wiql(value):
    return str(value).replace("'", "''")


def _canonical_iteration_path(value):
    parts = [part for part in str(value or "").replace("/", "\\").split("\\") if part]
    if parts and parts[0].casefold() == PROJECT.casefold():
        parts = parts[1:]
    if parts and parts[0].casefold() == "iteration":
        parts = parts[1:]
    return PROJECT + ("\\" + "\\".join(parts) if parts else "")


def resolve_iteration_inputs(client, input_values):
    tree = client.get_iteration_tree()
    nodes = []

    def visit(node):
        if not isinstance(node, dict):
            return
        name = str(node.get("name") or "")
        raw_path = node.get("path")
        if name and raw_path:
            canonical_path = _canonical_iteration_path(raw_path)
            if canonical_path.casefold() == PROJECT.casefold():
                for child in node.get("children") or []:
                    visit(child)
                return
            nodes.append(
                {
                    "name": name,
                    "path": canonical_path,
                }
            )
        for child in node.get("children") or []:
            visit(child)

    visit(tree)
    resolved = []
    seen_paths = set()
    for raw_input in input_values:
        user_input = (raw_input or "").strip()
        if not user_input:
            continue
        normalized = user_input.replace("/", "\\").strip("\\")
        candidate = _canonical_iteration_path(normalized).casefold()
        relative = normalized.casefold()
        matches = {}
        for node in nodes:
            full_path = node["path"]
            canonical = full_path.casefold()
            without_project = canonical[len(PROJECT) + 1 :] if canonical.startswith(PROJECT.casefold() + "\\") else canonical
            if (
                canonical == candidate
                or node["name"].casefold() == relative
                or without_project == relative
                or without_project.endswith("\\" + relative)
                or canonical.endswith("\\" + relative)
            ):
                matches[canonical] = node
        if len(matches) != 1:
            if not matches:
                raise ValueError(
                    "Iteration {!r} was not found. Enter its name or full iteration path.".format(user_input)
                )
            raise ValueError(
                "Iteration {!r} is ambiguous. Enter its full iteration path.".format(user_input)
            )
        node = next(iter(matches.values()))
        path_key = node["path"].casefold()
        if path_key in seen_paths:
            continue
        seen_paths.add(path_key)
        resolved.append(
            {
                "input": user_input,
                "name": node["name"],
                "path": node["path"],
            }
        )
    if not resolved:
        raise ValueError("Enter at least one iteration.")
    return resolved


class AdoClient:
    def __init__(self, credential, timeout=30, progress=None, *, auth_type="pat"):
        credential = (credential or "").strip()
        if not credential:
            raise ValueError("An Azure DevOps credential is required.")
        if auth_type == "pat":
            self._authorization = "Basic " + base64.b64encode(
                (":" + credential).encode("utf-8")
            ).decode("ascii")
        elif auth_type == "bearer":
            self._authorization = "Bearer " + credential
        else:
            raise ValueError("Unsupported Azure DevOps authentication type.")
        self.timeout = timeout
        self.progress = progress or (lambda _message: None)
        self.project_url = "{}/{}".format(
            ORGANIZATION_URL,
            urllib.parse.quote(PROJECT, safe=""),
        )

    def clear_credentials(self):
        self._authorization = ""

    def _request_json(self, method, url, payload=None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": self._authorization,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"

        for attempt in range(4):
            request = urllib.request.Request(
                url,
                data=body,
                headers=headers,
                method=method,
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8-sig"))
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    raise AuthenticationError(
                        "Azure DevOps did not accept the saved PAT (HTTP 401). "
                        "Check that it is active and includes Work Items (Read). "
                        "If you replaced it, remove the LIC Testing Report Publisher credential from Windows Credential Manager and try again."
                    ) from None
                if exc.code == 403:
                    raise AuthenticationError(
                        "The Azure DevOps PAT owner does not have Work Items (Read) access to the AspenTech SAFe project (HTTP 403). "
                        "Use a PAT owned by an account with project access or contact your administrator."
                    ) from None
                if exc.code == 404:
                    raise AzureDevOpsError(
                        "Azure DevOps returned 404. Check the organization and project configuration."
                    ) from None
                if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                    retry_after = exc.headers.get("Retry-After")
                    try:
                        delay = min(max(float(retry_after), 1.0), 10.0)
                    except (TypeError, ValueError):
                        delay = 1.5 * (attempt + 1)
                    time.sleep(delay)
                    continue
                raise AzureDevOpsError(
                    "Azure DevOps request failed with HTTP {} ({} {}).".format(
                        exc.code, method, urllib.parse.urlsplit(url).path
                    )
                ) from None
            except urllib.error.URLError as exc:
                raise AzureDevOpsError(
                    "Could not connect to Azure DevOps: {}.".format(exc.reason)
                ) from None
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AzureDevOpsError(
                    "Azure DevOps returned an invalid JSON response."
                ) from exc
        raise AzureDevOpsError("Azure DevOps request failed after retries.")

    def test_connection(self):
        self.query_wiql(
            "SELECT [System.Id] FROM WorkItems "
            "WHERE [System.TeamProject] = @project",
            top=1,
        )

    def query_wiql(self, wiql, top=MAX_QUERY_RESULTS):
        query_limit = min(top, MAX_QUERY_RESULTS)
        ordered_wiql = wiql.rstrip().rstrip(";")
        if not re.search(r"\bORDER\s+BY\b", ordered_wiql, re.IGNORECASE):
            ordered_wiql += " ORDER BY [System.Id] ASC"
        items = self._query_wiql_page(ordered_wiql, query_limit)
        if top < MAX_QUERY_RESULTS or len(items) < query_limit:
            return items

        # WIQL has a hard result cap. Re-run saturated queries in disjoint ID
        # ranges, splitting any range that still reaches the cap.
        last_initial_id = max(items)
        pending = [
            (1, last_initial_id + 1),
            (last_initial_id + 1, MAX_WORK_ITEM_ID + 1),
        ]
        complete_ids = set()
        while pending:
            lower_id, upper_id = pending.pop()
            if lower_id >= upper_id:
                continue
            base_query = wiql.rstrip().rstrip(";")
            range_clause = "[System.Id] >= {} AND [System.Id] < {}".format(
                lower_id,
                upper_id,
            )
            order_by = re.search(r"\bORDER\s+BY\b", base_query, re.IGNORECASE)
            if order_by:
                range_query = "{} AND {} {}".format(
                    base_query[: order_by.start()].rstrip(),
                    range_clause,
                    base_query[order_by.start() :],
                )
            else:
                range_query = "{} AND {}".format(base_query, range_clause)
            range_items = self._query_wiql_page(range_query, query_limit)
            if len(range_items) >= query_limit:
                if upper_id - lower_id <= 1:
                    raise AzureDevOpsError(
                        "A work-item ID range reached the query limit and cannot be partitioned further."
                    )
                midpoint = lower_id + (upper_id - lower_id) // 2
                pending.extend(
                    [(midpoint, upper_id), (lower_id, midpoint)]
                )
            else:
                complete_ids.update(range_items)
        return sorted(complete_ids)

    def _query_wiql_page(self, wiql, top):
        query = urllib.parse.urlencode(
            {"$top": top, "timePrecision": "true", "api-version": API_VERSION}
        )
        result = self._request_json(
            "POST",
            "{}/_apis/wit/wiql?{}".format(self.project_url, query),
            {"query": wiql},
        )
        return [
            int(item["id"])
            for item in result.get("workItems") or []
            if item.get("id") is not None
        ]

    def get_iteration_tree(self):
        query = urllib.parse.urlencode(
            {"$depth": 20, "api-version": API_VERSION}
        )
        return self._request_json(
            "GET",
            "{}/_apis/wit/classificationnodes/Iterations?{}".format(
                self.project_url, query
            ),
        )

    def get_work_item(self, work_item_id, fields, relations=False):
        query_values = {"api-version": API_VERSION}
        if fields and not relations:
            query_values["fields"] = ",".join(fields)
        if relations:
            query_values["$expand"] = "relations"
        query = urllib.parse.urlencode(query_values)
        return self._request_json(
            "GET",
            "{}/_apis/wit/workitems/{}?{}".format(
                self.project_url, int(work_item_id), query
            ),
        )

    def get_work_items(self, ids, fields):
        unique_ids = list(dict.fromkeys(int(item_id) for item_id in ids))
        records = {}
        for offset in range(0, len(unique_ids), 200):
            batch = unique_ids[offset : offset + 200]
            result = self._request_json(
                "POST",
                "{}/_apis/wit/workitemsbatch?api-version={}".format(
                    self.project_url, API_VERSION
                ),
                {"ids": batch, "fields": fields},
            )
            for item in result.get("value") or []:
                records[int(item["id"])] = item
        missing = set(unique_ids) - set(records)
        if missing:
            raise AzureDevOpsError(
                "Azure DevOps did not return linked work items: {}.".format(
                    ", ".join(str(item_id) for item_id in sorted(missing))
                )
            )
        return records

    def get_revisions(self, work_item_id):
        revisions = []
        skip = 0
        while True:
            query = urllib.parse.urlencode(
                {
                    "$top": REVISION_PAGE_SIZE,
                    "$skip": skip,
                    "api-version": API_VERSION,
                }
            )
            result = self._request_json(
                "GET",
                "{}/_apis/wit/workitems/{}/revisions?{}".format(
                    self.project_url, int(work_item_id), query
                ),
            )
            page = result.get("value") or []
            if not page:
                break
            revisions.extend(page)
            skip += len(page)
            if len(page) < REVISION_PAGE_SIZE:
                break
        revisions.sort(key=lambda item: int(item.get("rev", 0)))
        return revisions


def _parallel_map(function, identifiers, max_workers=6):
    identifiers = list(identifiers)
    if not identifiers:
        return {}
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(function, identifier): identifier
            for identifier in identifiers
        }
        for future in concurrent.futures.as_completed(futures):
            identifier = futures[future]
            results[identifier] = future.result()
    return results


def _revisions_state(revisions):
    if not revisions:
        raise AzureDevOpsError("Azure DevOps returned no revisions for a work item.")
    fields = revisions[-1].get("fields") or {}
    return fields.get("System.State")


def _state_transitions(revisions, start_utc, end_utc):
    return [
        transition
        for transition in _all_state_transitions(revisions)
        if start_utc <= transition["date"] < end_utc
    ]


def _all_state_transitions(revisions):
    transitions = []
    previous_state = None
    for revision in revisions:
        fields = revision.get("fields") or {}
        current_state = fields.get("System.State")
        if current_state is None:
            raise AzureDevOpsError(
                "A work-item revision did not include System.State."
            )
        changed_at = parse_ado_datetime(fields.get("System.ChangedDate"))
        if previous_state is not None and current_state != previous_state:
            if changed_at is None:
                raise AzureDevOpsError(
                    "A state transition did not include System.ChangedDate."
                )
            transitions.append(
                {
                    "from": previous_state,
                    "to": current_state,
                    "date": changed_at,
                }
            )
        previous_state = current_state
    return transitions


def _refresh_if_revision_state_mismatch(client, item, revisions, fields):
    current_state = _field(item, "System.State")
    latest_revision = int(revisions[-1].get("rev", 0)) if revisions else 0
    current_revision = int(item.get("rev", 0))
    if _revisions_state(revisions) == current_state and latest_revision == current_revision:
        return item, revisions
    refreshed = client.get_work_item(int(item["id"]), fields)
    refreshed_revisions = client.get_revisions(int(item["id"]))
    refreshed_latest_revision = (
        int(refreshed_revisions[-1].get("rev", 0)) if refreshed_revisions else 0
    )
    if (
        _revisions_state(refreshed_revisions) != _field(refreshed, "System.State")
        or refreshed_latest_revision != int(refreshed.get("rev", 0))
    ):
        raise AzureDevOpsError(
            "Work item {} changed while it was being read; retry the report.".format(
                item["id"]
            )
        )
    return refreshed, refreshed_revisions


def collect_report_data(client, start_text, end_text, iteration_inputs):
    start_date, end_date, start_utc, end_utc = parse_reporting_period(
        start_text, end_text
    )
    client.progress("Resolving selected iterations...")
    selections = resolve_iteration_inputs(client, iteration_inputs)
    client.progress("Querying current User Stories...")

    story_ids = set()
    tag_condition = " OR ".join(
        "[System.Tags] CONTAINS '{}'".format(_escape_wiql(tag))
        for tag in sorted(REQUIRED_TAGS)
    )
    for team in TEAM_AREAS:
        for selection in selections:
            wiql = (
                "SELECT [System.Id] FROM WorkItems "
                "WHERE [System.TeamProject] = @project "
                "AND [System.WorkItemType] = 'User Story' "
                "AND [System.AreaPath] UNDER '{}' "
                "AND [System.IterationPath] UNDER '{}' "
                "AND ({})"
            ).format(
                _escape_wiql(team["area"]),
                _escape_wiql(selection["path"]),
                tag_condition,
            )
            story_ids.update(client.query_wiql(wiql))

    story_items = client.get_work_items(sorted(story_ids), STORY_FIELDS)
    stories = {}
    for story_id, item in story_items.items():
        fields = item.get("fields") or {}
        area = fields.get("System.AreaPath", "")
        iteration_path = fields.get("System.IterationPath", "")
        tags = exact_tags(fields.get("System.Tags"))
        if fields.get("System.WorkItemType") != "User Story":
            continue
        if not tags.intersection(REQUIRED_TAGS):
            continue
        team = next(
            (
                candidate
                for candidate in TEAM_AREAS
                if is_descendant_or_same(area, candidate["area"])
            ),
            None,
        )
        if team is None:
            continue
        matching_selections = [
            selection
            for selection in selections
            if is_descendant_or_same(iteration_path, selection["path"])
        ]
        if not matching_selections:
            continue
        selection = max(matching_selections, key=lambda value: len(value["path"]))
        stories[story_id] = {
            "id": story_id,
            "team": team["key"],
            "iteration": selection["name"],
            "iteration_path": selection["path"],
            "area": area,
            "title": fields.get("System.Title", ""),
            "state": fields.get("System.State", ""),
            "tags": fields.get("System.Tags", ""),
            "task_ids": [],
            "test_case_ids": [],
            "tasks": [],
            "test_cases": [],
        }

    client.progress("Reading current Story links...")
    relation_items = _parallel_map(
        lambda story_id: client.get_work_item(
            story_id,
            STORY_FIELDS,
            relations=True,
        ),
        sorted(stories),
    )
    relation_map = {}
    target_ids = set()
    for story_id, item in relation_items.items():
        links = []
        for relation in item.get("relations") or []:
            target = relation.get("url") or ""
            rel = relation.get("rel") or ""
            if not target or not (
                rel.startswith("System.LinkTypes.")
                or rel == TESTED_BY_FORWARD
            ):
                continue
            match = re.search(r"/workitems/(\d+)(?:\?|$)", target, re.IGNORECASE)
            if not match:
                continue
            target_id = int(match.group(1))
            links.append((rel, target_id))
            target_ids.add(target_id)
        relation_map[story_id] = sorted(set(links))

    target_items = client.get_work_items(sorted(target_ids), LINKED_FIELDS)
    for story_id, links in relation_map.items():
        task_ids = set()
        test_case_ids = set()
        for rel, target_id in links:
            item = target_items.get(target_id)
            if item is None:
                continue
            fields = item.get("fields") or {}
            work_item_type = fields.get("System.WorkItemType")
            assigned_email = identity_email(fields.get("System.AssignedTo"))
            if assigned_email not in TARGET_EMAILS:
                continue
            if rel == TESTED_BY_FORWARD and work_item_type == "Test Case":
                test_case_ids.add(target_id)
            elif rel.startswith("System.LinkTypes.") and work_item_type == "Task":
                task_ids.add(target_id)
        stories[story_id]["task_ids"] = sorted(task_ids)
        stories[story_id]["test_case_ids"] = sorted(test_case_ids)

    tasks_by_id = {}
    cases_by_id = {}
    for story_id, story in stories.items():
        for item_id in story["task_ids"]:
            item = target_items[item_id]
            fields = item.get("fields") or {}
            tasks_by_id[item_id] = {
                "id": item_id,
                "title": fields.get("System.Title", ""),
                "state": fields.get("System.State", ""),
                "assigned": display_identity(fields.get("System.AssignedTo")),
                "has_state_transition": False,
                "latest_close_in_period": False,
            }
        for item_id in story["test_case_ids"]:
            item = target_items[item_id]
            fields = item.get("fields") or {}
            cases_by_id[item_id] = {
                "id": item_id,
                "title": fields.get("System.Title", ""),
                "state": fields.get("System.State", ""),
                "assigned": display_identity(fields.get("System.AssignedTo")),
            }

    closed_task_ids = [
        task_id
        for task_id, task in tasks_by_id.items()
        if task["state"] == "Closed"
    ]
    client.progress(
        "Checking revision history for {} Closed linked Tasks...".format(
            len(closed_task_ids)
        )
    )
    task_revisions = _parallel_map(client.get_revisions, closed_task_ids)
    for task_id, revisions in task_revisions.items():
        item = target_items[task_id]
        item, revisions = _refresh_if_revision_state_mismatch(
            client, item, revisions, LINKED_FIELDS
        )
        target_items[task_id] = item
        fields = item.get("fields") or {}
        task = tasks_by_id[task_id]
        task["state"] = fields.get("System.State", "")
        transitions = _state_transitions(revisions, start_utc, end_utc)
        task["has_state_transition"] = bool(transitions)
        close_transitions = [
            transition
            for transition in _all_state_transitions(revisions)
            if transition["to"] == "Closed"
        ]
        task["latest_close_in_period"] = bool(
            task["state"] == "Closed"
            and close_transitions
            and start_utc <= close_transitions[-1]["date"] < end_utc
        )

    for story in stories.values():
        displayed_tasks = [tasks_by_id[task_id] for task_id in story["task_ids"]]
        story["tasks"] = displayed_tasks
        story["test_cases"] = [
            cases_by_id[case_id] for case_id in story["test_case_ids"]
        ]
        story["category"] = (
            "Tested Done User Story"
            if displayed_tasks
            and all(
                task["state"] == "Closed"
                and not task["has_state_transition"]
                for task in displayed_tasks
            )
            else "Testing User Story"
        )

    client.progress("Querying current Bug and Post Development Bug items...")
    bug_ids = set()
    for team in TEAM_AREAS:
        wiql = (
            "SELECT [System.Id] FROM WorkItems "
            "WHERE [System.TeamProject] = @project "
            "AND [System.WorkItemType] IN ('Bug', 'Post Development Bug') "
            "AND [System.AreaPath] UNDER '{}' "
            "AND [System.ChangedDate] >= '{}'"
        ).format(_escape_wiql(team["area"]), start_utc.isoformat())
        bug_ids.update(client.query_wiql(wiql))

    bug_items = client.get_work_items(sorted(bug_ids), BUG_FIELDS)
    histories_to_fetch = []
    for bug_id, item in bug_items.items():
        fields = item.get("fields") or {}
        if fields.get("System.State") != "Closed":
            histories_to_fetch.append(bug_id)
            continue
        closed_date = parse_ado_datetime(
            fields.get("Microsoft.VSTS.Common.ClosedDate")
        )
        if closed_date is None or start_utc <= closed_date < end_utc:
            histories_to_fetch.append(bug_id)

    client.progress(
        "Checking activity and state history for {} Bug candidates...".format(
            len(histories_to_fetch)
        )
    )
    bug_revisions = _parallel_map(client.get_revisions, histories_to_fetch)
    bug_rows = []
    for bug_id in histories_to_fetch:
        item, revisions = _refresh_if_revision_state_mismatch(
            client, bug_items[bug_id], bug_revisions[bug_id], BUG_FIELDS
        )
        bug_items[bug_id] = item
        fields = item.get("fields") or {}
        work_item_type = fields.get("System.WorkItemType")
        team = next(
            (
                candidate
                for candidate in TEAM_AREAS
                if is_descendant_or_same(
                    fields.get("System.AreaPath", ""),
                    candidate["area"],
                )
            ),
            None,
        )
        if team is None or work_item_type not in ("Bug", "Post Development Bug"):
            continue

        state = fields.get("System.State", "")
        closed_date_value = fields.get("Microsoft.VSTS.Common.ClosedDate")
        if state == "Closed":
            closed_date = parse_ado_datetime(closed_date_value)
            if closed_date is None:
                created_matches = is_in_interval(
                    fields.get("System.CreatedDate"), start_utc, end_utc
                ) and identity_email(fields.get("System.CreatedBy")) in TARGET_EMAILS
                revision_matches = any(
                    is_in_interval(
                        (_revision.get("fields") or {}).get("System.ChangedDate"),
                        start_utc,
                        end_utc,
                    )
                    and identity_email(
                        (_revision.get("fields") or {}).get("System.ChangedBy")
                    )
                    in TARGET_EMAILS
                    for _revision in revisions
                )
                if created_matches or revision_matches:
                    raise AzureDevOpsError(
                        "Bug {} is currently Closed and qualifies by activity, but its Closed Date is missing or invalid. The report was not generated as complete.".format(
                            bug_id
                        )
                    )
                continue
            if not start_utc <= closed_date < end_utc:
                continue

        created_matches = (
            is_in_interval(fields.get("System.CreatedDate"), start_utc, end_utc)
            and identity_email(fields.get("System.CreatedBy")) in TARGET_EMAILS
        )
        revision_matches = any(
            is_in_interval(
                (_revision.get("fields") or {}).get("System.ChangedDate"),
                start_utc,
                end_utc,
            )
            and identity_email(
                (_revision.get("fields") or {}).get("System.ChangedBy")
            )
            in TARGET_EMAILS
            for _revision in revisions
        )
        if not (created_matches or revision_matches):
            continue

        transitions = _state_transitions(revisions, start_utc, end_utc)
        priority_field = (
            "Microsoft.VSTS.Common.Priority"
            if work_item_type == "Bug"
            else "Custom.DefectPriority"
        )
        bug_rows.append(
            {
                "id": bug_id,
                "team": team["key"],
                "type": work_item_type,
                "title": fields.get("System.Title", ""),
                "state": state,
                "assigned": display_identity(fields.get("System.AssignedTo")),
                "priority": fields.get(priority_field) or "Not set",
                "submitted": display_identity(fields.get("System.CreatedBy")),
                "changed": display_identity(fields.get("System.ChangedBy")),
                "closed_by": (
                    display_identity(
                        fields.get("Microsoft.VSTS.Common.ClosedBy")
                    )
                    if state == "Closed"
                    else ""
                ),
                "state_changed_in_period": bool(transitions),
                "closed_date": closed_date_value or "",
            }
        )

    teams = []
    for team in TEAM_AREAS:
        team_stories = [
            story for story in stories.values() if story["team"] == team["key"]
        ]
        team_bugs = [
            bug for bug in bug_rows if bug["team"] == team["key"]
        ]
        teams.append(
            {
                "key": team["key"],
                "heading": team["heading"],
                "area": team["area"],
                "stories": team_stories,
                "bugs": team_bugs,
            }
        )

    queried_at = datetime.now(timezone.utc).astimezone(REPORT_TZ)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "start_text": start_text,
        "end_text": end_text,
        "iteration_inputs": [
            str(value).strip()
            for value in iteration_inputs
            if str(value).strip()
        ],
        "start_utc": start_utc,
        "end_utc": end_utc,
        "queried_at": queried_at,
        "iterations": selections,
        "teams": teams,
    }
