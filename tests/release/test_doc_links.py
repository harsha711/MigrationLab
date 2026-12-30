"""Check that relative Markdown links in the docs point to existing paths.

Uses only the standard library and makes no network requests.
"""

from pathlib import Path
import re
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
DOC_DIRS = ("docs", "examples", "research")
SKIP_DIRS = (
    Path("docs/release/v0.1.0/proposed"),
    Path("research/history"),
)

FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
ATX_HEADING_RE = re.compile(r"^#{1,6}(?:[ \t]|$)")
REF_DEF_RE = re.compile(
    r"^(?: {0,3}> ?)* {0,3}\[((?:\\.|[^\\\[\]\n])+)\]:",
    re.MULTILINE,
)
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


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
            if any(rel == skip or skip in rel.parents for skip in SKIP_DIRS):
                continue
            files.append(path)
    return files


def _strip_bq(line: str, max_depth: int | None = None) -> tuple[int, str]:
    depth = 0
    pos = 0
    n = len(line)
    while (max_depth is None or depth < max_depth) and pos < n:
        spaces = 0
        while spaces < 3 and pos + spaces < n and line[pos + spaces] == " ":
            spaces += 1
        if pos + spaces >= n or line[pos + spaces] != ">":
            break
        pos += spaces + 1
        if pos < n and line[pos] == " ":
            pos += 1
        depth += 1
    return depth, line[pos:]


def _measure_indent(line: str) -> tuple[int, int]:
    col = 0
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            break
        idx += 1
    return col, idx


def _match_list_marker(
    line: str, col: int, idx: int
) -> tuple[int, bool, int] | None:
    n = len(line)
    if idx >= n:
        return None
    if line[idx] in "-+*":
        marker_end = idx + 1
        marker_col = col + 1
    else:
        j = idx
        while j < n and line[j].isdigit() and j - idx < 9:
            j += 1
        if j == idx or j >= n or line[j] not in ".)":
            return None
        marker_end = j + 1
        marker_col = col + (marker_end - idx)
    if marker_end >= n or line[marker_end] in "\r\n":
        return marker_col + 1, True, marker_end
    if line[marker_end] not in " \t":
        return None
    extra_cols, ws_end = _measure_indent(line[marker_end:])
    content_col = marker_col + (1 if extra_cols >= 5 else extra_cols)
    content_idx = marker_end + ws_end
    is_empty = content_idx >= n or line[content_idx] in "\r\n"
    return content_col, is_empty, content_idx


def _strip_ignored(text: str) -> str:
    """Blank HTML comments, fenced/indented code blocks and inline code while preserving line numbers."""
    out: list[str] = []
    i = 0
    n = len(text)
    at_line_start = True
    fence: str | None = None
    fence_bq_depth = 0
    fence_base_indent = 0
    in_indented_code = False
    indented_bq_depth = 0
    indented_base_indent = 0
    can_start_indented_code = True
    last_line_blank = True
    list_stack: list[tuple[int, int]] = []
    in_comment = False

    while i < n:
        if fence is not None:
            nl = text.find("\n", i)
            end = n if nl == -1 else nl + 1
            line = text[i:end]
            depth, stripped = _strip_bq(line, fence_bq_depth)
            if depth < fence_bq_depth:
                fence = None
                fence_bq_depth = 0
                fence_base_indent = 0
                can_start_indented_code = True
                continue
            col, idx = _measure_indent(stripped)
            m = FENCE_RE.match(stripped[idx:]) if col - fence_base_indent < 4 else None
            if (
                m
                and m.group(1)[0] == fence[0]
                and len(m.group(1)) >= len(fence)
                and stripped[idx + m.end():].strip() == ""
            ):
                fence = None
                fence_bq_depth = 0
                fence_base_indent = 0
                can_start_indented_code = True
            if nl != -1:
                out.append("\n")
            i = end
            at_line_start = True
            last_line_blank = False
            continue

        if in_comment:
            end = text.find("-->", i)
            if end == -1:
                out.append("\n" * text.count("\n", i))
                break
            out.append("\n" * text.count("\n", i, end + 3))
            i = end + 3
            in_comment = False
            at_line_start = False
            continue

        if in_indented_code:
            nl = text.find("\n", i)
            end = n if nl == -1 else nl + 1
            line = text[i:end]
            depth, stripped = _strip_bq(line, indented_bq_depth)
            if depth < indented_bq_depth:
                in_indented_code = False
                can_start_indented_code = last_line_blank
                continue
            if stripped.strip() == "":
                if nl != -1:
                    out.append("\n")
                i = end
                at_line_start = True
                last_line_blank = True
                continue
            col, _ = _measure_indent(stripped)
            if col >= indented_base_indent + 4:
                if nl != -1:
                    out.append("\n")
                i = end
                at_line_start = True
                last_line_blank = False
                continue
            in_indented_code = False
            can_start_indented_code = last_line_blank

        if at_line_start:
            nl = text.find("\n", i)
            line_end = n if nl == -1 else nl
            line = text[i:line_end]
            depth, stripped = _strip_bq(line)
            if stripped.strip() == "":
                can_start_indented_code = True
                last_line_blank = True
                if nl != -1:
                    out.append(line + "\n")
                    i = nl + 1
                else:
                    out.append(line)
                    i = n
                at_line_start = True
                continue

            col, idx = _measure_indent(stripped)
            while list_stack and (
                list_stack[-1][0] > depth
                or (list_stack[-1][0] == depth and col < list_stack[-1][1])
            ):
                list_stack.pop()
            base_indent = (
                list_stack[-1][1]
                if list_stack and list_stack[-1][0] == depth
                else 0
            )

            if col >= base_indent + 4 and can_start_indented_code:
                in_indented_code = True
                indented_bq_depth = depth
                indented_base_indent = base_indent
                if nl != -1:
                    out.append("\n")
                    i = nl + 1
                else:
                    i = n
                at_line_start = True
                last_line_blank = False
                continue

            list_hit = (
                _match_list_marker(stripped, col, idx)
                if col - base_indent < 4
                else None
            )
            if list_hit is not None:
                content_col, is_empty, content_idx = list_hit
                list_stack.append((depth, content_col))
                fence_idx = content_idx
                fence_indent = content_col
            else:
                fence_idx = idx
                fence_indent = base_indent

            m = (
                FENCE_RE.match(stripped[fence_idx:])
                if col - base_indent < 4
                else None
            )
            if m and (
                m.group(1)[0] == "~"
                or "`" not in stripped[fence_idx + m.end():]
            ):
                fence = m.group(1)
                fence_bq_depth = depth
                fence_base_indent = fence_indent
                if nl != -1:
                    out.append("\n")
                    i = nl + 1
                else:
                    i = n
                at_line_start = True
                last_line_blank = False
                continue

            if list_hit is not None:
                can_start_indented_code = is_empty
            elif col - base_indent < 4 and ATX_HEADING_RE.match(stripped[idx:]):
                can_start_indented_code = True
            else:
                can_start_indented_code = False

            last_line_blank = False

        if text.startswith("<!--", i):
            in_comment = True
            i += 4
            at_line_start = False
            continue

        if text[i] == "`" and not _is_escaped(text, i):
            j = i
            while j < n and text[j] == "`":
                j += 1
            tick_len = j - i
            para_end = text.find("\n\n", j)
            close = text.find("`" * tick_len, j)
            while close != -1 and (
                (para_end == -1 or close < para_end)
                and close + tick_len < n
                and text[close + tick_len] == "`"
            ):
                next_pos = close
                while next_pos < n and text[next_pos] == "`":
                    next_pos += 1
                close = text.find("`" * tick_len, next_pos)
            if close != -1 and (para_end == -1 or close < para_end):
                span_nl = text.count("\n", i, close + tick_len)
                out.append("\n" * span_nl if span_nl else " ")
                i = close + tick_len
            else:
                out.append(text[i:j])
                i = j
            at_line_start = False
            continue

        ch = text[i]
        out.append(ch)
        at_line_start = ch == "\n"
        i += 1

    return "".join(out)


def _is_escaped(text: str, pos: int) -> bool:
    backslashes = 0
    pos -= 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def _skip_ws(text: str, pos: int) -> int | None:
    n = len(text)
    saw_nl = False
    while pos < n and text[pos] in " \t\r\n":
        if text[pos] == "\n":
            if saw_nl:
                return None
            saw_nl = True
        pos += 1
    return pos


def _read_dest(text: str, pos: int, *, stop_on_paren: bool) -> tuple[str, int] | None:
    n = len(text)
    if pos >= n:
        return None
    if text[pos] == "<":
        pos += 1
        start = pos
        while pos < n:
            ch = text[pos]
            if ch in "\r\n<":
                return None
            if ch == "\\" and pos + 1 < n:
                pos += 2
                continue
            if ch == ">":
                return text[start:pos], pos + 1
            pos += 1
        return None

    start = pos
    depth = 0
    while pos < n:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n and not text[pos + 1].isspace():
            pos += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                if stop_on_paren:
                    break
                return None
            depth -= 1
        elif ch in " \t\r\n":
            if depth != 0:
                return None
            break
        pos += 1
    if depth != 0:
        return None
    return text[start:pos], pos


def _skip_title(text: str, pos: int) -> int | None:
    n = len(text)
    if pos >= n or text[pos] not in "\"'(":
        return None
    opener = text[pos]
    closer = ")" if opener == "(" else opener
    pos += 1
    while pos < n:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n:
            pos += 2
            continue
        if opener == "(" and ch == "(":
            return None
        if ch == "\n" and pos + 1 < n and text[pos + 1] == "\n":
            return None
        if ch == closer:
            return pos + 1
        pos += 1
    return None


def _iter_inline_links(text: str):
    i = 0
    n = len(text)
    while i < n:
        pos = text.find("](", i)
        if pos == -1:
            break
        if _is_escaped(text, pos):
            i = pos + 2
            continue
        cur = _skip_ws(text, pos + 2)
        if cur is None:
            i = pos + 2
            continue
        parsed = _read_dest(text, cur, stop_on_paren=True)
        if parsed is None:
            i = pos + 2
            continue
        dest, cur = parsed
        has_ws = cur < n and text[cur] in " \t\r\n"
        cur = _skip_ws(text, cur)
        if cur is None:
            i = pos + 2
            continue
        if has_ws and cur < n and text[cur] in "\"'(":
            after_title = _skip_title(text, cur)
            if after_title is None:
                i = pos + 2
                continue
            cur = _skip_ws(text, after_title)
            if cur is None:
                i = pos + 2
                continue
        if cur < n and text[cur] == ")":
            yield pos, dest
            i = cur + 1
        else:
            i = pos + 2


def _iter_ref_links(text: str):
    n = len(text)
    for match in REF_DEF_RE.finditer(text):
        label = match.group(1)
        if not label.strip() or label.lstrip().startswith("^"):
            continue
        cur = _skip_ws(text, match.end())
        if cur is None:
            continue
        parsed = _read_dest(text, cur, stop_on_paren=False)
        if parsed is None:
            continue
        dest, cur = parsed
        if not dest:
            continue
        while cur < n and text[cur] in " \t\r":
            cur += 1
        if cur < n and text[cur] != "\n":
            after_title = _skip_title(text, cur)
            if after_title is None:
                continue
            cur = after_title
            while cur < n and text[cur] in " \t\r":
                cur += 1
            if cur < n and text[cur] != "\n":
                continue
        yield match.start(), dest


def find_broken_links(root: Path) -> list[str]:
    broken: list[str] = []
    for path in doc_files(root):
        rel = path.relative_to(root).as_posix()
        cleaned = _strip_ignored(path.read_text(encoding="utf-8"))
        candidates = sorted(
            [*_iter_inline_links(cleaned), *_iter_ref_links(cleaned)],
            key=lambda item: item[0],
        )
        for pos, target in candidates:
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
                line = cleaned.count("\n", 0, pos) + 1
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
                "[^1]: missing-footnote-note",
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
    _write(tmp_path / "docs/release/v0.1.0/proposed/draft.md", "[x](gone.md)\n")
    _write(tmp_path / "research/history/old.md", "[x](gone.md)\n")
    _write(tmp_path / "migproto/notes.md", "[x](gone.md)\n")
    assert find_broken_links(tmp_path) == []


def test_code_and_comment_markers_do_not_hide_following_broken_links(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "<!-- ``` --> [after-comment](missing-1.md)",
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

def test_fenced_code_blocks_inside_list_items_are_ignored(tmp_path):
    _write(
        tmp_path / "README.md",
        "\n".join(
            [
                "- ```bash",
                "  [inside-bullet](missing-bullet-inside.md)",
                "  ```",
                "- [after-bullet](missing-bullet-after.md)",
                "1. ~~~python",
                "   [inside-numbered](missing-numbered-inside.md)",
                "   ~~~",
                "1. [after-numbered](missing-numbered-after.md)",
            ]
        ),
    )
    assert find_broken_links(tmp_path) == [
        "README.md:4: missing-bullet-after.md",
        "README.md:8: missing-numbered-after.md",
    ]
