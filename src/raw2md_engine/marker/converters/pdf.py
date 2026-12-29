import os

from raw2md_engine.marker.schema.document import Document

os.environ["TOKENIZERS_PARALLELISM"] = "false"  # disables a tokenizers warning

import io
import tempfile
from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from typing import Annotated, Any

from raw2md_engine.marker.builders.document import DocumentBuilder
from raw2md_engine.marker.builders.layout import LayoutBuilder
from raw2md_engine.marker.builders.line import LineBuilder
from raw2md_engine.marker.builders.ocr import OcrBuilder
from raw2md_engine.marker.builders.structure import StructureBuilder
from raw2md_engine.marker.converters import BaseConverter
from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.processors.blockquote import BlockquoteProcessor
from raw2md_engine.marker.processors.code import CodeProcessor
from raw2md_engine.marker.processors.contents import ContentsProcessor
from raw2md_engine.marker.processors.debug import DebugProcessor
from raw2md_engine.marker.processors.document_toc import DocumentTOCProcessor
from raw2md_engine.marker.processors.equation import EquationProcessor
from raw2md_engine.marker.processors.footnote import FootnoteProcessor
from raw2md_engine.marker.processors.ignoretext import IgnoreTextProcessor
from raw2md_engine.marker.processors.image_furniture import ImageFurnitureProcessor
from raw2md_engine.marker.processors.line_numbers import LineNumbersProcessor
from raw2md_engine.marker.processors.list import ListProcessor
from raw2md_engine.marker.processors.order import OrderProcessor
from raw2md_engine.marker.processors.page_header import PageHeaderProcessor
from raw2md_engine.marker.processors.sectionheader import SectionHeaderProcessor
from raw2md_engine.marker.processors.table import TableProcessor
from raw2md_engine.marker.processors.table_merge import TableMergeProcessor
from raw2md_engine.marker.processors.text import TextProcessor
from raw2md_engine.marker.providers.pdf import PdfProvider
from raw2md_engine.marker.renderers.markdown import MarkdownRenderer
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks import Block
from raw2md_engine.marker.schema.registry import register_block_class
from raw2md_engine.marker.util import strings_to_classes


class PdfConverter(BaseConverter):
    """
    A converter for processing and rendering PDF files into Markdown, JSON, HTML and other formats.
    """

    override_map: Annotated[
        dict[BlockTypes, type[Block]],
        "A mapping to override the default block classes for specific block types.",
        "The keys are `BlockTypes` enum values, representing the types of blocks,",
        "and the values are corresponding `Block` class implementations to use",
        "instead of the defaults.",
    ] = defaultdict()
    default_processors: tuple[BaseProcessor, ...] = (
        OrderProcessor,
        BlockquoteProcessor,
        CodeProcessor,
        DocumentTOCProcessor,
        EquationProcessor,
        FootnoteProcessor,
        IgnoreTextProcessor,
        ImageFurnitureProcessor,
        LineNumbersProcessor,
        ListProcessor,
        PageHeaderProcessor,
        SectionHeaderProcessor,
        ContentsProcessor,
        TableProcessor,
        TableMergeProcessor,
        TextProcessor,
        DebugProcessor,
    )
    # Receives the name of each step before it runs: pages, structure,
    # processors i/N, rendering. An exception in it is not caught.
    phase_callback: Callable[[str], None] | None = None

    def __init__(
        self,
        artifact_dict: dict[str, Any],
        processor_list: list[str] | None = None,
        renderer: str | None = None,
        config=None,
    ):
        super().__init__(config)

        if config is None:
            config = {}

        for block_type, override_block_type in self.override_map.items():
            register_block_class(block_type, override_block_type)

        if processor_list is not None:
            processor_list = strings_to_classes(processor_list)
        else:
            processor_list = self.default_processors

        if renderer:
            renderer = strings_to_classes([renderer])[0]
        else:
            renderer = MarkdownRenderer

        # Put here so that resolve_dependencies can access it
        self.artifact_dict = artifact_dict

        self.renderer = renderer

        processor_list = self.initialize_processors(processor_list)
        self.processor_list = processor_list

        self.layout_builder_class = LayoutBuilder
        self.page_count = None  # Track how many pages were converted

    @contextmanager
    def filepath_to_str(self, file_input: str | io.BytesIO):
        temp_file = None
        try:
            if isinstance(file_input, str):
                yield file_input
            else:
                with tempfile.NamedTemporaryFile(
                    delete=False, suffix=".pdf"
                ) as temp_file:
                    if isinstance(file_input, io.BytesIO):
                        file_input.seek(0)
                        temp_file.write(file_input.getvalue())
                    else:
                        raise TypeError(
                            f"Expected str or BytesIO, got {type(file_input)}"
                        )

                yield temp_file.name
        finally:
            if temp_file is not None and os.path.exists(temp_file.name):
                os.unlink(temp_file.name)

    def build_document(self, filepath: str) -> Document:
        layout_builder = self.resolve_dependencies(self.layout_builder_class)
        line_builder = self.resolve_dependencies(LineBuilder)
        ocr_builder = self.resolve_dependencies(OcrBuilder)
        self._report_phase("pages")
        provider = PdfProvider(filepath, self.config)
        document = DocumentBuilder(self.config)(
            provider, layout_builder, line_builder, ocr_builder
        )
        self._report_phase("structure")
        structure_builder_cls = self.resolve_dependencies(StructureBuilder)
        structure_builder_cls(document)

        total = len(self.processor_list)
        for index, processor in enumerate(self.processor_list, start=1):
            self._report_phase(f"processors {index}/{total}")
            processor(document)

        return document

    def _report_phase(self, phase: str) -> None:
        if self.phase_callback is not None:
            self.phase_callback(phase)

    def __call__(self, filepath: str | io.BytesIO):
        with self.filepath_to_str(filepath) as temp_path:
            document = self.build_document(temp_path)
            self.page_count = len(document.pages)
            self._report_phase("rendering")
            renderer = self.resolve_dependencies(self.renderer)
            rendered = renderer(document)
        return rendered
