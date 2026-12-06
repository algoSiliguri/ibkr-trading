#!/usr/bin/python3
"""SwiftBar plugin: is it safe to close the laptop? Reads the dispatcher's local files only; never calls GitHub or IBKR."""

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

LOGS = Path(os.environ.get("IBKR_DISPATCH_LOGS", Path.home() / "Library" / "Logs" / "ibkr-dispatcher"))
STALE_S = 10 * 60
TAIL_BYTES = 65536


def process_start(pid):
    return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or None


def tail_events(log, nbytes=TAIL_BYTES):
    """Parsed stream-json events from the end of the run log (a cut first line is skipped)."""
    try:
        with open(log, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - nbytes))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def phase_of(events):
    """reading / editing / pytest / codex review / git-gh / thinking, from the last tool call in the log tail."""
    for e in reversed(events):
        for block in reversed((e.get("message") or {}).get("content") or []) if e.get("type") == "assistant" else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name, cmd = block.get("name", ""), (block.get("input") or {}).get("command", "")
            if name in ("Read", "Grep", "Glob"):
                return "reading"
            if name in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
                return "editing"
            if name == "Bash":
                if "codex review" in cmd:
                    return "codex review"
                if "pytest" in cmd:
                    return "pytest"
                if "git " in cmd or "gh " in cmd or cmd.startswith(("git", "gh")):
                    return "git-gh"
            return "thinking"
    return "thinking"


def active(run, alive=process_start):
    """Alive only if the same process (pid + start time) still runs and the log has no final `result` event."""
    started = alive(run["pid"])
    if not started or started != run["lstart"]:
        return False
    return not any(e.get("type") == "result" for e in tail_events(run["log"]))


def minutes(seconds):
    m = int(seconds // 60)
    return f"{m}m" if m < 60 else f"{m // 60}h{m % 60:02d}m"


def ago(seconds):
    return f"{int(seconds)}s ago" if seconds < 90 else f"{minutes(seconds)} ago"


def run_line(run, now):
    task = "fix" if run["task"].startswith("Fix") else "build"
    try:
        idle = now - os.path.getmtime(run["log"])
    except OSError:
        idle = now - run["started"]
    return f"● #{run['issue']} {task} · {minutes(now - run['started'])} · {phase_of(tail_events(run['log']))} · {ago(max(idle, 0))}"


def render(status, now=None, alive=process_start):
    """SwiftBar text: title line, `---`, dropdown lines."""
    now = time.time() if now is None else now
    if status is None:
        return "⚠ no status\n---\nstatus.json not found: is the dispatcher installed?"
    runs = [r for r in status.get("runs", []) if active(r, alive)]
    flags = []
    age = now - datetime.fromisoformat(status["updated_at"]).timestamp()
    if age > STALE_S:
        flags.append("⚠ stale")
    if status.get("error"):
        flags.append("⚠ error")
    title = " ".join(flags + [" ".join(run_line(r, now) for r in runs) or "○ idle"]) if runs else " ".join(flags) or "○ idle"
    owner = status.get("needs_owner") or 0
    if owner:
        title = f"⚑ {owner} {title}"
    lines = [title, "---"]
    if age > STALE_S:
        lines.append(f"Dispatcher last ticked {minutes(age)} ago | color=red")
    if status.get("error"):
        lines.append(f"Error: {status['error']} | color=red")
    if status.get("halt"):
        lines.append(f"{status['halt']} | color=red")
    if age > STALE_S:
        lines.append("Unknown whether it is safe to close the laptop" if not runs else "A run is live: closing the lid would stop it")
    else:
        lines.append("Safe to close the laptop" if not runs else "A run is live: closing the lid would stop it")
    lines.append(f"Gateway: {'up' if status.get('gateway') else 'down'}")
    lines.append("---")
    for p in status.get("prs", []):
        lines.append(f"PR #{p['number']} (#{p['issue']}) · {stage(p)} | href={p['url']}")
    if not status.get("prs"):
        lines.append("No open agent PRs")
    if status.get("hub_error"):
        lines.append(f"Research hub not refreshed: {status['hub_error']} | color=red")
    last = status.get("last_verdict")
    if last:
        lines.append(f"Last verdict: variant {last['variant']}{' (held-out)' if last.get('held_out') else ''}"
                     f" — {last['long']} / {last['short']}")
    if status.get("hub"):
        lines.append(f"Open research hub | href=file://{quote(status['hub'])}")
    return "\n".join(lines)


def stage(p):
    if p.get("needs_owner"):
        return "needs owner"
    if p.get("conflict"):
        return "conflicts with main"
    if p.get("merge_ready"):
        return "merge-ready"
    return f"CI {p['ci']} · Codex {p['codex']} · fix round {p['rounds']}"


def main():
    try:
        status = json.loads((LOGS / "status.json").read_text())
    except (OSError, ValueError):
        status = None
    print(render(status))


if __name__ == "__main__":
    main()
