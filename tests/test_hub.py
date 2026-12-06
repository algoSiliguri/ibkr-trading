"""Research hub page (scripts/hub.py), its dispatcher wiring and the menu-bar plugin lines."""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import scripts.dispatch as dispatch
from scripts import hub

spec = importlib.util.spec_from_file_location("plugin", Path(dispatch.__file__).parent / "ibkr_status.30s.py")
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def direction(verdict="No edge", avg=-0.02, low=-0.11, trades=1077):
    return {"decision": verdict, "verdict": verdict, "average_r": avg, "ci_low": low, "trades": trades}


def report(variant=1, period="development", long=None, short=None):
    return json.dumps({"kind": "pool", "variant": variant, "period": period,
                       "pool": {"long": long or direction(), "short": short or direction("Edge", 0.05, 0.01, 959)}})


def fake_git(files, dates=None):
    """files: path -> text (or an Exception to raise on show)."""
    def git(*args):
        if args[0] == "ls-tree":
            return "\n".join(files) + "\n"
        if args[0] == "fetch":
            return ""
        if args[0] == "log":
            return (dates or {}).get(args[-1], "2026-12-05") + "\n"
        text = files[args[1].split(":", 1)[1]]
        if isinstance(text, Exception):
            raise text
        return text
    return git


def page(files, items=(), runs=(), generated=NOW, now=NOW):
    rows = hub.load_reports("o/r", git=fake_git(files))
    return hub.render(rows, list(items), list(runs), generated, now), rows


def test_zero_reports_still_renders_all_three_sections_in_order():
    html, _ = page({})
    assert html.index("Needs you") < html.index("Strategies tested") < html.index("Running now")
    assert "No pool reports on main yet" in html and "<p>idle</p>" in html and "Nothing needs you" in html


def test_a_report_row_shows_variant_verdicts_numbers_and_links_its_html():
    html, _ = page({"docs/reports/46-x.json": report(variant=1)})
    assert "https://github.com/o/r/blob/main/docs/reports/46-x.html" in html
    assert "-0.020" in html and "-0.110" in html and "1077" in html and "+0.050" in html and "959" in html
    assert "held-out" not in html


def test_held_out_report_is_marked():
    html, rows = page({"docs/reports/60-x.json": report(period="held-out")})
    assert rows[0]["held_out"] and "<b>held-out</b>" in html


def test_broken_and_foreign_reports_are_listed_not_skipped():
    html, rows = page({"docs/reports/a.json": "{nope", "docs/reports/b.json": json.dumps({"kind": "aapl"}),
                       "docs/reports/c.json": json.dumps({"kind": "pool", "variant": 2}),
                       "docs/reports/d.json": RuntimeError("git boom")})
    assert all("error" in r for r in rows)
    for name in "abcd":
        assert f"docs/reports/{name}.json" in html
    assert html.count("class=bad") == 4


def test_needs_you_lists_title_link_and_age_and_running_lists_runs():
    item = {"number": 7, "title": "Pick one", "url": "https://x/7", "label": "needs-owner", "kind": "PR",
            "created_at": NOW - timedelta(hours=5)}
    html, _ = page({}, [item], [{"issue": 83, "task": "build", "minutes": 12}])
    assert "href='https://x/7'" in html and "PR #7" in html and "Pick one" in html and ">5h" in html.replace("<td>", ">")
    assert "#83 build · 12 min" in html and "<p>idle</p>" not in html


def test_stale_flag_after_ten_minutes_only():
    assert "Stale" not in page({}, generated=NOW, now=NOW + timedelta(minutes=10))[0]
    assert "Stale" in page({}, generated=NOW, now=NOW + timedelta(minutes=11))[0]


def test_html_in_titles_is_escaped():
    item = {"number": 1, "title": "<script>x</script>", "url": "u", "label": "needs-owner", "kind": "Issue", "created_at": NOW}
    assert "<script>" not in page({}, [item])[0]


def test_last_verdict_is_the_newest_readable_report():
    files = {"docs/reports/a.json": report(variant=1), "docs/reports/b.json": report(variant=2), "docs/reports/c.json": "{"}
    rows = hub.load_reports("o/r", git=fake_git(files, {"docs/reports/a.json": "2026-12-05", "docs/reports/b.json": "2026-12-06"}))
    assert hub.last_verdict(rows) == {"variant": 2, "long": "No edge", "short": "Edge", "held_out": False}
    assert hub.last_verdict([]) is None


# --- dispatcher wiring ------------------------------------------------------------------------

def test_update_hub_writes_page_and_status_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "git", fake_git({"docs/reports/a.json": report()}))
    monkeypatch.setattr(dispatch, "read_owner_items", lambda: [
        {"number": 7, "title": "t", "url": "u", "label": "needs-owner", "kind": "Issue", "created_at": NOW}])
    status = {}
    dispatch.update_hub(status, {83: {"issue": 83, "task": "Build issue #83: x.", "started": 0}})
    assert "#83 build" in (tmp_path / "hub.html").read_text()
    assert status["needs_owner"] == 1 and status["last_verdict"]["variant"] == 1 and status["hub"] == str(tmp_path / "hub.html")
    assert not list(tmp_path.glob("*.tmp"))


def test_a_hub_failure_does_not_stop_the_tick(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "git", lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(dispatch, "sweep_locks", lambda n, d: {})
    monkeypatch.setattr(dispatch, "read_open_issues", lambda: [])
    monkeypatch.setattr(dispatch, "read_github", lambda live: ([], []))
    monkeypatch.setattr(dispatch, "gateway_up", lambda: False)
    monkeypatch.setattr(dispatch, "read_token", lambda: None)
    monkeypatch.setattr(dispatch, "halt_reason", lambda *a: None)
    assert "hub page not updated: RuntimeError: offline" in dispatch.tick(False, {})


# --- menu-bar plugin --------------------------------------------------------------------------

def plugin_status(**kw):
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "runs": [], "prs": [], "gateway": True, **kw}


def test_title_shows_flag_count_only_when_something_needs_the_owner():
    assert plugin.render(plugin_status(needs_owner=2)).splitlines()[0] == "⚑ 2 ○ idle"
    assert plugin.render(plugin_status(needs_owner=0)).splitlines()[0] == "○ idle"
    assert plugin.render(plugin_status()).splitlines()[0] == "○ idle"


def test_dropdown_has_last_verdict_and_hub_link():
    out = plugin.render(plugin_status(last_verdict={"variant": 1, "long": "No edge", "short": "Edge", "held_out": False},
                                      hub="/Users/a b/Logs/hub.html"))
    assert "Last verdict: variant 1 — No edge / Edge" in out
    assert "Open research hub | href=file:///Users/a%20b/Logs/hub.html" in out


def test_dropdown_without_hub_facts_has_neither_line():
    out = plugin.render(plugin_status())
    assert "Last verdict" not in out and "research hub" not in out
