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
    files = {**{p[:-5] + ".html": "<html>r</html>" for p in files if p.endswith(".json")}, **files}
    """files: path -> text (or an Exception to raise on show)."""
    def git(*args):
        if args[0] == "ls-tree":
            return "\n".join(p for p in files if p.endswith(".json")) + "\n"
        if args[0] == "fetch":
            return ""
        if args[0] == "log":
            return (dates or {}).get(args[-1], "2026-12-05T10:00:00-05:00") + "\n"
        text = files.get(args[1].split(":", 1)[1])
        if text is None:
            raise RuntimeError("no such path")
        if isinstance(text, Exception):
            raise text
        return text
    return git


def page(files, items=(), runs=(), generated=NOW, now=NOW):
    rows = hub.load_reports(git=fake_git(files))
    return hub.render(rows, list(items), list(runs), generated, now), rows


def test_zero_reports_still_renders_all_three_sections_in_order():
    html, _ = page({})
    assert html.index("Needs you") < html.index("Strategies tested") < html.index("Running now")
    assert "No pool reports on main yet" in html and "<p>idle</p>" in html and "Nothing needs you" in html


def test_a_report_row_shows_variant_verdicts_numbers_and_links_its_html():
    html, _ = page({"docs/reports/46-x.json": report(variant=1)})
    assert "href='hub-reports/46-x.html'" in html
    assert "-0.020" in html and "-0.110" in html and "1077" in html and "+0.050" in html and "959" in html
    assert "held-out" not in html


def test_null_metrics_render_as_na_and_a_bad_metric_type_is_listed():
    nulls = report(long=direction("No verdict", None, None, 0))
    html, rows = page({"docs/reports/a.json": nulls, "docs/reports/b.json": report(long=direction(avg="x"))})
    assert "n/a" in html and "error" not in rows[0] and "average_r is str" in rows[1]["error"]


def test_report_without_html_on_main_says_so_instead_of_a_dead_link():
    files = {"docs/reports/a.json": report()}
    git = fake_git(files)
    rows = hub.load_reports(git=lambda *a: (_ for _ in ()).throw(RuntimeError("x")) if a[0] == "show" and a[1].endswith(".html") else git(*a))
    html = hub.render(rows, [], [], NOW, NOW)
    assert "report HTML missing on main" in html and "hub-reports" not in html


def test_saved_page_flags_staleness_in_the_browser_from_its_embedded_timestamp():
    html, _ = page({})
    assert "Date.parse('2026-12-06T12:00:00+00:00')" in html and "id=stale hidden" in html and "if(m>10)" in html and "setInterval(chk," in html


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
    assert "<p class=stale>" not in page({}, generated=NOW, now=NOW + timedelta(minutes=10))[0]
    assert "<p class=stale>" in page({}, generated=NOW, now=NOW + timedelta(minutes=11))[0]


def test_html_in_titles_is_escaped():
    item = {"number": 1, "title": "<script>x</script>", "url": "u", "label": "needs-owner", "kind": "Issue", "created_at": NOW}
    html = page({}, [item])[0]
    assert "&lt;script&gt;x" in html and "<script>x" not in html


def test_same_day_reports_are_ordered_by_commit_time_not_variant():
    files = {"docs/reports/a.json": report(variant=2), "docs/reports/b.json": report(variant=1, period="held-out", short=direction())}
    rows = hub.load_reports(git=fake_git(files, {"docs/reports/a.json": "2026-12-06T09:00:00-05:00",
                                                 "docs/reports/b.json": "2026-12-06T15:00:00-05:00"}))
    assert hub.last_verdict(rows)["variant"] == 1 and hub.last_verdict(rows)["held_out"]


def test_last_verdict_is_the_newest_readable_report():
    files = {"docs/reports/a.json": report(variant=1), "docs/reports/b.json": report(variant=2), "docs/reports/c.json": "{"}
    rows = hub.load_reports(git=fake_git(files, {"docs/reports/a.json": "2026-12-05T10:00:00-05:00", "docs/reports/b.json": "2026-12-06T10:00:00-05:00"}))
    assert hub.last_verdict(rows) == {"variant": 2, "long": "No edge", "short": "Edge", "held_out": False}
    assert hub.last_verdict([]) is None


def test_last_verdict_compares_mixed_offsets_as_instants():
    files = {"docs/reports/a.json": report(variant=1), "docs/reports/b.json": report(variant=2)}
    rows = hub.load_reports(git=fake_git(files, {"docs/reports/a.json": "2026-12-06T14:00:00+00:00",
                                                 "docs/reports/b.json": "2026-12-06T10:00:00-05:00"}))
    assert hub.last_verdict(rows)["variant"] == 2  # 15:00Z is newer than 14:00Z


# --- dispatcher wiring ------------------------------------------------------------------------

def an_open_item(n, label, pr=False):
    d = {"number": n, "title": f"t{n}", "html_url": f"https://x/{n}", "labels": [{"name": label}], "created_at": "2026-12-06T10:00:00Z"}
    return {**d, "pull_request": {}} if pr else d


def test_owner_items_come_from_the_ticks_open_items_with_prs_and_labels():
    items = dispatch.owner_items([an_open_item(1, "needs-owner"), an_open_item(2, "merge-ready", pr=True),
                                  an_open_item(3, "ready-for-agent")])
    assert [(i["number"], i["kind"], i["label"]) for i in items] == [(1, "Issue", "needs-owner"), (2, "PR", "merge-ready")]


def test_update_hub_writes_page_reports_and_status_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "CHECKOUT", tmp_path)
    monkeypatch.setattr(dispatch.subprocess, "run", lambda *a, **k: None)  # the fetch
    monkeypatch.setattr(dispatch, "git", fake_git({"docs/reports/a.json": report()}))
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", [an_open_item(7, "needs-owner")])
    status = {}
    dispatch.update_hub(status, {83: {"issue": 83, "task": "Build issue #83: x.", "started": 0}})
    assert "#83 build" in (tmp_path / "hub.html").read_text()
    assert (tmp_path / "hub-reports" / "a.html").read_text() == "<html>r</html>"
    assert status["needs_owner"] == 1 and status["last_verdict"]["variant"] == 1 and status["hub"] == str(tmp_path / "hub.html")
    assert not list(tmp_path.glob("*.tmp"))


def _tick_env(tmp_path, monkeypatch, lock_after):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path / "wt")
    monkeypatch.setattr(dispatch, "sweep_locks", lambda n, d: {})
    monkeypatch.setattr(dispatch, "read_open_issues", lambda: [])
    monkeypatch.setattr(dispatch, "read_github", lambda live: ([], []))
    monkeypatch.setattr(dispatch, "gateway_ok", lambda *a: False)
    monkeypatch.setattr(dispatch, "read_token", lambda: None)
    monkeypatch.setattr(dispatch, "halt_reason", lambda *a: None)
    monkeypatch.setattr(dispatch, "read_locks", lambda: lock_after)


def test_a_hub_failure_does_not_stop_the_tick_and_is_flagged(tmp_path, monkeypatch):
    _tick_env(tmp_path, monkeypatch, {})
    monkeypatch.setattr(dispatch, "update_hub", lambda s, l: (_ for _ in ()).throw(RuntimeError("offline")))
    status = {}
    assert "hub page not updated: RuntimeError: offline" in dispatch.tick(False, status)
    assert status["hub_error"] == "RuntimeError: offline"


def test_the_page_is_built_after_the_actions_from_the_locks_as_they_then_are(tmp_path, monkeypatch):
    started = {83: {"issue": 83, "task": "Build issue #83: x.", "started": 0}}
    _tick_env(tmp_path, monkeypatch, started)
    seen = []
    monkeypatch.setattr(dispatch, "update_hub", lambda s, live: seen.append(live))
    dispatch.tick(False, {})
    assert seen == [started]  # not the (empty) locks swept at the start of the tick


def test_a_failed_hub_refresh_keeps_the_last_good_facts_in_status(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "WORKTREES", tmp_path / "wt")
    (tmp_path / "wt" / ".locks").mkdir(parents=True)
    dispatch.write_status({"needs_owner": 2, "last_verdict": {"variant": 1}, "hub": "/h.html", "prs": []})
    dispatch.write_status({"hub_error": "RuntimeError: offline", "prs": []})
    s = json.loads((tmp_path / "status.json").read_text())
    assert (s["needs_owner"], s["hub"], s["hub_error"]) == (2, "/h.html", "RuntimeError: offline")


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


def test_dropdown_flags_a_failed_hub_refresh():
    assert "Research hub not refreshed: boom" in plugin.render(plugin_status(hub_error="boom"))


def test_embedded_script_is_valid_javascript_and_shows_banner_when_stale():
    import re, shutil, subprocess
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node not installed")
    html, _ = page({})
    js = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    prog = (
        "var els={stale:{hidden:true},ago:{}};var document={getElementById:function(i){return els[i]}};"
        "var Date0=Date;Date={parse:Date0.parse,now:function(){return Date0.parse('2026-12-06T12:20:00+00:00')}};"
        "var setInterval=function(){};" + js + ";if(els.stale.hidden||els.ago.textContent!=='20m')throw new Error('banner not shown')"
    )
    r = subprocess.run([node, "-e", prog], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
