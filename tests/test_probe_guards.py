"""The discovery probe must refuse anything not positively identified as paper."""

import pytest

from discovery.probe_ibkr import require_paper_accounts, require_paper_port


@pytest.mark.parametrize("port", [4001, 7496])
def test_live_default_ports_refused(port):
    with pytest.raises(SystemExit, match="REFUSED"):
        require_paper_port(port)


@pytest.mark.parametrize("accounts", [[], ["U1234567"], ["DU111", "U222"], ["F333"]])
def test_unidentified_or_live_accounts_refused(accounts):
    with pytest.raises(SystemExit, match="REFUSED"):
        require_paper_accounts(accounts)


def test_paper_accounts_and_port_accepted():
    require_paper_port(4002)
    require_paper_accounts(["DU1234567"])
