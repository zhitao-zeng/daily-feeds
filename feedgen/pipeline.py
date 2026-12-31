"""Main orchestration pipeline: fetch -> curate -> privacy check -> render."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import COLUMNS, DOCS_DIR, LOG_PATH, STATE_DIR, TZ
from .curator import curate_column
from .fetchers import fetch_kaggle_candidates, fetch_rsi_candidates, fetch_sidehustle_candidates
from .llm import PhanthyLLMClient
from .privacy import assert_public_safe
from .renderer import write_all_outputs
from .state import FeedState

logger = logging.getLogger("daily_feeds")


def _stream_targets_same_file(stream: Any, path: Path) -> bool:
    """Return True when stream (e.g. systemd stdout redirect) already writes to path."""
    try:
        if not path.exists():
            return False
        s_stat = os.fstat(stream.fileno())
        p_stat = os.stat(path)
        return (s_stat.st_dev, s_stat.st_ino) == (p_stat.st_dev, p_stat.st_ino)
    except Exception:
        return False


def _setup_logging(log_path: Path = LOG_PATH) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if not _stream_targets_same_file(sys.stdout, log_path) and not _stream_targets_same_file(sys.stderr, log_path):
        try:
            handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )


def run_pipeline(
    *,
    docs_dir: Path = DOCS_DIR,
    state_dir: Path = STATE_DIR,
    llm: PhanthyLLMClient | None = None,
    fetchers: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
    rerender: bool = False,
) -> dict[str, Any]:
    """Run one complete curation cycle with atomic staging and privacy gate."""
    current = (now or datetime.now(TZ)).astimezone(TZ)
    today_str = current.strftime("%Y-%m-%d")

    state = FeedState(state_dir=state_dir)
    issue_num, issue_label = state.next_issue_label(today_str)
    seen_ids = set(state.seen.keys())

    summary: dict[str, Any] = {
        "issue": issue_label,
        "date": today_str,
        "run_at": current.isoformat(),
        "columns": {},
        "total_new": 0,
    }

    with tempfile.TemporaryDirectory(prefix="daily-feeds-stage-") as tmp:
        stage_root = Path(tmp)
        stage_dir = stage_root / "docs"
        stage_papers_dir = stage_dir / "assets" / "papers"
        # Preserve any already-published paper figures in staging so incremental runs never drop them.
        existing_assets = docs_dir / "assets"
        if existing_assets.exists():
            shutil.copytree(existing_assets, stage_dir / "assets", dirs_exist_ok=True)

        all_new_cards: list[dict[str, Any]] = []
        if not rerender:
            llm_client = llm or PhanthyLLMClient()
            active_fetchers = fetchers or {
                "kaggle": lambda: fetch_kaggle_candidates(seen=seen_ids),
                "rsi": lambda: fetch_rsi_candidates(seen=seen_ids),
                "sidehustle": lambda: fetch_sidehustle_candidates(seen=seen_ids),
            }
            active_col_set = {c.strip() for c in columns if c.strip()} if columns else None
            for col in COLUMNS:
                key = col["key"]
                if active_col_set is not None and key not in active_col_set:
                    logger.info("Skipping column %s (not in --columns).", key)
                    continue
                logger.info("Fetching column %s (%s)...", key, col["full_title"])
                col_report: dict[str, Any] = {
                    "candidates": 0,
                    "sources_ok": 0,
                    "sources_failed": 0,
                    "new_count": 0,
                    "model": "none",
                    "titles": [],
                    "errors": [],
                }
                try:
                    t0 = time.monotonic()
                    fres = active_fetchers[key]()
                    fetch_sec = time.monotonic() - t0
                    col_report["candidates"] = len(fres.entries)
                    col_report["sources_ok"] = fres.sources_ok
                    col_report["sources_failed"] = fres.sources_failed
                    col_report["errors"] = fres.errors[:10]
                    logger.info(
                        "[%s] fetched %d candidates (%d ok / %d fail) in %.1fs",
                        key, len(fres.entries), fres.sources_ok, fres.sources_failed, fetch_sec,
                    )
                    for err in fres.errors:
                        logger.warning("[%s] source warning: %s", key, err)

                    if fres.entries:
                        t1 = time.monotonic()
                        cards, model_used = curate_column(
                            key,
                            fres.entries,
                            llm_client,
                            issue_label=issue_label,
                            issue_date=today_str,
                            now=current,
                            fetch_meta=fres.meta,
                            assets_dir=stage_papers_dir if key == "rsi" else None,
                        )
                        llm_sec = time.monotonic() - t1
                        logger.info(
                            "[%s] curated %d/%d items with %s in %.1fs",
                            key, len(cards), len(fres.entries), model_used, llm_sec,
                        )
                        col_report["model"] = model_used
                        all_new_cards.extend(cards)
                        col_report["new_count"] = len(cards)
                        col_report["titles"] = [
                            {
                                "title": c["title"],
                                "tag": c["tag"],
                                "score": c["score"],
                                "slug": c.get("slug", ""),
                                "source_url": c["url"],
                                "figures": len(c.get("figures") or []),
                                "has_diagram": bool(c.get("diagram")),
                            }
                            for c in cards
                        ]
                    else:
                        logger.info("[%s] 0 new candidates; publishing 0 new items.", key)
                except Exception as exc:
                    logger.exception("[%s] column failed gracefully: %s", key, exc)
                    col_report["errors"].append(str(exc))

                summary["columns"][key] = col_report
                summary["total_new"] += col_report["new_count"]

        added = state.add_items(all_new_cards, current)
        summary["added_after_dedup"] = added

        # Prune any staged figure files not referenced by any archived item (e.g. rejected/dropped candidates).
        referenced_figs = {
            str(f.get("filename") or "")
            for it in state.items
            for f in (it.get("figures") or [])
            if isinstance(f, dict) and f.get("filename")
        }
        if stage_papers_dir.exists():
            for fp in list(stage_papers_dir.iterdir()):
                if fp.is_file() and fp.name not in referenced_figs:
                    fp.unlink()
            if not any(stage_papers_dir.iterdir()):
                shutil.rmtree(stage_papers_dir)
                assets_parent = stage_dir / "assets"
                if assets_parent.exists() and not any(assets_parent.iterdir()):
                    shutil.rmtree(assets_parent)

        # Clean no-op when no new items were added and published docs already exist.
        if not rerender and not dry_run and added == 0 and (docs_dir / "feed.xml").exists():
            summary["skipped_rewrite"] = True
            summary["archive_total"] = len(state.items)
            logger.info("No new items added; skipping docs/ rewrite for clean no-op.")
            logger.info("RUN_SUMMARY %s", json.dumps(summary, ensure_ascii=False))
            return summary

        # Render to temporary staging directory and run privacy guard BEFORE touching docs/
        write_all_outputs(
            stage_dir,
            state.items,
            issue_label=issue_label,
            issue_date=today_str,
            now=current,
        )
        assert_public_safe(stage_dir)
        if not dry_run:
            docs_dir.mkdir(parents=True, exist_ok=True)
            # Cleanly sync staged tree (including articles/ and issues/) while preserving assets/.
            for child in list(docs_dir.iterdir()):
                if child.name in ("articles", "issues") and child.is_dir():
                    shutil.rmtree(child)
            for item_path in stage_dir.iterdir():
                target = docs_dir / item_path.name
                if item_path.is_dir():
                    if item_path.name == "assets":
                        shutil.copytree(item_path, target, dirs_exist_ok=True)
                    else:
                        shutil.copytree(item_path, target)
                else:
                    shutil.copy2(item_path, target)
            # Final guard check on actual docs/ directory
            assert_public_safe(docs_dir)
            if not rerender:
                state.record_run(issue_num, today_str, current)
                state.save()

    summary["archive_total"] = len(state.items)
    logger.info("RUN_SUMMARY %s", json.dumps(summary, ensure_ascii=False))
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate curated daily RSS feeds.")
    parser.add_argument("--run-once", action="store_true", help="Execute one full curation cycle.")
    parser.add_argument("--dry-run", action="store_true", help="Run without modifying docs/ or state/.")
    parser.add_argument("--rerender", action="store_true", help="Re-render docs/ from existing archive without fetching/LLM.")
    parser.add_argument("--columns", default="", help="Optional comma-separated column keys to run incrementally.")
    parser.add_argument("--check-privacy", action="store_true", help="Only run privacy guard on docs/.")
    args = parser.parse_args(argv)

    _setup_logging()
    if args.check_privacy:
        assert_public_safe(DOCS_DIR)
        logger.info("Privacy guard passed for %s", DOCS_DIR)
        return 0

    if not args.run_once and not args.dry_run and not args.rerender:
        parser.print_help()
        return 2

    selected_cols = [c.strip() for c in args.columns.split(",") if c.strip()] or None
    run_pipeline(columns=selected_cols, dry_run=args.dry_run, rerender=args.rerender)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
