import argparse
from pathlib import Path

from zhihu_feed_capture.config import Settings, load_settings


def project_paths(settings: Settings) -> list[Path]:
    return [
        settings.auth_state_path.parent,
        settings.raw_data_dir,
        settings.processed_data_dir,
        settings.markdown_dir,
        settings.logs_dir,
    ]


def init() -> None:
    """Create local working directories."""
    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)
        gitkeep = path / ".gitkeep"
        gitkeep.touch(exist_ok=True)

    print("Initialized local project directories.")


def doctor() -> None:
    """Show local configuration and directory status."""
    settings = load_settings()
    rows = {
        "home_url": str(settings.home_url),
        "profile_url": str(settings.profile_url),
        "auth_state_path": str(settings.auth_state_path),
        "raw_data_dir": str(settings.raw_data_dir),
        "processed_data_dir": str(settings.processed_data_dir),
        "markdown_dir": str(settings.markdown_dir),
        "logs_dir": str(settings.logs_dir),
    }

    print("Zhihu Capture Doctor")
    print("-" * 80)
    print(f"{'Setting':<22} {'Exists':<8} Value")
    print("-" * 80)
    for key, value in rows.items():
        path = Path(value)
        exists = "yes" if path.exists() else "no"
        if key in {"home_url", "profile_url"}:
            exists = "n/a"
        print(f"{key:<22} {exists:<8} {value}")


def login(url: str | None, timeout_seconds: int) -> None:
    """Open a headed browser and save Zhihu auth state."""
    from zhihu_feed_capture.browser import save_login_state

    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)

    result = save_login_state(
        settings,
        start_url=url,
        timeout_ms=timeout_seconds * 1000,
    )
    print(f"Saved login state: {result.auth_state_path}")
    print(f"Final page: {result.title} ({result.final_url})")


def probe(
    url: str | None,
    scrolls: int,
    wait_ms: int,
    headed: bool,
    timeout_seconds: int,
    until_end: bool,
) -> None:
    """Capture a raw dynamic-feed probe from the Zhihu profile page."""
    from zhihu_feed_capture.browser import run_profile_probe

    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)

    result = run_profile_probe(
        settings,
        start_url=url,
        scrolls=scrolls,
        wait_ms=wait_ms,
        headless=not headed,
        timeout_ms=timeout_seconds * 1000,
        until_end=until_end,
    )
    print("Probe finished.")
    print(f"Summary: {result.summary_path}")
    print(f"HTML: {result.html_path}")
    print(f"Screenshot: {result.screenshot_path}")
    print(f"Final page: {result.title} ({result.final_url})")
    print(
        "Found "
        f"{result.link_count} links, {result.answer_link_count} answer links, "
        f"{result.card_count} feed/card-like elements."
    )
    if not result.auth_state_used:
        print("No saved auth state was found; run `zhihu-capture login` for logged-in probing.")


def process(input_path: str | None, all_probes: bool, markdown: bool) -> None:
    """Clean raw probe data and deduplicate records into processed JSON."""
    from zhihu_feed_capture.processing import process_probes

    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)

    result = process_probes(
        settings,
        input_path=Path(input_path) if input_path else None,
        all_probes=all_probes,
        export_markdown=markdown,
    )
    print("Processing finished.")
    print(f"Processed JSON: {result.processed_path}")
    if result.markdown_index_path:
        print(f"Markdown index: {result.markdown_index_path}")
        print(f"Markdown answer files: {len(result.markdown_files)}")
    print(f"Source probe files: {len(result.source_files)}")
    print(f"Records: {result.record_count}")
    print(f"Duplicates skipped: {result.duplicate_count}")


def export_markdown(input_path: str | None, output_dir: str | None, clean: bool) -> None:
    """Export processed liked-answer JSON to Obsidian-friendly Markdown."""
    from zhihu_feed_capture.processing import export_markdown_from_processed

    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)

    result = export_markdown_from_processed(
        settings,
        input_path=Path(input_path) if input_path else None,
        output_dir=Path(output_dir) if output_dir else None,
        clean=clean,
    )
    print("Markdown export finished.")
    print(f"Input JSON: {result.input_path}")
    print(f"Markdown index: {result.markdown_index_path}")
    print(f"Markdown answer files: {len(result.markdown_files)}")
    print(f"Records: {result.record_count}")


def enrich(
    input_path: str | None,
    limit: int | None,
    wait_ms: int,
    headed: bool,
    timeout_seconds: int,
    refresh: bool,
    top_comments: int,
) -> None:
    """Visit answer pages and save detail snapshots for full-content processing."""
    from zhihu_feed_capture.browser import enrich_answer_details

    settings = load_settings()
    for path in project_paths(settings):
        path.mkdir(parents=True, exist_ok=True)

    result = enrich_answer_details(
        settings,
        input_path=Path(input_path) if input_path else None,
        limit=limit,
        wait_ms=wait_ms,
        headless=not headed,
        timeout_ms=timeout_seconds * 1000,
        skip_existing=not refresh,
        top_comments=top_comments,
    )
    print("Enrichment finished.")
    print(f"Input: {result.input_path}")
    print(f"Candidates: {result.total_candidates}")
    print(f"Saved detail snapshots: {len(result.detail_paths)}")
    print(f"Empty detail snapshots: {len(result.empty_detail_paths)}")
    print(f"Skipped existing snapshots: {len(result.skipped_answer_ids)}")
    print(f"Failed answers: {len(result.failed_answers)}")
    if not result.auth_state_used:
        print("No saved auth state was found; run `zhihu-capture login` for logged-in pages.")
    if result.failed_answers:
        print("Failures:")
        for failure in result.failed_answers[:10]:
            print(f"- {failure['answer_id']}: {failure['error']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zhihu-capture",
        description="Capture liked Zhihu content and export Obsidian Markdown.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Create local working directories.")
    subparsers.add_parser("doctor", help="Show local configuration and directory status.")

    login_parser = subparsers.add_parser("login", help="Log in to Zhihu and save browser state.")
    login_parser.add_argument("--url", default=None, help="URL to open for login.")
    login_parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Navigation timeout in seconds.",
    )

    probe_parser = subparsers.add_parser("probe", help="Probe Zhihu profile dynamic feed.")
    probe_parser.add_argument(
        "--url",
        default=None,
        help="URL to probe; defaults to ZHIHU_PROFILE_URL.",
    )
    probe_parser.add_argument(
        "--scrolls",
        type=int,
        default=500,
        help="Maximum number of feed scrolls.",
    )
    probe_parser.add_argument("--wait-ms", type=int, default=2200, help="Wait after each scroll.")
    probe_parser.add_argument("--headed", action="store_true", help="Show Chromium while probing.")
    probe_parser.add_argument(
        "--until-end",
        action="store_true",
        help="Keep scrolling until the loaded feed appears to stop growing.",
    )
    probe_parser.add_argument(
        "--timeout",
        type=int,
        default=45,
        help="Navigation timeout in seconds.",
    )

    process_parser = subparsers.add_parser(
        "process",
        help="Clean probe JSON and deduplicate liked answers into processed JSON.",
    )
    process_parser.add_argument(
        "--input",
        default=None,
        help="Specific probe JSON file to process; defaults to the newest probe.",
    )
    process_parser.add_argument(
        "--all-probes",
        action="store_true",
        help="Process all probe JSON files in data/raw/probes.",
    )
    process_parser.add_argument(
        "--markdown",
        action="store_true",
        help="Also export Markdown after writing processed JSON.",
    )
    process_parser.add_argument(
        "--no-markdown",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    export_parser = subparsers.add_parser(
        "export",
        help="Step 6: export processed JSON to Obsidian-friendly Markdown.",
    )
    export_parser.add_argument(
        "--input",
        default=None,
        help="Processed JSON file to export; defaults to data/processed/liked_answers.json.",
    )
    export_parser.add_argument(
        "--output",
        default=None,
        help="Markdown output directory; defaults to ZHIHU_MARKDOWN_DIR.",
    )
    export_parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove old generated answer Markdown files before exporting.",
    )

    enrich_parser = subparsers.add_parser(
        "enrich",
        help="Capture answer detail pages for full content.",
    )
    enrich_parser.add_argument(
        "--input",
        default=None,
        help="Processed JSON file to read; defaults to data/processed/liked_answers.json.",
    )
    enrich_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of answers to visit.",
    )
    enrich_parser.add_argument(
        "--wait-ms",
        type=int,
        default=1500,
        help="Wait after navigation and UI interactions.",
    )
    enrich_parser.add_argument(
        "--headed",
        action="store_true",
        help="Show Chromium while enriching.",
    )
    enrich_parser.add_argument(
        "--timeout",
        type=int,
        default=45,
        help="Navigation timeout in seconds.",
    )
    enrich_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Revisit answers even if a detail snapshot already exists.",
    )
    enrich_parser.add_argument(
        "--comments",
        type=int,
        default=0,
        help="Number of top comments to keep per answer.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        init()
        return
    if args.command == "doctor":
        doctor()
        return
    if args.command == "login":
        login(args.url, args.timeout)
        return
    if args.command == "probe":
        probe(args.url, args.scrolls, args.wait_ms, args.headed, args.timeout, args.until_end)
        return
    if args.command == "process":
        process(args.input, args.all_probes, args.markdown and not args.no_markdown)
        return
    if args.command == "export":
        export_markdown(args.input, args.output, args.clean)
        return
    if args.command == "enrich":
        enrich(
            args.input,
            args.limit,
            args.wait_ms,
            args.headed,
            args.timeout,
            args.refresh,
            args.comments,
        )
        return

    parser.error(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
