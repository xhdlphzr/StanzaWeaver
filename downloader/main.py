# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Standalone GUI downloader for StanzaWeaver releases.

The downloader embeds its own application version (read from
``pyproject.toml`` at build time), resolves the matching GitHub release, and
downloads every platform archive volume before extracting it safely.
"""

from __future__ import annotations

import os
import queue
import shutil
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from src.downloader_core import (
    DownloaderCancelled,
    collect_platform_assets,
    download_release_assets,
    extract_release,
    fetch_release,
    partial_download_bytes,
    platform_name,
)
from src.version import get_version

APP_TITLE = "StanzaWeaver Downloader"


class DownloaderApp:
    """Tkinter downloader window."""

    def __init__(self, root: tk.Tk) -> None:
        """Create the downloader UI.

        Args:
            root: Tk root window.

        """
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("720x460")
        self.root.minsize(620, 400)
        self.version = get_version()
        self.platform = platform_name()
        self.release: dict[str, Any] | None = None
        self.assets: list[dict[str, Any]] = []
        self.target_dir = tk.StringVar(
            value=str(Path.home() / "Downloads" / f"StanzaWeaver-{self.version}")
        )
        self.status = tk.StringVar(value="Loading release information...")
        self.progress = tk.DoubleVar(value=0.0)
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.total_bytes = 0
        self.downloaded_bytes = 0
        self.token = tk.StringVar(value=os.environ.get("GITHUB_TOKEN", ""))
        self.cancel_event = threading.Event()
        self._build_ui()
        self.root.after(100, self._poll_messages)
        threading.Thread(target=self._load_release, daemon=True).start()

    def _build_ui(self) -> None:
        """Build the widgets."""
        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        header = ttk.Label(
            frame,
            text=f"StanzaWeaver Downloader {self.version}",
            font=("", 16, "bold"),
        )
        header.pack(anchor=tk.W)
        ttk.Label(
            frame,
            text=f"Platform: {self.platform}",
        ).pack(anchor=tk.W, pady=(2, 12))

        info = ttk.LabelFrame(frame, text="Release", padding=10)
        info.pack(fill=tk.X)
        self.info_label = ttk.Label(info, text="...", justify=tk.LEFT)
        self.info_label.pack(anchor=tk.W, fill=tk.X)

        target_row = ttk.Frame(frame)
        target_row.pack(fill=tk.X, pady=(12, 0))
        ttk.Label(target_row, text="Save to:").pack(side=tk.LEFT)
        ttk.Entry(target_row, textvariable=self.target_dir).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8
        )
        ttk.Button(target_row, text="Browse...", command=self._browse_target).pack(
            side=tk.LEFT
        )

        token_row = ttk.Frame(frame)
        token_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(token_row, text="GitHub token (optional):").pack(side=tk.LEFT)
        ttk.Entry(token_row, textvariable=self.token, show="*").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8
        )
        ttk.Label(
            token_row,
            text="Helps when GitHub API rate-limits anonymous checks",
        ).pack(side=tk.LEFT)

        bar = ttk.Progressbar(
            frame, variable=self.progress, maximum=100.0, mode="determinate"
        )
        bar.pack(fill=tk.X, pady=(16, 4))
        ttk.Label(frame, textvariable=self.status).pack(anchor=tk.W)

        self.buttons = ttk.Frame(frame)
        self.buttons.pack(fill=tk.X, pady=(16, 0))
        self.download_button = ttk.Button(
            self.buttons, text="Download", command=self._start_download
        )
        self.download_button.pack(side=tk.LEFT)
        self.open_button = ttk.Button(
            self.buttons,
            text="Open folder",
            command=self._open_folder,
            state=tk.DISABLED,
        )
        self.open_button.pack(side=tk.LEFT, padx=8)
        self.launch_button = ttk.Button(
            self.buttons, text="Launch", command=self._launch, state=tk.DISABLED
        )
        self.launch_button.pack(side=tk.LEFT)
        self.cancel_button = ttk.Button(
            self.buttons,
            text="Cancel",
            command=self._cancel_download,
            state=tk.DISABLED,
        )
        self.cancel_button.pack(side=tk.LEFT, padx=8)

        self.log = tk.Text(frame, height=6, state=tk.DISABLED, wrap=tk.WORD)
        self.log.pack(fill=tk.BOTH, expand=True, pady=(12, 0))

    def _append_log(self, message: str) -> None:
        """Append a line to the log pane.

        Args:
            message: Text to append.

        """
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, message + "\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def _browse_target(self) -> None:
        """Ask the user for an extraction directory."""
        selected = filedialog.askdirectory(initialdir=str(Path.home()))
        if selected:
            self.target_dir.set(str(Path(selected) / f"StanzaWeaver-{self.version}"))

    def _load_release(self) -> None:
        """Fetch release metadata in a background thread."""
        try:
            release = fetch_release(self.version, token=self.token.get().strip())
            assets = collect_platform_assets(release.get("assets"), self.platform)
        except Exception as e:  # noqa: BLE001 - shown in the GUI
            self.messages.put(("error", str(e)))
            return
        self.messages.put(("release", (release, assets)))

    def _poll_messages(self) -> None:
        """Drain worker messages on the Tk thread."""
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "release":
                    self.release, self.assets = payload
                    self._show_release()
                elif kind == "error":
                    self.status.set(f"Error: {payload}")
                    self._append_log(str(payload))
                    messagebox.showerror(APP_TITLE, str(payload))
                elif kind == "progress":
                    current, total = payload
                    self.downloaded_bytes += current
                    if total:
                        self.progress.set(
                            min(100.0, self.downloaded_bytes * 100.0 / total)
                        )
                    else:
                        self.status.set(
                            f"Downloaded {self.downloaded_bytes / (1024 * 1024):.1f} MB"
                        )
                elif kind == "status":
                    self.status.set(str(payload))
                    self._append_log(str(payload))
                elif kind == "done":
                    self.progress.set(100.0)
                    self.status.set("Download complete")
                    self._append_log(f"Extracted to {payload}")
                    self.open_button.configure(state=tk.NORMAL)
                    self.launch_button.configure(state=tk.NORMAL)
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                    messagebox.showinfo(APP_TITLE, f"Downloaded to:\n{payload}")
                elif kind == "cancelled":
                    self.status.set("Download cancelled; partial files kept for resume")
                    self._append_log(str(payload))
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                elif kind == "failed":
                    self.status.set("Download failed")
                    self._append_log(str(payload))
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                    messagebox.showerror(APP_TITLE, str(payload))
        except queue.Empty:
            pass
        self.root.after(100, self._poll_messages)

    def _show_release(self) -> None:
        """Display release and volume information."""
        if self.release is None:
            return
        self.total_bytes = sum(int(a.get("size", 0)) for a in self.assets)
        tags = self.release.get("tag_name", self.version)
        self.info_label.configure(
            text=(
                f"Release: {tags}\n"
                f"Platform assets: {len(self.assets)} volume(s)\n"
                f"Download size: {self.total_bytes / (1024 * 1024):.1f} MB\n"
                f"Target: {self.target_dir.get()}"
            )
        )
        self.status.set("Ready to download")
        self.download_button.configure(state=tk.NORMAL)

    def _start_download(self) -> None:
        """Start downloading and extracting in a worker thread."""
        if self.release is None or not self.assets:
            return
        target = Path(self.target_dir.get()).expanduser()
        if (
            target.exists()
            and any(target.iterdir())
            and not messagebox.askyesno(
                APP_TITLE,
                f"Target folder is not empty:\n{target}\n\nContinue and overwrite?",
            )
        ):
            return
        self.download_button.configure(state=tk.DISABLED)
        self.open_button.configure(state=tk.DISABLED)
        self.launch_button.configure(state=tk.DISABLED)
        self.cancel_event.clear()
        self.cancel_button.configure(state=tk.NORMAL)
        cache = target / ".download"
        self.downloaded_bytes = partial_download_bytes(self.assets, cache)
        self.progress.set(
            min(100.0, self.downloaded_bytes * 100.0 / self.total_bytes)
            if self.total_bytes
            else 0.0
        )
        threading.Thread(
            target=self._download_worker,
            args=(target,),
            daemon=True,
        ).start()

    def _download_worker(self, target: Path) -> None:
        """Download all volumes and extract them.

        Args:
            target: Extraction directory.

        """
        try:
            target.mkdir(parents=True, exist_ok=True)
            cache = target / ".download"
            cache.mkdir(parents=True, exist_ok=True)
            resume_bytes = partial_download_bytes(self.assets, cache)
            if resume_bytes:
                self.messages.put(
                    (
                        "status",
                        f"Resuming from {resume_bytes / (1024 * 1024):.1f} MB...",
                    )
                )
            else:
                self.messages.put(
                    ("status", f"Downloading {len(self.assets)} volume(s)...")
                )
            parts = download_release_assets(
                self.assets,
                cache,
                progress=lambda current, _total: self.messages.put(
                    ("progress", (current, self.total_bytes or None))
                ),
                cancel=self.cancel_event.is_set,
                token=self.token.get().strip(),
            )
            self.messages.put(("status", "Verifying and extracting..."))
            extract_release(parts, target)
            shutil.rmtree(cache, ignore_errors=True)
            self.messages.put(("done", str(target)))
        except DownloaderCancelled as e:
            self.messages.put(("cancelled", str(e)))
        except Exception as e:  # noqa: BLE001 - shown in the GUI
            self.messages.put(("failed", str(e)))

    def _cancel_download(self) -> None:
        """Request cancellation of the current download."""
        self.cancel_event.set()
        self.cancel_button.configure(state=tk.DISABLED)
        self.status.set("Cancelling...")

    def _open_folder(self) -> None:
        """Open the extraction directory in the platform file manager."""
        path = Path(self.target_dir.get()).expanduser()
        if not path.exists():
            return
        try:
            if sys.platform == "win32":
                import os

                os.startfile(str(path))
            elif sys.platform == "darwin":
                import subprocess

                subprocess.Popen(["open", str(path)])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # noqa: BLE001 - optional convenience
            messagebox.showerror(APP_TITLE, str(e))

    def _launch(self) -> None:
        """Launch the extracted application executable."""
        root = Path(self.target_dir.get()).expanduser()
        candidates = [
            root / "StanzaWeaver" / "StanzaWeaver.exe",
            root / "StanzaWeaver" / "StanzaWeaver",
            root / "StanzaWeaver.exe",
            root / "StanzaWeaver",
        ]
        executable = next((p for p in candidates if p.is_file()), None)
        if executable is None:
            messagebox.showerror(APP_TITLE, "Could not find StanzaWeaver executable")
            return
        try:
            import subprocess

            subprocess.Popen([str(executable)])
        except Exception as e:  # noqa: BLE001 - optional convenience
            messagebox.showerror(APP_TITLE, str(e))


def main() -> None:
    """Run the downloader GUI."""
    root = tk.Tk()
    DownloaderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
