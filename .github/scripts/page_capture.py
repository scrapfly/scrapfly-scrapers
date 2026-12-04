import inspect
import itertools
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

ROOT = Path(os.environ["CAPTURE_PAGES"]).resolve() if os.environ.get("CAPTURE_PAGES") else None
NO_CACHE = os.environ.get("CAPTURE_NO_CACHE") == "true"

state = {"dir": None, "pages": [], "outputs": [], "depth": 0}
counter = itertools.count(1)
wrapped = set()


def page_entry(scrape_config: Any, response: Any, error: Optional[BaseException]) -> dict:
    entry = {"url": scrape_config.url, "file": None, "status_code": None, "content_type": None, "error": None}
    if error is not None:
        entry["error"] = {"type": type(error).__name__}
        if hasattr(error, "code"):
            entry["error"].update(code=str(error.code), message=error.message, http_status_code=error.http_status_code)
        response = getattr(error, "api_response", None)
    result = getattr(response, "scrape_result", None)
    if result:
        entry.update(url=result.get("url") or entry["url"], status_code=result.get("status_code"),
                     content_type=result.get("content_type"))
        if result.get("format") == "text" and isinstance(result.get("content"), str):
            extension = "json" if "json" in (entry["content_type"] or "") else "html"
            entry["file"] = f"page-{next(counter):03d}.{extension}"
            (state["dir"] / entry["file"]).write_text(result["content"], encoding="utf-8")
        if entry["error"] is None and result.get("error"):
            entry["error"] = {"code": result["error"].get("code"), "message": result["error"].get("message")}
    return entry


def capture_scrape(original: Callable) -> Callable:
    def scrape(self, scrape_config, *args, **kwargs):
        if NO_CACHE:
            scrape_config.cache = False
        if state["dir"] is None:
            return original(self, scrape_config, *args, **kwargs)
        try:
            response = original(self, scrape_config, *args, **kwargs)
        except Exception as error:
            state["pages"].append(page_entry(scrape_config, None, error))
            raise
        state["pages"].append(page_entry(scrape_config, response, None))
        return response

    return scrape


def record_output(function: Callable, result: Any) -> None:
    if state["depth"] == 0 and state["dir"] is not None:
        state["outputs"].append({"function": function.__name__, "result": result})


def capture_output(function: Callable) -> Callable:
    if inspect.iscoroutinefunction(function):
        async def wrapper(*args, **kwargs):
            state["depth"] += 1
            try:
                result = await function(*args, **kwargs)
            finally:
                state["depth"] -= 1
            record_output(function, result)
            return result
    else:
        def wrapper(*args, **kwargs):
            state["depth"] += 1
            try:
                result = function(*args, **kwargs)
            finally:
                state["depth"] -= 1
            record_output(function, result)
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


def pytest_configure(config):
    if ROOT is None:
        return
    from scrapfly import ScrapflyClient
    ScrapflyClient.scrape = capture_scrape(ScrapflyClient.scrape)


def pytest_collection_modifyitems(session, config, items):
    if ROOT is None:
        return
    for test_file in {str(item.fspath) for item in items}:
        wrap_scraper_modules(test_file)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    if ROOT is None:
        yield
        return
    folder = ROOT / item.name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    state.update(dir=folder, pages=[], outputs=[], depth=0)
    try:
        yield
    finally:
        (folder / "pages.json").write_text(json.dumps(state["pages"], indent=2, ensure_ascii=False))
        (folder / "outputs.json").write_text(json.dumps(state["outputs"], indent=2, ensure_ascii=False, default=str))
        state["dir"] = None
