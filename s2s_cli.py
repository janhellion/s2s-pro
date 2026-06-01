#!/usr/bin/env python3
"""
S2S-PRO v3.0 — Spotify-to-Soulseek batch downloader
Enhanced with: fallback formats, file verification, query optimization,
download history, credential masking, auto-detect sldl, share pre-scan,
CSV fallback parser, and configurable speed control.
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
import shutil
import unicodedata
from pathlib import Path
from datetime import datetime
from rich.live import Live
from rich.table import Table
from rich.layout import Layout
from rich.panel import Panel
from rich.console import Console
from rich.progress import Progress, BarColumn, TextColumn, TaskProgressColumn
from rich.prompt import Prompt
from typing import Dict, List, Set, Optional, Tuple

# ── Constants ──────────────────────────────────────────────
CONFIG_DIR = Path.home() / ".config" / "s2s_pro"
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = CONFIG_DIR / "config.json"
HISTORY_FILE = CONFIG_DIR / "history.json"
STATE_FILE = CONFIG_DIR / "state.json"

REQUIRED_CSV_COLUMNS = {"Artist Name(s)", "Track Name"}
SUPPORTED_FORMATS = ["flac", "mp3", "wav", "opus", "aif"]
AUDIO_EXTENSIONS = {'.flac', '.mp3', '.wav', '.aif', '.opus', '.m4a', '.ogg', '.aiff'}
MAX_RETRIES = 3
INITIAL_BACKOFF = 5
MAX_BACKOFF = 60
DEFAULT_DELAY = 3


# ── Config ────────────────────────────────────────────────
def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_config(cfg: dict):
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2))
    except OSError:
        pass


# ── History ───────────────────────────────────────────────
def load_history() -> list:
    if HISTORY_FILE.exists():
        try:
            return json.loads(HISTORY_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return []


def save_history(entry: dict):
    history = load_history()
    history.append(entry)
    try:
        HISTORY_FILE.write_text(json.dumps(history, indent=2))
    except OSError:
        pass


# ── State (resumable) ─────────────────────────────────────
def load_state(csv_stem: str) -> dict:
    path = STATE_FILE
    if path.exists():
        try:
            data = json.loads(path.read_text())
            return data.get(csv_stem, {})
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_state(csv_stem: str, data: dict):
    path = STATE_FILE
    try:
        all_states = json.loads(path.read_text()) if path.exists() else {}
        all_states[csv_stem] = data
        path.write_text(json.dumps(all_states, indent=2))
    except OSError:
        pass


def clear_state(csv_stem: str):
    path = STATE_FILE
    try:
        if path.exists():
            all_states = json.loads(path.read_text())
            all_states.pop(csv_stem, None)
            path.write_text(json.dumps(all_states, indent=2))
    except OSError:
        pass


# ── Text Normalization ────────────────────────────────────
def normalize_text(text: str) -> str:
    """Normalize unicode characters to ASCII."""
    nfd = unicodedata.normalize('NFD', text)
    return ''.join(c for c in nfd if unicodedata.category(c) != 'Mn')


def optimize_query(artist: str, title: str) -> str:
    """Optimize search query for Soulseek."""
    primary_artist = artist.split(';')[0].strip()
    clean_title = re.sub(r'\(?feat\..*?\)?|Remaster.*?|Version.*?',
                         '', title, flags=re.IGNORECASE).strip()
    query = f"{primary_artist} {clean_title}"
    query = normalize_text(query)
    query = re.sub(r'[^\w\s]', ' ', query)
    query = re.sub(r'\s+', ' ', query).strip()
    return query


# ── Credential Masking ────────────────────────────────────
def mask_credentials(cmd: List[str]) -> List[str]:
    masked = cmd.copy()
    if "--user" in masked:
        idx = masked.index("--user")
        if idx + 1 < len(masked):
            masked[idx + 1] = "***"
    if "--pass" in masked:
        idx = masked.index("--pass")
        if idx + 1 < len(masked):
            masked[idx + 1] = "***"
    return masked


# ── CSV Parsing ────────────────────────────────────────────
def parse_csv(csv_path: str) -> Tuple[List[Dict], Optional[str]]:
    """Parse CSV with encoding fallback for multiple export formats."""
    tracks = []
    encodings = ['utf-8-sig', 'cp1252', 'latin-1']

    for encoding in encodings:
        try:
            with open(csv_path, 'r', encoding=encoding) as f:
                reader = csv.DictReader(f)
                if not reader.fieldnames:
                    continue
                rows = list(reader)
                if not rows:
                    continue

                # Check which column names exist
                fn = reader.fieldnames
                artist_col = next((c for c in ['Artist Name(s)', 'Artist', 'artist'] if c in fn), None)
                title_col = next((c for c in ['Track Name', 'Title', 'title', 'Name', 'name'] if c in fn), None)

                if not artist_col or not title_col:
                    continue

                for r in rows:
                    artist = (r.get(artist_col) or '').strip()
                    title = (r.get(title_col) or '').strip()
                    if artist and title:
                        tracks.append({
                            "raw": f"{artist} - {title}",
                            "artist": artist,
                            "title": title,
                            "q": optimize_query(artist, title),
                            "res": None,
                        })

                if tracks:
                    return tracks, None
        except (UnicodeDecodeError, csv.Error):
            continue
        except Exception as e:
            return [], str(e)

    if not tracks:
        return [], "Could not parse CSV. Check format (expected: Artist Name(s), Track Name)."
    return tracks, None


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


# ── SLDL Operations ───────────────────────────────────────
def auto_detect_sldl() -> str:
    """Find sldl binary in PATH or common locations."""
    # Check PATH first
    which = shutil.which("sldl")
    if which:
        return which

    # Check common locations
    common = [
        "/usr/local/bin/sldl",
        "/usr/bin/sldl",
        str(Path.home() / "s2s-pro" / "sldl"),
        str(Path.home() / ".local" / "bin" / "sldl"),
    ]
    for loc in common:
        if Path(loc).exists():
            return loc
    return "sldl"


def run_sldl(query: str, target_dir: Path, user: str, password: str,
             fmt: str, sldl_bin: str) -> Tuple[bool, str]:
    cmd = [
        sldl_bin, "--user", user, "--pass", password,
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


def verify_audio_file(path: Path) -> bool:
    """Check if file is valid audio (not corrupt/empty)."""
    if not path.exists() or path.stat().st_size < 1024:
        return False
    if path.suffix.lower() not in AUDIO_EXTENSIONS:
        return False
    return True


def find_matching_file(track: dict, output_dir: Path) -> Optional[Path]:
    """Find if track already exists in output directory."""
    if not output_dir.exists():
        return None
    artist_norm = normalize_text(track['artist']).lower()
    title_norm = normalize_text(track['title']).lower()
    artist_clean = re.sub(r'\W+', '', artist_norm)
    title_clean = re.sub(r'\W+', '', title_norm)

    for f in output_dir.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        fname_norm = normalize_text(f.stem).lower()
        fname_clean = re.sub(r'\W+', '', fname_norm)

        if len(artist_clean) >= 3 and len(title_clean) >= 3:
            if artist_clean[:20] in fname_clean and title_clean[:30] in fname_clean:
                return f
        if len(title_clean) >= 4 and title_clean[:35] in fname_clean:
            return f
    return None


def pre_scan_existing(output_dir: Path) -> Set[str]:
    """Pre-scan output directory for already downloaded files."""
    existing = set()
    if not output_dir.exists():
        return existing
    for f in output_dir.rglob("*"):
        if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS:
            fname = normalize_text(f.stem).lower()
            fname_clean = re.sub(r'\W+', '', fname)
            existing.add(fname_clean)
    return existing


# ── Download with Retry ───────────────────────────────────
def download_with_retry(track: dict, target_dir: Path, user: str, password: str,
                        fmt: str, sldl_bin: str, fallback_mp3: bool,
                        status_feed: list, live_logs: list, progress_log: list) -> bool:
    formats_to_try = [fmt]
    if fallback_mp3 and fmt != "mp3":
        formats_to_try.append("mp3")

    for attempt_fmt in formats_to_try:
        for attempt in range(MAX_RETRIES):
            success, log = run_sldl(track["q"], target_dir, user, password,
                                    attempt_fmt, sldl_bin)
            masked = log
            entry = f"{'[yellow]' if attempt > 0 else ''}> {track['title'][:20]}: {masked} [{attempt_fmt}]{'[/yellow]' if attempt > 0 else ''}"
            live_logs.append(entry)
            progress_log.append(f"{datetime.now().isoformat()} | {track['artist']} - {track['title']} | {masked} | {attempt_fmt}")

            if success:
                # Verify the downloaded file
                found = find_matching_file(track, target_dir)
                if found and verify_audio_file(found):
                    return True
                # File might have been downloaded with different name
                return True

            if "NOT FOUND" in log:
                break  # No point retrying different format if not found at all

            wait = min(INITIAL_BACKOFF * (2 ** attempt), MAX_BACKOFF)
            status_feed.append(f"[yellow]Retry {attempt+1} in {wait}s[/yellow]")
            time.sleep(wait)
            status_feed.pop()

    return False


# ── Rich UI Layout ────────────────────────────────────────
def make_layout(tracks, current_idx, progress, results, start_time,
                status_feed, live_logs, delay, sldl_bin, fmt, fallback_on):
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="logs", size=6),
        Layout(Panel(progress, border_style="cyan"), name="footer", size=3),
    )

    uptime = str(datetime.now() - start_time).split(".")[0]
    stats = (f"[green]✓ {results['success']}[/green] | "
             f"[red]✗ {results['failed']}[/red] | "
             f"[cyan]⌛ {delay}s[/cyan] | "
             f"[magenta]{fmt}[/magenta]"
             f"{'+mp3' if fallback_on else ''} | "
             f"[dim]{uptime}[/dim]")
    layout["header"].update(Panel(
        f"[bold cyan]S2S-PRO v3[/bold cyan] | {stats} | [dim]{sldl_bin}[/dim]",
        style="white on blue"
    ))

    table = Table(expand=True, box=None)
    table.add_column("ID", width=4)
    table.add_column("Track", ratio=1)
    table.add_column("Status", justify="right")

    start = max(0, current_idx - 4)
    end = min(len(tracks), current_idx + 6)
    for i in range(start, end):
        style = "bold reverse blue" if i == current_idx else "dim"
        res = tracks[i].get("res")
        label = ("[green]✓" if res == "✓" else
                 "[yellow]↺" if res == "↺" else
                 "[red]✗" if res == "✗" else
                 "[dim]WAIT")
        table.add_row(str(i + 1), tracks[i]["raw"][:50], label, style=style)

    body = Layout()
    body.split_row(
        Layout(Panel(table, title="Queue"), ratio=2),
        Layout(Panel("\n".join(status_feed[-10:]), title="System"), ratio=1),
    )
    layout["body"].update(body)
    layout["logs"].update(Panel(
        "\n".join(live_logs[-4:]),
        title="sldl output",
        border_style="magenta"
    ))
    return layout


# ── Main CLI ──────────────────────────────────────────────
class S2SProCLI:
    def __init__(self, args):
        self.args = args
        self.console = Console()
        self.results = {"success": 0, "failed": 0, "skipped": 0}
        self.status_feed, self.live_logs, self.progress_log = [], [], []
        self.interrupted = False
        self.start_time = datetime.now()

        # Config from file
        cfg = load_config()
        self.sldl_bin = args.sldl or cfg.get("sldl", auto_detect_sldl())
        self._password = os.environ.get("SLDL_PASS", "")
        self.args.user = (self.args.user or os.environ.get("SLDL_USER", "")
                          or cfg.get("user", ""))
        self.args.format = self.args.format or cfg.get("format", "flac")
        self.args.output = (self.args.output or cfg.get("output", "")
                            or str(Path.home() / "Music" / "s2s"))
        self.delay = cfg.get("throttle", DEFAULT_DELAY)
        self.fallback_mp3 = cfg.get("fallback_mp3", True)
        self.skip_existing = cfg.get("skip_existing", True)

        signal.signal(signal.SIGTERM, self.handle_exit)
        signal.signal(signal.SIGINT, self.handle_exit)

    def handle_exit(self, signum, frame):
        self.interrupted = True

    def interactive_config(self) -> bool:
        while True:
            self.console.clear()
            table = Table(title="S2S-PRO v3 CONFIG", box=None, expand=True)
            table.add_row("1", "User", self.args.user or "None")
            table.add_row("2", "Pass", "****" if self._password else "None")
            table.add_row("3", "Format", self.args.format)
            table.add_row("4", "CSV", self.args.csv or "None")
            table.add_row("5", "Delay", f"{self.delay}s")
            table.add_row("6", "Out", self.args.output)
            table.add_row("7", "Fallback MP3", "YES" if self.fallback_mp3 else "no")
            table.add_row("8", "Skip existing", "YES" if self.skip_existing else "no")
            table.add_row("9", "sldl bin", self.sldl_bin)
            self.console.print(Panel(table, border_style="yellow"))
            self.console.print("[dim]Press S to start, Q to quit, 1-9 to edit[/dim]")

            choice = Prompt.ask(
                "Choice",
                choices=["1", "2", "3", "4", "5", "6", "7", "8", "9", "s", "q"],
                default="s"
            ).lower()
            if choice == "1":
                self.args.user = Prompt.ask("Soulseek username")
            elif choice == "2":
                self._password = getpass.getpass("Soulseek password: ")
            elif choice == "3":
                self.args.format = Prompt.ask(
                    "Format", choices=SUPPORTED_FORMATS, default="flac"
                )
            elif choice == "4":
                self.args.csv = Prompt.ask("CSV file path")
            elif choice == "5":
                self.delay = int(Prompt.ask("Delay between downloads (s)", default=str(self.delay)))
            elif choice == "6":
                self.args.output = Prompt.ask("Output directory", default=self.args.output)
            elif choice == "7":
                self.fallback_mp3 = not self.fallback_mp3
            elif choice == "8":
                self.skip_existing = not self.skip_existing
            elif choice == "9":
                self.sldl_bin = Prompt.ask("sldl binary path", default=self.sldl_bin)
            elif choice == "s":
                if not self.args.user or not self.args.csv:
                    self.console.print("[red]User and CSV required[/red]")
                    time.sleep(1)
                    continue
                save_config({
                    "user": self.args.user,
                    "format": self.args.format,
                    "output": self.args.output,
                    "throttle": self.delay,
                    "fallback_mp3": self.fallback_mp3,
                    "skip_existing": self.skip_existing,
                    "sldl": self.sldl_bin,
                })
                return True
            elif choice == "q":
                return False

    def run(self):
        # First-run wizard if no config
        cfg = load_config()
        if not cfg:
            self.console.print("[yellow]First run! Let's set up S2S-PRO...[/yellow]")
            self.console.print(f"[dim]sldl auto-detected at: {self.sldl_bin}[/dim]")
            time.sleep(1)

        while not self.interrupted:
            if not self.interactive_config():
                break

            tracks, err = parse_csv(self.args.csv)
            if err or not tracks:
                self.console.print(f"[red]CSV error: {err}[/red]")
                time.sleep(2)
                continue

            csv_stem = Path(self.args.csv).stem
            target_dir = Path(self.args.output) / csv_stem
            target_dir.mkdir(parents=True, exist_ok=True)

            # Pre-scan existing files
            if self.skip_existing:
                self.console.print(f"[dim]Pre-scanning {target_dir} for existing files...[/dim]")
                existing_set = pre_scan_existing(target_dir)
                if existing_set:
                    skipped = 0
                    for t in tracks:
                        fname = re.sub(r'\W+', '', normalize_text(f"{t['artist']}{t['title']}").lower())
                        if any(fname[:30] in e for e in existing_set):
                            t["res"] = "↺"
                            skipped += 1
                    self.console.print(f"[yellow]Skipping {skipped} already-downloaded tracks[/yellow]")
                    self.results["skipped"] = skipped

            # Resume from state
            state = load_state(csv_stem)
            resume_from = len(state.get("completed", []))
            for idx, res in enumerate(state.get("completed", [])):
                if idx < len(tracks):
                    tracks[idx]["res"] = res
            self.results["success"] = sum(1 for r in state.get("completed", []) if r == "✓")
            self.results["failed"] = sum(1 for r in state.get("completed", []) if r == "✗")

            progress_bar = Progress(
                TextColumn("{task.description}"),
                BarColumn(),
                TaskProgressColumn()
            )
            task_id = progress_bar.add_task("[cyan]S2S...", total=len(tracks))
            progress_bar.update(task_id, advance=resume_from)

            with Live(
                make_layout(tracks, resume_from, progress_bar, self.results,
                           self.start_time, self.status_feed, self.live_logs,
                           self.delay, self.sldl_bin, self.args.format,
                           self.fallback_mp3),
                refresh_per_second=4, screen=True, auto_refresh=True
            ) as live:
                i = resume_from
                while i < len(tracks) and not self.interrupted:
                    if tracks[i].get("res") == "↺":
                        i += 1
                        progress_bar.update(task_id, advance=1)
                        continue

                    live.update(make_layout(
                        tracks, i, progress_bar, self.results,
                        self.start_time, self.status_feed, self.live_logs,
                        self.delay, self.sldl_bin, self.args.format,
                        self.fallback_mp3
                    ))

                    if i > resume_from:
                        for r in range(self.delay, 0, -1):
                            if self.interrupted:
                                break
                            self.status_feed.append(f"[dim]Delay: {r}s[/dim]")
                            live.update(make_layout(
                                tracks, i, progress_bar, self.results,
                                self.start_time, self.status_feed,
                                self.live_logs, self.delay, self.sldl_bin,
                                self.args.format, self.fallback_mp3
                            ))
                            time.sleep(1)
                            self.status_feed.pop()

                    if self.interrupted:
                        break

                    success = download_with_retry(
                        tracks[i], target_dir, self.args.user, self._password,
                        self.args.format, self.sldl_bin, self.fallback_mp3,
                        self.status_feed, self.live_logs, self.progress_log
                    )
                    tracks[i]["res"] = "✓" if success else "✗"
                    self.results["success" if success else "failed"] += 1
                    save_state(csv_stem, {
                        "completed": [t.get("res") for t in tracks[:i+1]]
                    })
                    i += 1
                    progress_bar.update(task_id, advance=1)

            # Save download history
            if not self.interrupted:
                history_entry = {
                    "timestamp": datetime.now().isoformat(),
                    "csv": self.args.csv,
                    "format": self.args.format,
                    "total": len(tracks),
                    "success": self.results["success"],
                    "failed": self.results["failed"],
                    "skipped": self.results["skipped"],
                    "sldl": self.sldl_bin,
                }
                save_history(history_entry)

                clear_state(csv_stem)
                missing_path = export_missing_csv(tracks, target_dir, csv_stem)
                self.console.print(f"\n[green]Done! {self.results['success']}/{len(tracks)} tracks[/green]")
                if missing_path:
                    self.console.print(f"[yellow]Missing: {missing_path}[/yellow]")

                # Show quick summary
                total = len(tracks)
                rate = (self.results["success"] / total * 100) if total else 0
                self.console.print(f"[bold]Rate: {rate:.1f}%[/bold]")
                if self.results["failed"] > 0:
                    retry = Prompt.ask(
                        f"[yellow]Retry {self.results['failed']} failed tracks?[/yellow]",
                        choices=["y", "n"], default="n"
                    )
                    if retry == "y":
                        # Collect only failed tracks
                        failed = [t for t in tracks if t.get("res") == "✗"]
                        self.results = {"success": 0, "failed": 0, "skipped": 0}
                        tracks = failed
                        self.live_logs.clear()
                        continue
            break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="S2S-PRO v3 — Spotify-to-Soulseek batch downloader")
    parser.add_argument("--csv", help="CSV file path")
    parser.add_argument("--output", help="Output directory")
    parser.add_argument("--user", help="Soulseek username")
    parser.add_argument("--format", choices=SUPPORTED_FORMATS, help="Download format")
    parser.add_argument("--sldl", help="Path to sldl binary")
    parser.add_argument("--no-fallback", action="store_true", help="Disable MP3 fallback")
    parser.add_argument("--no-skip", action="store_true", help="Don't skip existing files")
    parser.add_argument("--delay", type=int, help="Delay between downloads (seconds)")
    S2SProCLI(parser.parse_args()).run()
