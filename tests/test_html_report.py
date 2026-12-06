"""HTML report: rendered only from the JSON, offline, shows JSON values and the insufficient-sample flag."""

import re

from research.html_report import render_html

ROW = {"session": "2025-03-03", "direction": "long", "entry_time": "2025-03-03T09:55:00-05:00",
       "entry_price": "101.51", "stop": "100", "target": "104.5", "shares": 66,
       "exit_time": "2025-03-03T15:55:00-05:00", "exit_price": "101.99", "exit_reason": "time",
       "ambiguous": True, "net_r": 0.3129}


def _dir(trades, sample, verdict=None):
    return {"trades": trades, "sessions": trades - 1 if trades > 1 else trades, "expectancy_r": 0.3129, "expectancy_r_ci": [-0.5, 1.25], "win_rate": 0.6,
            "win_rate_ci": [0.2, 0.9], "reward_to_risk": 1.17, "reward_to_risk_ci": [0.4, 2.5],
            "max_drawdown_r": 2.0, "max_drawdown_r_ci": [1.0, 3.5], "expectancy_ci": [-0.5, 1.25],
            "sample": sample, "verdict": verdict}


def _run(slip, long_sample="Insufficient sample"):
    short = {"trades": 0, "sessions": 0, **dict.fromkeys(("expectancy_r", "win_rate", "reward_to_risk", "max_drawdown_r"))}
    for k in ("expectancy_r", "win_rate", "reward_to_risk", "max_drawdown_r"):
        short[f"{k}_ci"] = None
    short.update(expectancy_ci=None, sample="Insufficient sample", verdict=None)
    return {"slippage_per_share": slip, "long": _dir(1 if long_sample.startswith("Ins") else 100, long_sample,
                                                      None if long_sample.startswith("Ins") else "inconclusive"),
            "short": short, "trade_rows": [ROW],
            "skipped_days": [{"session": "2025-03-04", "reason": "missing opening range bar <x>"}],
            "skipped_signals": [{"session": "2025-03-05", "direction": "short", "reason": "sized under one share"}],
            "ambiguous_bars": [ROW],
            "gaps": [{"session": "2025-03-06", "direction": "long", "breakout": "2025-03-06T09:45:00-05:00",
                      "missing": "2025-03-06T10:05:00-05:00", "reason": "bar missing", "stage": "setup"}],
            "counts": {"skipped_days": 1, "skipped_signals": 1, "ambiguous_bars": 1, "gaps": 1}}


REP = {"symbol": "AAPL", "variant": 1, "variants_tried": 3, "period": "development", "sessions": 78,
       "min_trades": 100, "bootstrap": {"resamples": 10000, "seed": 20251205, "confidence": 0.95},
       "baseline": _run("0.01"), "sensitivity": _run("0.02")}


def test_page_makes_no_external_requests():
    html = render_html(REP)
    assert not re.search(r"(?:src|href|action)\s*=", html, re.I)  # no linked resources at all
    assert not re.search(r"https?://|//cdn|@import|url\(", html, re.I)
    assert "<link" not in html and "<img" not in html and "<iframe" not in html
    assert not re.search(r"<script[^>]*\ssrc", html, re.I)


def test_values_match_the_json():
    html = render_html(REP)
    for text in ("0.31 [-0.50, 1.25]", "60.0% [20.0%, 90.0%]", "1.17 [0.40, 2.50]", "2.00 [1.00, 3.50]",
                 "3 variants tried", "<td>0.31</td>", "exit bar start", "78 sessions", "1 in 1 sessions", "$0.01/share", "$0.02/share", "101.51", "104.5", "66",
                 "2025-03-03T09:55:00-05:00", "sized under one share", "bar missing", "2025-03-06T10:05:00-05:00"):
        assert text in html, text
    assert "missing opening range bar &lt;x&gt;" in html  # escaped, not injected
    assert "<x>" not in html


def test_insufficient_sample_is_visible_on_the_cards():
    html = render_html(REP)
    cards = re.findall(r'<div class="card".*?</div>', html, re.S)
    assert len(cards) == 4 and all("Insufficient sample" in c and 'class="warn"' in c for c in cards)
    rep = {**REP, "baseline": _run("0.01", "Sufficient")}
    long_card = re.findall(r'<div class="card" data-direction="long".*?</div>', render_html(rep), re.S)[0]
    assert "Insufficient" not in long_card and "inconclusive" in long_card and "no strategy verdict" not in long_card


def test_charts_and_filterable_tables_present():
    html = render_html(REP)
    assert html.count("<svg") == 4 and "Cumulative R" in html and "R distribution" in html
    assert html.count('class="filter"') >= 8  # trades, skipped signals/days, ambiguous, gaps, per run


def test_empty_report_renders():
    empty = _run("0.01")
    empty.update(trade_rows=[], skipped_days=[], skipped_signals=[], ambiguous_bars=[], gaps=[])
    render_html({**REP, "baseline": empty, "sensitivity": empty})
