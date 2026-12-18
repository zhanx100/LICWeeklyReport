"""LAN publisher for the newest LIC Testing Report."""

import argparse
import hmac
import ipaddress
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from ado_report import (
    AdoClient,
    AuthenticationError,
    AzureDevOpsError,
    collect_report_data,
    parse_reporting_period,
)
from credential_store import load_azure_devops_pat
from report_html import write_report

try:
    import winreg
except ImportError:
    winreg = None


if getattr(sys, "frozen", False):
    REPORT_DIR = Path(sys.executable).resolve().parent
else:
    REPORT_DIR = Path(__file__).resolve().parent
REPORT_PREFIX = "LIC Testing Report ("
DEFAULT_PORT = 8765
MAX_REFRESH_BODY_BYTES = 16 * 1024
REFRESH_FORM_MARKER = b'<form class="refresh-form" method="post" action="/refresh">'
REFRESH_CSRF_TOKEN = secrets.token_urlsafe(32)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "SpotCheckLatestReportPublisher"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SpotCheck" / "ReportPublisher"


class ReportUnavailableError(Exception):
    """Raised when no complete report is ready to serve."""


class _RefreshFormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._inside_refresh_form = False
        self.criteria = {
            "start_date": [],
            "end_date": [],
            "iteration": [],
        }

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "form":
            classes = attributes.get("class", "").split()
            self._inside_refresh_form = (
                attributes.get("action") == "/refresh"
                and attributes.get("method", "").lower() == "post"
                and "refresh-form" in classes
            )
        elif self._inside_refresh_form and tag == "input":
            name = attributes.get("name")
            if (
                attributes.get("type") == "hidden"
                and name in self.criteria
            ):
                self.criteria[name].append(attributes.get("value", ""))

    def handle_endtag(self, tag):
        if tag == "form":
            self._inside_refresh_form = False


class ReportHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def latest_report(report_dir=REPORT_DIR):
    root = Path(report_dir).resolve(strict=True)
    if not root.is_dir():
        raise FileNotFoundError("The report directory is unavailable.")

    candidates = []
    for path in root.iterdir():
        if path.is_symlink() or not path.is_file():
            continue
        if not path.name.startswith(REPORT_PREFIX) or path.suffix.lower() != ".html":
            continue
        resolved = path.resolve(strict=True)
        if resolved.parent != root:
            continue
        candidates.append((path.stat().st_mtime_ns, path.name, path))

    if not candidates:
        raise FileNotFoundError("No LIC Testing Report is available.")
    return max(candidates)[2]


def read_complete_report(path, attempts=5):
    for _ in range(attempts):
        try:
            before = path.stat()
            content = path.read_bytes()
            after = path.stat()
        except FileNotFoundError:
            time.sleep(0.05)
            continue

        stable = (
            before.st_size == after.st_size == len(content)
            and before.st_mtime_ns == after.st_mtime_ns
        )
        complete_html = (
            content.lstrip().lower().startswith(b"<!doctype html")
            and content.rstrip().lower().endswith(b"</html>")
        )
        if stable and complete_html:
            return content
        time.sleep(0.05)
    raise ReportUnavailableError("The latest report is being updated or is incomplete.")


def report_refresh_criteria(report_dir):
    document = read_complete_report(latest_report(report_dir)).decode("utf-8")
    parser = _RefreshFormParser()
    parser.feed(document)
    parser.close()
    criteria = parser.criteria
    if (
        len(criteria["start_date"]) != 1
        or len(criteria["end_date"]) != 1
        or not 1 <= len(criteria["iteration"]) <= 2
    ):
        return None
    return {
        "start_date": criteria["start_date"][0],
        "end_date": criteria["end_date"][0],
        "iteration": criteria["iteration"],
    }


def add_refresh_csrf_token(content):
    marker_count = content.count(REFRESH_FORM_MARKER)
    if marker_count > 1:
        raise ReportUnavailableError("The latest report has multiple refresh forms.")
    if marker_count == 0:
        return content

    token_field = (
        b'\n<input type="hidden" name="csrf_token" value="'
        + REFRESH_CSRF_TOKEN.encode("ascii")
        + b'">'
    )
    return content.replace(REFRESH_FORM_MARKER, REFRESH_FORM_MARKER + token_field, 1)


def make_handler(report_dir=REPORT_DIR):
    class BoundReportHandler(ReportRequestHandler):
        reports_dir = Path(report_dir)

    return BoundReportHandler


class ReportRequestHandler(BaseHTTPRequestHandler):
    reports_dir = REPORT_DIR
    server_version = "ReportPublisher"
    sys_version = ""

    def do_GET(self):
        self._handle_request(include_body=True)

    def do_HEAD(self):
        self._handle_request(include_body=False)

    def do_POST(self):
        if urlsplit(self.path).path != "/refresh":
            self._send_response(404, b"Not found\n", "text/plain; charset=utf-8", True)
            return
        origin = self.headers.get("Origin")
        if origin not in (None, "null") and not self._is_same_origin_request():
            self._send_response(
                403,
                b"Refresh requests must come from this report page.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return

        raw_length = self.headers.get("Content-Length")
        try:
            content_length = int(raw_length)
        except (TypeError, ValueError):
            self._send_response(
                411,
                b"Refresh request length is required.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return
        if content_length < 0:
            self._send_response(
                400,
                b"Invalid refresh request length.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return
        if content_length > MAX_REFRESH_BODY_BYTES:
            self._send_response(
                413,
                b"Refresh request is too large.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return

        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            self._send_response(
                415,
                b"Refresh request must use form encoding.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return

        try:
            encoded_fields = self.rfile.read(content_length).decode("utf-8")
            fields = parse_qs(
                encoded_fields,
                keep_blank_values=True,
                strict_parsing=True,
                max_num_fields=5,
            )
            if set(fields) - {"start_date", "end_date", "iteration", "csrf_token"}:
                raise ValueError("Unexpected refresh fields.")
            csrf_tokens = fields.pop("csrf_token", [])
            if len(csrf_tokens) != 1 or not hmac.compare_digest(
                csrf_tokens[0].encode("utf-8"),
                REFRESH_CSRF_TOKEN.encode("ascii"),
            ):
                self._send_response(
                    403,
                    b"Invalid refresh request token.\n",
                    "text/plain; charset=utf-8",
                    True,
                )
                return
            start_text = self._single_field(fields, "start_date")
            end_text = self._single_field(fields, "end_date")
            iteration_inputs = fields.get("iteration", [])
            if not 1 <= len(iteration_inputs) <= 2 or any(
                not value.strip() for value in iteration_inputs
            ):
                raise ValueError("Enter one or two selected iterations.")
            parse_reporting_period(start_text, end_text)
        except (UnicodeDecodeError, ValueError) as exc:
            self._send_response(
                400,
                "Invalid refresh request: {}\n".format(exc).encode("utf-8"),
                "text/plain; charset=utf-8",
                True,
            )
            return

        try:
            saved_criteria = report_refresh_criteria(self.reports_dir)
        except (FileNotFoundError, ReportUnavailableError, UnicodeDecodeError) as exc:
            logging.warning("Could not read refresh criteria from the latest report: %s", exc)
            self._send_response(
                503,
                b"The latest report does not have saved refresh criteria.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return
        if saved_criteria != {
            "start_date": start_text,
            "end_date": end_text,
            "iteration": iteration_inputs,
        }:
            self._send_response(
                409,
                b"The report or its search criteria changed. Reload the latest report before refreshing.\n",
                "text/plain; charset=utf-8",
                True,
            )
            return

        try:
            content = add_refresh_csrf_token(
                refresh_report(
                    self.reports_dir,
                    start_text,
                    end_text,
                    iteration_inputs,
                )
            )
        except (AzureDevOpsError, OSError, ReportUnavailableError, ValueError) as exc:
            logging.exception("Could not refresh the report")
            self._send_response(
                502,
                "Report refresh failed: {}\n".format(exc).encode("utf-8"),
                "text/plain; charset=utf-8",
                True,
            )
            return

        self._send_response(200, content, "text/html; charset=utf-8", True)

    def _handle_request(self, include_body):
        route = urlsplit(self.path).path
        if route == "/health":
            self._send_response(200, b"ok\n", "text/plain; charset=utf-8", include_body)
            return
        if route not in ("/", "/latest"):
            self._send_response(404, b"Not found\n", "text/plain; charset=utf-8", include_body)
            return

        try:
            content = add_refresh_csrf_token(
                read_complete_report(latest_report(self.reports_dir))
            )
        except (FileNotFoundError, ReportUnavailableError) as exc:
            logging.warning("Report unavailable: %s", exc)
            self._send_response(
                503,
                b"The latest report is not ready. Try again shortly.\n",
                "text/plain; charset=utf-8",
                include_body,
            )
            return

        self._send_response(200, content, "text/html; charset=utf-8", include_body)

    def _is_same_origin_request(self):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if not origin or not host:
            return False
        try:
            parsed_origin = urlsplit(origin)
        except ValueError:
            return False
        return (
            parsed_origin.scheme.lower() == "http"
            and parsed_origin.netloc.lower() == host.lower()
            and not parsed_origin.path
            and not parsed_origin.query
            and not parsed_origin.fragment
        )

    @staticmethod
    def _single_field(fields, name):
        values = fields.get(name, [])
        if len(values) != 1 or not values[0]:
            raise ValueError("Exactly one {} value is required.".format(name))
        return values[0]

    def _send_response(self, status, content, content_type, include_body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        if include_body:
            self.wfile.write(content)

    def log_message(self, fmt, *args):
        logging.info("client=%s %s", self.client_address[0], fmt % args)


def refresh_report(report_dir, start_text, end_text, iteration_inputs):
    pat = load_azure_devops_pat()
    if pat is None:
        raise AuthenticationError(
            "No Azure DevOps PAT is saved. Generate a report in the desktop app first."
        )
    client = AdoClient(pat, auth_type="pat")
    try:
        client.test_connection()
        data = collect_report_data(
            client,
            start_text,
            end_text,
            iteration_inputs,
        )
        destination = write_report(data, iteration_inputs, report_dir)
        return read_complete_report(destination)
    finally:
        client.clear_credentials()


def detect_private_lan_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        address = probe.getsockname()[0]
        if _is_private_ipv4(address):
            return address
    except OSError:
        pass
    finally:
        probe.close()

    candidates = set()
    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if _is_private_ipv4(address):
                candidates.add(address)
    except socket.gaierror:
        pass

    if candidates:
        return sorted(candidates)[0]
    raise RuntimeError(
        "No private IPv4 address was found. Connect this computer to the intended LAN "
        "and try again."
    )


def _is_private_ipv4(address):
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return parsed.version == 4 and parsed.is_private and not parsed.is_loopback and not parsed.is_link_local


def configure_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=LOG_DIR / "server.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def serve(port=DEFAULT_PORT):
    configure_logging()
    try:
        address = detect_private_lan_address()
        server = ReportHTTPServer((address, port), make_handler())
    except (OSError, RuntimeError):
        logging.exception("Could not start the report publisher")
        raise
    url = "http://{}:{}/".format(address, port)
    logging.info("Serving the latest report at %s", url)
    if sys.stdout is not None:
        print("Serving the latest LIC Testing Report at {}".format(url), flush=True)
        print("Bound to private LAN address only; no login is configured.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Server stopped by keyboard interrupt")
    finally:
        server.server_close()


def is_server_running(address=None, port=DEFAULT_PORT):
    address = address or detect_private_lan_address()
    try:
        with urlopen(
            "http://{}:{}/health".format(address, port),
            timeout=1.5,
        ) as response:
            return response.status == 200 and response.read(16) == b"ok\n"
    except (OSError, URLError):
        return False


def install_autostart():
    if os.name != "nt":
        raise RuntimeError("Automatic startup registration is supported only on Windows.")
    if winreg is None:
        raise RuntimeError("The Windows startup registry is unavailable.")

    if getattr(sys, "frozen", False):
        command = [str(Path(sys.executable).resolve()), "--serve"]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        executable = pythonw if pythonw.is_file() else Path(sys.executable)
        command = [
            str(executable.resolve()),
            str(Path(__file__).resolve()),
            "--serve",
        ]
    registry_command = subprocess.list2cmdline(command)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        try:
            previous, _ = winreg.QueryValueEx(key, RUN_VALUE)
        except FileNotFoundError:
            previous = None
        if (
            previous is not None
            and previous != registry_command
            and "publish_report.py" not in previous
            and "LICReportPublisher.exe" not in previous
        ):
            raise RuntimeError(
                "A different Windows startup entry already uses {}.".format(RUN_VALUE)
            )
        winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, registry_command)

    address = detect_private_lan_address()
    if is_server_running(address):
        print("The report publisher is already running at http://{}:{}/.".format(address, DEFAULT_PORT))
        print("Automatic startup is registered for the current Windows user.")
        return

    log_file = (LOG_DIR / "server.log").open("a", encoding="utf-8")
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen(
            command,
            cwd=str(REPORT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    except OSError:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if previous is None:
                winreg.DeleteValue(key, RUN_VALUE)
            else:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, previous)
        raise
    finally:
        log_file.close()

    print("Automatic startup is registered for the current Windows user.")
    print("Publisher process started with PID {}.".format(process.pid))
    print("Server startup details: {}".format(LOG_DIR / "server.log"))


def remove_autostart():
    if os.name != "nt":
        raise RuntimeError("Automatic startup registration is supported only on Windows.")
    if winreg is None:
        raise RuntimeError("The Windows startup registry is unavailable.")
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        print("Automatic startup entry was not present.")
        return
    print("Automatic startup entry removed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--serve", action="store_true", help="Serve the latest report.")
    actions.add_argument(
        "--install-autostart",
        action="store_true",
        help="Start serving now and register the server to run at Windows logon.",
    )
    actions.add_argument(
        "--remove-autostart",
        action="store_true",
        help="Remove the current-user Windows logon startup entry.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.serve:
        serve(args.port)
    elif args.install_autostart:
        if args.port != DEFAULT_PORT:
            parser.error("--install-autostart uses the configured default port")
        install_autostart()
    else:
        remove_autostart()


if __name__ == "__main__":
    main()
