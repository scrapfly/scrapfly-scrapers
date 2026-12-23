import argparse
import json
import re
import sys
from pathlib import Path

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
FILE_EXTENSIONS = (".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".avif")
PHONE_KEY = re.compile(r"(e[-_]?mail|phone|mobile|telephone|fax|whatsapp|callto)", re.IGNORECASE)
NOT_PHONE_KEY = re.compile(
    r"(type|eligible|enabled|likely|^has|^is|show|verified|visible|count|label|url|link|icon|preview)", re.IGNORECASE
)
KEY_TOKEN = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
PHONE = re.compile(
    r"(?<![\w/=.%-])(?:\+\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}"
    r"|\(\d{3}\) ?\d{3}[ .-]\d{4}|\d{3}[.-]\d{3}[.-]\d{4})(?![\w/%-])"
)
DIGIT = re.compile(r"\d")
INDENTS = (2, 4, 1, 3, 8, "\t", None)
SEPARATORS = (None, (",", ":"))


def mask_email(match: re.Match) -> str:
    text = match.group(0)
    if text.lower().endswith(FILE_EXTENSIONS):
        return text
    return "user@" + text.split("@", 1)[1]


def mask_digits(text: str) -> str:
    seen = 0

    def keep_or_zero(match: re.Match) -> str:
        nonlocal seen
        seen += 1
        return match.group(0) if seen <= 3 else "0"

    return DIGIT.sub(keep_or_zero, text)


def digit_count(text: str) -> int:
    return len(DIGIT.findall(text))


def is_phone_key(key: str | None) -> bool:
    if not key or NOT_PHONE_KEY.search(key):
        return False
    return bool(PHONE_KEY.search(key)) or "tel" in (token.lower() for token in KEY_TOKEN.findall(key))


def mask_phone_match(match: re.Match) -> str:
    text = match.group(0)
    return mask_digits(text) if digit_count(text) >= 9 else text


def mask_string(text: str, key: str | None) -> str:
    text = EMAIL.sub(mask_email, text)
    if text.startswith("http"):
        return text
    if "@" not in text and is_phone_key(key) and digit_count(text) >= 7:
        return mask_digits(text)
    return PHONE.sub(mask_phone_match, text)


def mask_value(value, key: str | None, path: str, changes: list[str]):
    if isinstance(value, dict):
        return {k: mask_value(v, k, f"{path}.{k}", changes) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_value(v, key, f"{path}[{i}]", changes) for i, v in enumerate(value)]
    if isinstance(value, str):
        masked = mask_string(value, key)
    elif isinstance(value, int) and not isinstance(value, bool) and is_phone_key(key) and digit_count(str(abs(value))) >= 7:
        masked = int(mask_digits(str(abs(value)))) * (-1 if value < 0 else 1)
    else:
        return value
    if masked != value:
        changes.append(path)
    return masked


def detect_format(text: str, data) -> dict | None:
    for indent in INDENTS:
        for separators in SEPARATORS:
            for ensure_ascii in (True, False):
                options = {"indent": indent, "separators": separators, "ensure_ascii": ensure_ascii}
                dumped = json.dumps(data, **options)
                if text in (dumped, dumped + "\n"):
                    return {**options, "newline": text.endswith("\n")}
    return None


def process(path: Path, check: bool) -> list[str]:
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        print(f"{path}: skipped, not valid JSON ({e})", file=sys.stderr)
        return []
    changes: list[str] = []
    masked = mask_value(data, None, "$", changes)
    if not changes or check:
        return changes
    options = detect_format(text, data)
    if options is None:
        print(f"{path}: skipped, formatting not reproducible", file=sys.stderr)
        return []
    newline = "\n" if options.pop("newline") else ""
    path.write_text(json.dumps(masked, **options) + newline, encoding="utf-8")
    return changes


def self_test() -> None:
    def run(value, key=None):
        changes: list[str] = []
        return mask_value(value, key, "$", changes), changes

    assert run("JSmith@nvidia.com")[0] == "user@nvidia.com"
    assert run("mail a@b.co or c@d.org")[0] == "mail user@b.co or user@d.org"
    assert run("user@nvidia.com") == ("user@nvidia.com", [])
    assert run("logo@2x.webp") == ("logo@2x.webp", [])
    assert run("a@b.PNG") == ("a@b.PNG", [])
    assert run("Mon, 01 Jan +0000 2026") == ("Mon, 01 Jan +0000 2026", [])
    assert run("123456789012") == ("123456789012", [])
    assert run("123456", "phone") == ("123456", [])
    assert run("1234567", "hotel_id") == ("1234567", [])
    assert run("1234567", "phone_type") == ("1234567", [])
    assert run("1234567", "hasPhone") == ("1234567", [])
    assert run("(212) 555-1234")[0] == "(212) 000-0000"
    assert run("call +44 20 7946 0958 now")[0] == "call +44 20 0000 0000 now"
    assert run("212-555-1234")[0] == "212-000-0000"
    assert run("https://x.com/+44 20 7946 0958", "phone") == ("https://x.com/+44 20 7946 0958", [])
    assert run("5551234567", "mobile")[0] == "5550000000"
    assert run("5551234567", "tel")[0] == "5550000000"
    assert run("5551234567", "contactTel")[0] == "5550000000"
    assert run(5551234567, "phone")[0] == 5550000000
    assert run(True, "phone") == (True, [])
    assert run({"phones": ["5551234567", "x"]})[0] == {"phones": ["5550000000", "x"]}
    assert run({"phones": ["5551234567"]})[1] == ["$.phones[0]"]
    for sample, key in (("JSmith@nvidia.com", None), ("(212) 555-1234", None), ("5551234567", "phone"), (5551234567, "tel")):
        once = run(sample, key)[0]
        assert run(once, key) == (once, [])
    text = json.dumps({"a": "é@x.com"}, indent=2, ensure_ascii=False) + "\n"
    assert detect_format(text, json.loads(text)) == {
        "indent": 2,
        "separators": None,
        "ensure_ascii": False,
        "newline": True,
    }
    print("self-test passed")


def main() -> None:
    parser = argparse.ArgumentParser(description="Mask emails and phone numbers in the */results/*.json files")
    parser.add_argument("--check", action="store_true", help="change nothing, exit 1 when a value is unmasked")
    parser.add_argument("--self-test", action="store_true", help="run the built-in asserts")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    root = Path(__file__).resolve().parents[2]
    found = False
    for path in sorted(root.glob("*/results/*.json")):
        for json_path in process(path, args.check):
            if args.check:
                found = True
                print(f"{path.relative_to(root)}: {json_path}")
    if found:
        sys.exit("mask_results.py: unmasked values found - run python3 .github/scripts/mask_results.py")


if __name__ == "__main__":
    main()
