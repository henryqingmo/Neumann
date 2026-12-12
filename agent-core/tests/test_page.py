"""Page parsing and per-page validation (schema/page-schema.md)."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.page import load_page

BASE = {
    "type": "concept",
    "title": "Example",
    "summary": "An example page.",
    "sources": [
        {"id": "paper", "resource": "https://example.com/paper.pdf", "accessed": date(2026, 12, 12)},
    ],
    "generated": {"by": "claude-opus-5-5", "at": date(2026, 12, 12)},
}
BASE_BODY = "A claim.[^paper]\n"


def write(tmp_path: Path, frontmatter: dict | str | None, body: str = BASE_BODY, name: str = "example") -> Path:
    wiki = tmp_path / "wiki"
    wiki.mkdir(exist_ok=True)
    path = wiki / f"{name}.md"
    if frontmatter is None:
        text = body
    elif isinstance(frontmatter, str):
        text = f"---\n{frontmatter}---\n{body}"
    else:
        text = f"---\n{yaml.safe_dump(frontmatter, sort_keys=False)}---\n{body}"
    path.write_text(text)
    return path


def with_(**changes) -> dict:
    fm = {**BASE, **changes}
    return {k: v for k, v in fm.items() if v is not ...}


def codes(issues) -> list[str]:
    return sorted(i.code for i in issues)


def test_valid_page_has_no_issues_and_parses_fields(tmp_path):
    fm = with_(
        sources=[
            {"id": "paper", "resource": "https://example.com/paper.pdf"},
            {"id": "impl", "resource": "repo://agent-core/src/x.py#L1-L9", "commit": "abc1234"},
            {"id": "copy", "resource": "raw/notes/talk.md", "sha256": "00ff"},
        ],
        verified=[{"by": "human:henry", "at": date(2026, 12, 12)}],
        stale_after=date(2027, 3, 1),
    )
    body = "One.[^paper] Two.[^impl] Three.[^copy] My guess.^[inferred]\nSee [[other-page]] and [[third|alias]].\n"
    page, issues = load_page(write(tmp_path, fm, body), tmp_path)

    assert issues == []
    assert page.id == "example"
    assert [(s.id, s.kind) for s in page.sources] == [("paper", "url"), ("impl", "repo"), ("copy", "raw")]
    impl = page.sources[1]
    assert (impl.repo, impl.path, impl.commit) == ("agent-core", "src/x.py", "abc1234")
    assert page.citations == {"paper", "impl", "copy"}
    assert page.links == {"other-page", "third"}
    assert page.inferred_count == 1
    assert page.verified[0].by == "human:henry"
    assert page.stale_after == date(2027, 3, 1)
    assert page.status == "stable"  # absent means stable (OKF)


def test_page_without_frontmatter(tmp_path):
    _, issues = load_page(write(tmp_path, None, "just text\n"), tmp_path)
    assert codes(issues) == ["frontmatter-missing"]


def test_unparseable_yaml(tmp_path):
    _, issues = load_page(write(tmp_path, "type: [unclosed\n"), tmp_path)
    assert codes(issues) == ["frontmatter-invalid"]


@pytest.mark.parametrize("field", ["type", "title", "summary", "generated", "sources"])
def test_required_field_missing(tmp_path, field):
    _, issues = load_page(write(tmp_path, with_(**{field: ...}), "No citations here.\n"), tmp_path)
    assert "field-missing" in codes(issues)


@pytest.mark.parametrize(
    "changes",
    [
        {"type": "essay"},
        {"status": "published"},
        {"stale_after": "next spring"},
        {"generated": {"at": date(2026, 12, 12)}},  # no `by`
        {"generated": {"by": "claude", "at": "yesterday"}},
        {"verified": {"by": "human:henry", "at": date(2026, 12, 12)}},  # must be a list
        {"superseded_by": "[[newer]]"},  # an id, not a link
    ],
)
def test_invalid_field_values(tmp_path, changes):
    _, issues = load_page(write(tmp_path, with_(**changes)), tmp_path)
    assert codes(issues) == ["field-invalid"]


def test_concept_needs_sources_but_question_does_not(tmp_path):
    _, concept_issues = load_page(write(tmp_path, with_(sources=[]), "No claims.\n"), tmp_path)
    _, question_issues = load_page(write(tmp_path, with_(type="question", sources=[]), "Why?\n"), tmp_path)
    assert codes(concept_issues) == ["no-sources"]
    assert question_issues == []


@pytest.mark.parametrize("resource", ["wiki/other.md", "[[other]]", "drafts/other.md", "./wiki/other.md"])
def test_wiki_pages_cannot_be_sources(tmp_path, resource):
    fm = with_(sources=[{"id": "paper", "resource": resource}])
    _, issues = load_page(write(tmp_path, fm), tmp_path)
    assert codes(issues) == ["wiki-cites-wiki"]


@pytest.mark.parametrize(
    "sources",
    [
        [{"id": "paper", "resource": "ftp://example.com/x"}],  # unknown scheme
        [{"id": "paper", "resource": "repo://agent-core/src/x.py"}],  # code without commit
        [{"id": "paper", "resource": "repo://agent-core"}],  # repo without path
        [{"resource": "https://example.com"}],  # no id
        [{"id": "paper"}],  # no resource
        [
            {"id": "paper", "resource": "https://example.com/a"},
            {"id": "paper", "resource": "https://example.com/b"},
        ],  # duplicate id
    ],
)
def test_invalid_sources(tmp_path, sources):
    _, issues = load_page(write(tmp_path, with_(sources=sources)), tmp_path)
    assert "source-invalid" in codes(issues)


def test_citation_must_name_a_source_of_this_page(tmp_path):
    _, issues = load_page(write(tmp_path, BASE, "A claim.[^paper] Another.[^nowhere]\n"), tmp_path)
    assert codes(issues) == ["citation-unknown"]


def test_source_never_cited_is_a_warning(tmp_path):
    _, issues = load_page(write(tmp_path, BASE, "No citations.\n"), tmp_path)
    assert [(i.code, i.severity) for i in issues] == [("source-unused", "warning")]


def test_footnote_definitions_count_as_citations_only_if_known(tmp_path):
    body = "A claim.[^paper]\n\n[^paper]: The paper.\n[^ghost]: Not a source.\n"
    _, issues = load_page(write(tmp_path, BASE, body), tmp_path)
    assert codes(issues) == ["citation-unknown"]


def test_code_blocks_are_not_parsed_for_links_or_citations(tmp_path):
    body = "A claim.[^paper]\n\n```markdown\nSee [[fake]] and [^fake]\n```\nInline `[[also-fake]]` too.\n"
    page, issues = load_page(write(tmp_path, BASE, body), tmp_path)
    assert issues == []
    assert page.links == set()
