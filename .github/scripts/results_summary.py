#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

MAX_CHARS = 3000


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def items(data) -> list:
    return data if isinstance(data, list) else [data]


def filled(value) -> bool:
    return value not in (None, "", [], {})


def fill_counts(rows: list) -> dict:
    counts = {}
    for row in rows:
        if isinstance(row, dict):
            for key, value in row.items():
                counts[key] = counts.get(key, 0) + filled(value)
    return counts


def sample(title: str, rows: list) -> str:
    text = json.dumps(rows[0], indent=2, ensure_ascii=False) if rows else "no items"
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n... truncated"
    return f"<details><summary>{title}</summary>\n\n```json\n{text}\n```\n\n</details>\n"


def describe(scraper: str, test: str, path: Path, committed_path: Path) -> str:
    now = items(load(path))
    out = [f"### {scraper} / {test} / {path.name}\n"]
    if not committed_path.exists():
        before = None
        out.append(f"Items: {len(now)} now, no committed copy\n")
    else:
        before = items(load(committed_path))
        out.append(f"Items: {len(now)} now, {len(before)} committed\n")
    counts_now = fill_counts(now)
    counts_before = fill_counts(before or [])
    out.append("| Field | Filled now | Filled committed | Fill rate |")
    out.append("|---|---|---|---|")
    for key in sorted(set(counts_now) | set(counts_before)):
        now_rate = counts_now.get(key, 0) / len(now) if now else 0
        before_rate = counts_before.get(key, 0) / len(before) if before else 0
        dropped = before is not None and now_rate < before_rate
        committed_cell = f"{counts_before.get(key, 0)}/{len(before)}" if before else "-"
        out.append(f"| {key} | {counts_now.get(key, 0)}/{len(now)} | {committed_cell} | {'dropped' if dropped else ''} |")
    out.append("")
    out.append(sample("First item now", now))
    if before is not None:
        out.append(sample("First committed item", before))
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True, help="scraper directory, e.g. amazon-scraper")
    parser.add_argument("--test", required=True, help="test function name")
    parser.add_argument("--snapshot", required=True, help="copy of the committed results directory")
    parser.add_argument("--marker", required=True, help="file touched before the test ran")
    args = parser.parse_args()

    scraper = Path(args.dir)
    started = Path(args.marker).stat().st_mtime
    written = [p for p in sorted((scraper / "results").glob("*.json")) if p.stat().st_mtime > started]
    print(f"## {scraper.name}: {args.test}\n")
    if not written:
        print("The test saved no output (it failed, or its test.py does not save results).")
    for path in written:
        print(describe(scraper.name, args.test, path, Path(args.snapshot) / path.name))


if __name__ == "__main__":
    main()
