"""Local macOS notifications for the owner: a new "Needs you" item or a new pool report on main.

Local only: no GitHub notifications, no email, no accounts. Each item is announced once; what was announced is
remembered in a state file across ticks and restarts. The first run (no state file) announces nothing old.
Pure functions plus an injectable `send`, so tests need no macOS.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path


def announcements(items, rows, hub_url):
    """{key: (title, message, url, group)} for everything announceable now. items: hub needs-you dicts; rows: hub report rows."""
    out = {}
    for i in items:
        what = "ready to merge" if i["label"] == "merge-ready" else "needs you"
        key = f"{i['label']}:{i['kind']}#{i['number']}"
        out[key] = ("Needs you" if i["label"] == "needs-owner" else "Ready to merge",
                    f"{i['kind']} #{i['number']} {what}: {i['title']}", i["url"], key)
    for r in rows:
        if "error" in r:
            continue  # unreadable now; announced once it can be read
        period = "held-out" if r["held_out"] else "development"
        out[f"report:{r['path']}"] = (
            "Research verdict",
            f"Verdict: variant #{r['variant']} ({period}), long {r['long']['verdict'].lower()} / "
            f"short {r['short']['verdict'].lower()}", hub_url, f"report:{r['path']}")
    return out


def send(title, message, url, group=None):
    """Post one notification; clicking opens `url` when terminal-notifier is installed. Returns True on success."""
    tn = shutil.which("terminal-notifier") or ("/opt/homebrew/bin/terminal-notifier"
                                               if os.access("/opt/homebrew/bin/terminal-notifier", os.X_OK) else None)
    group = group or url
    if tn:
        cmd = [tn, "-title", title, "-message", message, "-open", url, "-group", group]
    else:  # no click target without terminal-notifier
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        cmd = ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"']
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exited {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")
    return True


def notify_new(state_path, items, rows, hub_url, send=send):
    """Announce what is new since the last call; returns the messages sent. First call ever: record, announce nothing."""
    state_path = Path(state_path)
    now = announcements(items, rows, hub_url)
    try:
        seen = set(json.loads(state_path.read_text())["announced"])
    except (OSError, ValueError, KeyError, TypeError):
        seen = None
    sent, errors = [], []
    if seen is None:
        keep = set(now)  # install baseline: nothing old is announced
    else:
        keep = set(seen)  # never forgotten: an item is announced once, even if it is hidden for a tick
        for k, (title, msg, url, group) in now.items():
            if k in seen:
                continue
            try:
                ok = send(title, msg, url, group)
                err = None if ok else "send returned failure"
            except Exception as e:
                ok, err = False, f"{type(e).__name__}: {e}"
            if ok:
                keep.add(k)
                sent.append(msg)
            else:  # retried next tick, and reported
                errors.append(err)
    tmp = state_path.with_name(state_path.name + ".tmp")
    tmp.write_text(json.dumps({"announced": sorted(keep)}))
    os.replace(tmp, state_path)
    if errors:
        raise RuntimeError(f"{len(errors)} notification(s) not delivered: {errors[0]}")
    return sent
