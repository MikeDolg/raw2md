import re

from pydantic import BaseModel

from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks.basetable import BaseTable

# The place before a mark that opens a list, a heading, or a quote at the start
# of a list item. The text is HTML, so `>` stands as its entity.
BLOCK_MARK = re.compile(r"^(\d{1,9}(?=[.)](?:\s|$))|(?=(?:[-+]|#{1,6})(?:\s|$)|&gt;))")


class ContentsEntry(BaseModel):
    """One entry of a contents: its inline HTML and its depth, 0 at the top."""

    html: str
    depth: int


class TableOfContents(BaseTable):
    block_type: str = BlockTypes.TableOfContents
    block_description: str = "A table of contents."
    # None until a processor reads the block as a list; an empty list when all
    # its lines belong to other blocks.
    entries: list[ContentsEntry] | None = None

    def assemble_html(
        self, document, child_blocks, parent_structure=None, block_config=None
    ):
        if self.entries is None:
            return super().assemble_html(
                document, child_blocks, parent_structure, block_config
            )
        if self.ignore_for_output:
            return ""
        return nested_list(self.entries)


def nested_list(entries: list[ContentsEntry]) -> str:
    """The entries as nested `<ul>` lists.

    An entry nests under the nearest entry above it that has a smaller depth.
    So a contents that opens inside its tree starts at the margin, and no item
    is more than one level below the item before it.
    """
    html = ""
    open_depths = []
    for entry in entries:
        if not open_depths or entry.depth > open_depths[-1]:
            html += "<ul>"
        else:
            html += "</li>"
            while len(open_depths) > 1 and entry.depth <= open_depths[-2]:
                open_depths.pop()
                html += "</ul></li>"
            open_depths.pop()
        open_depths.append(entry.depth)
        html += "<li>" + BLOCK_MARK.sub(r"\1\\", entry.html)
    return html + "</li></ul>" * len(open_depths)
