import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from earnings import edgar, report

ET = ZoneInfo("America/New_York")
FIX = Path(__file__).parent / "fixtures" / "edgar"


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=ET)


# --- reaction session ---

@pytest.mark.parametrize("accepted, session", [
    ("2026-10-30 07:05", "2026-10-30"),   # before the open: same session
    ("2026-10-30 09:29:59", "2026-10-30"),
    ("2026-10-30 09:30:00", "2026-11-02"),  # at the open: next session
    ("2026-10-29 16:30", "2026-10-30"),    # after the close
    ("2026-10-30 16:30", "2026-11-02"),    # Friday after the close: Monday
    ("2026-10-31 08:00", "2026-11-02"),    # Saturday morning: Monday, not the same day
    ("2026-11-26 08:00", "2026-11-27"),    # Thanksgiving, no session: the next one
])
def test_reaction_session(accepted, session):
    assert edgar.reaction_session(at(accepted)) == date.fromisoformat(session)


def test_naive_time_is_refused():
    with pytest.raises(ValueError):
        edgar.reaction_session(datetime(2026, 10, 30, 8, 0))


def test_acceptance_time_is_converted_from_utc_to_new_york():
    a = edgar.parse_accepted("2026-07-30T20:30:56.000Z")  # summer: UTC-4
    assert a.tzinfo is not None and a.utcoffset().total_seconds() == -4 * 3600 and a.hour == 16
    assert edgar.parse_accepted("2026-12-03T23:35:15.000Z").hour == 18  # winter: UTC-5


# --- parsing recorded SEC responses (tests/fixtures/edgar, trimmed copies of data.sec.gov answers) ---

def load(name):
    return json.loads((FIX / name).read_text())


def fake_opener(url):
    return (FIX / url.rsplit("/", 1)[1]).read_bytes()


def test_only_8k_with_item_202_are_events():
    sub = load("CIK0000070858.json")
    events = edgar.parse_filings(sub["filings"]["recent"], "BAC", "0000070858")
    assert events and all(e.items.split(",").count("2.02") == 1 for e in events)
    assert all(e.accepted.tzinfo is not None and e.accepted.tzinfo.key == "America/New_York" for e in events)
    recent = sub["filings"]["recent"]
    expected = {acc for acc, f, i in zip(recent["accessionNumber"], recent["form"], recent["items"])
                if f == "8-K" and "2.02" in i.split(",")}
    assert {e.accession for e in events} == expected and expected


def test_older_filing_pages_are_followed_and_calendar_is_sorted_and_deduplicated():
    events = edgar.fetch_company(edgar.Client(fake_opener), "BAC", "0000070858")
    assert [e.accepted for e in events] == sorted(e.accepted for e in events)
    assert len({e.accession for e in events}) == len(events)
    recent = load("CIK0000070858.json")["filings"]["recent"]["filingDate"]
    assert events[0].filing_date < date.fromisoformat(min(recent))  # reached back through the older page


def test_a_filing_without_acceptance_time_is_listed_not_dated():
    block = {"form": ["8-K"], "items": ["2.02,9.01"], "accessionNumber": ["X-1"], "filingDate": ["2020-01-30"],
             "acceptanceDateTime": [""]}
    problems = []
    assert edgar.parse_filings(block, "X", "1", problems) == []
    assert problems and "X-1" in problems[0]


def test_8k_a_and_other_items_are_not_events():
    block = {"form": ["8-K/A", "8-K", "8-K"], "items": ["2.02", "5.02", "12.02"],
             "accessionNumber": ["A", "B", "C"], "filingDate": ["2020-01-30"] * 3,
             "acceptanceDateTime": ["2020-01-30T21:00:00.000Z"] * 3}
    assert edgar.parse_filings(block, "X", "1") == []


def test_sec_refusal_stops_the_run():
    def refuse(url):
        return b"<html>Request Rate Threshold Exceeded</html>"
    with pytest.raises(edgar.SECRefused):
        edgar.Client(refuse).get("CIK0000070858.json")


def test_requests_are_spaced_to_at_most_10_a_second():
    import time
    c = edgar.Client(lambda u: b"{}")
    t = time.monotonic()
    for _ in range(6):
        c.get("x")
    assert time.monotonic() - t >= 5 * 0.1  # 6 requests need at least five 0.1 s gaps
    assert edgar.MIN_INTERVAL >= 0.1


def test_only_data_sec_gov_is_used():
    assert edgar.BASE.startswith("https://data.sec.gov/")
    assert "www.sec.gov" not in Path(edgar.__file__).read_text()


def test_events_round_trip_keeps_acceptance_time(tmp_path):
    e = edgar.Event("BAC", "0000070858", "A-1", date(2026, 10, 30), at("2026-10-30 16:30"), date(2026, 11, 2), "2.02,9.01")
    edgar.write_events([e], tmp_path / "e.csv")
    assert edgar.read_events(tmp_path / "e.csv") == [e]


# --- known-at-T: committed calendar ---

def test_committed_events_carry_time_zone_and_consistent_reaction_session():
    events = edgar.read_events()
    assert events
    for e in events[::50]:
        assert e.accepted.utcoffset() is not None
        assert e.reaction_session == edgar.reaction_session(e.accepted)


# --- coverage ---

def d(s):
    return date.fromisoformat(s)


def test_thin_window_found_when_a_year_holds_fewer_than_three_filings():
    ds = [d("2020-02-01"), d("2020-05-01"), d("2020-08-01"), d("2020-11-01"), d("2021-02-01"), d("2022-02-01")]
    thin = report.thin_windows(ds, d("2020-01-01"), d("2022-06-01"))
    assert thin and all(n < 3 for _, n in thin)
    assert report.thin_windows(ds[:5], d("2020-01-01"), d("2021-02-15")) == []  # one year, 5 filings


def test_spell_shorter_than_a_year_is_not_judged():
    assert report.thin_windows([], d("2020-01-01"), d("2020-09-01")) == []


def test_quarterly_filer_has_no_thin_window():
    ds = [d("2020-01-30") + __import__("datetime").timedelta(days=91 * i) for i in range(12)]
    assert report.thin_windows(ds, d("2020-01-01"), d("2022-12-31")) == []


def test_coverage_lists_missing_cik_with_reason_and_never_guesses():
    spells = [("AAA", None, None), ("GONE", None, d("2021-01-04"))]
    no_cik, thin = report.coverage({"AAA": "0000000001", "GONE": None}, [], spells)
    assert len(no_cik) == 1 and no_cik[0].startswith("GONE:") and "no CIK" in no_cik[0]
    assert len(thin) == 1 and thin[0].startswith("AAA:")


def test_volume_ratio_is_against_the_prior_20_sessions():
    from barstore.bars import Bar
    from decimal import Decimal
    sessions = [d("2026-03-02") + __import__("datetime").timedelta(days=i) for i in range(40)]
    sessions = [x for x in sessions if x.weekday() < 5][:22]
    bars = [Bar(datetime(x.year, x.month, x.day, 14, 30, tzinfo=ZoneInfo("UTC")), *[Decimal(1)] * 4,
                Decimal(300 if i == 21 else 100), None, 1) for i, x in enumerate(sessions)]
    ev = edgar.Event("S", "1", "A", sessions[21], at(f"{sessions[21]} 08:00"), sessions[21], "2.02")
    (line,) = report.accuracy("S", [ev], bars, sessions[0], sessions[-1])
    assert line.endswith("3.00x |")
