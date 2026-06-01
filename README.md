# S2S-PRO v3

Spotify-to-Soulseek batch downloader. Reads a Spotify playlist CSV, searches each track on Soulseek via `sldl`, and downloads matches — all through a terminal UI.

## Features

- **Fallback to MP3** — if FLAC isn't found, auto-retry as MP3
- **Skip existing files** — pre-scans output directory, skips already-downloaded tracks
- **Query optimization** — unicode normalization, special char stripping, improved match rates
- **File verification** — checks downloaded files are valid audio before marking success
- **Multiple formats** — flac, mp3, wav, opus, aif
- **Auto-detect sldl** — finds sldl in PATH or common locations automatically
- **Download history** — logs every session with timestamps, counts, format
- **Retry failed only** — after a batch, option to retry just the failed tracks
- **CSV fallback parser** — handles multiple Spotify CSV export formats gracefully
- **Resumable** — saves progress, pick up where you left off after interruption
- **Credential masking** — passwords hidden from terminal output
- **Configurable delay** — speed control between downloads
- **First-run wizard** — auto-detects sldl, guided setup

## Quick Start

### Prerequisites

- Docker + Docker Compose (recommended), or Python 3.8+
- `sldl` binary — place in PATH or let auto-detect find it

### Configuration

Edit `docker-compose.yml` with your Soulseek credentials, or use the interactive config UI.

### Run with Docker

```bash
docker compose up -d
```

Open `http://localhost:7681` in your browser.

### Run directly

```bash
pip install -r requirements.txt
python s2s_cli.py
```

## Usage

1. Launch — you'll see the interactive config screen
2. Set Soulseek username/password, format, CSV path
3. Press **S** to start
4. Watch live progress — each track shows match status
5. Interrupt with Ctrl+C, resume later

### CLI Arguments

```
--csv PATH         CSV file path
--output DIR       Output directory
--user USERNAME    Soulseek username
--format FORMAT    flac, mp3, wav, opus, aif
--sldl PATH        Path to sldl binary
--no-fallback      Disable MP3 fallback
--no-skip          Don't skip existing files
--delay SECONDS    Delay between downloads
```

## Output

- Downloads → `./output/{csv_name}/`
- Missing tracks → `{csv_name}_missing.csv`
- Download history → `~/.config/s2s_pro/history.json`
- Progress logs tracked for each session

## Changelog

### v3.0
- Fallback to MP3 when primary format not found
- Pre-scan output directory, skip existing files
- Query optimization (unicode normalization, better matching)
- File verification after download
- wav, opus, aif format support
- Auto-detect sldl binary
- Download history tracking
- Retry failed tracks only
- CSV fallback parser (multiple encodings, column formats)
- Credential masking in logs
- Configurable download delay
- **s2s-pro** refactored from original s2s_pro.py (1662 lines, Windows GUI)
