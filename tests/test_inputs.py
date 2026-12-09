import pytest

from app.github.url import InvalidPRUrl, parse_pr_url
from app.tools.context import ReviewInputError, select_review_file
from app.tools.diff_parser import parse_patch, render_numbered
from app.tools.secret_scan import scan_added_lines
from tests.helpers import PATCH, py_file


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/acme/shop/pull/7", ("acme", "shop", 7)),
    ("https://github.com/acme/shop/pull/7/", ("acme", "shop", 7)),
    ("https://github.com/acme/shop/pull/7/files", ("acme", "shop", 7)),
    ("  https://github.com/acme/my.repo-x/pull/123?diff=split#discussion  ", ("acme", "my.repo-x", 123)),
])
def test_valid_urls(url, expected):
    ref = parse_pr_url(url)
    assert (ref.owner, ref.repo, ref.number) == expected


@pytest.mark.parametrize("url", [
    "", "not a url", "http://github.com/a/b/pull/1", "https://gitlab.com/a/b/pull/1",
    "https://github.com/a/b/issues/1", "https://github.com/a/b/pull/0", "https://github.com/a/b/pull/x",
    "https://github.com.evil.com/a/b/pull/1", "https://evil.com/https://github.com/a/b/pull/1",
    "https://github.com/a/../pull/1", "https://github.com/a/b/pull/1/../../x",
])
def test_invalid_urls(url):
    with pytest.raises(InvalidPRUrl):
        parse_pr_url(url)


def test_patch_line_numbers_use_new_file_numbering():
    parsed = parse_patch(PATCH)
    assert parsed.added_lines == {7, 8, 10, 11, 12}
    assert parsed.visible_lines == {4, 5, 6, 7, 8, 10, 11, 12}  # context + added, never deleted lines
    rendered = render_numbered(parsed)
    assert "    7 +     total = amount * 1.2" in rendered
    assert "      -     return amount" in rendered          # deleted line has no number


def test_patch_handles_no_newline_marker_and_empty_patch():
    parsed = parse_patch("@@ -1,1 +1,1 @@\n-a\n\\ No newline at end of file\n+b\n")
    assert parsed.added_lines == {1}
    assert parse_patch(None).hunks == [] and parse_patch("").visible_lines == set()


def test_one_file_rule():
    chosen, skipped = select_review_file(
        [py_file("a.py"), {"filename": "README.md", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"},
         py_file("gone.py", status="removed")])
    assert chosen["filename"] == "a.py" and skipped == ["README.md", "gone.py"]
    with pytest.raises(ReviewInputError, match="no reviewable Python file"):
        select_review_file([{"filename": "x.js", "status": "added", "patch": "@@ -0,0 +1 @@\n+1"}])
    with pytest.raises(ReviewInputError, match="2 Python files"):
        select_review_file([py_file("a.py"), py_file("b.py")])
    with pytest.raises(ReviewInputError):  # binary/huge files have no patch
        select_review_file([py_file("a.py", patch="")])


def test_secret_scan_flags_only_added_secrets():
    hits = scan_added_lines("a.py", [
        (3, 'AWS = "AKIAABCDEFGHIJKLMNOP"'), (4, "x = 1"),
        (5, 'api_key = "abcd1234efgh5678ijkl"'), (6, "password = os.environ['PW']")])
    assert [h.line for h in hits] == [3, 5]
    assert all(h.severity == "critical" and h.category == "security" and h.confidence >= 0.9 for h in hits)
