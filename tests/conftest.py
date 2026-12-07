"""When `CI` is set (to anything), a test or module that is skipped or marked xfail fails the run (ADR 0003).
With `CI` unset, skips are allowed."""

import os
from pathlib import Path

import pytest

_NOT_RUN: list[str] = []  # "nodeid (why)"


def _in_ci() -> bool:
    return "CI" in os.environ


def pytest_runtest_logreport(report):
    if hasattr(report, "wasxfail"):
        _NOT_RUN.append(f"{report.nodeid} (xfail: {report.wasxfail or 'no reason'})")
    elif report.skipped:
        _NOT_RUN.append(f"{report.nodeid} ({_reason(report)})")


def _reason(report) -> str:
    return report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)


def pytest_collectreport(report):
    if report.skipped:  # a whole module skipped at import, e.g. pytest.importorskip
        _NOT_RUN.append(f"{report.nodeid} (module skipped: {_reason(report)})")


def pytest_sessionfinish(session, exitstatus):
    if _in_ci() and _NOT_RUN and exitstatus in (0, 5):  # 5: no tests collected, e.g. every module skipped
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    if _in_ci() and _NOT_RUN:
        terminalreporter.section("did not run (fails in CI, ADR 0003)", red=True)
        for line in _NOT_RUN:
            terminalreporter.write_line(line)


@pytest.fixture(autouse=True)
def _no_hub_refresh(request, monkeypatch):
    """Dispatcher tick tests never fetch the owner's real clone; test_hub.py tests the refresh itself."""
    if request.module.__name__.endswith(("test_hub", "test_notify")):
        return
    try:
        import scripts.dispatch as dispatch
    except ImportError:
        return
    monkeypatch.setattr(dispatch, "update_hub", lambda status, live: None)


@pytest.fixture(autouse=True)
def _no_real_notifications(monkeypatch):
    """No test ever posts a real macOS notification."""
    try:
        import scripts.dispatch as dispatch
    except ImportError:
        return
    monkeypatch.setattr(dispatch.notify, "send", lambda *a: (_ for _ in ()).throw(AssertionError("real notification")))


import importlib.util  # noqa: E402
import sys  # noqa: E402

_GUARD = Path(__file__).parent / "invariants" / "external_guard.py"
if _GUARD.exists():  # absent when test_no_silent_skips copies this file alone into a temp dir
    _spec = importlib.util.spec_from_file_location("external_guard", _GUARD)
    _guard = importlib.util.module_from_spec(_spec)
    sys.modules["external_guard"] = _guard
    _spec.loader.exec_module(_guard)
    _no_external_access = _guard._no_external_access  # locked autouse guard
