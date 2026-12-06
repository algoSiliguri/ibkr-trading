"""Research hub: one static, self-contained HTML page the dispatcher rebuilds every tick. No server, no dependencies.

Sections: Needs you, Strategies tested (pool reports on main), Running now. A report that cannot be read is listed as
such, never skipped. Pure functions over plain data, so tests need no GitHub and no git.
"""

import html
import json
import subprocess
from datetime import datetime, timezone

STALE_S = 10 * 60
REPORTS_DIR = "docs/reports/"
CSS = ("body{font:15px/1.5 -apple-system,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}"
       "table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ddd;padding:.3rem .5rem;text-align:left}"
       ".stale{background:#fde8e8;border:1px solid #c33;padding:.5rem;border-radius:4px}.bad{color:#b00}.muted{color:#666}")


def age_text(seconds) -> str:
    m = int(max(seconds, 0) // 60)
    if m < 60:
        return f"{m}m"
    if m < 60 * 48:
        return f"{m // 60}h"
    return f"{m // 1440}d"


def parse_report(path, text, date, blob_base):
    """One report row, or {'path', 'error'} when the file is not a readable pool report."""
    try:
        d = json.loads(text)
        if d.get("kind") != "pool":
            return {"path": path, "error": f"not a pool report (kind={d.get('kind')!r})"}
        row = {"path": path, "variant": d["variant"], "period": d["period"], "date": date,
               "held_out": d["period"] != "development", "url": blob_base + path.removesuffix(".json") + ".html"}
        for side in ("long", "short"):
            v = d["pool"][side]
            row[side] = {"verdict": v.get("decision") or v["verdict"], "average_r": v["average_r"],
                         "ci_low": v["ci_low"], "trades": v["trades"]}
        return row
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return {"path": path, "error": f"unreadable ({type(e).__name__}: {e})"}


def load_reports(repo, ref="origin/main", git=None, blob_base=None):
    """Pool reports under docs/reports/ on `ref`, via `git` (a callable taking args, returning stdout)."""
    blob_base = blob_base or f"https://github.com/{repo}/blob/main/"
    paths = [p for p in git("ls-tree", "-r", "--name-only", ref, "--", REPORTS_DIR).splitlines() if p.endswith(".json")]
    rows = []
    for p in sorted(paths):
        try:
            date = git("log", "-1", "--format=%cs", ref, "--", p).strip() or "unknown"
            rows.append(parse_report(p, git("show", f"{ref}:{p}"), date, blob_base))
        except Exception as e:  # git failed on this one file: list it, keep going
            rows.append({"path": p, "error": f"unreadable ({type(e).__name__}: {e})"})
    return rows


def last_verdict(rows):
    """Newest readable report: (variant, long verdict, short verdict), or None."""
    good = [r for r in rows if "error" not in r]
    if not good:
        return None
    r = max(good, key=lambda r: (r["date"], r["variant"], r["path"]))
    return {"variant": r["variant"], "long": r["long"]["verdict"], "short": r["short"]["verdict"],
            "held_out": r["held_out"]}


def _e(x):
    return html.escape(str(x))


def _dir_cells(v):
    return (f"<td>{_e(v['verdict'])}</td><td>{v['average_r']:+.3f}</td><td>{v['ci_low']:+.3f}</td><td>{v['trades']}</td>")


def render(rows, needs_owner, runs, generated_at, now):
    """The page. generated_at/now: aware datetimes. needs_owner: dicts number,title,url,kind,created_at (aware dt)."""
    age = (now - generated_at).total_seconds()
    out = [f"<!doctype html><meta charset=utf-8><title>Research hub</title><style>{CSS}</style><h1>Research hub</h1>",
           f"<p class=muted>Generated {generated_at:%Y-%m-%d %H:%M:%S %Z}</p>"]
    if age > STALE_S:
        out.append(f"<p class=stale>Stale: generated {age_text(age)} ago; the dispatcher may not be ticking.</p>")
    out.append("<h2>Needs you</h2>")
    if needs_owner:
        out.append("<table><tr><th>Item<th>Label<th>Age")
        for i in needs_owner:
            out.append(f"<tr><td><a href='{_e(i['url'])}'>{_e(i['kind'])} #{i['number']}</a> {_e(i['title'])}"
                       f"<td>{_e(i['label'])}<td>{age_text((now - i['created_at']).total_seconds())}")
        out.append("</table>")
    else:
        out.append("<p class=muted>Nothing needs you.</p>")
    out.append("<h2>Strategies tested</h2>")
    if not rows:
        out.append("<p class=muted>No pool reports on main yet.</p>")
    else:
        out.append("<table><tr><th rowspan=2>Variant<th rowspan=2>Period<th rowspan=2>Date"
                   "<th colspan=4>Long<th colspan=4>Short<th rowspan=2>Report"
                   "<tr><th>Verdict<th>Avg net R<th>CI low<th>Trades<th>Verdict<th>Avg net R<th>CI low<th>Trades")
        for r in rows:
            if "error" in r:
                out.append(f"<tr><td colspan=11 class=bad>{_e(r['path'])}: {_e(r['error'])}")
                continue
            period = _e(r["period"]) + (" · <b>held-out</b>" if r["held_out"] else "")
            out.append(f"<tr><td>{_e(r['variant'])}<td>{period}<td>{_e(r['date'])}{_dir_cells(r['long'])}"
                       f"{_dir_cells(r['short'])}<td><a href='{_e(r['url'])}'>report</a>")
        out.append("</table>")
    out.append("<h2>Running now</h2>")
    if runs:
        out.append("<ul>" + "".join(f"<li>#{r['issue']} {_e(r['task'])} · {r['minutes']} min" for r in runs) + "</ul>")
    else:
        out.append("<p>idle</p>")
    return "\n".join(out)


def build(repo, git, needs_owner, runs, now=None):
    """-> (html, last_verdict). `runs`: dicts issue, task ('build'|'fix'), minutes."""
    now = now or datetime.now(timezone.utc)
    rows = load_reports(repo, git=git)
    return render(rows, needs_owner, runs, now, now), last_verdict(rows)


def git_in(checkout):
    def run(*args):
        return subprocess.run(["git", "-C", str(checkout), *args], check=True, capture_output=True, text=True).stdout
    return run
