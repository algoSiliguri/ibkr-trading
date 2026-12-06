"""When `CI` is set (to anything), a test or module that is skipped or marked xfail fails the run (ADR 0003).
With `CI` unset, skips are allowed."""

import os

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
