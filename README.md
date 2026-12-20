# JW Player Subtitle Downloader

`download_subs.py` is a Python script that extracts WebVTT (`.vtt`) subtitles from web pages hosting a JW Player instance—including players embedded inside iframes—using Playwright and Chromium.

## Features

- **Interactive and CLI workflows** — Run the script with no source flags to launch an interactive prompt, or pass flags directly for scripted, non-interactive runs.
- **Three input modes**:
  - **Single URL** (`--url`) for a one-off page.
  - **Episode-range template** (`--template`) using `{ep}` placeholders (including Python format specifiers such as `{ep:02d}`).
  - **URL list file** (`--url-file`) reading one URL per line, ignoring blank lines and `#` comments.
- **Iframe detection and popup handling** — Scans the main page and all child frames for JW Player and automatically closes unexpected popup tabs or windows.
- **Language matching** — Matches preferred caption tracks case-insensitively by language code or label (`--lang`), falling back to the first available `captions` or `subtitles` track when no match is found.
- **Safe output handling** — Skips existing `.vtt` files by default (`--overwrite` to replace them), sanitises filenames, derives default names from URL slugs, and deduplicates colliding stems in URL-file mode.
- **Configurable timeouts and display** — Supports custom navigation, player initialisation, and caption timeouts, visible or headless Chromium execution, and respects the `NO_COLOR` environment variable.

## Requirements

- **Python 3.10 or newer**
- **Playwright** and its **Chromium** browser binary

## Installation

```bash
pip install playwright
playwright install chromium
```

## Usage

### Interactive Mode

Run the script without `--url`, `--template`, or `--url-file` to use the interactive workflow:

```bash
python3 download_subs.py
```

You can still supply other options—such as `-o`, `-p`, `--start`, `--lang`, `--headless`, `--overwrite`, or timeout flags—to pre-fill the interactive defaults.

### Single URL

```bash
python3 download_subs.py \
  --url "https://example.com/watch/my-video" \
  -p "my-video"
```

Saves to `subtitles/my-video.vtt`. If `-p` / `--prefix` is omitted, the filename stem is derived from the final path segment (or hostname) of the URL.

### Batch — Episode Range

```bash
python3 download_subs.py \
  --template "https://example.com/series/show-name/episode-{ep:02d}" \
  --start 1 \
  --end 12 \
  -p "show_name" \
  --lang "English" \
  --headless
```

- The URL template must include an `{ep}` placeholder (for example `{ep}` or `{ep:02d}`).
- `--start` defaults to `1` and must be `0` or greater; `--end` is required and cannot be less than `--start`.
- Output files are named `<prefix>_<episode>.vtt` and zero-padded to at least two digits (or wider if `--end` has more digits), e.g. `show_name_01.vtt` through `show_name_12.vtt`.

### Batch — URL File

Create a plain-text file (for example `urls.txt`) containing one HTTP(S) URL per line. Blank lines and lines starting with `#` are ignored:

```text
# Series episodes
https://example.com/watch/pilot
https://example.com/watch/episode-two
```

Then run:

```bash
python3 download_subs.py \
  --url-file urls.txt \
  -o ./my_subs \
  --overwrite
```

Without `-p` / `--prefix`, filenames are derived from each URL's slug. Duplicate slugs automatically receive a numeric suffix (such as `_02`, incrementing if needed) to avoid overwriting earlier items in the same batch. When `-p` is provided, files are named `<prefix>_01.vtt`, `<prefix>_02.vtt`, and so on.

## Command-Line Options

The source flags (`--url`, `--template`, and `--url-file`) are mutually exclusive.

| Option | Default | Description |
| --- | --- | --- |
| `--url URL` | — | Single page URL to extract subtitles from. |
| `--template TEMPLATE` | — | URL template containing an `{ep}` placeholder (supports format specifiers such as `{ep:02d}`). |
| `--url-file PATH` | — | Text file with one URL per line (`#` comments and blank lines allowed). |
| `--start N` | `1` | Starting episode number for `--template` (must be `0` or greater). |
| `--end N` | — | Ending episode number for `--template` (required when using `--template`). |
| `-o`, `--output-dir PATH` | `subtitles` | Directory in which to save `.vtt` files. |
| `-p`, `--prefix NAME` | — | Filename stem in single mode, or filename prefix in batch mode. |
| `--lang TEXT` | — | Preferred caption track language or label substring (case-insensitive). |
| `--headless` | Off | Run Chromium in headless mode. |
| `--overwrite` | Off | Overwrite existing `.vtt` files instead of skipping them. |
| `--player-timeout SECONDS` | `30` | Seconds to wait for JW Player to initialise (must be greater than `0`). |
| `--caption-timeout SECONDS` | `25` | Seconds to wait for caption cues to load (must be greater than `0`). |
| `--nav-timeout SECONDS` | `60` | Seconds to wait for page navigation (must be greater than `0`). |

## How It Works

1. Launches Chromium via Playwright with `--autoplay-policy=no-user-gesture-required` and attaches a handler to close any popup pages automatically.
2. Navigates to each target URL waiting for `domcontentloaded` (up to `--nav-timeout`).
3. Polls the main page and every embedded frame every `0.5` seconds (up to `--player-timeout`) until `jwplayer()` exposes `getPlaylist()`.
4. Inspects the player's track list for `captions` or `subtitles` tracks containing cue text. If cues are not yet populated, it starts playback, selects the preferred (or first available) caption track, and listens for `captionsList`, `captionsChanged`, and `time` events until cues appear or `--caption-timeout` expires.
5. Serialises the cues as UTF-8 `WEBVTT`, writes the `.vtt` file to disk, and pauses the player in a `finally` block.

## Exit Codes and Environment

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | All jobs succeeded or were skipped, the interactive prompt was cancelled, or input ended (`EOF`). |
| `1` | One or more jobs failed, or Playwright is not installed. |
| `130` | Interrupted by the user (`Ctrl+C`). |

### Environment Variables

- `NO_COLOR` — When set to any value, disables ANSI colour formatting in terminal output (colours are otherwise shown only when stdout is a TTY).

## Troubleshooting

- **Player or captions time out**: Re-run without `--headless` to watch what happens on the page (for example, consent banners, slow embeds, or bot checks), and consider raising `--nav-timeout`, `--player-timeout`, or `--caption-timeout`.
- **No caption cues retrieved**: The script reads cues exposed through JW Player's JavaScript track API (`getPlaylistItem()` / `getPlaylist()`). Subtitles that are burned into the video stream, served outside JW Player, or never loaded into `track.data` cannot be extracted.
- **Wrong subtitle track selected**: Supply a more specific substring with `--lang` matching the track's language code or label (for instance `--lang "en"` or `--lang "English (CC)"`).
- **Playwright not installed**: Run `pip install playwright && playwright install chromium` in the same Python environment used to invoke `download_subs.py`.
