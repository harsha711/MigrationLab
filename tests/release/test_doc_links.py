"""Check that relative Markdown links in the docs point to existing paths.

Uses markdown-it-py and the standard library, and makes no network requests.
"""

from pathlib import Path
import re
from urllib.parse import unquote

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[2]
DOC_DIRS = ("docs", "examples", "research")
SKIP_DIRS = (
    Path("docs/agents"),
    Path("docs/release/v0.1.0/proposed"),
    Path("research/history"),
)

SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
MD_PARSER = MarkdownIt("commonmark", {"inline_definitions": True, "store_labels": True})


def doc_files(root: Path) -> list[Path]:
    files = sorted(p for p in root.glob("*.md") if p.is_file())
    for dirname in DOC_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part.startswith(".") for part in rel.parent.parts):
                continue
            if any(rel == skip or skip in rel.parents for skip in SKIP_DIRS):
                continue
            files.append(path)
    return files


def _advance_newlines(src: str, pos: int, count: int) -> int:
    for _ in range(count):
        nl = src.find("\n", pos)
        if nl == -1:
            return len(src)
        pos = nl + 1
    return pos


def _is_escaped(text: str, pos: int) -> bool:
    backslashes = 0
    pos -= 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def _advance_code_span(src: str, pos: int, ticks: str) -> tuple[int, int]:
    tick_len = len(ticks)
    n = len(src)
    open_idx = src.find(ticks, pos)
    while open_idx != -1 and (
        _is_escaped(src, open_idx)
        or (open_idx > 0 and src[open_idx - 1] == "`")
        or (open_idx + tick_len < n and src[open_idx + tick_len] == "`")
    ):
        open_idx = src.find(ticks, open_idx + 1)
    if open_idx == -1:
        return 0, pos
    close_idx = src.find(ticks, open_idx + tick_len)
    while close_idx != -1 and (
        (close_idx > 0 and src[close_idx - 1] == "`")
        or (close_idx + tick_len < n and src[close_idx + tick_len] == "`")
    ):
        close_idx = src.find(ticks, close_idx + 1)
    if close_idx == -1:
        return 0, open_idx + tick_len
    return src.count("\n", open_idx + tick_len, close_idx), close_idx + tick_len


def _iter_inline_links(token):
    if not token.children or not token.map:
        return
    src = token.content
    line = token.map[0] + 1
    pos = 0
    link_stack: list[tuple[str | None, int]] = []

    for child in token.children:
        if child.type in ("softbreak", "hardbreak"):
            line += 1
            pos = _advance_newlines(src, pos, 1)
        elif child.type == "html_inline":
            nls = child.content.count("\n")
            found = src.find(child.content, pos)
            if found != -1:
                pos = found + len(child.content)
            else:
                pos = _advance_newlines(src, pos, nls)
            line += nls
        elif child.type == "code_inline":
            nls, pos = _advance_code_span(src, pos, child.markup)
            line += nls
        elif child.type == "image":
            alt_nls = child.content.count("\n")
            title_nls = (child.attrGet("title") or "").count("\n")
            line += alt_nls
            pos = _advance_newlines(src, pos, alt_nls)
            if "label" not in child.meta:
                yield line, child.attrGet("src") or ""
            line += title_nls
            pos = _advance_newlines(src, pos, title_nls)
        elif child.type == "link_open":
            href = (
                None
                if child.markup == "autolink" or "label" in child.meta
                else (child.attrGet("href") or "")
            )
            title_nls = (child.attrGet("title") or "").count("\n")
            link_stack.append((href, title_nls))
        elif child.type == "link_close":
            href, title_nls = link_stack.pop()
            if href is not None:
                yield line, href
            line += title_nls
            pos = _advance_newlines(src, pos, title_nls)


def _definition_line(token, lines: list[str], target: str) -> int:
    start, end = token.map
    if end - start > 1:
        decoded = unquote(target)
        for idx in range(start, min(end, len(lines))):
            if target in lines[idx] or decoded in lines[idx]:
                return idx + 1
    return start + 1


def find_broken_links(root: Path) -> list[str]:
    broken: list[str] = []
    for path in doc_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        tokens = MD_PARSER.parse(text)
        candidates: list[tuple[int, str]] = []
        for token in tokens:
            if token.type == "inline":
                candidates.extend(_iter_inline_links(token))
            elif token.type == "definition" and token.map:
                if token.meta.get("label", "").startswith("^"):
                    continue
                target = token.meta.get("url", "")
                candidates.append((_definition_line(token, lines, target), target))
        for line, target in candidates:
            if (
                not target
                or target.startswith(("#", "//"))
                or SCHEME_RE.match(target)
            ):
                continue
            path_part = unquote(target.split("#", 1)[0].split("?", 1)[0])
            if not path_part:
                continue
            target_path = (
                root / path_part.lstrip("/")
                if path_part.startswith("/")
                else path.parent / path_part
            )
            if not target_path.exists():
                broken.append(f"{rel}:{line}: {target}")
    return broken


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_repository_doc_links():
    assert doc_files(ROOT)
    broken = find_broken_links(ROOT)
    assert not broken, "Broken documentation links:\n" + "\n".join(broken)


def test_accepts_valid_relative_links_and_ignores_non_file_links(tmp_path):
    _write(tmp_path / "docs/target.md", "# Target\n")
    _write(tmp_path / "docs/nested/page.md", "# Page\n")
    _write(tmp_path / "docs/with space.md", "# Space\n")
    _write(tmp_path / "docs/file(a(b)).md", "# Nested parens\n")
    _write(tmp_path / "docs/img.png", "png")
    _write(
        tmp_path / "docs/nested/sub.md",
        "[root-rel](/docs/target.md)\n",
    )
    _write(
        tmp_path / "docs/index.md",
        "\n".join(
            [
                "[sibling](target.md)",
                "[heading](nested/page.md#missing-heading)",
                "[dir](nested)",
                "[encoded](with%20space.md)",
                "[angle](<with space.md>)",
                "[nested-parens](file(a(b)).md)",
                '[titled](target.md "Title")',
                "[![alt](img.png)](target.md)",
                "[Guide][ok]",
                "[ok]: target.md",
                "[Note]: this prose line is not a link",
                "Text.[^1]",
                "",
                "[^1]: missing-footnote-note",
                "",
                "[https](https://example.com/missing.md)",
                "[http](http://example.com/missing.md)",
                "[mail](mailto:user@example.com)",
                "[proto-rel](//example.com/missing.md)",
                "[anchor](#does-not-exist)",
                r"[escaped\]\(not-a-link.md\)",
                "Inline `[code](missing-inline.md)` and ``code `[x](missing-2.md)` ``",
                "<!-- [comment](missing-comment.md) -->",
                "<!--",
                "[multiline](missing-multiline.md)",
                "-->",
                "```markdown",
                "[fenced](missing-fenced.md)",
                "```",
                "~~~markdown",
                "[tilde](missing-tilde.md)",
                "~~~",
                "> ~~~",
                "> [bq-tilde](missing-bq-tilde.md)",
                "> ~~~",
                "> > ```markdown",
                "> >",
                "> > [bq-backtick](missing-bq-backtick.md)",
                "> > ```",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == []


def test_rejects_broken_relative_link_with_file_line_and_target(tmp_path):
    _write(
        tmp_path / "docs/bad.md",
        "\n".join(
            [
                "line 1",
                "<!--",
                "line 3 comment",
                "-->",
                "```",
                "line 6 code",
                "```",
                "See [missing](no-such-file.md#section).",
                "[![alt](missing.png)](missing.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "docs/bad.md:8: no-such-file.md#section",
        "docs/bad.md:9: missing.png",
        "docs/bad.md:9: missing.md",
    ]


def test_rejects_broken_root_relative_nested_paren_and_reference_links(tmp_path):
    _write(
        tmp_path / "docs/edges.md",
        "\n".join(
            [
                "[Root link](/docs/missing.md)",
                "[Nested](missing(foo(bar)).md)",
                "[Guide][setup]",
                "",
                "[setup]: missing-guide.md",
                '[guide]: missing-ref.md "Title"',
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "docs/edges.md:1: /docs/missing.md",
        "docs/edges.md:2: missing(foo(bar)).md",
        "docs/edges.md:5: missing-guide.md",
        "docs/edges.md:6: missing-ref.md",
    ]


def test_skips_excluded_and_unscoped_directories(tmp_path):
    _write(tmp_path / "docs/agents/local.md", "[x](gone.md)\n")
    _write(tmp_path / "docs/release/v0.1.0/proposed/draft.md", "[x](gone.md)\n")
    _write(tmp_path / "examples/apps/tickets/.venv/pkg/README.md", "[x](gone.md)\n")
    _write(tmp_path / "research/history/old.md", "[x](gone.md)\n")
    _write(tmp_path / "migproto/notes.md", "[x](gone.md)\n")
    assert find_broken_links(tmp_path) == []


def test_code_and_comment_markers_do_not_hide_following_broken_links(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "text <!-- ``` --> [after-comment](missing-1.md)",
                "```",
                "<!-- unclosed inside code",
                "```",
                "[after-fence](missing-2.md)",
                "```inline``` [after-inline](missing-3.md)",
                r"\`escaped-tick [after-escaped-tick](missing-4.md)`",
                "> ~~~",
                "> [inside-bq](ignored.md)",
                "",
                "[after-unclosed-bq](missing-5.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:1: missing-1.md",
        "README.md:5: missing-2.md",
        "README.md:6: missing-3.md",
        "README.md:7: missing-4.md",
        "README.md:11: missing-5.md",
    ]


def test_collapsed_reference_links_are_checked(tmp_path):
    _write(
        tmp_path / "README.md",
        "[Guide][]\n\n"
        "[Guide]: missing-guide.md\n",
    )
    assert find_broken_links(tmp_path) == [
        "README.md:3: missing-guide.md"
    ]


def test_shortcut_reference_links_are_checked(tmp_path):
    _write(
        tmp_path / "README.md",
        "[Guide]\n\n"
        "[Guide]: missing-guide.md\n",
    )
    assert find_broken_links(tmp_path) == [
        "README.md:3: missing-guide.md"
    ]


def test_multiline_inline_code_links_are_ignored(tmp_path):
    _write(
        tmp_path / "README.md",
        "This is `some code\n"
        "[Fake](missing-multiline.md)\n"
        "continued code` here.\n",
    )
    assert find_broken_links(tmp_path) == []


def test_unmatched_inline_code_does_not_hide_links(tmp_path):
    _write(
        tmp_path / "README.md",
        "This backtick is unmatched: `\n"
        "[Missing](missing-after-backtick.md)\n",
    )
    assert find_broken_links(tmp_path) == [
        "README.md:2: missing-after-backtick.md"
    ]


def test_multiline_double_backtick_code_is_ignored(tmp_path):
    _write(
        tmp_path / "README.md",
        "This is ``some ` code\n"
        "[Fake](missing-double-backtick.md)\n"
        "continued code`` here.\n",
    )
    assert find_broken_links(tmp_path) == []


def test_indented_code_blocks_are_ignored_while_following_links_are_checked(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "Example:",
                "",
                "    [sample](sample.md)",
                "",
                "[real](missing.md)",
                "",
                "Tab:",
                "",
                "\t[tab-sample](tab-sample.md)",
                "",
                "\t[tab-second](tab-second.md)",
                "",
                "[after-tab](after-tab.md)",
                "",
                "> Quote:",
                ">",
                ">     [bq-sample](bq-sample.md)",
                "",
                "[after-bq](after-bq.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:5: missing.md",
        "README.md:13: after-tab.md",
        "README.md:19: after-bq.md",
    ]


def test_indented_paragraphs_in_list_items_and_continuations_are_checked(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "- Bullet item",
                "",
                "  [list-para](missing-list-2.md)",
                "",
                "    [list-four](missing-list-4.md)",
                "",
                "      [list-code](ignored-list-code.md)",
                "",
                "10. Numbered item",
                "",
                "    [ordered-para](missing-ordered-4.md)",
                "",
                "Paragraph line",
                "    [para-cont](missing-cont.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:3: missing-list-2.md",
        "README.md:5: missing-list-4.md",
        "README.md:11: missing-ordered-4.md",
        "README.md:14: missing-cont.md",
    ]


def test_list_marker_fenced_code_blocks_are_ignored(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "- ```bash",
                "  echo one",
                "  [ignored-bullet](ignored-1.md)",
                "",
                "  echo two",
                "  ```",
                "",
                "[real](missing.md)",
                "",
                "1. ~~~markdown",
                "   [ignored-ordered](ignored-2.md)",
                "",
                "   ~~~",
                "",
                "[after-ordered](missing-ordered.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:8: missing.md",
        "README.md:15: missing-ordered.md",
    ]


def test_multiline_paragraph_reports_exact_link_lines(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "Line 1",
                "Line 2 with `code",
                "spanning` and [third](missing-3.md)",
                "Line 4 <!-- multi",
                "comment --> [fifth](missing-5.md)",
                '[titled](missing-6.md "line6',
                'line7") and [seventh](missing-7.md)',
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:3: missing-3.md",
        "README.md:5: missing-5.md",
        "README.md:6: missing-6.md",
        "README.md:7: missing-7.md",
    ]
