import re

from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.processors.table_merge import GROUP_TYPES
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks import Block
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups import PageGroup


class FootnoteProcessor(BaseProcessor):
    """
    A processor for pushing the footnotes at the foot of a column to the bottom of
    the page, and relabeling mislabeled text blocks.
    """

    block_types = (BlockTypes.Footnote,)
    text_types = (BlockTypes.Text, BlockTypes.TextInlineMath)
    # A block that starts this far above the foot of a note, as a share of the
    # page height, still stands under it: layout boxes overlap by a little.
    overlap_tolerance = 0.005

    def __call__(self, document: Document):
        for page in document.pages:
            self.push_footnotes_to_bottom(page, document)
            self.assign_superscripts(page, document)

    def push_footnotes_to_bottom(self, page: PageGroup, document: Document):
        # A join can put a block of another page into this structure
        blocks = [
            page.get_block(block_id)
            for block_id in page.structure or []
            if block_id.page_id == page.page_id
        ]
        content = [b for b in blocks if self.is_content(document, b)]
        footnotes = [b for b in blocks if self.is_note(document, b)]

        # A note with content under it in its column is no foot of the column
        for note in footnotes:
            if not self.has_content_below(page, note, content):
                page.structure.remove(note.id)
                page.add_structure(note)

    def is_content(self, document: Document, block: Block) -> bool:
        if block.removed or block.ignore_for_output:
            return False
        if block.block_type in self.block_types:
            return False
        if block.block_type in GROUP_TYPES:
            return any(
                self.is_content(document, child)
                for child in block.structure_blocks(document)
            )
        # A text block without a letter is a page number or a stray mark
        if block.block_type in self.text_types:
            return any(char.isalpha() for char in block.raw_text(document))
        return True

    def is_note(self, document: Document, block: Block) -> bool:
        """A footnote, or a group that shows no content besides footnotes."""
        if block.removed:
            return False
        if block.block_type in self.block_types:
            return True
        return (
            block.block_type in GROUP_TYPES
            and not self.is_content(document, block)
            and any(
                child.block_type in self.block_types
                for child in block.structure_blocks(document)
            )
        )

    def has_content_below(
        self, page: PageGroup, note: Block, content: list[Block]
    ) -> bool:
        foot = note.polygon.y_end - self.overlap_tolerance * page.polygon.height
        return any(
            block.polygon.y_start >= foot and note.polygon.overlap_x(block.polygon) > 0
            for block in content
        )

    def assign_superscripts(self, page: PageGroup, document: Document):
        footnote_blocks = page.contained_blocks(document, self.block_types)

        for block in footnote_blocks:
            for span in block.contained_blocks(document, (BlockTypes.Span,)):
                if re.match(r"^[0-9\W]+", span.text):
                    span.has_superscript = True
                break
