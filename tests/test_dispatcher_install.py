"""The installed dispatcher must start: every module it imports and every file a module loads from beside itself is
copied, and the installed copy imports under the Python launchd runs it with (/usr/bin/python3 on macOS is 3.9).
CI runs 3.12, which accepts syntax 3.9 rejects."""
import ast
import re
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
INSTALLER = SCRIPTS / "install_dispatcher.sh"
LAUNCHD_PYTHON = "3.9"  # the installer's ProgramArguments use /usr/bin/python3
SIBLING_FILE = re.compile(r'Path\(__file__\)\.resolve\(\)\.parent\s*/\s*"([^"]+)"')


def copied_files() -> set[str]:
    """File names the installer copies next to the installed dispatch.py."""
    cp = next(line for line in INSTALLER.read_text().splitlines() if line.startswith("cp ") and "dispatch.py" in line)
    return set(re.findall(r'"\$SRC/([^"]+)"', cp))


def local_imports(module: str) -> set[str]:
    """Modules from scripts/ that `module` imports, followed transitively (including `module`)."""
    seen, todo = {module}, [module]
    while todo:
        tree = ast.parse((SCRIPTS / f"{todo.pop()}.py").read_text())
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else []
            for name in names:
                top = name.split(".")[0]
                if (SCRIPTS / f"{top}.py").exists() and top not in seen:
                    seen.add(top)
                    todo.append(top)
    return seen


def needed_files() -> set[str]:
    """The dispatcher's modules and the files they read from beside themselves."""
    mods = local_imports("dispatch")
    data = {f for m in mods for f in SIBLING_FILE.findall((SCRIPTS / f"{m}.py").read_text())}
    return {f"{m}.py" for m in mods} | data


def test_installer_copies_every_module_and_sibling_file_the_dispatcher_needs():
    missing = needed_files() - copied_files()
    assert not missing, f"install_dispatcher.sh does not copy {sorted(missing)}; the installed dispatcher would crash"


@pytest.mark.allow_exec("sh")  # runs the installer script against stub tools (test guard, #118)
def test_installed_dispatcher_imports_and_loads_under_launchd_python(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for stub in ("launchctl", "terminal-notifier"):  # terminal-notifier present, so brew never runs
        (bin_dir / stub).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / stub).chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin", "IBKR_SKIP_SWIFTBAR": "1"}
    subprocess.run(["sh", str(INSTALLER)], env=env, check=True, capture_output=True)
    installed = tmp_path / "Library/Application Support/ibkr-dispatcher"
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); import dispatch, door_check; "
             "door_check.load_allowlist(); assert dispatch.PROMPT.is_file()")
    # -B: no bytecode written, so a sandbox that denies Python's user cache can't fail this
    r = subprocess.run(["uv", "run", "--no-project", "--python", LAUNCHD_PYTHON, "python", "-B", "-c", probe,
                        str(installed)], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, f"installed dispatcher fails under Python {LAUNCHD_PYTHON}:\n{r.stderr}"
