import re
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request
from urllib.request import urlopen
from unittest.mock import Mock, patch

from publish_report import ReportHTTPServer, latest_report, make_handler


class ReportPublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.report_dir = Path(self.temp_dir.name)
        self.report = self.report_dir / "LIC Testing Report (Iteration 5-2).html"
        self.report.write_text(
            "<!doctype html><html><body>first report</body></html>",
            encoding="utf-8",
        )
        self.server = ReportHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.report_dir),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp_dir.cleanup()

    def _get_csrf_token(self):
        with urlopen(self.base_url + "/") as response:
            document = response.read().decode("utf-8")
        match = re.search(
            r'<input type="hidden" name="csrf_token" value="([^"]+)">',
            document,
        )
        self.assertIsNotNone(match)
        return match.group(1)

    def test_root_serves_latest_report_without_caching(self):
        with urlopen(self.base_url + "/") as response:
            first = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store, no-cache, must-revalidate")
            self.assertIn("form-action 'self'", response.headers["Content-Security-Policy"])
            self.assertIn("first report", first)

        newer = self.report_dir / "LIC Testing Report (Iteration 5-2 + Iteration 5-3).html"
        newer.write_text(
            "<!doctype html><html><body>new report</body></html>",
            encoding="utf-8",
        )
        with urlopen(self.base_url + "/latest") as response:
            self.assertIn("new report", response.read().decode("utf-8"))

    def test_unrelated_paths_are_not_served(self):
        with self.assertRaises(HTTPError) as error:
            urlopen(self.base_url + "/LIC%20Testing%20Report.html")
        self.assertEqual(error.exception.code, 404)

    def test_health_endpoint_does_not_expose_report_listing(self):
        with urlopen(self.base_url + "/health") as response:
            self.assertEqual(response.read(), b"ok\n")

    def test_latest_report_ignores_non_report_html_files(self):
        latest = self.report_dir / "LIC Testing Report (Iteration 5-2 + Iteration 5-3).html"
        latest.write_text(
            "<!doctype html><html><body>newer</body></html>",
            encoding="utf-8",
        )
        unrelated = self.report_dir / "internal-notes.html"
        unrelated.write_text(
            "<!doctype html><html><body>not for publishing</body></html>",
            encoding="utf-8",
        )
        self.assertEqual(latest_report(self.report_dir).name, latest.name)

    def test_refresh_post_requeries_with_embedded_iteration_and_date_params(self):
        self.report.write_text(
            '<!doctype html><html><body><form class="refresh-form" '
            'method="post" action="/refresh">'
            '<input type="hidden" name="start_date" value="2026-12-07">'
            '<input type="hidden" name="end_date" value="2026-12-08">'
            '<input type="hidden" name="iteration" value="Iteration 5-2">'
            '<input type="hidden" name="iteration" value="Iteration 5-3">'
            "</form></body></html>",
            encoding="utf-8",
        )
        csrf_token = self._get_csrf_token()
        body = urlencode(
            [
                ("start_date", "2026-12-07"),
                ("end_date", "2026-12-08"),
                ("iteration", "Iteration 5-2"),
                ("iteration", "Iteration 5-3"),
                ("csrf_token", csrf_token),
            ]
        ).encode("utf-8")
        request = Request(
            self.base_url + "/refresh",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "null",
            },
            method="POST",
        )
        client = Mock()
        refreshed_data = object()

        def write_refreshed_report(_data, _iterations, _output_dir):
            self.report.write_text(
                '<!doctype html><html><body><form class="refresh-form" '
                'method="post" action="/refresh"></form>refreshed report</body></html>',
                encoding="utf-8",
            )
            return self.report

        with patch(
            "publish_report.load_azure_devops_pat",
            return_value="test-token",
        ) as get_token, patch(
            "publish_report.AdoClient",
            return_value=client,
        ) as ado_client, patch(
            "publish_report.collect_report_data",
            return_value=refreshed_data,
        ) as collect_data, patch(
            "publish_report.write_report",
            side_effect=write_refreshed_report,
        ) as write_report:
            with urlopen(request) as response:
                document = response.read().decode("utf-8")
                self.assertEqual(response.status, 200)

        self.assertIn("refreshed report", document)
        self.assertIn('name="csrf_token" value="{}"'.format(csrf_token), document)
        get_token.assert_called_once_with()
        ado_client.assert_called_once_with("test-token", auth_type="pat")
        client.test_connection.assert_called_once_with()
        collect_data.assert_called_once_with(
            client,
            "2026-12-07",
            "2026-12-08",
            ["Iteration 5-2", "Iteration 5-3"],
        )
        write_report.assert_called_once_with(
            refreshed_data,
            ["Iteration 5-2", "Iteration 5-3"],
            self.report_dir,
        )
        client.clear_credentials.assert_called_once_with()

    def test_refresh_rejects_invalid_request_without_querying_ado(self):
        self.report.write_text(
            '<!doctype html><html><body><form class="refresh-form" '
            'method="post" action="/refresh">'
            '<input type="hidden" name="start_date" value="2026-12-07">'
            '<input type="hidden" name="end_date" value="2026-12-08">'
            '<input type="hidden" name="iteration" value="Iteration 5-2">'
            "</form></body></html>",
            encoding="utf-8",
        )
        csrf_token = self._get_csrf_token()
        invalid_body = urlencode(
            [
                ("start_date", "2026-12-07"),
                ("iteration", "Iteration 5-2"),
                ("csrf_token", csrf_token),
            ]
        ).encode("utf-8")
        cross_origin_body = urlencode(
            [
                ("start_date", "2026-12-07"),
                ("end_date", "2026-12-08"),
                ("iteration", "Iteration 5-2"),
                ("csrf_token", csrf_token),
            ]
        ).encode("utf-8")
        changed_criteria_body = urlencode(
            [
                ("start_date", "2026-12-06"),
                ("end_date", "2026-12-08"),
                ("iteration", "Iteration 5-2"),
                ("csrf_token", csrf_token),
            ]
        ).encode("utf-8")
        missing_token_body = urlencode(
            [
                ("start_date", "2026-12-07"),
                ("end_date", "2026-12-08"),
                ("iteration", "Iteration 5-2"),
            ]
        ).encode("utf-8")
        invalid_token_body = urlencode(
            [
                ("start_date", "2026-12-07"),
                ("end_date", "2026-12-08"),
                ("iteration", "Iteration 5-2"),
                ("csrf_token", "forged-token"),
            ]
        ).encode("utf-8")
        invalid_request = Request(
            self.base_url + "/refresh",
            data=invalid_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": self.base_url,
            },
            method="POST",
        )
        cross_origin_request = Request(
            self.base_url + "/refresh",
            data=cross_origin_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "http://attacker.example",
            },
            method="POST",
        )
        changed_criteria_request = Request(
            self.base_url + "/refresh",
            data=changed_criteria_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": self.base_url,
            },
            method="POST",
        )
        missing_token_request = Request(
            self.base_url + "/refresh",
            data=missing_token_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "null",
            },
            method="POST",
        )
        invalid_token_request = Request(
            self.base_url + "/refresh",
            data=invalid_token_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "null",
            },
            method="POST",
        )
        with patch("publish_report.load_azure_devops_pat") as get_token:
            for request, expected_status in (
                (invalid_request, 400),
                (cross_origin_request, 403),
                (changed_criteria_request, 409),
                (missing_token_request, 403),
                (invalid_token_request, 403),
            ):
                with self.subTest(expected_status=expected_status):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(request)
                    self.assertEqual(error.exception.code, expected_status)
            get_token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
