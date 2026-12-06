"""Extract the two tables of Wikipedia's "List of S&P 500 companies" from a saved HTML page into CSVs.

    uv run python -m membership.extract CONSTITUENTS.html CONSTITUENTS_URL CHANGES.html CHANGES_URL RETRIEVED_DATE

Writes membership/source/constituents.csv (table on "List of S&P 500 companies") and
membership/source/changes.csv (table on "Historical components of the S&P 500", where Wikipedia now keeps the
dated change list), each led by '#' comment lines giving the source revision and retrieval date.
The committed CSVs are the build input; the pages themselves are not kept.
"""

import csv
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

OUT = Path(__file__).parent / "source"


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._stack: list[dict] = []
        self._cell: list[str] | None = None
        self._row: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            t = {"id": a.get("id", ""), "classes": a.get("class", ""), "rows": []}
            self._stack.append(t)
            self.tables.append(t)
        elif not self._stack:
            return
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag in ("sup", "style") and self._cell is not None:
            self._skip += 1  # footnote markers like [12]
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if not self._stack:
            return
        if tag in ("sup", "style") and self._cell is not None and self._skip:
            self._skip -= 1
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._stack[-1]["rows"].append(self._row)
            self._row = None
        elif tag == "table":
            self._stack.pop()

    def handle_data(self, data):
        if self._cell is not None and not self._skip:
            self._cell.append(data)


def tables(html: str) -> dict[str, list[list[str]]]:
    p = _Tables()
    p.feed(html)
    return {t["id"]: t["rows"] for t in p.tables if t["id"] in ("constituents", "changes")}


def main(cons_page: Path, cons_url: str, changes_page: Path, changes_url: str, retrieved: str) -> None:
    OUT.mkdir(exist_ok=True)
    for name, page, url in (("constituents", cons_page, cons_url), ("changes", changes_page, changes_url)):
        rows = tables(page.read_text())[name]
        with open(OUT / f"{name}.csv", "w", newline="") as f:
            f.write(f"# Source: {url}\n# Retrieved: {retrieved}\n")
            csv.writer(f, lineterminator="\n").writerows(rows)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), sys.argv[4], sys.argv[5])
