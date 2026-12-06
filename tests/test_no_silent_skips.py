"""In CI a skipped or xfailed test fails the run (ADR 0003): a check that doesn't run must not look like a pass."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

CONFTEST = Path(__file__).with_name("conftest.py")
SUITE = """
import pytest

def test_runs():
    assert True

def test_skipped():
    pytest.skip("no main ref")

@pytest.mark.xfail(reason="known")
def test_xfailed():
    assert False
"""


def _run(tmp_path, ci, suite=SUITE):
    (tmp_path / "conftest.py").write_text(CONFTEST.read_text())
    (tmp_path / "test_sample.py").write_text(suite)
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "PYTEST_ADDOPTS")}
    if ci is not None:
        env["CI"] = ci
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                          cwd=tmp_path, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("ci", ["true", "1", "", "false", "0"])  # set at all = CI
def test_skip_and_xfail_fail_the_run_in_ci_and_are_named(tmp_path, ci):
    r = _run(tmp_path, ci)
    assert r.returncode == 1, r.stdout
    assert "test_sample.py::test_skipped" in r.stdout and "test_sample.py::test_xfailed" in r.stdout
    assert "test_sample.py::test_runs" not in r.stdout.split("did not run")[-1]


def test_skips_are_allowed_when_ci_is_unset(tmp_path):
    assert _run(tmp_path, None).returncode == 0


SKIPPED_MODULE = "import pytest\n\npytest.importorskip('no_such_module_xyz')\n\ndef test_x():\n    assert True\n"


def test_module_skipped_at_collection_fails_in_ci(tmp_path):
    (tmp_path / "test_other.py").write_text("def test_ok():\n    assert True\n")  # without the guard: exit 0
    r = _run(tmp_path, "true", SKIPPED_MODULE)
    assert r.returncode == 1 and "test_sample.py" in r.stdout.split("did not run")[-1], r.stdout


def test_run_where_every_module_is_skipped_fails_in_ci(tmp_path):
    assert _run(tmp_path, "true", SKIPPED_MODULE).returncode == 1  # pytest alone would exit 5


def test_clean_run_in_ci_passes(tmp_path):
    assert _run(tmp_path, "true", "def test_runs():\n    assert True\n").returncode == 0


def test_real_failure_in_ci_keeps_its_exit_code(tmp_path):
    assert _run(tmp_path, "true", "def test_fails():\n    assert False\n").returncode == 1


def test_unexpected_pass_of_an_xfail_also_fails_in_ci(tmp_path):
    suite = "import pytest\n\n@pytest.mark.xfail(reason='known')\ndef test_x():\n    assert True\n"
    r = _run(tmp_path, "true", suite)
    assert r.returncode == 1 and "test_sample.py::test_x" in r.stdout
