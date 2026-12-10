"""Checks that links and path references in core docs point to real files or directories."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import available_timezones

ROOT = Path(__file__).resolve().parents[1]
DOC_EXTENSIONS = (".md", ".py", ".json", ".toml", ".yaml", ".yml")
SKIP_CHARS = (" ", "*", "<", ">")
TIMEZONES = available_timezones()
FENCE_RE = re.compile(r"^```.*?^```", re.M | re.S)
MD_INLINE_LINK_RE = re.compile(
    r"\[[^\]]+\]\([ \t]*(?:<([^>\n]+)>|([^)\s]+))(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*\)"
)
MD_REF_USE_RE = re.compile(r"\[[^\]]+\]\[[^\]]*\]")
MD_REF_DEF_RE = re.compile(
    r"^[ \t]*\[[^\]]+\]:[ \t]*(?:<([^>\n]+)>|(\S+))(?:[ \t]+(?:\"[^\"]*\"|'[^']*'))?[ \t]*$",
    re.M,
)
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


def _markdown_target_exists(root: Path, doc_path: Path, target: str) -> bool:
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return True
    clean = urlsplit(target).path.rstrip("/")
    if not clean or any(c in clean for c in SKIP_CHARS):
        return True
    candidate = (root / clean.lstrip("/")) if target.startswith("/") else (doc_path.parent / clean)
    return candidate.exists()


def missing_references_in_doc(root: Path, doc_path: Path, text: str | None = None) -> list[str]:
    """Return missing path/link references found in markdown links and path-like backticked tokens."""
    content = FENCE_RE.sub("", doc_path.read_text() if text is None else text)
    patterns = _gitignore_patterns(root)
    missing: list[str] = []

    md_targets = [
        m.group(1) or m.group(2)
        for pattern in (MD_INLINE_LINK_RE, MD_REF_DEF_RE)
        for m in pattern.finditer(content)
    ]
    for target in md_targets:
        if not _markdown_target_exists(root, doc_path, target):
            missing.append(target)

    stripped = MD_REF_USE_RE.sub("", MD_REF_DEF_RE.sub("", MD_INLINE_LINK_RE.sub("", content)))
    for token in BACKTICK_RE.findall(stripped):
        if not _should_check_backtick(token):
            continue
        clean = urlsplit(token).path.rstrip("/")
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


def test_nested_relative_markdown_link_resolves_from_source_doc_and_allows_code_labels(tmp_path):
    """Relative markdown links resolve from doc_path.parent; query strings and code-formatted labels work."""
    (tmp_path / "PRODUCT.md").write_text("# Product\n")
    nested = tmp_path / "docs" / "strategies" / "03-trend-breakout.md"
    nested.parent.mkdir(parents=True)
    sibling = tmp_path / "docs" / "strategies" / "02-pullback.md"
    sibling.write_text("# Pullback\n")
    nested.write_text(
        "See [Product](PRODUCT.md), [Query](../../PRODUCT.md?plain=1), and [`02-pullback.md`](02-pullback.md).\n"
    )
    assert missing_references_in_doc(tmp_path, nested) == ["PRODUCT.md"]


def test_markdown_titles_angle_brackets_ref_links_and_gitignored_destinations(tmp_path):
    """Titles, angle-bracket targets, reference-style links, and missing gitignored markdown destinations fail."""
    (tmp_path / ".gitignore").write_text(".agents/skills/\n")
    doc = tmp_path / "AGENTS.md"
    doc.write_text(
        "See [T](missing1.md \"Title\"), [A](<missing2.md>), [G](.agents/skills/missing/SKILL.md), and [R][ref].\n\n"
        "[ref]: <missing3.md> \"Ref\"\n"
    )
    assert missing_references_in_doc(tmp_path, doc) == [
        "missing1.md",
        "missing2.md",
        ".agents/skills/missing/SKILL.md",
        "missing3.md",
    ]
