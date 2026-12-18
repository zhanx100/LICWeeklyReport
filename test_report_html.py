import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from report_html import render_report, write_report


class ReportHtmlTests(unittest.TestCase):
    def setUp(self):
        self.iterations = [
            {
                "input": "Iteration 5-2",
                "name": "Iteration 5-2",
                "path": r"AspenTech SAFe\PI 5\Iteration 5-2",
            },
            {
                "input": "Iteration 5-3",
                "name": "Iteration 5-3",
                "path": r"AspenTech SAFe\PI 5\Iteration 5-3",
            },
        ]
        self.data = {
            "start_date": date(2026, 12, 7),
            "end_date": date(2026, 12, 8),
            "start_utc": datetime.fromisoformat("2026-12-06T16:00:00+00:00"),
            "end_utc": datetime.fromisoformat("2026-12-08T16:00:00+00:00"),
            "queried_at": datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc),
            "iterations": self.iterations,
            "teams": [
                {
                    "key": "Nexus",
                    "heading": "Nexus (V16.x Licensing)",
                    "area": r"AspenTech SAFe\Shared Service ART\Nexus",
                    "stories": [],
                    "bugs": [],
                },
                {
                    "key": "Foundry",
                    "heading": "Foundry (V16.x/V15.x Installataion)",
                    "area": r"AspenTech SAFe\Shared Service ART\Foundry",
                    "stories": [
                        {
                            "id": 123,
                            "iteration_path": self.iterations[0]["path"],
                            "title": '<script>alert("x")</script>',
                            "state": "Testing",
                            "category": "Testing User Story",
                            "tasks": [
                                {
                                    "id": 456,
                                    "title": "Task title",
                                    "state": "New",
                                    "assigned": "Lulu Deng",
                                    "latest_close_in_period": False,
                                }
                            ],
                            "test_cases": [],
                        }
                    ],
                    "bugs": [
                        {
                            "id": 789,
                            "type": "Bug",
                            "title": "Bug title",
                            "state": "Active",
                            "assigned": "Person",
                            "priority": "Not set",
                            "submitted": "Reporter",
                            "changed": "Editor",
                            "closed_by": "",
                            "state_changed_in_period": True,
                        }
                    ],
                },
                {
                    "key": "Atlas",
                    "heading": "Atlas (V16.x Components)",
                    "area": r"AspenTech SAFe\Shared Service ART\Atlas",
                    "stories": [],
                    "bugs": [],
                },
            ],
        }

    def test_renderer_creates_collapsed_user_stories_sibling_with_open_testing(self):
        document = render_report(
            self.data,
            ["Iteration 5-2", "Iteration 5-3"],
        )
        self.assertIn("<title>LIC Testing Report (Iteration 5-2 + Iteration 5-3)</title>", document)
        self.assertIn(
            '<details class="user-stories-section"><summary><h3>User Stories (1)</h3>',
            document,
        )
        self.assertIn(
            '<details class="iteration-section" open><summary><h4>Iteration 5-2</h4>',
            document,
        )
        self.assertIn(
            '<details class="story-category" open><summary><h5>Testing User Story (1)</h5>',
            document,
        )
        self.assertIn(
            '<details class="bug-section"><summary><h3>Bug (1)</h3>',
            document,
        )
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", document)
        self.assertNotIn("<script>alert", document)
        self.assertIn("state-open-highlight", document)
        self.assertIn("bug-state-highlight", document)
        self.assertNotIn("User Stories (0)", document)

    def test_report_explains_new_selection(self):
        document = render_report(self.data, ["Iteration 5-2"])
        self.assertIn("<code>MXQE</code>", document)
        self.assertIn("Wenjun Xiang, or Diego Gomez", document)
        self.assertIn("one of the four named testers", document)
        self.assertIn("one of the four testers", document)

    def test_report_html_includes_refresh_button_and_original_selection(self):
        document = render_report(
            self.data,
            ["Iteration 5-2", "Iteration 5-3"],
        )
        self.assertIn('<div class="report-heading">', document)
        self.assertIn(
            '<form class="refresh-form" method="post" action="/refresh">',
            document,
        )
        self.assertIn(
            '<button type="submit" aria-label="Refresh report using its current '
            'selections and date range">Refresh</button>',
            document,
        )
        self.assertIn('name="start_date" value="2026-12-07"', document)
        self.assertIn('name="end_date" value="2026-12-08"', document)
        self.assertIn('name="iteration" value="Iteration 5-2"', document)
        self.assertIn('name="iteration" value="Iteration 5-3"', document)

    def test_write_report_sanitizes_filename_and_writes_complete_html(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = write_report(
                self.data,
                [r"PI 5\Iteration 5-2", "Iteration 5-3"],
                temp_dir,
            )
            self.assertEqual(
                path.name,
                "LIC Testing Report (PI 5_Iteration 5-2 + Iteration 5-3).html",
            )
            content = path.read_text(encoding="utf-8")
            self.assertTrue(content.startswith("<!doctype html>"))
            self.assertTrue(content.endswith("</html>\n"))


if __name__ == "__main__":
    unittest.main()
