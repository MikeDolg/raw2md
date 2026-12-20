from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks import Block, BlockOutput
from raw2md_engine.marker.schema.blocks.tablecell import TableCell


class BaseTable(Block):
    block_type: BlockTypes | None = None
    html: str | None = None

    @staticmethod
    def format_cells(
        document, child_blocks, block_config, child_cells: list[TableCell] | None = None
    ):
        if child_cells is None:
            child_cells: list[TableCell] = [
                document.get_block(c.id)
                for c in child_blocks
                if c.id.block_type == BlockTypes.TableCell
            ]

        # A row that a rowspan covers entirely keeps an empty `<tr>`, so the
        # next row does not move up into the span.
        row_ids = {c.row_id for c in child_cells}
        for cell in child_cells:
            row_ids.update(range(cell.row_id, cell.row_id + cell.rowspan))
        unique_rows = sorted(row_ids)
        html_repr = "<table><tbody>"
        for row_id in unique_rows:
            row_cells = sorted(
                [c for c in child_cells if c.row_id == row_id], key=lambda x: x.col_id
            )
            html_repr += "<tr>"
            for cell in row_cells:
                html_repr += cell.assemble_html(
                    document, child_blocks, None, block_config
                )
            html_repr += "</tr>"
        html_repr += "</tbody></table>"
        return html_repr

    def assemble_html(
        self,
        document,
        child_blocks: list[BlockOutput],
        parent_structure=None,
        block_config: dict | None = None,
    ):
        # Filter out the table cells, so they don't render twice
        template = super().assemble_html(document, [], parent_structure, block_config)

        child_block_types = set([c.id.block_type for c in child_blocks])
        if self.html:
            # LLM processor
            return template + self.html
        if len(child_blocks) > 0 and BlockTypes.TableCell in child_block_types:
            # Table processor
            return template + self.format_cells(document, child_blocks, block_config)
        # Default text lines and spans
        return f"<p>{template}</p>"
