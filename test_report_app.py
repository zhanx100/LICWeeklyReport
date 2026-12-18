import subprocess
import unittest
from unittest.mock import Mock, call, patch

import report_app
from report_app import ReportWindow, stop_owned_publisher


class ReportAppLifecycleTests(unittest.TestCase):
    def make_window(self, publisher_process):
        window = ReportWindow.__new__(ReportWindow)
        window.is_generating = False
        window.publisher_process = publisher_process
        window.root = Mock()
        return window

    def test_close_stops_owned_publisher_process(self):
        process = Mock()
        process.poll.return_value = None
        window = self.make_window(process)

        with patch("report_app.messagebox.showerror") as showerror:
            window.close()

        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)
        window.root.destroy.assert_called_once_with()
        showerror.assert_not_called()

    def test_close_does_not_stop_unowned_publisher(self):
        window = self.make_window(None)

        window.close()

        window.root.destroy.assert_called_once_with()

    def test_stop_owned_publisher_kills_after_grace_timeout(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [
            subprocess.TimeoutExpired(cmd="publisher", timeout=5),
            None,
        ]

        stop_owned_publisher(process)

        process.terminate.assert_called_once_with()
        process.wait.assert_has_calls([call(timeout=5), call(timeout=5)])
        process.kill.assert_called_once_with()


class ReportAppCredentialTests(unittest.TestCase):
    def setUp(self):
        self.window = ReportWindow.__new__(ReportWindow)
        self.window.root = Mock()

    def test_existing_pat_is_reused_without_prompt(self):
        with patch(
            "report_app.load_azure_devops_pat",
            return_value="stored-pat",
        ), patch("report_app.simpledialog.askstring") as ask:
            pat, save_pat = self.window._get_azure_devops_pat()

        self.assertEqual(pat, "stored-pat")
        self.assertFalse(save_pat)
        ask.assert_not_called()

    def test_new_pat_is_masked_and_returned_for_save(self):
        with patch(
            "report_app.load_azure_devops_pat",
            return_value=None,
        ), patch(
            "report_app.simpledialog.askstring",
            return_value="  new-pat  ",
        ) as ask:
            pat, save_pat = self.window._get_azure_devops_pat()

        self.assertEqual(pat, "new-pat")
        self.assertTrue(save_pat)
        self.assertEqual(ask.call_args.kwargs["show"], "*")

    def test_cancelled_pat_prompt_aborts_generation(self):
        with patch(
            "report_app.load_azure_devops_pat",
            return_value=None,
        ), patch(
            "report_app.simpledialog.askstring",
            return_value=None,
        ):
            pat, save_pat = self.window._get_azure_devops_pat()

        self.assertIsNone(pat)
        self.assertFalse(save_pat)


if __name__ == "__main__":
    unittest.main()
