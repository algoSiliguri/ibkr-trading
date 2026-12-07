"""Meta-test for the external-access guard: unstubbed brew and outbound sockets fail; stubbed calls pass."""

from pathlib import Path
import socket
import subprocess

import pytest

from external_guard import ExternalAccessError


@pytest.mark.parametrize("call, name", [
    (lambda: subprocess.run(["brew", "install", "x"]), "brew"),
    (lambda: subprocess.check_output(["/opt/homebrew/bin/brew", "list"]), "brew"),
    (lambda: subprocess.check_call("brew list", shell=True), "shell command"),
    (lambda: subprocess.Popen(["osascript", "-e", "x"]), "osascript"),
])
def test_unstubbed_external_command_fails_naming_it(call, name, _no_external_access):
    with pytest.raises(ExternalAccessError, match=name):
        call()
    assert len(_no_external_access) == 1  # the guard also fails the test at teardown; cleared here on purpose
    _no_external_access.clear()


def test_outbound_socket_fails(_no_external_access):
    s = socket.socket()
    try:
        with pytest.raises(ExternalAccessError, match="93.184.216.34"):
            socket.create_connection(("93.184.216.34", 80), timeout=1)
    finally:
        s.close()
    assert len(_no_external_access) == 1
    _no_external_access.clear()


def test_violation_swallowed_by_code_still_fails_the_test(pytester):
    guard = Path(__file__).with_name("external_guard.py")
    pytester.makeconftest(f"exec(compile({guard.read_text()!r}, {str(guard)!r}, 'exec'))")
    pytester.makepyfile("""
        import subprocess
        def test_x():
            try:
                subprocess.run(["brew", "list"])
            except Exception:
                pass
    """)
    res = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    res.assert_outcomes(passed=1, errors=1)
    res.stdout.fnmatch_lines(["*'brew'*"])


def test_outbound_hostname_and_datagram_fail(_no_external_access):
    with pytest.raises(ExternalAccessError, match="example.com"):
        socket.getaddrinfo("example.com", 80)
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(ExternalAccessError, match="93.184.216.34"):
            u.sendto(b"x", ("93.184.216.34", 9))
    finally:
        u.close()
    assert len(_no_external_access) == 2
    _no_external_access.clear()


def test_executable_kwarg_and_shell_lines_are_checked(_no_external_access):
    with pytest.raises(ExternalAccessError, match="'brew'"):
        subprocess.run(["git", "--version"], executable="/opt/homebrew/bin/brew")
    with pytest.raises(ExternalAccessError, match="shell command"):
        subprocess.run("git --version; brew list", shell=True)
    assert len(_no_external_access) == 2
    _no_external_access.clear()


def test_positional_executable_and_shell_are_checked(_no_external_access):
    with pytest.raises(ExternalAccessError, match="'brew'"):
        subprocess.Popen(["git", "probe"], -1, "/opt/homebrew/bin/brew")
    with pytest.raises(ExternalAccessError, match="shell command"):
        subprocess.Popen("git x; brew list", -1, None, None, None, None, None, None, True)
    assert len(_no_external_access) == 2
    _no_external_access.clear()


def test_stub_under_pytest_basetemp_passes(pytester):
    guard = Path(__file__).with_name("external_guard.py")
    pytester.makeconftest(f"exec(compile({guard.read_text()!r}, {str(guard)!r}, 'exec'))")
    pytester.makepyfile("""
        import subprocess, os, pathlib
        def test_x(tmp_path):
            f = tmp_path / "fakecmd"
            f.write_text("#!/bin/sh\\nexit 0\\n")
            f.chmod(0o755)
            assert subprocess.run([str(f)]).returncode == 0
    """)
    base = pytester.path / "custombase"
    res = pytester.runpytest_subprocess("-p", "no:cacheprovider", f"--basetemp={base}")
    res.assert_outcomes(passed=1)


def test_stubbed_call_passes(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: "stubbed")
    assert subprocess.run(["brew", "install", "x"]) == "stubbed"


def test_allowed_executable_and_localhost_pass():
    assert subprocess.run(["git", "--version"], capture_output=True).returncode == 0
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    c = socket.create_connection(srv.getsockname())
    c.close()
    srv.close()


def test_stub_lookup_uses_child_cwd_and_env(tmp_path, monkeypatch, _no_external_access):
    fake = tmp_path / "echo"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ExternalAccessError, match="'echo'"):
        subprocess.run(["./echo", "probe"], cwd="/bin")  # child would run the real /bin/echo
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with pytest.raises(ExternalAccessError, match="'echo'"):
        subprocess.run(["echo", "probe"], env={})  # empty env: no inherited PATH
    assert subprocess.run(["./echo"], cwd=tmp_path).returncode == 0  # stub in the child's own cwd
    assert len(_no_external_access) == 2
    _no_external_access.clear()
