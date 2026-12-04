import argparse
import ast
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Iterator, Optional

BLOCKED_CODES = re.compile(r"ERR::(ASP|PROXY|THROTTLE|ACCOUNT|SESSION)::|CAPTCHA|BLOCKED|QUOTA", re.I)
BLOCKED_STATUS = {401, 403, 407, 429}
JSON_SCRIPT = re.compile(r"<script[^>]*(application/(ld\+)?json|__NEXT_DATA__|__NUXT__)[^>]*>", re.I)
STATE_ASSIGNMENT = re.compile(r"window\.[\w$.\[\]'\"]+\s*=\s*[{\[]|\w+\.bootstrap\s*=\s*[{\[]")
MAX_VALUES = 20
SNIPPET = 160


def failure_text(log: str) -> str:
    start = log.find("= FAILURES =")
    end = log.find("short test summary info", start if start >= 0 else 0)
    section = log[start if start >= 0 else 0:end if end >= 0 else len(log)]
    return "\n".join(section.splitlines()[-200:])


def broken_fields(failure: str) -> list[str]:
    fields: list[str] = []
    for match in re.finditer(r"Errors: (\{.*\})\s*$", failure, re.M):
        try:
            fields += list(ast.literal_eval(match.group(1)))
        except (ValueError, SyntaxError):
            print(f"autofix_evidence: could not parse validator errors: {match.group(1)[:200]}", file=sys.stderr)
    fields += re.findall(r'inadequate presence of "([^"]+)"', failure)
    fields += re.findall(r"KeyError: '([^']+)'", failure)
    return list(dict.fromkeys(str(field) for field in fields))


def blocked_reason(pages: list[dict], failure: str) -> Optional[str]:
    for page in pages:
        error = page.get("error") or {}
        code = str(error.get("code") or "")
        if BLOCKED_CODES.search(code):
            return f"{page['request']['url']}: {code} {error.get('message') or ''}".strip()
        if page.get("status_code") in BLOCKED_STATUS:
            return f"{page['request']['url']}: HTTP {page['status_code']}"
    match = BLOCKED_CODES.search(failure)
    return f"test error mentions {match.group(0)}" if match else None


def values_of(data: Any, field: str) -> Iterator[str]:
    if isinstance(data, dict):
        for key, value in data.items():
            if key == field and isinstance(value, (str, int, float)) and not isinstance(value, bool):
                if len(str(value)) >= 3:
                    yield str(value)
            yield from values_of(value, field)
    elif isinstance(data, list):
        for item in data:
            yield from values_of(item, field)


def baseline_result(baseline: Optional[Path]) -> Any:
    if baseline is None or not baseline.exists():
        return None
    data = json.loads(baseline.read_text(encoding="utf-8"))
    if baseline.name == "outputs.json":
        results = [output["result"] for output in data]
        return results[0] if len(results) == 1 else results
    return data


def location(text: str, index: int, file: str) -> str:
    if file.endswith(".json"):
        return "JSON response"
    before = text[:index]
    script_start = before.rfind("<script")
    if script_start > before.rfind("</script"):
        tag = text[script_start:text.find(">", script_start) + 1]
        if JSON_SCRIPT.match(tag) or STATE_ASSIGNMENT.search(text[script_start:index]):
            return "hidden JSON in a <script>"
        return "inside a <script>"
    return "HTML"


def find(value: str, folder: Path, pages: list[dict]) -> list[dict]:
    hits = []
    needles = {value, json.dumps(value)[1:-1]}
    for page in pages:
        for name in (page.get("file"), page.get("browser_data")):
            if not name:
                continue
            text = (folder / name).read_text(encoding="utf-8", errors="replace")
            for needle in needles:
                index = text.find(needle)
                if index >= 0:
                    where = location(text, index, name)
                    snippet = text[max(0, index - SNIPPET):index + len(needle) + SNIPPET].replace("\n", " ")
                    hits.append({"file": name, "url": page["request"]["url"], "where": where, "snippet": snippet})
                    break
    return sorted(hits, key=lambda hit: "JSON" not in hit["where"])


def committed_results(folder: Path, test: str) -> Optional[Path]:
    source = (folder / "test.py").read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test:
            match = re.search(r"results/([\w.-]+\.json)", ast.get_source_segment(source, node) or "")
            return folder / "results" / match.group(1) if match else None
    raise SystemExit(f"autofix_evidence: {folder}/test.py has no {test}")


def load_pages(folder: Optional[Path]) -> list[dict]:
    if folder is None or not (folder / "pages.json").exists():
        return []
    return json.loads((folder / "pages.json").read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--module", required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--tonight", type=Path, required=True)
    parser.add_argument("--last-night", type=Path)
    parser.add_argument("--baseline-out", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    failure = failure_text(args.log.read_text(encoding="utf-8", errors="replace"))
    pages = load_pages(args.tonight)
    old_pages = load_pages(args.last_night)
    lines = [f"# {args.dir}: {args.test}", "", f"Module: `{args.dir}/{args.module}`", "",
             "## Test failure", "", "```", failure, "```", ""]

    reason = blocked_reason(pages, failure)
    verdict = "blocked" if reason else "fixable"
    fields = broken_fields(failure)
    baseline_source = args.last_night / "outputs.json" if old_pages else committed_results(Path(args.dir), args.test)
    baseline = baseline_result(baseline_source)
    baseline_copy = args.baseline_out / baseline_source.name if baseline is not None else None
    if baseline_copy is not None:
        args.baseline_out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(baseline_source, baseline_copy)
    lines += [f"Classification: **{verdict}**" + (f" ({reason})" if reason else ""), "",
              f"Broken fields: {', '.join(f'`{field}`' for field in fields) or 'none named in the error'}", "",
              f"Last good output: `{baseline_source}`" if baseline is not None else "Last good output: none found", ""]

    for field in fields if verdict == "fixable" else []:
        values = list(dict.fromkeys(values_of(baseline, field)))[:MAX_VALUES]
        lines += [f"## Field `{field}`", "", f"Last good values: {json.dumps(values[:5], ensure_ascii=False)}", ""]
        if not values:
            lines += ["No last good value to look for.", ""]
            continue
        was_on_page = [hit for value in values for hit in find(value, args.last_night, old_pages)] if old_pages else []
        on_page = [hit for value in values for hit in find(value, args.tonight, pages)]
        for title, hits in (("Last night's page", was_on_page), ("Tonight's page", on_page)):
            if hits:
                lines += [f"{title}:", ""]
                lines += [f"- `{hit['file']}` ({hit['where']}, {hit['url']}): `{hit['snippet']}`" for hit in hits[:3]]
                lines += [""]
        if was_on_page and not on_page:
            verdict = "value_gone"
            lines += [f"None of the last good values of `{field}` are in tonight's pages.", ""]
        elif not on_page:
            lines += ["Not found in tonight's pages.", ""]

    lines += [f"Result: **{verdict}**", "", "## Tonight's pages", "", "| # | Method | Requested URL | Status | File | Error |", "|---|---|---|---|---|---|"]
    for page in pages:
        error = page.get("error") or {}
        lines.append(f"| {page['sequence']} | {page['request']['method']} | {page['request']['url']} | "
                     f"{page.get('status_code')} | {page.get('file') or ''} | {error.get('code') or ''} |")
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"verdict={verdict}")
    print(f"baseline={baseline_copy or ''}")


if __name__ == "__main__":
    main()
