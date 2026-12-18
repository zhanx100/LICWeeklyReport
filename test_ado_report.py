import re
import base64
import unittest
import urllib.error
from urllib.parse import parse_qs, urlsplit
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from ado_report import (
    AdoClient,
    AuthenticationError,
    AzureDevOpsError,
    REPORT_TZ,
    _all_state_transitions,
    _state_transitions,
    collect_report_data,
    exact_tags,
    identity_email,
    parse_reporting_period,
    resolve_iteration_inputs,
)


class FakeIterationClient:
    def get_iteration_tree(self):
        return {
            "name": "AspenTech SAFe",
            "path": r"\AspenTech SAFe\Iteration",
            "children": [
                {
                    "name": "PI 5",
                    "path": r"\AspenTech SAFe\Iteration\PI 5",
                    "children": [
                        {
                            "name": "Iteration 5-2",
                            "path": r"\AspenTech SAFe\Iteration\PI 5\Iteration 5-2",
                        },
                        {
                            "name": "Iteration 5-3",
                            "path": r"\AspenTech SAFe\Iteration\PI 5\Iteration 5-3",
                        },
                    ],
                }
            ],
        }


class AdoReportTests(unittest.TestCase):
    def test_pat_authentication_uses_basic(self):
        client = AdoClient("test-pat", auth_type="pat")
        mock_response = Mock()
        mock_response.__enter__ = Mock(return_value=mock_response)
        mock_response.__exit__ = Mock(return_value=False)
        mock_response.read.return_value = b"{}"
        with patch("ado_report.urllib.request.urlopen", return_value=mock_response) as urlopen:
            client.test_connection()
        request = urlopen.call_args.args[0]
        encoded_pat = base64.b64encode(b":test-pat").decode("ascii")
        self.assertEqual(
            request.get_header("Authorization"),
            "Basic " + encoded_pat,
        )
        client.clear_credentials()
        self.assertEqual(client._authorization, "")

    def test_startup_shows_main_without_authentication(self):
        import report_app

        with patch.object(report_app.tk, "Tk") as tk_root, patch.object(
            report_app, "ReportWindow"
        ) as window, patch.object(report_app, "load_azure_devops_pat") as auth:
            report_app.show_gui()
        window.assert_called_once_with(tk_root.return_value)
        tk_root.return_value.mainloop.assert_called_once_with()
        auth.assert_not_called()

    def test_relation_request_omits_fields(self):
        client = AdoClient("test-token", auth_type="pat")
        with patch.object(client, "_request_json", return_value={}) as request:
            client.get_work_item(123, ["System.Title"], relations=True)
            query = parse_qs(urlsplit(request.call_args.args[1]).query)
            self.assertEqual(query["$expand"], ["relations"])
            self.assertNotIn("fields", query)

            client.get_work_item(123, ["System.Title"])
            query = parse_qs(urlsplit(request.call_args.args[1]).query)
            self.assertEqual(query["fields"], ["System.Title"])
            self.assertNotIn("$expand", query)

    def test_http_error_identifies_request_without_credentials(self):
        client = AdoClient("test-secret", auth_type="pat")
        error = urllib.error.HTTPError(
            "https://dev.azure.com/aspentechnology/_apis/wit/wiql?secret=test-secret",
            400, "Bad Request", {}, None,
        )
        with patch("ado_report.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(AzureDevOpsError) as raised:
                client._request_json("POST", error.url, {"query": "SELECT"})
        self.assertIn("HTTP 400", str(raised.exception))
        self.assertIn("POST /aspentechnology/_apis/wit/wiql", str(raised.exception))
        self.assertNotIn("test-secret", str(raised.exception))

    def test_authentication_http_errors_explain_recovery(self):
        client = AdoClient("test-secret", auth_type="pat")
        for status, expected_text in (
            (401, "did not accept the saved PAT"),
            (403, "PAT owner does not have Work Items (Read) access"),
        ):
            with self.subTest(status=status):
                error = urllib.error.HTTPError(
                    "https://dev.azure.com/aspentechnology/_apis/wit/wiql",
                    status,
                    "Authentication error",
                    {},
                    None,
                )
                with patch("ado_report.urllib.request.urlopen", side_effect=error):
                    with self.assertRaises(AuthenticationError) as raised:
                        client._request_json("POST", error.url, {"query": "SELECT"})
                self.assertIn(expected_text, str(raised.exception))
                self.assertIn("HTTP {}".format(status), str(raised.exception))

    def test_reporting_period_uses_inclusive_utc_plus_eight_dates(self):
        start_date, end_date, start_utc, end_utc = parse_reporting_period(
            "2026-12-07",
            "2026-12-08",
        )
        self.assertEqual(start_date.isoformat(), "2026-12-07")
        self.assertEqual(end_date.isoformat(), "2026-12-08")
        self.assertEqual(start_utc.isoformat(), "2026-12-06T16:00:00+00:00")
        self.assertEqual(end_utc.isoformat(), "2026-12-08T16:00:00+00:00")
        self.assertEqual(start_utc.astimezone(REPORT_TZ).date(), start_date)

    def test_reporting_period_rejects_bad_formats_and_reversed_dates(self):
        for start, end in (
            ("2026-12-7", "2026-12-08"),
            ("2026-02-30", "2026-03-01"),
            ("2026-12-09", "2026-12-08"),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    parse_reporting_period(start, end)

    def test_tag_matching_uses_whole_semicolon_delimited_tags(self):
        self.assertEqual(
            exact_tags("InstallQE; NewFeatureTC ; SHQE"),
            {"InstallQE", "NewFeatureTC", "SHQE"},
        )
        self.assertNotIn("InstallQE", exact_tags("NotInstallQE; SHQE2"))

    def test_mxqe_and_diego_are_selected(self):
        area = r"AspenTech SAFe\Shared Service ART\Foundry"
        iteration = r"AspenTech SAFe\PI 5\Iteration 5-2"
        diego = "Gomez, Diego EMR CSS AT CDMX <diego.gomez@emerson.com>"
        other = "Other Person <other@example.com>"
        records = {
            1: {"id": 1, "fields": {
                "System.WorkItemType": "User Story", "System.AreaPath": area,
                "System.IterationPath": iteration, "System.Tags": "MXQE",
            }},
            2: {"id": 2, "fields": {
                "System.WorkItemType": "User Story", "System.AreaPath": area,
                "System.IterationPath": iteration, "System.Tags": "NotMXQE",
            }},
            3: {"id": 3, "fields": {
                "System.WorkItemType": "Task", "System.State": "Active",
                "System.AssignedTo": diego,
            }},
            4: {"id": 4, "fields": {
                "System.WorkItemType": "Test Case", "System.State": "Ready",
                "System.AssignedTo": diego,
            }},
            5: {"id": 5, "rev": 1, "fields": {
                "System.WorkItemType": "Bug", "System.AreaPath": area,
                "System.State": "Active", "System.CreatedBy": diego,
                "System.CreatedDate": "2026-12-07T01:00:00Z",
            }},
            6: {"id": 6, "rev": 3, "fields": {
                "System.WorkItemType": "Post Development Bug", "System.AreaPath": area,
                "System.State": "Active", "System.CreatedBy": other,
                "System.CreatedDate": "2026-12-01T01:00:00Z",
                "System.ChangedBy": other,
            }},
        }
        revisions = {
            5: [{"rev": 1, "fields": {
                "System.State": "Active", "System.ChangedBy": diego,
                "System.ChangedDate": "2026-12-07T01:00:00Z",
            }}],
            6: [
                {"rev": 1, "fields": {
                    "System.State": "Active", "System.ChangedBy": other,
                    "System.ChangedDate": "2026-12-01T01:00:00Z",
                }},
                {"rev": 2, "fields": {
                    "System.State": "Active", "System.ChangedBy": diego,
                    "System.ChangedDate": "2026-12-07T01:00:00Z",
                }},
                {"rev": 3, "fields": {
                    "System.State": "Active", "System.ChangedBy": other,
                    "System.ChangedDate": "2026-12-09T01:00:00Z",
                }},
            ],
        }
        client = Mock()
        client.get_iteration_tree.return_value = FakeIterationClient().get_iteration_tree()

        def query(wiql):
            if area not in wiql:
                return []
            if "'User Story'" in wiql:
                self.assertIn("[System.Tags] CONTAINS 'MXQE'", wiql)
                return [1, 2]
            return [5, 6]

        client.query_wiql.side_effect = query
        client.get_work_items.side_effect = lambda ids, fields: {
            item_id: records[item_id] for item_id in ids
        }
        client.get_work_item.return_value = {
            "relations": [
                {"rel": "System.LinkTypes.Related", "url": "https://example.com/workitems/3"},
                {"rel": "Microsoft.VSTS.Common.TestedBy-Forward", "url": "https://example.com/workitems/4"},
            ]
        }
        client.get_revisions.side_effect = lambda item_id: revisions[item_id]

        data = collect_report_data(client, "2026-12-07", "2026-12-08", ["Iteration 5-2"])
        foundry = next(team for team in data["teams"] if team["key"] == "Foundry")
        self.assertEqual([story["id"] for story in foundry["stories"]], [1])
        story = foundry["stories"][0]
        self.assertEqual([task["id"] for task in story["tasks"]], [3])
        self.assertEqual(story["tasks"][0]["assigned"], "Diego Gomez")
        self.assertEqual([case["id"] for case in story["test_cases"]], [4])
        self.assertEqual(story["category"], "Testing User Story")
        self.assertEqual({bug["id"] for bug in foundry["bugs"]}, {5, 6})

    def test_diego_identity_does_not_match_another_email(self):
        self.assertEqual(
            identity_email("Gomez, Diego EMR CSS AT CDMX <diego.gomez@emerson.com>"),
            "diego.gomez@emerson.com",
        )
        self.assertEqual(
            identity_email({"displayName": "Gomez, Diego EMR CSS AT CDMX"}),
            "diego.gomez@emerson.com",
        )
        self.assertIsNone(identity_email({
            "displayName": "Gomez, Diego EMR CSS AT CDMX",
            "uniqueName": "another.gomez@example.com",
        }))

    def test_iteration_resolution_supports_optional_and_duplicate_inputs(self):
        client = FakeIterationClient()
        one = resolve_iteration_inputs(client, ["Iteration 5-2", ""])
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0]["path"], r"AspenTech SAFe\PI 5\Iteration 5-2")

        duplicates = resolve_iteration_inputs(
            client,
            [
                "Iteration 5-2",
                r"AspenTech SAFe\PI 5\Iteration 5-2",
            ],
        )
        self.assertEqual(len(duplicates), 1)

    def test_iteration_resolution_requires_one_exact_match(self):
        with self.assertRaisesRegex(ValueError, "not found"):
            resolve_iteration_inputs(FakeIterationClient(), ["Iteration 9-1", ""])
        with self.assertRaisesRegex(ValueError, "at least one"):
            resolve_iteration_inputs(FakeIterationClient(), ["", ""])

    def test_wiql_query_partitions_saturated_results_without_omitting_ids(self):
        matching_ids = [10, 20, 30, 40, 50, 60, 70]
        request_urls = []
        client = AdoClient("test-pat")
        original_request = client._request_json

        def fake_request(method, url, payload=None):
            request_urls.append(url)
            query = payload["query"]
            lower = 1
            upper = 101
            lower_match = re.search(r"\[System\.Id\] >= (\d+)", query)
            upper_match = re.search(r"\[System\.Id\] < (\d+)", query)
            if lower_match:
                lower = int(lower_match.group(1))
            if upper_match:
                upper = int(upper_match.group(1))
            matches = [
                item_id
                for item_id in matching_ids
                if lower <= item_id < upper
            ]
            return {
                "workItems": [
                    {"id": item_id}
                    for item_id in matches[:3]
                ]
            }

        client._request_json = fake_request
        try:
            with patch("ado_report.MAX_QUERY_RESULTS", 3), patch(
                "ado_report.MAX_WORK_ITEM_ID",
                100,
            ):
                ids = client.query_wiql(
                    "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project",
                    top=3,
                )
        finally:
            client._request_json = original_request

        self.assertEqual(ids, matching_ids)
        self.assertGreater(len(request_urls), 1)
        for url in request_urls:
            self.assertEqual(parse_qs(urlsplit(url).query)["timePrecision"], ["true"])

    def test_identity_matching_uses_resolved_email_or_unique_display_name(self):
        self.assertEqual(
            identity_email(
                {
                    "displayName": "Deng, Lulu EMR CSS AT PDNG",
                    "uniqueName": "lulu.deng@emerson.com",
                }
            ),
            "lulu.deng@emerson.com",
        )
        self.assertEqual(
            identity_email("Xiang, Wenjun EMR CSS AT PDNG"),
            "wenjun.xiang@emerson.com",
        )
        self.assertIsNone(identity_email("Unresolved Person"))

    def test_state_transitions_respect_interval_and_keep_later_closures(self):
        start = datetime.fromisoformat("2026-12-06T16:00:00+00:00")
        end = datetime.fromisoformat("2026-12-08T16:00:00+00:00")
        revisions = [
            {
                "rev": 1,
                "fields": {
                    "System.State": "New",
                    "System.ChangedDate": "2026-12-07T01:00:00Z",
                },
            },
            {
                "rev": 2,
                "fields": {
                    "System.State": "Closed",
                    "System.ChangedDate": "2026-12-07T02:00:00Z",
                },
            },
            {
                "rev": 3,
                "fields": {
                    "System.State": "Active",
                    "System.ChangedDate": "2026-12-09T01:00:00Z",
                },
            },
            {
                "rev": 4,
                "fields": {
                    "System.State": "Closed",
                    "System.ChangedDate": "2026-12-09T02:00:00Z",
                },
            },
        ]
        all_transitions = _all_state_transitions(revisions)
        in_range = _state_transitions(revisions, start, end)
        self.assertEqual(
            [(item["from"], item["to"]) for item in all_transitions],
            [("New", "Closed"), ("Closed", "Active"), ("Active", "Closed")],
        )
        self.assertEqual(
            [(item["from"], item["to"]) for item in in_range],
            [("New", "Closed")],
        )
        self.assertGreater(all_transitions[-1]["date"], end)


if __name__ == "__main__":
    unittest.main()
