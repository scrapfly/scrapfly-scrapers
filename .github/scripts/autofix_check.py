import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

MAX_LINES = 150
MIN_LIST_RATIO = 0.8
FORBIDDEN = re.compile(r"(^|/)(test\.py|pyproject\.toml)$|^\.github/")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def changed_files(base: str) -> list[str]:
    tracked = git("diff", "--name-only", base).splitlines()
    untracked = git("ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(set(tracked + untracked))


def path_problems(files: list[str], folder: str, module: str) -> list[str]:
    allowed = re.compile(rf"^{re.escape(folder)}/({re.escape(module)}|results/[^/]+\.json)$")
    problems = [f"`{file}` must never change" for file in files if FORBIDDEN.search(file)]
    problems += [f"`{file}` is outside the allowed files" for file in files
                 if not allowed.match(file) and not FORBIDDEN.search(file)]
    if f"{folder}/{module}" not in files:
        problems.append(f"`{folder}/{module}` did not change")
    return problems


def changed_lines(base: str, path: str) -> int:
    numstat = git("diff", "--numstat", base, "--", path).split()
    return int(numstat[0]) + int(numstat[1]) if numstat else 0


def compare(old: Any, new: Any, path: str, problems: list[str]) -> None:
    if isinstance(old, dict):
        if not isinstance(new, dict):
            problems.append(f"`{path or 'output'}` was an object and is now {type(new).__name__}")
            return
        for key in old:
            if key not in new:
                problems.append(f"`{path}.{key}` is missing" if path else f"`{key}` is missing")
            else:
                compare(old[key], new[key], f"{path}.{key}" if path else key, problems)
    elif isinstance(old, list) and old:
        if not isinstance(new, list):
            problems.append(f"`{path or 'output'}` was a list and is now {type(new).__name__}")
            return
        if len(new) < len(old) * MIN_LIST_RATIO:
            problems.append(f"`{path or 'output'}` has {len(new)} items, the last good output had {len(old)}")
        if new:
            compare(old[0], new[0], f"{path}[0]", problems)


def load(path: Optional[Path]) -> Any:
    if path is None or not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if path.name == "outputs.json":
        results = [output["result"] for output in data]
        return results[0] if len(results) == 1 else results
    return data


def sample(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 80 else text[:77] + "..."


def first(data: Any) -> Any:
    return data[0] if isinstance(data, list) and data else data


def field_table(old: Any, new: Any) -> list[str]:
    old_item, new_item = first(old), first(new)
    if not isinstance(old_item, dict) or not isinstance(new_item, dict):
        return []
    rows = ["| Field | Last good | This fix |", "|---|---|---|"]
    for key in dict.fromkeys([*old_item, *new_item]):
        old_value, new_value = old_item.get(key, "(missing)"), new_item.get(key, "(missing)")
        marker = "" if old_value == new_value else " *"
        rows.append(f"| `{key}`{marker} | `{sample(old_value)}` | `{sample(new_value)}` |")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--module", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--stage", choices=["paths", "output"], required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--new", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    problems: list[str] = []
    report: list[str] = []
    if args.stage == "paths":
        problems += path_problems(changed_files(args.base), args.dir, args.module)
        lines = changed_lines(args.base, f"{args.dir}/{args.module}")
        if lines > MAX_LINES:
            problems.append(f"`{args.module}` changed {lines} lines, more than {MAX_LINES}")
        report.append(f"Changed lines in `{args.module}`: {lines}")
    else:
        old, new = load(args.baseline), load(args.new)
        if new is None:
            problems.append("the test recorded no output")
        elif old is None:
            report.append("No last good output to compare with.")
        else:
            compare(old, new, "", problems)
            report += [f"Compared with `{args.baseline}`.", "", *field_table(old, new)]
    report += ["", *(f"- {problem}" for problem in problems)] if problems else []
    args.out.write_text("\n".join(report) + "\n", encoding="utf-8")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
