#!/usr/bin/env python3
"""Download WebVTT subtitles from pages hosting a JW Player instance."""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from playwright.sync_api import Frame, Page

EPISODE_PATTERN = re.compile(r"\{ep(:[^}]+)?\}")
UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
MULTI_SEPARATOR = re.compile(r"[_\s]+")

DEFAULT_OUTPUT_DIR = Path("subtitles")
DEFAULT_PLAYER_TIMEOUT = 30.0
DEFAULT_CAPTION_TIMEOUT = 25.0
DEFAULT_NAV_TIMEOUT = 60.0
FRAME_POLL_INTERVAL = 0.5

DETECT_JWPLAYER_JS = """
() => {
    try {
        if (typeof jwplayer !== 'function') return false;
        const player = jwplayer();
        return Boolean(player && typeof player.getPlaylist === 'function');
    } catch (_) {
        return false;
    }
}
"""

PAUSE_PLAYER_JS = """
() => {
    try {
        const player = jwplayer();
        if (player && typeof player.pause === 'function') {
            player.pause();
        }
    } catch (_) {}
}
"""

EXTRACT_CAPTIONS_JS = """
async ({ timeoutMs, preferredLang }) => {
    return new Promise((resolve) => {
        let player;
        try {
            player = jwplayer();
        } catch (_) {
            resolve(null);
            return;
        }

        const langNeedle = (preferredLang || '').trim().toLowerCase();
        let settled = false;
        let timer = null;

        const matchesPreferred = (entry) => {
            if (!langNeedle || !entry) return false;
            const label = String(entry.label || '').toLowerCase();
            const lang = String(entry.language || entry.lang || '').toLowerCase();
            return label.includes(langNeedle) || lang.includes(langNeedle);
        };

        const formatTime = (seconds) => {
            if (typeof seconds !== 'number' || !Number.isFinite(seconds)) {
                return '00:00:00.000';
            }
            const totalMs = Math.max(0, Math.round(seconds * 1000));
            const h = Math.floor(totalMs / 3600000).toString().padStart(2, '0');
            const m = Math.floor((totalMs % 3600000) / 60000).toString().padStart(2, '0');
            const s = Math.floor((totalMs % 60000) / 1000).toString().padStart(2, '0');
            const ms = (totalMs % 1000).toString().padStart(3, '0');
            return `${h}:${m}:${s}.${ms}`;
        };

        const selectCaptionTrack = () => {
            try {
                const tracks = player.getCaptionsList?.() || [];
                if (tracks.length <= 1) return;
                let targetIndex = 1;
                if (langNeedle) {
                    const matched = tracks.findIndex((t, idx) => idx >= 1 && matchesPreferred(t));
                    if (matched >= 1) targetIndex = matched;
                }
                player.setCurrentCaptions(targetIndex);
            } catch (_) {}
        };

        const getTrackList = () => {
            try {
                const item = typeof player.getPlaylistItem === 'function'
                    ? player.getPlaylistItem()
                    : null;
                if (item && Array.isArray(item.tracks)) return item.tracks;
                const playlist = typeof player.getPlaylist === 'function'
                    ? player.getPlaylist()
                    : null;
                if (playlist && playlist[0] && Array.isArray(playlist[0].tracks)) {
                    return playlist[0].tracks;
                }
            } catch (_) {}
            return [];
        };

        const finish = (result) => {
            if (settled) return;
            settled = true;
            if (timer !== null) clearTimeout(timer);
            try {
                if (typeof player.off === 'function') {
                    player.off('captionsList', onCaptionsList);
                    player.off('captionsChanged', onCheck);
                    player.off('time', onCheck);
                }
            } catch (_) {}
            resolve(result);
        };

        const tryExtract = () => {
            if (settled) return true;
            try {
                const captionTracks = getTrackList().filter((track) => {
                    if (!track) return false;
                    const kind = String(track.kind || '').toLowerCase();
                    if (kind !== 'captions' && kind !== 'subtitles') return false;
                    return Array.isArray(track.data) && track.data.some(
                        (cue) => cue && typeof cue.text === 'string' && cue.text.trim() !== ''
                    );
                });
                if (captionTracks.length === 0) return false;

                const chosen = (langNeedle && captionTracks.find(matchesPreferred)) || captionTracks[0];
                let vtt = 'WEBVTT\\n\\n';
                let cueNum = 1;
                for (const cue of chosen.data) {
                    if (!cue || typeof cue.text !== 'string' || cue.text.trim() === '') continue;
                    vtt += `${cueNum}\\n${formatTime(cue.startTime)} --> ${formatTime(cue.endTime)}\\n${cue.text}\\n\\n`;
                    cueNum += 1;
                }
                if (cueNum === 1) return false;

                finish(vtt);
                return true;
            } catch (_) {
                return false;
            }
        };

        const onCaptionsList = () => {
            selectCaptionTrack();
            tryExtract();
        };
        const onCheck = () => {
            tryExtract();
        };

        if (tryExtract()) return;

        try {
            player.play?.();
        } catch (_) {}
        selectCaptionTrack();

        try {
            player.on?.('captionsList', onCaptionsList);
            player.on?.('captionsChanged', onCheck);
            player.on?.('time', onCheck);
        } catch (_) {}

        timer = setTimeout(() => finish(null), timeoutMs);
    });
}
"""


def _use_color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _style(text: str, code: str) -> str:
    if not _use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def info(text: str) -> str:
    return _style(text, "36")


def ok(text: str) -> str:
    return _style(text, "32")


def warn(text: str) -> str:
    return _style(text, "33")


def err(text: str) -> str:
    return _style(text, "31")


def bold(text: str) -> str:
    return _style(text, "1")


def dim(text: str) -> str:
    return _style(text, "2")


@dataclass(frozen=True)
class SubtitleJob:
    label: str
    url: str
    output_path: Path


@dataclass(frozen=True)
class RunConfig:
    jobs: list[SubtitleJob]
    output_dir: Path
    headless: bool
    overwrite: bool
    player_timeout: float
    caption_timeout: float
    nav_timeout: float
    preferred_lang: str | None


@dataclass
class RunSummary:
    succeeded: int = 0
    skipped: int = 0
    failed: list[tuple[SubtitleJob, str]] = field(default_factory=list)


def is_valid_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def sanitize_filename(name: str, fallback: str = "subtitles") -> str:
    cleaned = name.strip()
    if cleaned.lower().endswith(".vtt"):
        cleaned = cleaned[:-4]
    cleaned = UNSAFE_FILENAME_CHARS.sub("_", cleaned)
    cleaned = MULTI_SEPARATOR.sub("_", cleaned)
    cleaned = cleaned.strip("._ ")
    return cleaned or fallback


def slug_from_url(url: str, fallback: str = "subtitles") -> str:
    cleaned_url = EPISODE_PATTERN.sub("", url)
    parsed = urlparse(cleaned_url)
    segments = [seg for seg in parsed.path.split("/") if seg]
    candidate = segments[-1] if segments else parsed.netloc
    return sanitize_filename(candidate, fallback=fallback)


def expand_episode_template(template: str, ep: int) -> str:
    def _replace(match: re.Match[str]) -> str:
        spec = match.group(1)
        if spec:
            return format(ep, spec[1:])
        return str(ep)

    return EPISODE_PATTERN.sub(_replace, template)


def build_single_job(url: str, output_dir: Path, filename: str | None = None) -> SubtitleJob:
    clean_url = url.strip()
    if not is_valid_url(clean_url):
        raise ValueError(f"Invalid URL (expected http:// or https://): {url}")
    stem = sanitize_filename(filename) if filename else slug_from_url(clean_url)
    return SubtitleJob(label=stem, url=clean_url, output_path=output_dir / f"{stem}.vtt")


def build_template_jobs(
    template: str,
    start: int,
    end: int,
    output_dir: Path,
    prefix: str | None = None,
) -> list[SubtitleJob]:
    clean_template = template.strip()
    if not EPISODE_PATTERN.search(clean_template):
        raise ValueError("URL template must contain an {ep} placeholder (e.g. {ep} or {ep:02d}).")
    if start < 0:
        raise ValueError("Start episode must be 0 or greater.")
    if start > end:
        raise ValueError(f"Start episode ({start}) cannot be greater than end episode ({end}).")

    sample_url = expand_episode_template(clean_template, start)
    if not is_valid_url(sample_url):
        raise ValueError(f"Invalid URL template (expected http:// or https://): {template}")

    clean_prefix = sanitize_filename(prefix, fallback="episode") if prefix else slug_from_url(
        clean_template, fallback="episode"
    )
    pad = max(2, len(str(end)))
    jobs: list[SubtitleJob] = []
    for ep in range(start, end + 1):
        ep_url = expand_episode_template(clean_template, ep)
        ep_label = f"Ep {ep:0{pad}d}"
        out_path = output_dir / f"{clean_prefix}_{ep:0{pad}d}.vtt"
        jobs.append(SubtitleJob(label=ep_label, url=ep_url, output_path=out_path))
    return jobs


def load_urls_from_file(path: Path) -> list[str]:
    if not path.is_file():
        raise FileNotFoundError(f"URL file not found: {path}")

    urls: list[str] = []
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not is_valid_url(line):
            raise ValueError(f"{path}:{line_no}: Invalid URL '{line}'")
        urls.append(line)

    if not urls:
        raise ValueError(f"No URLs found in {path}")
    return urls


def build_file_jobs(
    urls: list[str],
    output_dir: Path,
    prefix: str | None = None,
) -> list[SubtitleJob]:
    if not urls:
        raise ValueError("URL list is empty.")

    pad = max(2, len(str(len(urls))))
    jobs: list[SubtitleJob] = []
    used_stems: set[str] = set()
    clean_prefix = sanitize_filename(prefix) if prefix else None

    for idx, url in enumerate(urls, start=1):
        if not is_valid_url(url):
            raise ValueError(f"Invalid URL at position {idx}: {url}")
        if clean_prefix:
            stem = f"{clean_prefix}_{idx:0{pad}d}"
        else:
            base = slug_from_url(url, fallback="subtitle")
            stem = base
            if stem in used_stems:
                candidate = f"{base}_{idx:0{pad}d}"
                suffix = idx
                while candidate in used_stems:
                    suffix += 1
                    candidate = f"{base}_{suffix:0{pad}d}"
                stem = candidate
        used_stems.add(stem)
        jobs.append(SubtitleJob(label=stem, url=url, output_path=output_dir / f"{stem}.vtt"))
    return jobs


def find_jwplayer_frame(page: Page, timeout: float) -> Frame | None:
    deadline = time.monotonic() + timeout
    while True:
        for frame in page.frames:
            try:
                if frame.evaluate(DETECT_JWPLAYER_JS):
                    return frame
            except Exception:
                continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(FRAME_POLL_INTERVAL, remaining))


def extract_subtitles_for_job(page: Page, job: SubtitleJob, config: RunConfig) -> tuple[bool, str | None]:
    page.goto(job.url, wait_until="domcontentloaded", timeout=int(config.nav_timeout * 1000))

    print(f"  {dim('Scanning frames for JW Player...')}")
    player_frame = find_jwplayer_frame(page, config.player_timeout)
    if not player_frame:
        return False, "JW Player not found within timeout."

    print(f"  {dim('Player found. Waiting for decrypted captions...')}")
    try:
        vtt_content = player_frame.evaluate(
            EXTRACT_CAPTIONS_JS,
            {
                "timeoutMs": int(config.caption_timeout * 1000),
                "preferredLang": config.preferred_lang or "",
            },
        )
    finally:
        try:
            player_frame.evaluate(PAUSE_PLAYER_JS)
        except Exception:
            pass

    if not vtt_content:
        return False, "No caption cues retrieved before timeout."

    job.output_path.parent.mkdir(parents=True, exist_ok=True)
    job.output_path.write_text(vtt_content, encoding="utf-8")
    return True, None


def run_downloads(config: RunConfig) -> tuple[RunSummary, bool]:
    summary = RunSummary()
    pending: list[tuple[int, SubtitleJob]] = []
    total = len(config.jobs)

    for idx, job in enumerate(config.jobs, start=1):
        if job.output_path.exists() and not config.overwrite:
            print(f"[{idx}/{total}] {job.label} {warn('skipped')} (exists: {job.output_path})")
            summary.skipped += 1
        else:
            pending.append((idx, job))

    if not pending:
        return summary, False

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            err("Playwright is not installed."),
            file=sys.stderr,
        )
        print(
            "Install it with:\n  pip install playwright && playwright install chromium",
            file=sys.stderr,
        )
        sys.exit(1)

    interrupted = False
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=config.headless,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        try:
            context = browser.new_context()
            page = context.new_page()

            def close_popup(new_page: Page) -> None:
                if new_page != page:
                    try:
                        new_page.close()
                    except Exception:
                        pass

            context.on("page", close_popup)

            for idx, job in pending:
                print(f"\n[{idx}/{total}] {bold(job.label)} -> {dim(job.url)}")
                try:
                    success, reason = extract_subtitles_for_job(page, job, config)
                except KeyboardInterrupt:
                    interrupted = True
                    print(f"\n{warn('Interrupted by user.')}")
                    break
                except Exception as exc:
                    message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                    print(f"  {err('Failed:')} {message}")
                    summary.failed.append((job, message))
                    continue

                if success:
                    print(f"  {ok('Saved:')} {job.output_path}")
                    summary.succeeded += 1
                else:
                    message = reason or "Unknown error"
                    print(f"  {err('Failed:')} {message}")
                    summary.failed.append((job, message))
        except KeyboardInterrupt:
            interrupted = True
            print(f"\n{warn('Interrupted by user.')}")
        finally:
            try:
                browser.close()
            except Exception:
                pass

    return summary, interrupted


def print_summary(summary: RunSummary) -> None:
    print(f"\n{bold('Summary')}")
    print(f"  Succeeded : {ok(str(summary.succeeded))}")
    print(f"  Skipped   : {warn(str(summary.skipped))}")
    failed_count = len(summary.failed)
    print(f"  Failed    : {err(str(failed_count)) if failed_count else str(failed_count)}")
    if summary.failed:
        print(f"\n{bold('Failed items')}")
        for job, reason in summary.failed:
            print(f"  - {job.label}: {reason}")


def _prompt(message: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None else ""
    raw = input(f"{message}{suffix}: ").strip()
    if not raw and default is not None:
        return default
    return raw


def _prompt_bool(message: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input(f"{message} [{hint}]: ").strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print(warn("  Please enter 'y' or 'n'."))


def _prompt_int(message: str, default: int | None = None, minimum: int = 0) -> int:
    while True:
        raw = _prompt(message, default=str(default) if default is not None else None)
        try:
            value = int(raw)
        except ValueError:
            print(warn("  Please enter a valid whole number."))
            continue
        if value < minimum:
            print(warn(f"  Value must be {minimum} or greater."))
            continue
        return value


def _prompt_url(message: str) -> str:
    while True:
        raw = _prompt(message)
        if is_valid_url(raw):
            return raw
        print(warn("  Please enter a valid http:// or https:// URL."))


def _prompt_template(message: str) -> str:
    while True:
        raw = _prompt(message)
        if not EPISODE_PATTERN.search(raw):
            print(warn("  Template must include an {ep} placeholder (e.g. {ep} or {ep:02d})."))
            continue
        sample = expand_episode_template(raw, 1)
        if not is_valid_url(sample):
            print(warn("  Please enter a valid http:// or https:// URL template."))
            continue
        return raw


def prompt_for_config(args: argparse.Namespace) -> RunConfig | None:
    print(bold("\nJW Player Subtitle Downloader"))
    print(dim("Extract WebVTT captions from pages running JW Player.\n"))

    print("Select mode:")
    print(f"  {info('1')}  Single URL")
    print(f"  {info('2')}  Batch — episode range (URL template with {{ep}})")
    print(f"  {info('3')}  Batch — URL list from file")

    while True:
        choice = _prompt("Mode", default="1")
        if choice in {"1", "2", "3"}:
            break
        print(warn("  Please choose 1, 2, or 3."))

    print()
    default_out = str(args.output_dir)

    if choice == "1":
        mode_label = "Single URL"
        url = _prompt_url("Page URL")
        default_name = sanitize_filename(args.prefix) if args.prefix else slug_from_url(url)
        filename = _prompt("Output filename (without .vtt)", default=default_name)
        output_dir = Path(_prompt("Output directory", default=default_out)).expanduser()
        preferred_lang = _prompt("Preferred language/label (optional)", default=args.lang or "") or None
        jobs = [build_single_job(url, output_dir, filename)]
        if jobs[0].output_path.exists():
            overwrite = _prompt_bool("Output file already exists. Overwrite?", default=False)
        else:
            overwrite = True
    elif choice == "2":
        mode_label = "Batch (episode template)"
        template = _prompt_template("URL template (use {ep} where the episode number goes)")
        start = _prompt_int("Start episode", default=args.start, minimum=0)
        end = _prompt_int("End episode", minimum=start)
        default_prefix = sanitize_filename(args.prefix, fallback="episode") if args.prefix else slug_from_url(
            template, fallback="episode"
        )
        prefix = _prompt("Filename prefix", default=default_prefix)
        output_dir = Path(_prompt("Output directory", default=default_out)).expanduser()
        preferred_lang = _prompt("Preferred language/label (optional)", default=args.lang or "") or None
        jobs = build_template_jobs(template, start, end, output_dir, prefix)
        skip_existing = _prompt_bool("Skip existing files?", default=not args.overwrite)
        overwrite = not skip_existing
    else:
        mode_label = "Batch (URL file)"
        while True:
            file_str = _prompt("Path to URL list file (.txt)")
            file_path = Path(file_str).expanduser()
            try:
                urls = load_urls_from_file(file_path)
                break
            except (FileNotFoundError, ValueError) as exc:
                print(warn(f"  {exc}"))
        prefix_input = _prompt(
            "Filename prefix (leave blank to derive from each URL)",
            default=args.prefix or "",
        )
        prefix = prefix_input or None
        output_dir = Path(_prompt("Output directory", default=default_out)).expanduser()
        preferred_lang = _prompt("Preferred language/label (optional)", default=args.lang or "") or None
        jobs = build_file_jobs(urls, output_dir, prefix)
        skip_existing = _prompt_bool("Skip existing files?", default=not args.overwrite)
        overwrite = not skip_existing

    headless = _prompt_bool("Run browser in headless mode?", default=args.headless)

    print(f"\n{bold('Ready to run')}")
    print(f"  Mode       : {mode_label}")
    if len(jobs) == 1:
        print(f"  URL        : {jobs[0].url}")
        print(f"  Output     : {jobs[0].output_path}")
    else:
        print(f"  Items      : {len(jobs)} ({jobs[0].label} .. {jobs[-1].label})")
        print(f"  Output dir : {output_dir}")
    print(f"  Language   : {preferred_lang or 'First available'}")
    print(f"  Headless   : {'Yes' if headless else 'No'}")
    print(f"  Existing   : {'Overwrite' if overwrite else 'Skip'}")

    if not _prompt_bool("\nStart download?", default=True):
        print("Cancelled.")
        return None

    return RunConfig(
        jobs=jobs,
        output_dir=output_dir,
        headless=headless,
        overwrite=overwrite,
        player_timeout=args.player_timeout,
        caption_timeout=args.caption_timeout,
        nav_timeout=args.nav_timeout,
        preferred_lang=preferred_lang,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download WebVTT subtitles from pages hosting a JW Player instance.",
        epilog="Run with no source flags (--url, --template, --url-file) to launch the interactive workflow.",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--url", help="Single page URL to extract subtitles from.")
    source.add_argument(
        "--template",
        help="URL template containing an {ep} placeholder (supports format specs like {ep:02d}).",
    )
    source.add_argument("--url-file", type=Path, help="Text file with one URL per line ('#' comments allowed).")

    parser.add_argument("--start", type=int, default=1, help="Start episode for --template (default: 1).")
    parser.add_argument("--end", type=int, default=None, help="End episode for --template (required with --template).")
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory to save .vtt files (default: subtitles).",
    )
    parser.add_argument(
        "-p",
        "--prefix",
        default=None,
        help="Filename stem in single mode, or filename prefix in batch mode.",
    )
    parser.add_argument(
        "--lang",
        default=None,
        help="Preferred caption track language or label substring (case-insensitive).",
    )
    parser.add_argument("--headless", action="store_true", help="Run Chromium in headless mode.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing .vtt files instead of skipping.")
    parser.add_argument(
        "--player-timeout",
        type=float,
        default=DEFAULT_PLAYER_TIMEOUT,
        help=f"Seconds to wait for JW Player to initialize (default: {DEFAULT_PLAYER_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--caption-timeout",
        type=float,
        default=DEFAULT_CAPTION_TIMEOUT,
        help=f"Seconds to wait for caption cues to load (default: {DEFAULT_CAPTION_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--nav-timeout",
        type=float,
        default=DEFAULT_NAV_TIMEOUT,
        help=f"Seconds to wait for page navigation (default: {DEFAULT_NAV_TIMEOUT:g}).",
    )
    return parser


def build_config_from_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> RunConfig:
    if args.player_timeout <= 0 or args.caption_timeout <= 0 or args.nav_timeout <= 0:
        parser.error("Timeouts must be greater than 0.")

    if args.end is not None and not args.template:
        parser.error("--end can only be used with --template.")

    output_dir = args.output_dir.expanduser()
    try:
        if args.url:
            jobs = [build_single_job(args.url, output_dir, args.prefix)]
        elif args.template:
            if args.end is None:
                parser.error("--end is required when using --template.")
            jobs = build_template_jobs(args.template, args.start, args.end, output_dir, args.prefix)
        else:
            urls = load_urls_from_file(args.url_file.expanduser())
            jobs = build_file_jobs(urls, output_dir, args.prefix)
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))

    return RunConfig(
        jobs=jobs,
        output_dir=output_dir,
        headless=args.headless,
        overwrite=args.overwrite,
        player_timeout=args.player_timeout,
        caption_timeout=args.caption_timeout,
        nav_timeout=args.nav_timeout,
        preferred_lang=args.lang.strip() if args.lang else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    has_source_flag = bool(args.url or args.template or args.url_file)
    try:
        if has_source_flag:
            config = build_config_from_args(parser, args)
        else:
            config = prompt_for_config(args)
            if config is None:
                return 0
    except EOFError:
        print("\nInput stream closed. Run with --help for CLI usage.", file=sys.stderr)
        return 0
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130

    summary, interrupted = run_downloads(config)
    print_summary(summary)
    if interrupted:
        return 130
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
