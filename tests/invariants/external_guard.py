"""Locked guard (ADR 0003): no test reaches a real external command or the network.

Imported by tests/conftest.py as an autouse fixture. A subprocess to an executable outside ALLOWED_EXECUTABLES,
or a socket connect to a non-loopback address, raises and also fails the test at teardown (so code that swallows
the error still fails). A test stubs the call (monkeypatch subprocess.run etc.), puts a fake executable under the temp dir, or
names a harmless executable with @pytest.mark.allow_exec("ps") to pass.
"""

import inspect
import ipaddress
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

import pytest

ALLOWED_EXECUTABLES = frozenset({"git", "uv", "node"})  # plus any python*, see _allowed


class ExternalAccessError(AssertionError):
    pass


def _allowed(name: str) -> bool:
    return name in ALLOWED_EXECUTABLES or name.startswith("python") or name == os.path.basename(sys.executable)


def _is_test_stub(args, shell, env, executable=None, roots=(), cwd=None) -> bool:
    """An executable the test itself created (under the temp dir), e.g. a fake `claude` on a stub PATH."""
    if shell:
        return False
    first = os.fsdecode(executable or (args if isinstance(args, (str, bytes, os.PathLike)) else args[0]))
    if os.sep in first:  # a path: relative ones resolve against the child's cwd
        found = os.path.join(os.fsdecode(cwd), first) if cwd else first
        found = found if os.path.isfile(found) and os.access(found, os.X_OK) else None
    else:  # same lookup Popen does: the child's env (None = inherit; {} has no PATH)
        found = shutil.which(first, path=os.pathsep.join(os.get_exec_path(env)))
    real = os.path.realpath(found) if found else ""
    return bool(found) and any(real.startswith(os.path.realpath(r) + os.sep) for r in (tempfile.gettempdir(), *roots))


def _executable(args, shell, executable=None) -> str:
    if shell:
        return "<shell command>"  # a shell line can chain anything; stub it
    if executable is not None:
        return os.path.basename(os.fsdecode(executable))
    if isinstance(args, (str, bytes, os.PathLike)):
        args = os.fsdecode(args)
        if shell:
            parts = shlex.split(args) if args.strip() else [""]
            return os.path.basename(parts[0])
        return os.path.basename(args)
    return os.path.basename(os.fsdecode(args[0])) if args else ""


def _loopback(address) -> bool:
    if not isinstance(address, tuple):
        return True  # AF_UNIX path
    host = address[0]
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _no_external_access(request, monkeypatch, tmp_path_factory):
    """Yields the list of violations; the guard's meta-test clears it after asserting on it."""
    violations: list[str] = []
    real_init = subprocess.Popen.__init__
    allowed_here = {a for m in request.node.iter_markers("allow_exec") for a in m.args}

    sig = inspect.signature(real_init)
    roots = (str(tmp_path_factory.getbasetemp()),)

    def popen_init(self, *a, **k):
        try:
            b = sig.bind(self, *a, **k).arguments
        except TypeError:
            return real_init(self, *a, **k)  # bad call; let Popen raise its own error
        args, shell, executable, env = b["args"], b.get("shell", False), b.get("executable"), b.get("env")
        cwd = b.get("cwd")
        name = _executable(args, shell, executable)
        if not (_allowed(name) or name in allowed_here or _is_test_stub(args, shell, env, executable, roots, cwd)):
            msg = f"test ran real external command {name!r}; stub it (allowed: {sorted(ALLOWED_EXECUTABLES)}, python)"
            violations.append(msg)
            raise ExternalAccessError(msg)
        return real_init(self, *a, **k)

    def guarded(real):
        def connect(self, address, *rest):
            if not _loopback(address):
                msg = f"test opened a network socket to {address!r}; only localhost is allowed"
                violations.append(msg)
                raise ExternalAccessError(msg)
            return real(self, address, *rest)

        return connect

    def refuse(address):
        msg = f"test opened a network socket to {address!r}; only localhost is allowed"
        violations.append(msg)
        raise ExternalAccessError(msg)

    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, *a, **k):
        if host is not None and not _loopback((host,)):
            refuse(host)  # no DNS lookups for outside names
        return real_getaddrinfo(host, *a, **k)

    real_sendto = socket.socket.sendto

    def sendto(self, data, *rest):
        if not _loopback(rest[-1]):
            refuse(rest[-1])
        return real_sendto(self, data, *rest)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    monkeypatch.setattr(subprocess.Popen, "__init__", popen_init)
    for method in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, method, guarded(getattr(socket.socket, method)))
    yield violations
    if violations:
        pytest.fail("; ".join(violations), pytrace=False)
