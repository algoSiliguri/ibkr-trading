from datetime import date

import pytest

from membership import build, resolve


def D(s):
    return date.fromisoformat(s)


@pytest.fixture(scope="module")
def spells():
    return build.read()


# --- build rules, on small synthetic input ---

def test_changes_are_undone_newest_first_and_replayed_once():
    ch = [build.Change(D("2020-03-02"), "NEW", "OLD", ""), build.Change(D("2021-03-02"), "NEWER", "NEW", "")]
    sp = build.build(["NEWER"], ch, start=D("2019-01-02"))
    assert sorted(sp) == [("NEW", D("2020-03-02"), D("2021-03-02")), ("NEWER", D("2021-03-02"), None),
                          ("OLD", None, D("2020-03-02"))]
    assert build.is_member(sp, D("2020-03-01")) == {"OLD"}
    assert build.is_member(sp, D("2020-03-02")) == {"NEW"}  # effective date: new member in, old member out
    assert build.is_member(sp, D("2021-03-02")) == {"NEWER"}


def test_a_change_that_does_not_fit_stops_the_build():
    with pytest.raises(SystemExit, match="ZZZ"):
        build.build(["A"], [build.Change(D("2020-03-02"), "ZZZ", "A", "")], start=D("2019-01-02"))


def test_a_pure_ticker_change_is_one_company_not_a_membership_change():
    ch = [build.Change(D("2022-01-10"), "WTW", "WLTW", "ticker change")]
    sp = build.build(["WTW"], ch, start=D("2019-01-02"), renames={"WLTW": "WTW"})
    assert sp == [("WTW", None, None)]


def test_a_company_that_leaves_and_returns_has_two_spells():
    ch = [build.Change(D("2020-01-02"), "", "X", ""), build.Change(D("2022-01-03"), "X", "", "")]
    assert build.build(["X"], ch, start=D("2019-01-02")) == [("X", None, D("2020-01-02")), ("X", D("2022-01-03"), None)]


# --- the committed data ---

# Each is a dated row of membership/source/changes.csv (Wikipedia, 'Historical components of the S&P 500').
@pytest.mark.parametrize("day_before, day, added, removed", [
    ("2019-01-17", "2019-01-18", "TFX", "PCG"),    # PG&E filed for bankruptcy; Teleflex added
    ("2020-12-18", "2020-12-21", "TSLA", "AIV"),   # Tesla added; Aimco spun off Apartment Income REIT
    ("2023-05-03", "2023-05-04", "AXON", "FRC"),   # First Republic placed into receivership; Axon added
])
def test_known_changes_flip_membership_on_their_effective_date(spells, day_before, day, added, removed):
    before, after = build.is_member(spells, D(day_before)), build.is_member(spells, D(day))
    assert added not in before and added in after
    assert removed in before and removed not in after
    assert len(before) == len(after)


def test_renamed_company_is_one_continuous_member(spells):
    assert "WLTW" not in {s for s, _, _ in spells}
    assert all("WTW" in build.is_member(spells, D(d)) for d in ("2019-01-02", "2021-12-31", "2022-01-10", "2026-12-04"))
    assert all("DAY" in build.is_member(spells, D(d)) for d in ("2021-09-20", "2024-06-03", "2026-02-06"))  # was CDAY


def test_member_count_is_about_500_on_every_session(spells):
    counts = {d: len(build.is_member(spells, d)) for d in resolve.sessions()}
    outside = {d: n for d, n in counts.items() if not 495 <= n <= 510}
    assert not outside, f"days outside 495-510: {outside}"


def test_every_change_in_the_window_appears_in_the_file_once(spells):
    renames = build.load_ticker_changes()
    cons, corrected = build.corrected_inputs()
    ch = build.apply_renames(corrected, renames)
    for c in (c for c in ch if c.effective > build.START):
        if c.added:
            assert sum(1 for s, a, _ in spells if s == c.added and a == c.effective) == 1, c
        if c.removed:
            assert sum(1 for s, _, r in spells if s == c.removed and r == c.effective) == 1, c


def test_committed_membership_matches_a_fresh_build(spells):
    cons, changes = build.corrected_inputs()
    fresh = build.build(cons, changes, renames=build.load_ticker_changes())
    assert fresh == spells


# --- resolution ---

def lookup_from(table):
    return lambda s: table.get(s, [])


def test_resolution_marks_unknown_and_reused_symbols_not_servable():
    names = {"AAA": "Alpha Inc", "OLD": "Oldco", "REU": "Reused Corp"}
    reasons = {"OLD": "Bigco acquired Oldco.", "REU": "Market capitalization changes."}
    table = {"AAA": [(1, "ALPHA INC")], "REU": [(2, "SOME ETF")]}
    rows = resolve.resolve(["AAA", "OLD", "REU"], lookup_from(table), names, reasons, current={"AAA"})
    assert rows[0] == ("AAA", "servable", "1", "ALPHA INC", "")
    assert rows[1][1] == "not servable" and rows[1][4].startswith("acquired:")
    assert rows[2][1] == "not servable" and "reused ticker" in rows[2][4]


def test_every_member_symbol_has_a_committed_lookup(spells):
    contracts = resolve.read_contracts()
    missing = {s for s, _, _ in spells} - set(contracts)
    assert not missing
    assert all(c["status"] == "servable" or c["reason"] for c in contracts.values())


def test_report_counts_not_servable_member_days_per_year():
    sp = [("A", None, None), ("B", None, D("2019-01-04"))]
    days = [D("2019-01-02"), D("2019-01-03"), D("2019-01-04")]
    text = resolve.report_text(sp, {"A": {"status": "servable", "reason": ""},
                                    "B": {"status": "not servable", "reason": "acquired: x"}}, days)
    assert "| 2019 | 5 | 2 | 40.00% |" in text


def test_acquisition_noun_counts_as_acquired():
    assert resolve.exit_reason("Acquisition of Activision Blizzard by Microsoft.") == "acquired"


def test_a_reused_ticker_is_not_accepted_on_one_shared_word():
    assert not resolve.same_company("Anadarko Petroleum", "ARKO PETROLEUM CORP", "APC")
    assert resolve.same_company("Aimco", "APARTMENT INVT & MGMT CO -A", "AIV")


def test_corrections_cover_the_days_after_the_source_snapshots(spells):
    assert "AES" in build.is_member(spells, D("2026-12-01")) and "SN" not in build.is_member(spells, D("2026-12-01"))
    assert "SN" in build.is_member(spells, D("2026-12-02")) and "AES" not in build.is_member(spells, D("2026-12-02"))
    assert "RKT" in build.is_member(spells, D("2026-12-04")) and "TECH" not in build.is_member(spells, D("2026-12-04"))
    # Okta joins at the open of 2026-11-04, not on the announcement date
    assert "KVUE" in build.is_member(spells, D("2026-11-03")) and "OKTA" not in build.is_member(spells, D("2026-11-03"))
    assert "OKTA" in build.is_member(spells, D("2026-11-04")) and "KVUE" not in build.is_member(spells, D("2026-11-04"))
    # WestRock until the Smurfit Westrock merger; EchoStar counted once, from its admission
    assert "WRK" in build.is_member(spells, D("2019-01-02")) and "SW" not in build.is_member(spells, D("2024-07-05"))
    assert "SW" in build.is_member(spells, D("2024-07-08"))
    assert [x for x in spells if x[0] in ("ECHO", "SATS")] == [("ECHO", D("2026-03-23"), None)]
    assert "HWM" in build.is_member(spells, D("2019-01-02"))  # Arconic, renamed Howmet


def test_same_day_changes_that_chain_replay_in_order():
    ch = [build.Change(D("2020-03-02"), "C", "B", ""), build.Change(D("2020-03-02"), "B", "A", "")]
    sp = build.build(["C"], ch, start=D("2019-01-02"))
    assert sorted(sp) == [("A", None, D("2020-03-02")), ("B", D("2020-03-02"), D("2020-03-02")), ("C", D("2020-03-02"), None)]


def test_contract_lookup_asks_for_contract_details_and_never_bars():
    class Detail:
        longName = "ALPHA INC"
        contract = type("C", (), {"conId": 7})()

    class FakeIB:
        def reqContractDetails(self, c):
            return [Detail()]

        def __getattr__(self, name):
            if "Historical" in name or "Bars" in name or "MktData" in name:
                raise AssertionError(f"bar/market-data request {name}")
            raise AttributeError(name)

    assert resolve.contract_lookup(FakeIB())("AAA") == [(7, "ALPHA INC")]
