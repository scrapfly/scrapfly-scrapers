import contextvars
import inspect
import itertools
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Generator, Optional

import pytest

ROOT = Path(os.environ["CAPTURE_PAGES"]).resolve() if os.environ.get("CAPTURE_PAGES") else None
NO_CACHE = os.environ.get("CAPTURE_NO_CACHE") == "true"

state: dict[str, Any] = {"dir": None, "pages": [], "outputs": []}
depth: contextvars.ContextVar[int] = contextvars.ContextVar("depth", default=0)
counter = itertools.count(1)
wrapped: set[str] = set()


def write_page(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8", errors="backslashreplace")


def write_json(path: Path, data: Any, test_id: str) -> None:
    try:
        text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as error:
        print(f"page_capture: {test_id}: {path.name} is not JSON serializable: {error}", file=sys.stderr)
        text = json.dumps({"error": f"not JSON serializable: {error}"})
    path.write_text(text, encoding="utf-8", errors="backslashreplace")


def page_entry(folder: Path, sequence: int, scrape_config: Any, response: Any,
               error: Optional[BaseException]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "sequence": sequence,
        "request": {"url": scrape_config.url, "method": scrape_config.method, "body": scrape_config.body,
                    "cache": scrape_config.cache},
        "url": None, "file": None, "browser_data": None, "status_code": None, "content_type": None, "cost": None,
        "error": None,
    }
    if error is not None:
        entry["error"] = {"type": type(error).__name__}
        if hasattr(error, "code"):
            entry["error"].update(code=str(error.code), message=getattr(error, "message", None),
                                  http_status_code=getattr(error, "http_status_code", None))
        response = getattr(error, "api_response", None)
    result = getattr(response, "scrape_result", None)
    if result is not None:
        entry["cost"] = response.cost
    if result:
        entry.update(url=result.get("url"), status_code=result.get("status_code"),
                     content_type=result.get("content_type"))
        if result.get("format") == "text" and isinstance(result.get("content"), str):
            extension = "json" if "json" in (entry["content_type"] or "") else "html"
            entry["file"] = f"page-{sequence:03d}.{extension}"
            write_page(folder, entry["file"], result["content"])
        if result.get("browser_data"):
            entry["browser_data"] = f"page-{sequence:03d}.browser.json"
            write_page(folder, entry["browser_data"], json.dumps(result["browser_data"], indent=2, default=str))
        if entry["error"] is None and result.get("error"):
            entry["error"] = {"code": result["error"].get("code"), "message": result["error"].get("message")}
    return entry


def capture_scrape(original: Callable) -> Callable:
    def scrape(self: Any, scrape_config: Any, *args: Any, **kwargs: Any) -> Any:
        if NO_CACHE:
            scrape_config.cache = False
        folder, pages = state["dir"], state["pages"]
        if folder is None:
            return original(self, scrape_config, *args, **kwargs)
        sequence = next(counter)
        try:
            response = original(self, scrape_config, *args, **kwargs)
        except Exception as error:
            pages.append(page_entry(folder, sequence, scrape_config, None, error))
            raise
        pages.append(page_entry(folder, sequence, scrape_config, response, None))
        return response

    return scrape


def record_output(function: Callable, args: tuple, kwargs: dict, result: Any) -> None:
    if depth.get() == 0 and state["dir"] is not None:
        state["outputs"].append({"function": function.__name__, "args": args, "kwargs": kwargs, "result": result})


def capture_output(function: Callable) -> Callable:
    if inspect.iscoroutinefunction(function):
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            token = depth.set(depth.get() + 1)
            try:
                result = await function(*args, **kwargs)
            finally:
                depth.reset(token)
            record_output(function, args, kwargs, result)
            return result
    else:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            token = depth.set(depth.get() + 1)
            try:
                result = function(*args, **kwargs)
            finally:
                depth.reset(token)
            record_output(function, args, kwargs, result)
            return result
    wrapper.__name__ = function.__name__
    wrapper.__wrapped__ = function
    return wrapper


def wrap_scraper_modules(test_file: str) -> None:
    folder = Path(test_file).resolve().parent
    for module in list(sys.modules.values()):
        module_file = getattr(module, "__file__", None)
        if not module_file or module.__name__ in wrapped or Path(module_file).name == "test.py":
            continue
        if Path(module_file).resolve().parent != folder:
            continue
        wrapped.add(module.__name__)
        for name, function in list(vars(module).items()):
            if (name.startswith("scrape") and inspect.isfunction(function)
                    and function.__module__ == module.__name__ and not inspect.isasyncgenfunction(function)):
                setattr(module, name, capture_output(function))


def pytest_configure(config: pytest.Config) -> None:
    if ROOT is None:
        return
    from scrapfly import ScrapflyClient
    ScrapflyClient.scrape = capture_scrape(ScrapflyClient.scrape)


def pytest_collection_modifyitems(session: pytest.Session, config: pytest.Config, items: list[pytest.Item]) -> None:
    if ROOT is None:
        return
    for test_file in {str(item.fspath) for item in items}:
        wrap_scraper_modules(test_file)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    if ROOT is None:
        yield
        return
    folder = ROOT / item.name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    state.update(dir=folder, pages=[], outputs=[])
    try:
        yield
    finally:
        state["dir"] = None
        write_json(folder / "pages.json", sorted(state["pages"], key=lambda page: page["sequence"]), item.nodeid)
        write_json(folder / "outputs.json", state["outputs"], item.nodeid)
