"""Gateway health: a history request answers (not an open port); checked only when needed; owner told once."""

import ast
from pathlib import Path

import pytest

import scripts.gateway_health as gh
from scripts.dispatch import Issue

ROOT = Path(__file__).resolve().parents[1]


def gw_issue(**kw):
    base = dict(number=8, labels={"ready-for-agent", "needs-gateway"}, blocked_by=0, has_pr=False, locked=False)
    return Issue(**{**base, **kw})


def run_check(tmp_path, issues, live=None, probe=lambda c: True, age=lambda l: None):
    sent = []
    r = gh.check(tmp_path / "s.json", tmp_path, issues, live or {}, 0, age, lambda t, m: sent.append((t, m)), probe)
    return r, sent


# AC1: the probe asks for 1 day of SPY daily bars, read-only, paper port, a client ID no run uses, 30 s.
def test_probe_requests_one_day_spy_daily_readonly_paper_unused_client():
    import barstore.gateway_probe as p
    src = (ROOT / "barstore" / "gateway_probe.py").read_text()
    assert p.TIMEOUT_S == 30 and '"SPY"' in src and '"1 D"' in src and '"1 day"' in src
    used = set()
    for f in ROOT.rglob("*.py"):
        if ".venv" in f.parts or f.name == "gateway_probe.py":
            continue
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.keyword) and n.arg == "default" and isinstance(n.value, ast.Constant):
                used.add(n.value.value)
    assert p.PROBE_CLIENT_ID not in used and p.PROBE_CLIENT_ID != 0
    assert "IBSource(" in src  # readonly=True connect and paper guards live in IBSource


def test_probe_main_fails_on_exception(monkeypatch, capsys):
    import barstore.gateway_probe as p
    monkeypatch.setattr(p, "probe", lambda port: (_ for _ in ()).throw(TimeoutError("no answer")))
    monkeypatch.setattr("sys.argv", ["x"])
    assert p.main() == 1 and "unhealthy" in capsys.readouterr().out


def test_probe_main_ok(monkeypatch, capsys):
    import barstore.gateway_probe as p
    monkeypatch.setattr(p, "probe", lambda port: "ok")
    monkeypatch.setattr("sys.argv", ["x"])
    assert p.main() == 0 and capsys.readouterr().out.strip() == "ok"


def test_open_port_without_answer_is_unhealthy(tmp_path):
    (ok, _), _ = run_check(tmp_path, [gw_issue()], probe=lambda c: False)
    assert ok is False


# AC2: checks only when gateway work waits or a run looks stalled.
def test_no_check_without_gateway_work(tmp_path):
    called = []
    run_check(tmp_path, [gw_issue(labels={"ready-for-agent"})], probe=lambda c: called.append(1) or True)
    run_check(tmp_path, [gw_issue(blocked_by=1)], probe=lambda c: called.append(1) or True)
    assert called == []


def test_check_when_gateway_work_waits(tmp_path):
    called = []
    (ok, _), _ = run_check(tmp_path, [gw_issue()], probe=lambda c: called.append(1) or True)
    assert called == [1] and ok is True


def test_check_when_gateway_run_looks_stalled(tmp_path):
    called = []
    live = {8: {"log": "x"}}
    run_check(tmp_path, [gw_issue(locked=True)], live, lambda c: called.append(1) or True, lambda l: gh.STALL_SECONDS + 1)
    run_check(tmp_path, [gw_issue(locked=True)], live, lambda c: called.append(1) or True, lambda l: 5)
    assert called == [1]


def test_work_waits_until_first_passing_probe(tmp_path):
    (ok, _), _ = run_check(tmp_path, [gw_issue(labels={"ready-for-agent"})])
    assert ok is False  # never checked: gateway work does not start


# AC3: the first failure pauses gateway work and spends nothing; a pass resumes it.
def test_first_failure_pauses_without_spending_attempts(tmp_path):
    issue = gw_issue(builds=0)
    (ok, _), sent = run_check(tmp_path, [issue], probe=lambda c: False)
    assert ok is False and sent == [] and issue.builds == 0
    from scripts.dispatch import decide
    assert decide([], [issue], ok, 0)[0][0] == "idle"  # paused: not built, not needs-owner
    (ok, _), _ = run_check(tmp_path, [issue])
    assert ok is True and decide([], [issue], ok, 0)[0][0] == "build"


# AC4: after 3 consecutive failures one notification; none more until a check passes again.
def test_notify_once_after_three_failures_then_again_after_a_pass(tmp_path):
    sent_all = []
    for _ in range(6):
        _, sent = run_check(tmp_path, [gw_issue()], probe=lambda c: False)
        sent_all += sent
    assert len(sent_all) == 1 and "login" in sent_all[0][0].lower()
    run_check(tmp_path, [gw_issue()])  # passes
    sent_all = []
    for _ in range(3):
        _, sent = run_check(tmp_path, [gw_issue()], probe=lambda c: False)
        sent_all += sent
    assert len(sent_all) == 1


def test_two_failures_then_pass_then_failure_does_not_notify(tmp_path):
    for p in (False, False, True, False):
        _, sent = run_check(tmp_path, [gw_issue()], probe=lambda c, p=p: p)
        assert sent == []


def test_corrupt_state_is_fresh(tmp_path):
    (tmp_path / "s.json").write_text("{nope")
    assert gh.load(tmp_path / "s.json") == gh.FRESH


def test_failed_notification_stays_pending_and_does_not_abort(tmp_path):
    def boom(t, m):
        raise RuntimeError("x")
    for _ in range(3):
        gh.check(tmp_path / "s.json", tmp_path, [gw_issue()], {}, 0, lambda l: None, boom, lambda c: False)
    _, sent = run_check(tmp_path, [gw_issue()], probe=lambda c: False)
    assert len(sent) == 1


def test_missing_probe_is_not_an_outage(tmp_path):
    (ok, note), sent = run_check(tmp_path, [gw_issue()], probe=lambda c: None)
    assert ok is False and sent == [] and gh.load(tmp_path / "s.json")["fails"] == 0
    assert gh.run_probe(tmp_path) is None


class FakeIB:
    calls = {}
    def __init__(self):
        from ib_async import Event
        self.errorEvent, self.requestTimeoutEvent = Event(), Event()
    def connect(self, host, port, **kw):
        FakeIB.calls["connect"] = (host, port, kw)
    def managedAccounts(self):
        return ["DU1234567"]
    def reqHistoricalData(self, contract, **kw):
        FakeIB.calls["req"] = (contract.symbol, kw)
        return FakeIB.bars
    def disconnect(self):
        FakeIB.calls["disc"] = True


def test_probe_asks_spy_one_day_readonly_30s_and_empty_answer_fails(monkeypatch):
    import barstore.gateway_probe as p
    import barstore.ib_source as src
    monkeypatch.setattr(src, "IB", FakeIB)
    FakeIB.bars = [object()]
    assert p.probe() == "ok"
    host, port, kw = FakeIB.calls["connect"]
    assert port == 4002 and kw["readonly"] is True and kw["clientId"] == p.PROBE_CLIENT_ID
    sym, req = FakeIB.calls["req"]
    assert sym == "SPY" and req["durationStr"] == "1 D" and req["barSizeSetting"] == "1 day" and req["timeout"] == 30
    FakeIB.bars = []
    with pytest.raises(RuntimeError):
        p.probe()
