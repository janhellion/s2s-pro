# S2S-PRO

Spotify-to-Soulseek batch downloader. Reads a Spotify playlist CSV, searches each track on Soulseek via `sldl`, and downloads matches — all through a web terminal interface.

## Features

- **Interactive config** — user/password/format/csv path, all configurable via terminal UI
- **Resumable downloads** — saves progress per CSV, picks up where it left off if interrupted
- **Auto-retry** — 3 retries with exponential backoff for failed downloads
- **Missing track export** — generates `_missing.csv` for tracks not found
- **Throttle control** — configurable delay between downloads to avoid rate limits
- **Web terminal** — runs via ttyd so you can access it from any browser

## Quick Start

### Prerequisites

- Docker + Docker Compose
- `sldl` binary (Soulseek download client) — place in this directory

### Configuration

Edit `docker-compose.yml`:

```yaml
environment:
  - SLDL_USER=your_soulseek_username
  - SLDL_PASS=your_soulseek_password
```

### Run

```bash
docker compose up -d
```

Open `http://localhost:7681` in your browser.

### Place CSV files

Drop Spotify CSV exports into `./csv/` (mounted at `/csv` in the container).

## Usage

1. Open the web terminal at port 7681
2. You'll see the interactive config screen
3. Enter your Soulseek credentials, select format (flac/mp3), pick the CSV file
4. Press **S** to start
5. Watch the live progress — each track shows match status
6. Interrupt with Ctrl+C, resume later — state is saved

### Output

- Downloads go to `./output/{csv_name}/`
- A `_missing.csv` is created for tracks that couldn't be found
- The program loops back to the config screen after completion

## How it works

1. **Validates CSV** — checks for required columns (`Artist Name(s)`, `Track Name`)
2. **Sanitizes queries** — strips special characters that confuse the search
3. **Searches Soulseek** — runs `sldl search` for each track
4. **Retries on failure** — up to 3 attempts with backoff
5. **Saves state** — records results per-track so you can resume interrupted runs
6. **Exports missing** — creates a CSV of tracks not found for manual retry

## Directory structure

```
.
├── s2s_cli.py          # Main application
├── Dockerfile          # Builds the container with ttyd + sldl
├── docker-compose.yml  # Orchestration
├── sldl                # Soulseek download binary (you provide this)
├── output/             # Downloaded tracks
├── csv/                # Place Spotify CSVs here
└── .gitignore
```
