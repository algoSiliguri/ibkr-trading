"""In CI, a test that is skipped or marked xfail fails the run (ADR 0003). Locally, skips are allowed."""

import os

_NOT_RUN: list[str] = []  # "nodeid (why)"


def _in_ci() -> bool:
    return os.environ.get("CI", "").strip().lower() not in ("", "0", "false")


def pytest_runtest_logreport(report):
    if hasattr(report, "wasxfail"):
        _NOT_RUN.append(f"{report.nodeid} (xfail: {report.wasxfail or 'no reason'})")
    elif report.skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        _NOT_RUN.append(f"{report.nodeid} ({reason})")


def pytest_sessionfinish(session, exitstatus):
    if _in_ci() and _NOT_RUN and exitstatus == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    if _in_ci() and _NOT_RUN:
        terminalreporter.section("did not run (fails in CI, ADR 0003)", red=True)
        for line in _NOT_RUN:
            terminalreporter.write_line(line)
