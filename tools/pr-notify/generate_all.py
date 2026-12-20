#!/usr/bin/env python3
"""Generate every configured dashboard from one GitHub PR snapshot."""

import argparse
import glob
import json
import logging
import sys
from pathlib import Path

from config import load_config
from generate import build_dashboard_data, setup_logging
from github import fetch_open_prs
from models import Config

DEFAULT_DATA_PATH = "docs/pr-dashboard/data.json"


def output_path(output_root: Path, data_path: str) -> Path:
    """Return a dashboard artifact path contained within the output root."""
    path = Path(data_path)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Dashboard data path must be relative: {data_path}")
    resolved_root = output_root.resolve()
    resolved_dest = (resolved_root / path).resolve()
    try:
        resolved_dest.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(
            f"Dashboard data path escapes output root: {data_path}"
        ) from exc
    return resolved_dest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate every configured PR dashboard from one snapshot"
    )
    parser.add_argument(
        "--config-glob",
        default="config*.example.toml",
        help="Glob matching dashboard configuration files",
    )
    parser.add_argument(
        "--output-root",
        required=True,
        help="Directory under which dashboard data paths are written",
    )
    args = parser.parse_args()

    setup_logging()
    logger = logging.getLogger(__name__)

    try:
        config_paths = sorted(glob.glob(args.config_glob))
        if not config_paths:
            raise ValueError(f"No dashboard configurations matched: {args.config_glob}")

        output_root = Path(args.output_root)
        planned: list[tuple[str, Config, Path]] = []
        seen_destinations: dict[Path, str] = {}
        for path in config_paths:
            config = load_config(path)
            data_path = (
                config.dashboard.data_path if config.dashboard else DEFAULT_DATA_PATH
            )
            destination = output_path(output_root, data_path)
            if destination in seen_destinations:
                raise ValueError(
                    f"Duplicate dashboard destination '{destination}' for "
                    f"'{seen_destinations[destination]}' and '{path}'"
                )
            seen_destinations[destination] = path
            planned.append((path, config, destination))

        repositories = list(
            dict.fromkeys(repo for _, config, _ in planned for repo in config.repos)
        )
        prs = fetch_open_prs(repositories)
        logger.info(
            "Fetched %d open PRs across %d repositories for %d dashboards",
            len(prs),
            len(repositories),
            len(planned),
        )

        for _, config, destination in planned:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("w") as data_file:
                json.dump(build_dashboard_data(prs, config), data_file, indent=2)
                data_file.write("\n")
            logger.info("Wrote dashboard data to %s", destination)

        return 0
    except SystemExit as error:
        logger.error("Fatal: %s", error)
        return 1
    except Exception:
        logger.exception("Unexpected error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
