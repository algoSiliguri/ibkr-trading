"""The IB adapter refuses anything not positively paper, before any data is reachable."""

import pytest

import barstore.ib_source as m
from barstore.ib_source import IBSource


@pytest.fixture
def fake_connect(monkeypatch):
    calls = {"connect": 0, "disconnect": 0}
    accounts = {"value": ["DU1234567"]}

    def connect(self, *a, **k):
        calls["connect"] += 1

    monkeypatch.setattr(m.IB, "connect", connect)
    monkeypatch.setattr(m.IB, "disconnect", lambda self: calls.__setitem__("disconnect", calls["disconnect"] + 1))
    monkeypatch.setattr(m.IB, "managedAccounts", lambda self: accounts["value"])
    return calls, accounts


@pytest.mark.parametrize("port", [4001, 7496, 4003, 7777])
def test_only_paper_ports_may_connect(port, fake_connect):
    calls, _ = fake_connect
    with pytest.raises(SystemExit, match="REFUSED"):
        IBSource(port)
    assert calls["connect"] == 0


def test_client_id_zero_refused_before_connecting(fake_connect):
    # clientId 0 makes ib_async send reqAutoOpenOrders (an order binding) on connect.
    calls, _ = fake_connect
    with pytest.raises(SystemExit, match="REFUSED"):
        IBSource(4002, client_id=0)
    assert calls["connect"] == 0


@pytest.mark.parametrize("accts", [[], ["U1234567"], ["DU1", "U2"]])
def test_non_paper_accounts_disconnect_right_after_handshake(accts, fake_connect):
    calls, accounts = fake_connect
    accounts["value"] = accts
    with pytest.raises(SystemExit, match="REFUSED"):
        IBSource(4002)
    assert calls["connect"] == 1 and calls["disconnect"] >= 1


def test_paper_port_and_accounts_accepted(fake_connect):
    calls, _ = fake_connect
    IBSource(4002).close()
    assert calls["connect"] == 1 and calls["disconnect"] >= 1
