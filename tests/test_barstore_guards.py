"""The bar fetcher refuses live ports before it even connects."""

import pytest

from barstore.ib_source import IBSource


@pytest.mark.parametrize("port", [4001, 7496])
def test_ib_source_refuses_live_port_before_connecting(port, monkeypatch):
    import barstore.ib_source as m
    monkeypatch.setattr(m.IB, "connect", lambda *a, **k: pytest.fail("connected to a live port"))
    with pytest.raises(SystemExit, match="REFUSED"):
        IBSource(port)
