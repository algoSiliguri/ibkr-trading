"""Checks that links and path references in core docs point to real files or directories."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from zoneinfo import available_timezones

ROOT = Path(__file__).resolve().parents[1]
DOC_EXTENSIONS = (".md", ".py", ".json", ".toml", ".yaml", ".yml")
SKIP_CHARS = (" ", "*", "<", ">")
TIMEZONES = available_timezones()
FENCE_RE = re.compile(r"^```.*?^```", re.M | re.S)
MD_INLINE_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
MD_REF_DEF_RE = re.compile(r"^[ \t]*\[[^\]]+\]:[ \t]*<?([^>\s]+)>?", re.M)
BACKTICK_RE = re.compile(r"`([^`\n]+)`")


def _gitignore_patterns(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    return [line.strip().rstrip("/") for line in gi.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")]


def _is_gitignored(token: str, patterns: list[str]) -> bool:
    clean = token.strip("/")
    return any(clean == p or clean.startswith(p + "/") or fnmatch.fnmatch(clean, p) for p in patterns)


def _should_check_backtick(token: str) -> bool:
    if not token or token.startswith("-") or any(c in token for c in SKIP_CHARS):
        return False
    if "://" in token or token in TIMEZONES or token.startswith("origin/"):
        return False
    return "/" in token or token.endswith(DOC_EXTENSIONS)


def _markdown_target_exists(root: Path, doc_path: Path, target: str, patterns: list[str]) -> bool:
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return True
    clean = target.split("#", 1)[0].rstrip("/")
    if not clean or any(c in clean for c in SKIP_CHARS):
        return True
    candidate = (root / clean.lstrip("/")) if target.startswith("/") else (doc_path.parent / clean)
    try:
        rel_str = candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_str = ""
    if rel_str and _is_gitignored(rel_str, patterns):
        return True
    return candidate.exists()


def missing_references_in_doc(root: Path, doc_path: Path, text: str | None = None) -> list[str]:
    """Return missing path/link references found in markdown links and path-like backticked tokens."""
    content = FENCE_RE.sub("", doc_path.read_text() if text is None else text)
    patterns = _gitignore_patterns(root)
    missing: list[str] = []

    for target in (*MD_INLINE_LINK_RE.findall(content), *MD_REF_DEF_RE.findall(content)):
        if not _markdown_target_exists(root, doc_path, target, patterns):
            missing.append(target)

    for token in BACKTICK_RE.findall(content):
        if not _should_check_backtick(token):
            continue
        clean = token.split("#", 1)[0].rstrip("/")
        if not clean or _is_gitignored(clean, patterns):
            continue
        if not (root / clean.lstrip("/")).exists():
            missing.append(token)

    return missing


def test_core_doc_links_and_paths_exist():
    """Every markdown link and path-like token in AGENTS.md, PRODUCT.md, and docs/strategies/*.md exists."""
    strategy_docs = sorted((ROOT / "docs" / "strategies").glob("*.md"))
    assert len(strategy_docs) >= 3
    docs = [ROOT / "AGENTS.md", ROOT / "PRODUCT.md", *strategy_docs]
    failures = {str(p.relative_to(ROOT)): missing for p in docs if (missing := missing_references_in_doc(ROOT, p))}
    assert failures == {}


def test_missing_glossary_reference_fails(tmp_path):
    """A dangling reference to a removed file like `GLOSSARY.md` is caught and reported."""
    doc = tmp_path / "PRODUCT.md"
    doc.write_text("Terms are defined in `GLOSSARY.md`.\n")
    assert missing_references_in_doc(tmp_path, doc) == ["GLOSSARY.md"]


def test_nested_relative_markdown_link_resolves_from_source_doc(tmp_path):
    """Relative markdown links in nested docs resolve from doc_path.parent, not repo root."""
    (tmp_path / "PRODUCT.md").write_text("# Product\n")
    nested = tmp_path / "docs" / "strategies" / "03-trend-breakout.md"
    nested.parent.mkdir(parents=True)
    nested.write_text("See [Product](PRODUCT.md) and [Valid](../../PRODUCT.md).\n")
    assert missing_references_in_doc(tmp_path, nested) == ["PRODUCT.md"]


def test_reference_style_markdown_links_are_checked(tmp_path):
    """Reference-style markdown link definitions pointing to missing files fail the check."""
    doc = tmp_path / "PRODUCT.md"
    doc.write_text("See [Terms][glossary] and [Repo][repo].\n\n[glossary]: missing.md\n[repo]: https://example.com\n")
    assert missing_references_in_doc(tmp_path, doc) == ["missing.md"]
