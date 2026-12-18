"""GUI entry point and local publisher launcher for the LIC report EXE."""

import argparse
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from ado_report import (
    AdoClient,
    AzureDevOpsError,
    collect_report_data,
    parse_reporting_period,
)
from credential_store import load_azure_devops_pat, save_azure_devops_pat
from publish_report import (
    DEFAULT_PORT,
    LOG_DIR,
    detect_private_lan_address,
    install_autostart,
    is_server_running,
    remove_autostart,
    serve,
)
from report_html import report_filename, report_name, write_report


def application_directory():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _publisher_command():
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), "--serve"]
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    executable = pythonw if pythonw.is_file() else Path(sys.executable)
    return [
        str(executable.resolve()),
        str(Path(__file__).resolve()),
        "--serve",
    ]


def stop_owned_publisher(process):
    if process is None or process.poll() is not None:
        return

    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def ensure_publisher_running():
    address = detect_private_lan_address()
    owned_process = None
    if not is_server_running(address):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "server.log").open("a", encoding="utf-8") as log_file:
            owned_process = subprocess.Popen(
                _publisher_command(),
                cwd=str(application_directory()),
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        for _ in range(40):
            if is_server_running(address):
                break
            if owned_process.poll() is not None:
                raise RuntimeError(
                    "The local report server exited during startup. Check {}.".format(
                        LOG_DIR / "server.log"
                    )
                )
            time.sleep(0.25)
        else:
            stop_owned_publisher(owned_process)
            raise RuntimeError(
                "The local report server did not start. Check {}.".format(
                    LOG_DIR / "server.log"
                )
            )
    return "http://{}:{}/".format(address, DEFAULT_PORT), owned_process


class ReportWindow:
    def __init__(self, root):
        self.root = root
        self.messages = queue.Queue()
        self.is_generating = False
        self.publisher_process = None
        self.root.title("LIC Testing Report Generator")
        self.root.geometry("720x520")
        self.root.minsize(640, 480)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        outer = ttk.Frame(root, padding=20)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="LIC Testing Report",
            font=("Segoe UI", 18, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            outer,
            text="Enter one or two iterations and the inclusive report date range.",
        ).pack(anchor="w", pady=(0, 16))

        form = ttk.Frame(outer)
        form.pack(fill="x")
        self.iteration_one = self._add_field(form, 0, "Iteration 1")
        self.iteration_two = self._add_field(form, 1, "Iteration 2 (optional)")
        self.start_date = self._add_field(form, 2, "Start date (YYYY-MM-DD)")
        self.end_date = self._add_field(form, 3, "End date (YYYY-MM-DD)")

        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=(18, 8))
        self.generate_button = ttk.Button(
            controls,
            text="Generate Report",
            command=self.generate,
        )
        self.generate_button.pack(side="left")
        self.progress = ttk.Progressbar(
            controls,
            mode="indeterminate",
            length=210,
        )
        self.progress.pack(side="left", padx=(12, 0))

        self.status = tk.StringVar(value="")
        ttk.Label(
            outer,
            textvariable=self.status,
            wraplength=670,
        ).pack(anchor="w", pady=(8, 8))
        self.link_frame = ttk.Frame(outer)
        self.link_frame.pack(fill="x", pady=(4, 0))

        ttk.Label(
            outer,
            text="The published address is available to devices that can reach this LAN. "
            "Windows Firewall may require an administrator rule for TCP port 8765.",
            wraplength=670,
        ).pack(anchor="w", side="bottom", pady=(18, 0))
        self.root.after(150, self._poll_messages)

    @staticmethod
    def _add_field(parent, row, label):
        ttk.Label(parent, text=label).grid(
            row=row,
            column=0,
            sticky="w",
            padx=(0, 14),
            pady=6,
        )
        entry = ttk.Entry(parent, width=58)
        entry.grid(row=row, column=1, sticky="ew", pady=6)
        parent.columnconfigure(1, weight=1)
        return entry

    def _get_azure_devops_pat(self):
        try:
            pat = load_azure_devops_pat()
        except OSError as exc:
            messagebox.showerror(
                "Could not read Azure DevOps credentials",
                str(exc),
                parent=self.root,
            )
            return None, False

        if pat is not None:
            return pat, False

        pat = simpledialog.askstring(
            "Azure DevOps PAT required",
            "Create an organization-scoped PAT with Work Items (Read) access, "
            "then paste it here. It will be saved in this Windows user's "
            "Credential Manager after Azure DevOps accepts it.",
            show="*",
            parent=self.root,
        )
        if pat is None:
            return None, False
        pat = pat.strip()
        if not pat:
            messagebox.showerror(
                "PAT required",
                "Enter an Azure DevOps PAT with Work Items (Read) access.",
                parent=self.root,
            )
            return None, False
        return pat, True

    def generate(self):
        iteration_inputs = [
            self.iteration_one.get().strip(),
            self.iteration_two.get().strip(),
        ]
        start_text = self.start_date.get().strip()
        end_text = self.end_date.get().strip()
        if not any(iteration_inputs):
            messagebox.showerror(
                "Iteration required",
                "Enter at least one iteration.",
                parent=self.root,
            )
            return
        try:
            parse_reporting_period(start_text, end_text)
            title = report_name(iteration_inputs)
            destination = application_directory() / report_filename(title)
        except ValueError as exc:
            messagebox.showerror("Invalid input", str(exc), parent=self.root)
            return

        if destination.exists() and not messagebox.askyesno(
            "Replace report?",
            "This report already exists:\n{}\n\nReplace it?".format(destination),
            parent=self.root,
        ):
            return

        pat, save_pat = self._get_azure_devops_pat()
        if pat is None:
            return

        self.is_generating = True
        self.generate_button.configure(state="disabled")
        self.progress.start(12)
        self.status.set("Connecting to Azure DevOps...")
        for child in self.link_frame.winfo_children():
            child.destroy()
        thread = threading.Thread(
            target=self._generate_worker,
            args=(iteration_inputs, start_text, end_text, pat, save_pat),
            daemon=True,
        )
        thread.start()

    def _generate_worker(self, iteration_inputs, start_text, end_text, pat, save_pat):
        client = None
        try:
            client = AdoClient(
                pat,
                auth_type="pat",
                progress=lambda message: self.messages.put(("progress", message)),
            )
            client.test_connection()
            if save_pat:
                save_azure_devops_pat(pat)
            data = collect_report_data(
                client,
                start_text,
                end_text,
                iteration_inputs,
            )
            destination = write_report(
                data,
                iteration_inputs,
                application_directory(),
            )
        except (AzureDevOpsError, ValueError, OSError) as exc:
            self.messages.put(("error", str(exc)))
            return
        finally:
            if client is not None:
                client.clear_credentials()

        try:
            published_url, publisher_process = ensure_publisher_running()
            self.messages.put(
                ("finish", (destination, published_url, "", publisher_process))
            )
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.messages.put(
                ("finish", (destination, "", str(exc), None))
            )

    def _poll_messages(self):
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "progress":
                    self.status.set(payload)
                elif kind == "error":
                    self.is_generating = False
                    self.progress.stop()
                    self.generate_button.configure(state="normal")
                    self.status.set("")
                    messagebox.showerror(
                        "Report generation failed",
                        payload,
                        parent=self.root,
                    )
                elif kind == "finish":
                    self._show_finish(*payload)
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(150, self._poll_messages)

    def _show_finish(
        self,
        destination,
        published_url,
        publish_error,
        publisher_process=None,
    ):
        if publisher_process is not None:
            self.publisher_process = publisher_process
        self.is_generating = False
        self.progress.stop()
        self.generate_button.configure(state="normal")
        self.status.set("Finish")

        local_link = ttk.Label(
            self.link_frame,
            text="Open local report",
            foreground="#0645ad",
            cursor="hand2",
        )
        local_link.pack(anchor="w", pady=2)
        local_link.bind(
            "<Button-1>",
            lambda _event: webbrowser.open(destination.as_uri()),
        )

        if published_url:
            ttk.Label(
                self.link_frame,
                text="Report saved and published.",
            ).pack(anchor="w", pady=(8, 2))
            ttk.Label(self.link_frame, text="Published report link:").pack(
                anchor="w",
                pady=(4, 2),
            )
            published_link = ttk.Label(
                self.link_frame,
                text=published_url,
                foreground="#0645ad",
                cursor="hand2",
            )
            published_link.pack(anchor="w")
            published_link.bind(
                "<Button-1>",
                lambda _event: webbrowser.open(published_url),
            )
        else:
            ttk.Label(
                self.link_frame,
                text="Report saved locally; publisher is unavailable.",
            ).pack(anchor="w", pady=(8, 2))
            messagebox.showwarning(
                "Report saved",
                "The report was generated at:\n{}\n\n"
                "The local publisher could not be reached:\n{}\n\n"
                "Check the publisher process and Windows Firewall.".format(
                    destination,
                    publish_error,
                ),
                parent=self.root,
            )

    def close(self):
        if self.is_generating:
            messagebox.showinfo(
                "Report in progress",
                "Wait for report generation to finish before closing.",
                parent=self.root,
            )
            return
        try:
            stop_owned_publisher(self.publisher_process)
        except (OSError, subprocess.TimeoutExpired) as exc:
            messagebox.showerror(
                "Could not stop report publisher",
                str(exc),
                parent=self.root,
            )
            return
        self.publisher_process = None
        self.root.destroy()


def show_gui():
    root = tk.Tk()
    ReportWindow(root)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--serve", action="store_true")
    actions.add_argument("--install-autostart", action="store_true")
    actions.add_argument("--remove-autostart", action="store_true")
    args = parser.parse_args()

    if args.serve:
        serve()
    elif args.install_autostart:
        install_autostart()
    elif args.remove_autostart:
        remove_autostart()
    else:
        show_gui()


if __name__ == "__main__":
    main()
