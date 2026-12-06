"""Self-contained HTML page rendered only from the JSON report (PRODUCT.md "UI").

No external requests: styles, script and the two result charts (cumulative R, R distribution) are inline.
No price charts. Every value comes from the report dict; nothing is recomputed except chart geometry.
"""

from html import escape

CSS = """body{font:14px system-ui,sans-serif;margin:24px;color:#1a1a1a;max-width:1100px}
h1{font-size:20px}h2{font-size:16px;margin-top:28px}.cards{display:flex;gap:16px;flex-wrap:wrap}
.card{border:1px solid #ccc;border-radius:6px;padding:12px;min-width:250px}.card h3{margin:0 0 8px;font-size:15px}
.card dl{margin:0;display:grid;grid-template-columns:auto 1fr;gap:2px 10px}.card dt{color:#555}.card dd{margin:0}
.warn{background:#fff3cd;border:1px solid #d39e00;padding:2px 6px;border-radius:4px;font-weight:600;display:inline-block}
.ok{color:#146c2e;font-weight:600}table{border-collapse:collapse;width:100%;margin:6px 0}
th,td{border-bottom:1px solid #ddd;padding:3px 6px;text-align:left}th{background:#f4f4f4}
input.filter{margin:4px 0;padding:3px 6px;width:240px}svg{border:1px solid #ddd;max-width:100%}
.long{color:#0b6b9c}.short{color:#a8460f}.note{color:#555}"""

JS = """document.querySelectorAll('input.filter').forEach(function(i){i.addEventListener('input',function(){
var q=i.value.toLowerCase();i.nextElementSibling.querySelectorAll('tbody tr').forEach(function(r){
r.style.display=r.textContent.toLowerCase().indexOf(q)<0?'none':''})})})"""

DIRS = ("long", "short")
COLOR = {"long": "#0b6b9c", "short": "#a8460f"}


def _e(v) -> str:
    return escape(str(v))


def _fmt(v, pct=False) -> str:
    if v is None:
        return "n/a"
    return f"{100 * v:.1f}%" if pct else f"{v:.2f}"


def _val(m: dict, k: str, pct=False) -> str:
    ci = m.get(f"{k}_ci")
    s = _fmt(m[k], pct)
    return f"{s} [{_fmt(ci[0], pct)}, {_fmt(ci[1], pct)}]" if ci and m[k] is not None else s


def _cards(run: dict, min_trades: int) -> str:
    out = ['<div class="cards">']
    for d in DIRS:
        m = run[d]
        flag = (f'<span class="warn">Insufficient sample: {m["trades"]} of {min_trades} trades, no verdict</span>'
                if m["sample"] == "Insufficient sample" else f'<span class="ok">{_e(m["sample"])}</span>')
        rows = [("Trades", f'{m["trades"]} in {m.get("sessions", m["trades"])} sessions'), ("Expectancy (R)", _val(m, "expectancy_r")),
                ("Win rate", _val(m, "win_rate", True)), ("Reward-to-risk", _val(m, "reward_to_risk")),
                ("Max drawdown (R)", _val(m, "max_drawdown_r")), ("Interval result", m["verdict"] or "none (no strategy verdict)")]
        dl = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows)
        out.append(f'<div class="card" data-direction="{d}"><h3 class="{d}">{d.capitalize()}</h3>{flag}<dl>{dl}</dl></div>')
    out.append("</div>")
    return "".join(out)


def _table(title: str, headers: list[str], rows: list[list], empty: str = "None.") -> str:
    head = f"<h3>{_e(title)} ({len(rows)})</h3>"
    if not rows:
        return head + f'<p class="note">{_e(empty)}</p>'
    th = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return (head + f'<input class="filter" type="search" placeholder="Filter {_e(title.lower())}" '
            f'aria-label="Filter {_e(title)}"><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>')


def _cum_chart(run: dict) -> str:
    w, h, pad = 520, 220, 34
    series = {}
    for d in DIRS:
        cum, pts = 0.0, [0.0]
        for t in run["trade_rows"]:
            if t["direction"] == d:
                cum += t["net_r"]
                pts.append(cum)
        series[d] = pts
    allv = [v for p in series.values() for v in p]
    lo, hi = min(allv), max(allv)
    span = (hi - lo) or 1.0
    n = max(len(p) for p in series.values()) - 1 or 1
    X = lambda i: pad + (w - 2 * pad) * i / n
    Y = lambda v: h - pad - (h - 2 * pad) * (v - lo) / span
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Cumulative R by trade">',
             f'<line x1="{pad}" y1="{Y(0):.1f}" x2="{w - pad}" y2="{Y(0):.1f}" stroke="#999" stroke-dasharray="3"/>',
             f'<text x="2" y="{Y(hi):.1f}" font-size="10">{hi:.1f}R</text>',
             f'<text x="2" y="{Y(lo):.1f}" font-size="10">{lo:.1f}R</text>']
    for d, p in series.items():
        pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(p))
        parts.append(f'<polyline fill="none" stroke="{COLOR[d]}" stroke-width="2" points="{pts}"><title>{d}</title></polyline>')
    parts.append(f'<text x="{pad}" y="{h - 8}" font-size="10">trade number; <tspan fill="{COLOR["long"]}">long</tspan> '
                 f'<tspan fill="{COLOR["short"]}">short</tspan></text></svg>')
    return "".join(parts)


def _hist_chart(run: dict) -> str:
    w, h, pad = 520, 220, 34
    vals = {d: [t["net_r"] for t in run["trade_rows"] if t["direction"] == d] for d in DIRS}
    allv = [v for x in vals.values() for v in x]
    if not allv:
        return '<p class="note">No trades.</p>'
    lo, hi = min(allv), max(allv)
    bins = 12
    step = ((hi - lo) / bins) or 1.0
    counts = {d: [0] * bins for d in DIRS}
    for d, x in vals.items():
        for v in x:
            counts[d][min(bins - 1, int((v - lo) / step))] += 1
    top = max(max(c) for c in counts.values()) or 1
    bw = (w - 2 * pad) / bins
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Distribution of net R">']
    for d, off in zip(DIRS, (0, 0.5)):
        for i, c in enumerate(counts[d]):
            bh = (h - 2 * pad) * c / top
            parts.append(f'<rect x="{pad + bw * (i + off):.1f}" y="{h - pad - bh:.1f}" width="{bw / 2:.1f}" '
                         f'height="{bh:.1f}" fill="{COLOR[d]}"><title>{d}: {c} trades from '
                         f'{lo + step * i:.2f}R</title></rect>')
    parts.append(f'<text x="{pad}" y="{h - 8}" font-size="10">net R per trade, {lo:.1f} to {hi:.1f}; '
                 f'<tspan fill="{COLOR["long"]}">long</tspan> <tspan fill="{COLOR["short"]}">short</tspan></text></svg>')
    return "".join(parts)


def _run(rep: dict, key: str, title: str) -> str:
    run = rep[key]
    c = run["counts"]
    trades = [[t["session"], t["direction"], t["entry_time"], t["entry_price"], t["stop"], t["target"], t["shares"],
               t["exit_time"], t["exit_price"], t["exit_reason"], f'{t["net_r"]:.2f}', "yes" if t["ambiguous"] else "no"]
              for t in run["trade_rows"]]
    th = ["session", "direction", "entry bar start", "entry price", "stop", "target", "shares", "exit bar start",
          "exit price", "exit reason", "net R", "ambiguous"]
    amb = [[t["session"], t["direction"], t["entry_time"], t["exit_time"], t["exit_reason"], t["net_r"]]
           for t in run["ambiguous_bars"]]
    return "".join([
        f'<section id="{key}"><h2>{_e(title)}: slippage ${_e(run["slippage_per_share"])}/share per side</h2>',
        _cards(run, rep["min_trades"]),
        f'<p class="note">Interval result is the 95% interval on expectancy only; a strategy verdict needs the 10-stock pool. Times are bar starts; a time exit fills at the bar close.</p>'
        f'<p class="note">Skipped days {c["skipped_days"]}, skipped signals {c["skipped_signals"]}, '
        f'ambiguous bars {c["ambiguous_bars"]}, gaps {c["gaps"]}.</p>',
        "<h3>Cumulative R</h3>", _cum_chart(run), "<h3>R distribution</h3>", _hist_chart(run),
        _table("Trades", th, trades),
        _table("Skipped signals", ["session", "direction", "reason"],
               [[s["session"], s["direction"], s["reason"]] for s in run["skipped_signals"]]),
        _table("Skipped days", ["session", "reason"], [[s["session"], s["reason"]] for s in run["skipped_days"]]),
        _table("Ambiguous bars", ["session", "direction", "entry bar start", "exit bar start", "exit reason", "net R"], amb),
        _table("Gaps", ["session", "direction", "stage", "breakout", "missing bar", "reason"],
               [[g["session"], g["direction"], g["stage"], g["breakout"], g["missing"], g["reason"]]
                for g in run["gaps"]]),
        "</section>"])


def _f(v) -> str:
    return "n/a" if v is None else f"{v:.3f}"


def pool_section(pool: dict) -> str:
    """Pooled verdict per direction with per-stock rows beside it; values come from the JSON."""
    parts = ['<section id="pool"><h2>Pool verdict</h2>',
             f'<p class="note">Pool: {_e(", ".join(pool["symbols"]))}. {_e(pool["survivorship_note"])}</p>']
    if pool["single_note"]:
        parts.append(f'<p><span class="warn">{_e(pool["single_note"].capitalize())}</span></p>')
    for d in DIRS:
        v = pool[d]
        c = v["ambiguous_check"]
        cls = "ok" if v["decision"] == "Edge" else "warn" if v["decision"] != "No edge" else ""
        parts.append(f'<div class="card" data-direction="{d}"><h3 class="{d}">{d.capitalize()}: '
                     f'<span class="{cls}">{_e(v["decision"])}</span></h3><p>{_e(v["reason"])}. Trades {v["trades"]} in {v["sessions"]} sessions, '
                     f'average net R {_f(v["average_r"])} (95% session-bootstrap CI lower bound {_f(v["ci_low"])}), at $0.02/share '
                     f'{_f(v["sensitivity_average_r"])}. Gap days {v["gap_days"]} of {v["direction_days"]}.</p>'
                     f'<p>Ambiguous-bar check: {_e(c["note"])}.</p></div>')
        parts.append(_table(f"{d.capitalize()} per stock", ["stock", "trades", "average net R", "average net R at $0.02",
                                                             "gap days"],
                            [[s["symbol"], s["trades"], _f(s["average_r"]), _f(s["sensitivity_average_r"]),
                              f'{s["gap_days"]} of {s["direction_days"]}'] for s in v["per_stock"]]))
    parts.append("</section>")
    return "".join(parts)


def render_pool_html(rep: dict) -> str:
    n = rep["variants_tried"]
    body = (f'<h1>Pool verdict, variant #{rep["variant"]}, {_e(rep["period"])} period</h1>'
            f'<p><strong>{n} variant{"s" if n != 1 else ""} tried.</strong></p>' + pool_section(rep["pool"]))
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Pool verdict</title>'
            f'<style>{CSS}</style></head><body>{body}<script>{JS}</script></body></html>\n')


def render_html(rep: dict) -> str:
    b = rep["bootstrap"]
    n = rep["variants_tried"]
    head = (f'<h1>{_e(rep["symbol"])} report, variant #{rep["variant"]}, {_e(rep["period"])} period</h1>'
            f'<p><strong>{n} variant{"s" if n != 1 else ""} tried.</strong> {rep["sessions"]} sessions. '
            f'Net R after commission and slippage. Intervals: {int(b["confidence"] * 100)}% bootstrap, '
            f'{b["resamples"]:,} resamples, seed {b["seed"]}. A direction with fewer than {rep["min_trades"]} '
            f'trades is an Insufficient sample: no verdict.</p>')
    body = head + (pool_section(rep["pool"]) if "pool" in rep else "") + _run(rep, "baseline", "Baseline") + _run(rep, "sensitivity", "Sensitivity")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_e(rep["symbol"])} report</title>'
            f'<style>{CSS}</style></head><body>{body}<script>{JS}</script></body></html>\n')
