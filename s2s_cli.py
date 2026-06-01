#!/usr/bin/env python3
"""
S2S-PRO v2.6 — Spotify-to-Soulseek batch downloader
Optimized for Docker/ttyd with fixed scaling and failure logging.
"""

import subprocess
import argparse
import csv
import time
import os
import json
import getpass
import signal
import re
from pathlib import Path
from datetime import datetime
from rich.live import Live
from rich.table import Table
from rich.layout import Layout
from rich.panel import Panel
from rich.console import Console
from rich.progress import Progress, BarColumn, TextColumn, TaskProgressColumn
from rich.prompt import Prompt

CONFIG_PATH = Path.home() / ".s2s_pro.json"
REQUIRED_CSV_COLUMNS = {"Artist Name(s)", "Track Name"}
MAX_RETRIES = 3
INITIAL_BACKOFF = 5
MAX_BACKOFF = 60


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_config(cfg: dict):
    try:
        with open(CONFIG_PATH, "w") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


def state_path(csv_path: str, output_dir: str) -> Path:
    stem = Path(csv_path).stem
    return Path(output_dir) / f".{stem}_state.json"


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_state(path: Path, data: dict):
    try:
        with open(path, "w") as f:
            json.dump(data, f)
    except OSError:
        pass


def clear_state(path: Path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def validate_csv(csv_path: str):
    try:
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                return [], "CSV is empty."
            missing = REQUIRED_CSV_COLUMNS - set(reader.fieldnames)
            if missing:
                return [], f"Missing: {', '.join(missing)}"
            rows = list(reader)
        if not rows:
            return [], "No data rows."

        tracks = []
        for r in rows:
            artist = r.get("Artist Name(s)", "").strip()
            title = r.get("Track Name", "").strip()
            if artist and title:
                raw_q = f"{artist} {title}"
                clean_q = re.sub(r'[^\w\s\-\.\(\)]', '', raw_q).strip()
                tracks.append({
                    "raw": f"{artist} - {title}",
                    "artist": artist,
                    "title": title,
                    "q": clean_q,
                    "res": None,
                })
        return tracks, None
    except Exception as e:
        return [], str(e)


def export_missing_csv(tracks: list, target_dir: Path, csv_stem: str):
    missing = [t for t in tracks if t.get("res") != "✓"]
    if not missing:
        return None
    path = target_dir / f"{csv_stem}_missing.csv"
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["Artist Name(s)", "Track Name"])
        writer.writeheader()
        for t in missing:
            writer.writerow({"Artist Name(s)": t["artist"], "Track Name": t["title"]})
    return path


def run_sldl(query: str, target_dir: Path, user: str, password: str, fmt: str):
    cmd = [
        "sldl", "--user", user, "--pass", password,
        "search", "--input", query, "-p", str(target_dir),
        "--pref-format", fmt, "--fast-search"
    ]

    try:
        process = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        return False, "TIMEOUT"

    output = (process.stdout or "").lower()
    log_tail = output.strip()[-60:] if output.strip() else "(no output)"

    fail_keys = ["search results: 0", "no results found", "0 results", "nothing found"]
    if any(k in output for k in fail_keys):
        return False, "NOT FOUND"

    if "already exists" in output:
        return True, "ALREADY EXISTS"

    if process.returncode == 0:
        return True, "SUCCESS"

    return False, log_tail


def download_with_retry(track, target_dir, user, password, fmt, status_feed, live_logs):
    for attempt in range(MAX_RETRIES):
        success, log = run_sldl(track["q"], target_dir, user, password, fmt)
        live_logs.append(f"> {track['title'][:20]}: {log}")

        if success:
            return True
        if "NOT FOUND" in log:
            return False

        wait = min(INITIAL_BACKOFF * (2 ** attempt), MAX_BACKOFF)
        status_feed.append(f"[yellow]Retry {attempt+1} in {wait}s[/yellow]")
        time.sleep(wait)
        status_feed.pop()
    return False


def make_layout(tracks, current_idx, progress, results, start_time, status_feed, live_logs, throttle):
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="logs", size=6),
        Layout(Panel(progress, border_style="cyan"), name="footer", size=3),
    )

    uptime = str(datetime.now() - start_time).split(".")[0]
    stats = f"[green]✓ {results['success']}[/green] | [red]✗ {results['failed']}[/red] | [cyan]⌛ {throttle}s[/cyan] | [dim]{uptime}[/dim]"
    layout["header"].update(Panel(f"[bold cyan]S2S-PRO[/bold cyan] | {stats}", style="white on blue"))

    table = Table(expand=True, box=None)
    table.add_column("ID", width=4)
    table.add_column("Track", ratio=1)
    table.add_column("Status", justify="right")

    start = max(0, current_idx - 4)
    end = min(len(tracks), current_idx + 6)
    for i in range(start, end):
        style = "bold reverse blue" if i == current_idx else "dim"
        res = tracks[i].get("res")
        label = "[green]✓" if res == "✓" else "[red]✗" if res == "✗" else "[dim]WAIT"
        table.add_row(str(i + 1), tracks[i]["raw"][:50], label, style=style)

    body = Layout()
    body.split_row(
        Layout(Panel(table, title="Queue"), ratio=2),
        Layout(Panel("\n".join(status_feed[-10:]), title="System"), ratio=1),
    )
    layout["body"].update(body)
    layout["logs"].update(Panel("\n".join(live_logs[-4:]), title="sldl output", border_style="magenta"))
    return layout


class S2SProCLI:
    def __init__(self, args):
        self.args = args
        self.console = Console()
        self.results = {"success": 0, "failed": 0}
        self.status_feed, self.live_logs = [], []
        self.interrupted = False
        self.start_time = datetime.now()

        self._password = os.environ.get("SLDL_PASS", "")
        cfg = load_config()
        self.args.user = self.args.user or os.environ.get("SLDL_USER", "") or cfg.get("user", "")
        self.args.format = self.args.format or cfg.get("format", "flac")
        self.args.output = self.args.output or cfg.get("output", str(Path.home() / "Music" / "s2s"))
        self.wait_time = cfg.get("throttle", 10)
        signal.signal(signal.SIGTERM, self.handle_exit)
        signal.signal(signal.SIGINT, self.handle_exit)

    def handle_exit(self, signum, frame):
        self.interrupted = True

    def interactive_config(self) -> bool:
        while True:
            self.console.clear()
            table = Table(title="S2S-PRO CONFIG", box=None, expand=True)
            table.add_row("1", "User", self.args.user or "None")
            table.add_row("2", "Pass", "****" if self._password else "None")
            table.add_row("3", "Fmt", self.args.format)
            table.add_row("4", "CSV", self.args.csv or "None")
            table.add_row("5", "Wait", f"{self.wait_time}s")
            table.add_row("6", "Out", self.args.output)
            self.console.print(Panel(table, border_style="yellow"))

            choice = Prompt.ask(
                "\n[S]tart | [Q]uit | [1-6] Edit",
                choices=["1", "2", "3", "4", "5", "6", "s", "q"],
                default="s"
            ).lower()
            if choice == "1":
                self.args.user = Prompt.ask("User")
            elif choice == "2":
                self._password = getpass.getpass("Pass: ")
            elif choice == "3":
                self.args.format = Prompt.ask("Fmt", choices=["mp3", "flac"], default="flac")
            elif choice == "4":
                self.args.csv = Prompt.ask("CSV")
            elif choice == "5":
                self.wait_time = int(Prompt.ask("Wait (s)"))
            elif choice == "6":
                self.args.output = Prompt.ask("Out", default=self.args.output)
            elif choice == "s":
                if not self.args.user or not self.args.csv:
                    continue
                save_config({
                    "user": self.args.user,
                    "format": self.args.format,
                    "output": self.args.output,
                    "throttle": self.wait_time
                })
                return True
            elif choice == "q":
                return False

    def run(self):
        while not self.interrupted:
            if not self.interactive_config():
                break
            tracks, err = validate_csv(self.args.csv)
            if err:
                self.console.print(f"[red]{err}[/red]")
                time.sleep(2)
                continue

            csv_stem = Path(self.args.csv).stem
            target_dir = Path(self.args.output) / csv_stem
            target_dir.mkdir(parents=True, exist_ok=True)

            s_path = state_path(self.args.csv, str(target_dir))
            state = load_state(s_path)
            resume_from = len(state.get("completed", []))

            for idx, res in enumerate(state.get("completed", [])):
                if idx < len(tracks):
                    tracks[idx]["res"] = res
            self.results["success"] = sum(1 for r in state.get("completed", []) if r == "✓")
            self.results["failed"] = sum(1 for r in state.get("completed", []) if r == "✗")

            progress = Progress(
                TextColumn("{task.description}"),
                BarColumn(),
                TaskProgressColumn()
            )
            task_id = progress.add_task("[cyan]S2S...", total=len(tracks))
            progress.update(task_id, advance=resume_from)

            with Live(
                make_layout(
                    tracks, resume_from, progress, self.results,
                    self.start_time, self.status_feed, self.live_logs,
                    self.wait_time
                ),
                refresh_per_second=4,
                screen=True,
                auto_refresh=True
            ) as live:
                i = resume_from
                while i < len(tracks) and not self.interrupted:
                    live.update(make_layout(
                        tracks, i, progress, self.results,
                        self.start_time, self.status_feed, self.live_logs,
                        self.wait_time
                    ))

                    if i > resume_from:
                        for r in range(self.wait_time, 0, -1):
                            if self.interrupted:
                                break
                            self.status_feed.append(f"[dim]Throttle: {r}s[/dim]")
                            live.update(make_layout(
                                tracks, i, progress, self.results,
                                self.start_time, self.status_feed,
                                self.live_logs, self.wait_time
                            ))
                            time.sleep(1)
                            self.status_feed.pop()

                    if self.interrupted:
                        break

                    success = download_with_retry(
                        tracks[i], target_dir,
                        self.args.user, self._password,
                        self.args.format,
                        self.status_feed, self.live_logs
                    )
                    tracks[i]["res"] = "✓" if success else "✗"
                    self.results["success" if success else "failed"] += 1
                    save_state(s_path, {
                        "completed": [t.get("res") for t in tracks[:i+1]]
                    })
                    i += 1
                    progress.update(task_id, advance=1)

            if not self.interrupted:
                clear_state(s_path)
                export_missing_csv(tracks, target_dir, csv_stem)
            break


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv")
    parser.add_argument("--output")
    parser.add_argument("--user")
    parser.add_argument("--format")
    S2SProCLI(parser.parse_args()).run()
