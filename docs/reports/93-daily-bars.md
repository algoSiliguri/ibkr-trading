# Daily bars for S&P 500 members (#93)

Sessions 2019-01-02 to 2026-12-04 (1993); bars requested from 2018-01-01. Servable symbols with member-days: 582; member-days: 944,631.

- TRADES: 3,971 member-days without a bar = 0.420%.
- ADJUSTED_LAST: 4,280 member-days without a bar = 0.453%.
- Missing either series (the strategy needs both): 4,280 member-days = 0.453% (within the 1% limit).
- Caveat: IBKR documents its TRADES daily bars as split-adjusted, so "actual" prices are as of the fetch date; splits are not undone here.
- This run: 1161 requests, 193.7 minutes.
- 16,408 bars IBKR returned outside the requested range were not stored (581 symbols; the request span is rounded up to whole years).

Failed this run (1; rerun resumes):
- SBNY: ArrowInvalid: Rescaling Decimal value would cause data loss

Missing member-days per symbol (TRADES / ADJUSTED_LAST), symbols with any gap:

| Symbol | Member-days | TRADES missing | ADJUSTED_LAST missing |
|---|---|---|---|
| AMCR | 1,885 | 2 | 2 |
| COO | 1,993 | 1191 | 1191 |
| EXPD | 1,993 | 1 | 1 |
| FISV | 1,993 | 1 | 1 |
| FITB | 1,993 | 1 | 1 |
| GM | 1,993 | 1 | 1 |
| HLT | 1,993 | 1 | 1 |
| LUMN | 1,060 | 3 | 3 |
| ODFL | 1,757 | 1109 | 1109 |
| SBNY | 309 | 0 | 309 |
| SKYD | 1,993 | 1659 | 1659 |
| SLG | 558 | 1 | 1 |
| VMRK | 1,993 | 1 | 1 |
