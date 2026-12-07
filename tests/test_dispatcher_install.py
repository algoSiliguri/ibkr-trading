"""The installed dispatcher must start: every module it imports is copied, and every copied file compiles under the
Python launchd runs it with (/usr/bin/python3 on macOS is 3.9). CI runs 3.12, which accepts syntax 3.9 rejects."""
import ast
import re
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
INSTALLER = SCRIPTS / "install_dispatcher.sh"
LAUNCHD_PYTHON = "3.9"  # the installer's ProgramArguments use /usr/bin/python3


def copied_files() -> set[str]:
    """File names the installer copies next to the installed dispatch.py."""
    cp = next(line for line in INSTALLER.read_text().splitlines() if line.startswith("cp ") and "dispatch.py" in line)
    return set(re.findall(r'"\$SRC/([^"]+)"', cp))


def local_imports(module: str) -> set[str]:
    """Modules from scripts/ that `module` imports, followed transitively."""
    seen, todo = set(), [module]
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


def test_installer_copies_every_module_the_dispatcher_imports():
    missing = {f"{m}.py" for m in local_imports("dispatch")} - copied_files()
    assert not missing, f"install_dispatcher.sh does not copy {sorted(missing)}; the installed dispatcher would crash"


def test_installed_python_files_compile_under_launchd_python():
    files = sorted(str(SCRIPTS / f) for f in copied_files() if f.endswith(".py"))
    r = subprocess.run(["uv", "run", "--no-project", "--python", LAUNCHD_PYTHON, "python", "-m", "py_compile", *files],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"does not compile under Python {LAUNCHD_PYTHON}:\n{r.stderr}"
