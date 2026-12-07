from bisect import bisect_right
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.rules_inline import image


class MarkdownImageError(ValueError):
    """A Markdown image reference the uploader can correct."""


@dataclass(frozen=True)
class MarkdownImage:
    destination: str
    start: int
    end: int


def image_with_span(state, silent):
    start = state.pos
    matched = image(state, silent)
    if matched and not silent:
        state.tokens[-1].meta["source_span"] = (start, state.pos)
    return matched


PARSER = MarkdownIt("commonmark")
PARSER.inline.ruler.at("image", image_with_span)


def line_starts(lines):
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    return starts


def find_markdown_images(content: str) -> list[MarkdownImage]:
    source_lines = content.split("\n")
    source_starts = line_starts(source_lines)
    images = []

    def source_offset(inline_offset):
        line = bisect_right(inline_starts, inline_offset) - 1
        source_line = first_line + line
        inline_text = inline_lines[line]
        # The inline parser has stripped blockquote/list prefixes and indentation.
        visible_text = inline_text.lstrip(" \t")
        column = source_lines[source_line].rfind(visible_text)
        if column == -1:
            raise MarkdownImageError(f"无法定位第 {source_line + 1} 行的图片引用。")
        return source_starts[source_line] + column + (
            inline_offset - inline_starts[line] - len(inline_text) + len(visible_text)
        )

    for token in PARSER.parse(content):
        if token.type != "inline" or not token.map:
            continue
        first_line = token.map[0]
        inline_lines = token.content.split("\n")
        inline_starts = line_starts(inline_lines)
        for child in token.children or []:
            if child.type == "image":
                start, end = child.meta["source_span"]
                images.append(MarkdownImage(child.attrGet("src"), source_offset(start), source_offset(end - 1) + 1))
    return images
