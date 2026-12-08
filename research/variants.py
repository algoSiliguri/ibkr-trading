"""Variant registry and held-out lock (ADR 0002).

The registry (variants.toml) is append-only and committed; a variant must be declared there, with a
hypothesis, before it runs. The held-out period is the last 6 calendar months before the latest stored
session; a held-out run needs an explicit flag and is allowed once per variant, recorded in
heldout_runs.toml.
"""

import subprocess
import tomllib
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from barstore.bars import Bar
from barstore.report import ET, _schedule

REGISTRY_FILE = Path(__file__).with_name("variants.toml")
HELDOUT_FILE = Path(__file__).with_name("heldout_runs.toml")
HELDOUT_MONTHS = 6
_DECIMALS = ("tolerance", "risk_per_trade", "commission_per_share", "commission_min", "slippage_per_share")


@dataclass(frozen=True)
class Variant:
    id: int
    hypothesis: str
    risk_per_trade: Decimal
    commission_per_share: Decimal
    commission_min: Decimal
    slippage_per_share: Decimal
    tolerance: Decimal | None = None  # strategy #1 only: retest tolerance
    strategy: int = 1  # entries written before the field existed are strategy #1


def _entries(text: str) -> list[dict]:
    return tomllib.loads(text).get("variant", [])


def load_registry(path: Path = REGISTRY_FILE) -> dict[int, Variant]:
    out = {}
    for e in _entries(path.read_text()):
        h = e.get("hypothesis")
        if not isinstance(h, str) or not h.strip() or "\n" in h.strip():
            raise SystemExit(f"REFUSED: variant {e.get('id')} in {path.name} has no one-line hypothesis")
        if e["id"] in out:
            raise SystemExit(f"REFUSED: variant {e['id']} is declared twice in {path.name}")
        out[e["id"]] = Variant(**{**e, **{k: Decimal(e[k]) for k in _DECIMALS if k in e}})
    return out


def get_variant(variant_id: int, path: Path = REGISTRY_FILE) -> Variant:
    reg = load_registry(path)
    if variant_id not in reg:
        raise SystemExit(f"REFUSED: variant {variant_id} is not declared in {path.name}; "
                         "declare it with a hypothesis and commit it before running")
    return reg[variant_id]


def variants_tried(strategy: int = 1, path: Path = REGISTRY_FILE) -> int:
    return sum(v.strategy == strategy for v in load_registry(path).values())


def require_committed(path: Path = REGISTRY_FILE) -> None:
    """Refuse to run unless the registry file is exactly as committed (ADR 0002: declare, commit, then run)."""
    r = subprocess.run(["git", "status", "--porcelain", "--", path.name], capture_output=True, text=True, cwd=path.parent)
    if r.returncode != 0 or r.stdout.strip():
        raise SystemExit(f"REFUSED: {path.name} has uncommitted changes (or git failed); "
                         "commit the variant declaration before running it")


def registry_violations(main_text: str, current_text: str) -> list[str]:
    """Entries of main's registry that are missing or changed in the current one. Additions are fine."""
    now = {e.get("id"): e for e in _entries(current_text)}
    return [f"variant {e['id']} {'removed' if e['id'] not in now else 'changed'}"
            for e in _entries(main_text) if now.get(e["id"]) != e]


def registry_at_main(path: Path = REGISTRY_FILE) -> str | None:
    """The registry as committed on main (origin/main first), or None if there is no such ref."""
    for ref in ("origin/main", "main"):
        r = subprocess.run(["git", "show", f"{ref}:research/{path.name}"], capture_output=True, text=True,
                           cwd=path.parent)
        if r.returncode == 0:
            return r.stdout
    return None


def heldout_start(bars: list[Bar]) -> date | None:
    """First day of the held-out period: 6 calendar months before the latest stored session."""
    if not bars:
        return None
    days = {b.date.astimezone(ET).date() for b in bars}
    sessions = [d for d in sorted(days) if d in _schedule(d, d)]  # a stray weekend or holiday bar is no anchor
    if not sessions:
        return None
    return months_before(sessions[-1], HELDOUT_MONTHS)


def months_before(last: date, months: int) -> date:
    """The same day `months` calendar months earlier (the month's last day if it has none such)."""
    y, m = divmod(last.year * 12 + last.month - 1 - months, 12)
    first, nxt = date(y, m + 1, 1), date(y + (m == 11), (m + 1) % 12 + 1, 1)
    return first.replace(day=min(last.day, (nxt - first).days))


def split_bars(bars: list[Bar], held_out: bool) -> list[Bar]:
    """Bars of the held-out period (`held_out`) or of everything before it."""
    start = heldout_start(bars)
    if start is None:
        return []
    return [b for b in bars if (b.date.astimezone(ET).date() >= start) == held_out]


def heldout_runs(path: Path = HELDOUT_FILE) -> dict[int, str]:
    """Variant id -> the symbol it was run on."""
    return {e["variant"]: e["symbol"] for e in tomllib.loads(path.read_text()).get("run", [])}


def refuse_if_run(variant_id: int, path: Path = HELDOUT_FILE) -> None:
    done = heldout_runs(path)
    if variant_id in done:
        raise SystemExit(f"REFUSED: variant {variant_id} already had its held-out run (on {done[variant_id]}, "
                         f"recorded in {path.name}); the period is no longer held out")


def record_heldout_run(variant_id: int, symbol: str, start: date, now: datetime, path: Path = HELDOUT_FILE) -> None:
    refuse_if_run(variant_id, path)
    with path.open("a") as f:
        f.write(f'\n[[run]]\nvariant = {variant_id}\nsymbol = "{symbol}"\nheld_out_from = {start}\n'
                f'run_at = "{now.isoformat()}"\n')


if __name__ == "__main__":  # `python -m research.variants`: check the registry against main
    main_text = registry_at_main()
    bad = registry_violations(main_text, REGISTRY_FILE.read_text()) if main_text else []
    load_registry()
    raise SystemExit("\n".join(bad) or 0)
