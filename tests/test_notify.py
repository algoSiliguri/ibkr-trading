"""Local macOS notifications: once per item, nothing old on first run, nothing in dry-run."""

import json
from pathlib import Path

import pytest

import scripts.dispatch as dispatch
from scripts import notify
from tests.test_hub import an_open_item, direction, fake_git, report

HUB = "file:///logs/hub.html"


def item(n, label="needs-owner", kind="Issue", title="merge gate fix"):
    return {"number": n, "title": title, "url": f"https://x/{n}", "label": label, "kind": kind}


def row(path="docs/reports/a.json", variant=1, held_out=False):
    return {"path": path, "variant": variant, "held_out": held_out,
            "long": {"verdict": "No edge"}, "short": {"verdict": "No edge"}}


class Sink:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def __call__(self, title, msg, url, group=None):
        self.calls.append((title, msg, url))
        self.groups = getattr(self, "groups", []) + [group]
        return self.ok


def test_first_run_announces_nothing_old_then_a_new_item_notifies_once(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    assert notify.notify_new(st, [item(1)], [row()], HUB, sink) == [] and sink.calls == []
    notify.notify_new(st, [item(1), item(59, kind="PR")], [row()], HUB, sink)
    assert sink.calls == [("Needs you", "PR #59 needs you: merge gate fix", "https://x/59")]


def test_the_same_item_next_tick_and_after_restart_is_silent(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [item(2)], [], HUB, sink)
    assert len(sink.calls) == 1
    notify.notify_new(st, [item(2)], [], HUB, sink)  # next tick
    fresh = Sink()
    notify.notify_new(st, [item(2)], [], HUB, fresh)  # "restart": fresh process, same state file
    assert len(sink.calls) == 1 and fresh.calls == []


def test_a_new_report_says_the_verdict_in_plain_words_and_opens_the_hub(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [], [row()], HUB, sink)
    assert sink.calls == [("Research verdict", "Verdict: variant #1 (development), long no edge / short no edge", HUB)]


def test_merge_ready_is_announced_and_unreadable_reports_are_not(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [item(3, "merge-ready", "PR", "hub")], [{"path": "x.json", "error": "bad"}], HUB, sink)
    assert [c[0] for c in sink.calls] == ["Ready to merge"]


def test_a_failed_send_is_retried_next_tick(tmp_path):
    st = tmp_path / "n.json"
    notify.notify_new(st, [], [], HUB, Sink())
    with pytest.raises(RuntimeError, match="not delivered"):  # reported, not silent
        notify.notify_new(st, [item(4)], [], HUB, Sink(ok=False))
    sink = Sink()
    notify.notify_new(st, [item(4)], [], HUB, sink)
    assert len(sink.calls) == 1


def test_an_item_hidden_for_a_tick_is_not_announced_again(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [item(5)], [], HUB, sink)
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [item(5)], [], HUB, sink)
    assert len(sink.calls) == 1


def test_two_reports_in_one_tick_get_separate_notifications(tmp_path):
    st, sink = tmp_path / "n.json", Sink()
    notify.notify_new(st, [], [], HUB, sink)
    notify.notify_new(st, [], [row(), row("docs/reports/b.json", 2)], HUB, sink)
    assert len(set(sink.groups)) == 2  # same click target, distinct groups: neither replaces the other


def test_a_relative_logs_dir_still_notifies(tmp_path, monkeypatch):
    sink = Sink()
    _hub_env(tmp_path, monkeypatch, sink)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dispatch, "LOGS", Path("logs"))
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(dispatch, "git", fake_git({}))
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", [])
    dispatch.update_hub({}, {})
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", [an_open_item(1, "needs-owner")])
    dispatch.update_hub({}, {})
    assert len(sink.calls) == 1


def _hub_env(tmp_path, monkeypatch, sink):
    monkeypatch.setattr(dispatch, "LOGS", tmp_path)
    monkeypatch.setattr(dispatch, "CHECKOUT", tmp_path)
    monkeypatch.setattr(dispatch.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(dispatch.notify, "send", sink)


def test_the_dispatcher_tick_notifies_new_items_through_the_hub_refresh(tmp_path, monkeypatch):
    sink = Sink()
    _hub_env(tmp_path, monkeypatch, sink)
    monkeypatch.setattr(dispatch, "git", fake_git({"docs/reports/a.json": report()}))
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", [an_open_item(1, "needs-owner")])
    dispatch.update_hub({}, {})
    assert sink.calls == []  # first run after install
    monkeypatch.setattr(dispatch, "git", fake_git({"docs/reports/a.json": report(), "docs/reports/b.json": report(variant=2)}))
    monkeypatch.setattr(dispatch, "OPEN_ITEMS", [an_open_item(1, "needs-owner"), an_open_item(2, "merge-ready", pr=True)])
    dispatch.update_hub({}, {})
    assert sorted(c[0] for c in sink.calls) == ["Ready to merge", "Research verdict"]
    dispatch.update_hub({}, {})
    assert len(sink.calls) == 2
    assert json.loads((tmp_path / "notified.json").read_text())["announced"]


def test_dry_run_notifies_nothing_and_writes_no_state(tmp_path, monkeypatch):
    sink = Sink()
    _hub_env(tmp_path, monkeypatch, sink)
    monkeypatch.setattr(dispatch, "sweep_locks", lambda n, d: {})
    monkeypatch.setattr(dispatch, "read_open_issues", lambda: [])
    monkeypatch.setattr(dispatch, "read_github", lambda live: ([], []))
    monkeypatch.setattr(dispatch, "gateway_ok", lambda *a: False)
    monkeypatch.setattr(dispatch, "read_token", lambda: None)
    monkeypatch.setattr(dispatch, "halt_reason", lambda *a: None)
    monkeypatch.setattr(dispatch, "update_hub", lambda *a: sink("t", "m", "u"))
    dispatch.tick(True, {})
    assert sink.calls == [] and not (tmp_path / "notified.json").exists()
