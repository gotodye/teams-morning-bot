#!/usr/bin/env python3
"""Generate the next half-year content batch under content/batches/<period>/.

Run by .github/workflows/refresh_content_batch.yml on Jun 15 and Dec 15:
  Jun 15 -> <year>-H2 (Jul–Dec), Dec 15 -> <year+1>-H1 (Jan–Jun).

Content source, in order:
  1. A curated seed module scripts/seeds/h<n>_<year>.py exposing get_batch()
     (same format scripts/build_h2_seed.py writes).
  2. Otherwise, every existing batch merged per category and de-duplicated.
     Items no earlier period reached come first, then items already shown,
     oldest first. Static messages are re-woven so formats keep rotating.

The script also counts how many days of each kind the schedule in main.py
needs in the target period and warns when a pool is too small (the
sequential picker would then wrap and repeat).

Usage:
  python scripts/generate_half_year_batch.py [PERIOD] [--force]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BATCHES_DIR = ROOT / "content" / "batches"
SEEDS_DIR = ROOT / "scripts" / "seeds"
CATEGORIES = ("management", "philosophy", "static", "articles", "interactions", "tech")
# message source (main.resolve_message_source) -> batch category
SOURCE_TO_CATEGORY = {
    "management": "management",
    "philosophy": "philosophy",
    "static": "static",
    "article": "articles",
    "interaction": "interactions",
    "tech": "tech",
}
PERIOD_RE = re.compile(r"^(\d{4})-H([12])$")


def next_period(today: date) -> str:
    """The half-year after the one containing today."""
    if today.month <= 6:
        return f"{today.year}-H2"
    return f"{today.year + 1}-H1"


def period_range(period: str) -> tuple[date, date]:
    match = PERIOD_RE.match(period)
    if not match:
        raise ValueError(f"Invalid period {period!r} (expected e.g. 2027-H1)")
    year, half = int(match.group(1)), int(match.group(2))
    if half == 1:
        return date(year, 1, 1), date(year, 6, 30)
    return date(year, 7, 1), date(year, 12, 31)


def load_seed(period: str) -> dict[str, Any] | None:
    year, half = period.split("-H")
    path = SEEDS_DIR / f"h{half}_{year}.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"seed_{year}_h{half}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    print(f"Using curated seed {path.relative_to(ROOT)}")
    return dict(module.get_batch())


def _existing_batches(before: str) -> list[Path]:
    """Batch directories for periods earlier than `before`, oldest first."""
    dirs = [
        d
        for d in BATCHES_DIR.iterdir()
        if d.is_dir() and PERIOD_RE.match(d.name) and d.name < before
    ]
    return sorted(dirs, key=lambda d: d.name)


def _item_key(item: Any) -> str:
    if isinstance(item, str):
        return item
    for field in ("text", "url", "headline", "title"):
        if isinstance(item, dict) and item.get(field):
            return f"{field}:{item[field]}"
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def _interleave_by_format(items: list[dict]) -> list[dict]:
    """Spread static items evenly by format so consecutive days rotate variety.

    Each format's items keep their order and are placed at evenly spaced
    positions (item i of n sits at (i + 0.5) / n), so every stretch of the
    period sees all formats in proportion instead of long two-format runs.
    """
    order = ["humor", "warm", "fact", "travel"]
    by_format: dict[str, list[dict]] = {}
    for item in items:
        by_format.setdefault(item.get("format", ""), []).append(item)

    placed: list[tuple[float, int, dict]] = []
    for fmt, group in by_format.items():
        rank = order.index(fmt) if fmt in order else len(order)
        for i, item in enumerate(group):
            placed.append(((i + 0.5) / len(group), rank, item))
    woven = [item for _, _, item in sorted(placed, key=lambda t: (t[0], t[1]))]

    # break up any same-format neighbours left by ties
    for i in range(1, len(woven)):
        if woven[i].get("format") == woven[i - 1].get("format"):
            for j in range(i + 1, len(woven)):
                if woven[j].get("format") != woven[i - 1].get("format"):
                    woven.insert(i, woven.pop(j))
                    break
    return woven


def merge_existing(period: str) -> tuple[dict[str, Any], list[str]]:
    batches = _existing_batches(period)
    if not batches:
        raise SystemExit(f"No earlier batch under {BATCHES_DIR} to build {period} from")

    # Items a past period never reached (the picker walks each pool from the
    # top) go first, then items already shown, oldest period first.
    unused: dict[str, list[Any]] = {cat: [] for cat in CATEGORIES}
    used: dict[str, list[Any]] = {cat: [] for cat in CATEGORIES}
    seen: dict[str, set[str]] = {cat: set() for cat in CATEGORIES}
    for batch_dir in batches:
        shown = needed_per_category(batch_dir.name)
        for cat in CATEGORIES:
            path = batch_dir / f"{cat}.json"
            if not path.is_file():
                continue
            for index, item in enumerate(json.loads(path.read_text(encoding="utf-8"))):
                key = _item_key(item)
                if key in seen[cat]:
                    continue
                seen[cat].add(key)
                (used if index < shown[cat] else unused)[cat].append(item)
    merged: dict[str, list[Any]] = {cat: unused[cat] + used[cat] for cat in CATEGORIES}

    if not merged["tech"]:
        from messages import TECH_TIDBITS

        merged["tech"] = list(TECH_TIDBITS)

    merged["static"] = _interleave_by_format(merged["static"])
    sources = [d.name for d in batches]
    print(f"No seed for {period} — merged existing batches (oldest first): {', '.join(sources)}")
    return merged, sources


def needed_per_category(period: str) -> dict[str, int]:
    """How many days of each kind main.py's schedule uses in the period."""
    from main import resolve_message_source

    start, end = period_range(period)
    counts: Counter[str] = Counter()
    current = start
    while current <= end:
        source = resolve_message_source(current)
        if source in SOURCE_TO_CATEGORY:
            counts[SOURCE_TO_CATEGORY[source]] += 1
        current += timedelta(days=1)
    return {cat: counts.get(cat, 0) for cat in CATEGORIES}


def write_batch(period: str, data: dict[str, Any], source: str, needed: dict[str, int]) -> Path:
    out_dir = BATCHES_DIR / period
    out_dir.mkdir(parents=True, exist_ok=True)
    for cat in CATEGORIES:
        (out_dir / f"{cat}.json").write_text(
            json.dumps(data.get(cat, []), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    manifest = {
        "period": period,
        "exported_on": date.today().isoformat(),
        "source": source,
        "counts": {cat: len(data.get(cat, [])) for cat in CATEGORIES},
        "days_needed": needed,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out_dir


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("period", nargs="?", help="e.g. 2027-H1; default = next half-year")
    parser.add_argument("--force", action="store_true", help="overwrite an existing batch")
    args = parser.parse_args()

    period = args.period or next_period(date.today())
    period_range(period)  # validate

    out_dir = BATCHES_DIR / period
    if (out_dir / "manifest.json").is_file() and not args.force:
        print(f"Batch {period} already exists — nothing to do (use --force to rebuild)")
        return 0

    seed = load_seed(period)
    if seed is not None:
        data, source = seed, "scripts/seeds (curated) via generate_half_year_batch.py"
    else:
        data, sources = merge_existing(period)
        source = f"generate_half_year_batch.py: merged {', '.join(sources)}"

    needed = needed_per_category(period)
    for cat in CATEGORIES:
        have = len(data.get(cat, []))
        if have < needed[cat]:
            print(
                f"WARNING: {cat} has {have} items but {period} needs {needed[cat]} "
                f"— later days will repeat. Add a curated seed to avoid this."
            )

    out = write_batch(period, data, source, needed)
    print(f"Wrote {out.relative_to(ROOT)}:", {c: len(data.get(c, [])) for c in CATEGORIES})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
