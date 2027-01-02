"""The charts and diagrams of a Word file, put into its text before pandoc.

pandoc skips a native chart and a SmartArt diagram without a trace. This module
gives it a copy of the file where a chart is an ordinary SVG picture, and where
an object that cannot be drawn is a visible mark.

The copy takes edits of the bytes of the main part, at the places that expat
reports: a rebuilt tree would rename the namespace prefixes, and
`mc:Ignorable` refers to them by name.
"""

from __future__ import annotations

import logging
import posixpath
import re
import shutil
import zlib
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr
from zipfile import BadZipFile, ZipFile, ZipInfo

from raw2md.echarts import draw
from raw2md.engines.docx_charts import read_chart, relations
from raw2md.temp import work_dir

_logger = logging.getLogger("raw2md")

_WORK_PREFIX = "raw2md_docx_"
# Fixed, so a non-ASCII source still yields an ASCII path.
_COPY_NAME = "source.docx"

# RuntimeError covers an encrypted entry and an unknown compression.
_ARCHIVE_ERRORS = (OSError, BadZipFile, KeyError, EOFError, RuntimeError, zlib.error)

# The last step of the `graphicData` URI. `chartex` holds the newer types of
# Word, such as a waterfall or a funnel.
_KINDS = {"chart": "chart", "chartex": "chart", "diagram": "diagram"}
# A file without these strings skips the parsing.
_HINT_RE = re.compile(rb"uri\s*=\s*[\"'][^\"']*/(?:chart|chartex|diagram)[\"']")

_TAG_RE = re.compile(rb"</?([^\s/>]+)(?:[^\"'>]+|\"[^\"]*\"|'[^']*')*>")
# An attribute of a tag; the group is the name of a namespace declaration.
_ATTRIBUTE_RE = re.compile(
    rb"\s(?:(xmlns(?::[^\s=]+)?)|[^\s=/>]+)\s*=\s*(?:\"[^\"]*\"|'[^']*')"
)

# pandoc takes many times the size of this part in memory, so a larger one does
# not convert anyway.
_MAX_PART_BYTES = 256 * 1024 * 1024

_EMU_PER_PX = 9525
# The size that Word gives to a new chart, for an object without a size.
_DEFAULT_EXTENT = (5_486_400, 3_200_400)

_TRANSITIONAL = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
_PACKAGE_RELATIONS = "http://schemas.openxmlformats.org/package/2006/relationships"
_STRICT = {
    "w": "http://purl.oclc.org/ooxml/wordprocessingml/main",
    "wp": "http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing",
    "a": "http://purl.oclc.org/ooxml/drawingml/main",
    "pic": "http://purl.oclc.org/ooxml/drawingml/picture",
    "r": "http://purl.oclc.org/ooxml/officeDocument/relationships",
}

# pandoc escapes the brackets of a mark, and `\[...\]` reads as a formula.
_ESCAPED_MARK_RE = re.compile(
    r"\\\[((?:chart|diagram) not converted(?:: [^\n]*?)?)\\\]"
)


def unescape_marks(body: str) -> str:
    """The Markdown that pandoc wrote, with plain brackets around each mark."""
    return _ESCAPED_MARK_RE.sub(r"[\1]", body)


# --- The elements of the main part -----------------------------------------


@dataclass(eq=False, slots=True)
class _Node:
    """An element with its place in the bytes: the tags are inside the place."""

    namespace: str
    name: str
    attributes: Mapping[str, str]
    parent: _Node | None
    start: int
    end: int = 0
    children: list[_Node] = field(default_factory=list)
    holds_object: bool = False

    def get(self, name: str) -> str | None:
        """The attribute with this name, in any namespace."""
        found = (key for key in self.attributes if key.rpartition(" ")[2] == name)
        return self.attributes.get(next(found, name))

    def above(self, *names: str) -> _Node | None:
        """The nearest element around this one with one of the names."""
        node = self.parent
        while node is not None and node.name not in names:
            node = node.parent
        return node

    def child(self, name: str) -> _Node | None:
        return next((node for node in self.children if node.name == name), None)

    def has(self, *names: str) -> bool:
        return any(node.name in names or node.has(*names) for node in self.children)


def _graphics(data: bytes) -> list[_Node]:
    """The `graphicData` element of each chart and diagram, in text order.

    A paragraph without one is dropped from the tree as soon as it ends, so a
    long text does not fill the memory.
    """
    found: list[_Node] = []
    stack: list[_Node] = []
    parser = expat.ParserCreate(namespace_separator=" ")

    def start(tag: str, attributes: dict[str, str]) -> None:
        namespace, _, name = tag.rpartition(" ")
        parent = stack[-1] if stack else None
        node = _Node(namespace, name, attributes, parent, parser.CurrentByteIndex)
        if parent is not None:
            parent.children.append(node)
        stack.append(node)
        if name == "graphicData" and _kind(node) in _KINDS:
            found.append(node)
            for outer in stack:
                outer.holds_object = True

    def end(_tag: str) -> None:
        node = stack.pop()
        node.end = parser.CurrentByteIndex
        if node.name == "p" and node.parent is not None and not node.holds_object:
            node.parent.children.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(data, True)
    if found:
        root = found[0]
        while root.parent is not None:
            root = root.parent
        _complete_places(root, data)
    return found


def _complete_places(root: _Node, data: bytes) -> None:
    """Move each end from the place that expat reports to behind the end tag."""
    nodes = [root]
    while nodes:
        node = nodes.pop()
        nodes += node.children
        tag = _TAG_RE.match(data, node.start)
        # An empty element has no end tag.
        if tag is not None and not tag[0].endswith(b"/>"):
            tag = _TAG_RE.match(data, node.end)
        if tag is None:
            raise ValueError(f"no tag of {node.name} at its place")
        node.end = tag.end()


def _kind(graphic: _Node) -> str:
    return (graphic.get("uri") or "").rpartition("/")[2].lower()


@dataclass(frozen=True)
class _Object:
    """A chart or a diagram, and the elements around it that the edits need.

    `target` is the element that holds this object and nothing else. It is None
    for an object of a group, which stands beside other shapes.
    """

    graphic: _Node
    drawing: _Node
    paragraph: _Node
    target: _Node | None
    extent: tuple[int, int]
    hidden: bool

    @property
    def kind(self) -> str:
        return _KINDS[_kind(self.graphic)]


def _located(graphic: _Node) -> _Object | None:
    """The object of a `graphicData`; None for one that the text does not show."""
    drawing = graphic.above("drawing")
    paragraph = drawing.above("p") if drawing is not None else None
    if drawing is None or paragraph is None or drawing.above("del", "moveFrom"):
        return None
    frame = graphic.above("inline", "anchor", "graphicFrame", "drawing")
    assert frame is not None
    target: _Node | None = None
    if frame.parent is drawing:
        size = frame.child("extent")
        target = drawing
        while target.parent is not None and target.parent.name in {
            "Choice",
            "Fallback",
        }:
            outer = target.parent.parent
            assert outer is not None
            target = outer
    else:
        transform = frame.child("xfrm")
        size = transform.child("ext") if transform is not None else None
    return _Object(
        graphic=graphic,
        drawing=drawing,
        paragraph=paragraph,
        target=target,
        extent=_extent(size),
        # A text box stands in the file twice, and its second copy is there.
        hidden=paragraph.above("Fallback") is not None,
    )


def _extent(size: _Node | None) -> tuple[int, int]:
    sides = [(size.get(key) if size else None) or "" for key in ("cx", "cy")]
    if not all(re.fullmatch(r"[0-9]{1,10}", side) for side in sides):
        return _DEFAULT_EXTENT
    width, height = map(int, sides)
    if min(width, height) < _EMU_PER_PX:
        return _DEFAULT_EXTENT
    return width, height


# --- The edits -------------------------------------------------------------


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    text: bytes


def _ascii(xml: str) -> bytes:
    """The XML as character references, good for any encoding of the part."""
    return xml.encode("ascii", "xmlcharrefreplace")


def _names(drawing: _Node) -> dict[str, str]:
    return _STRICT if drawing.namespace == _STRICT["w"] else _TRANSITIONAL


def _mark(kind: str, title: str | None) -> str:
    if title is None:
        return f"[{kind} not converted]"
    # A bracket inside would end the mark early.
    title = title.translate(str.maketrans("[]", "()"))
    return f"[{kind} not converted: {title}]"


class _Editor:
    """Collects the edits of the main part and the pictures they refer to."""

    def __init__(self, archive: ZipFile, part: str, data: bytes) -> None:
        self._archive = archive
        self._part = part
        self._data = data
        links = list(relations(archive, part))
        self._charts = {
            relation: target
            for relation, kind, target in links
            if kind.lower() in _KINDS
        }
        # A new picture gives its name to a file and to a relationship.
        self._taken = {
            posixpath.basename(name).casefold() for name in archive.namelist()
        } | {relation.casefold() for relation, _, _ in links}
        self._drawn: dict[tuple[str, int, int], tuple[str | None, str | None]] = {}
        self.edits: list[_Edit] = []
        # The SVG by the name of its file, which is also its relationship.
        self.pictures: dict[str, str] = {}
        self.lost: list[str] = []

    def place(self, item: _Object) -> None:
        name, title = self._picture(item)
        target = item.target
        if name is not None:
            picture = self._drawing(item, name)
            if target is None:
                self._insert_paragraph(item, picture)
            else:
                self._put_in_own_run(target, picture)
            return
        fallback = target.child("Fallback") if target is not None else None
        if (
            target is not None
            and fallback is not None
            and fallback.has("blip", "imagedata")
        ):
            content = self._unwrapped(target, fallback)
            self.edits.append(_Edit(target.start, target.end, content))
            return
        if not item.hidden:
            self.lost.append(item.kind)
        self._insert_paragraph(
            item,
            f'<w:t xml:space="preserve">{escape(_mark(item.kind, title))}</w:t>',
        )
        if target is not None:
            self.edits.append(_Edit(target.start, target.end, b""))

    def result(self) -> bytes:
        """The main part with the edits in it."""
        parts: list[bytes] = []
        position = 0
        for edit in sorted(self.edits, key=lambda edit: (edit.start, edit.end)):
            # An edit inside an element that is already replaced has no place.
            if edit.start < position:
                continue
            parts += (self._data[position : edit.start], edit.text)
            position = edit.end
        return b"".join((*parts, self._data[position:]))

    def _unwrapped(self, target: _Node, fallback: _Node) -> bytes:
        """The content of the fallback, fit to stand without its wrappers.

        Each child takes the namespaces that the wrappers declare.
        """
        declared: dict[bytes, bytes] = {}
        for node in (target, fallback):
            tag = _TAG_RE.match(self._data, node.start)
            assert tag is not None
            for found in _ATTRIBUTE_RE.finditer(tag[0]):
                if found[1]:
                    declared[found[1]] = found[0]
        parts: list[bytes] = []
        position = fallback.children[0].start
        for child in fallback.children:
            tag = _TAG_RE.match(self._data, child.start)
            assert tag is not None
            own = {found[1] for found in _ATTRIBUTE_RE.finditer(tag[0])}
            added = (text for name, text in declared.items() if name not in own)
            parts += (self._data[position : tag.end(1)], *added)
            position = tag.end(1)
        parts.append(self._data[position : fallback.children[-1].end])
        return b"".join(parts)

    def _picture(self, item: _Object) -> tuple[str | None, str | None]:
        """The file name of the drawn chart, if it is drawn, and its title."""
        reference = item.graphic.child("chart")
        relation = reference.get("id") if reference else None
        part = self._charts.get(relation or "")
        if part is None:
            return None, None
        width, height = (round(side / _EMU_PER_PX) for side in item.extent)
        key = (part, width, height)
        if key not in self._drawn:
            chart = read_chart(self._archive, part, width, height, document=self._part)
            svg = draw(chart.option, width, height) if chart.option else None
            name = None
            if svg is not None:
                name = self._free_name()
                self.pictures[name] = svg
            self._drawn[key] = name, chart.title
        return self._drawn[key]

    def _free_name(self) -> str:
        number = len(self.pictures) + 1
        while f"chart{number}.svg" in self._taken:
            number += 1
        name = f"chart{number}.svg"
        self._taken.add(name)
        return name

    def _drawing(self, item: _Object, name: str) -> str:
        names = _names(item.drawing)
        frame = item.graphic.above("inline", "anchor", "graphicFrame")
        about = (frame.child("docPr") or frame.child("cNvPr")) if frame else None
        texts = "".join(
            f" {key}={quoteattr(text)}"
            for key in ("descr", "title")
            if about is not None and (text := about.get(key))
        )
        width, height = item.extent
        # pandoc looks a prefix up in the root and in the element itself, so
        # each element with a prefix of its own declares it.
        return (
            f'<w:drawing xmlns:w="{names["w"]}" xmlns:wp="{names["wp"]}">'
            f'<wp:inline xmlns:wp="{names["wp"]}">'
            f'<wp:extent cx="{width}" cy="{height}"/>'
            f'<wp:docPr id="0" name="{name}"{texts}/>'
            f'<a:graphic xmlns:a="{names["a"]}"><a:graphicData uri="{names["pic"]}">'
            f'<pic:pic xmlns:pic="{names["pic"]}"><pic:blipFill>'
            f'<a:blip xmlns:r="{names["r"]}" r:embed="{name}"/>'
            "</pic:blipFill></pic:pic></a:graphicData></a:graphic>"
            "</wp:inline></w:drawing>"
        )

    def _insert_paragraph(self, item: _Object, content: str) -> None:
        """Put the content into a paragraph of its own, ahead of the object's.

        A mark inside the paragraph would join its text, such as a caption.
        """
        start = item.paragraph.start
        namespace = _names(item.drawing)["w"]
        xml = f'<w:p xmlns:w="{namespace}"><w:r>{content}</w:r></w:p>'
        self.edits.append(_Edit(start, start, _ascii(xml)))

    def _put_in_own_run(self, target: _Node, picture: str) -> None:
        """Replace the target by the picture, apart from the rest of its run.

        pandoc takes one drawing of a run and drops the text beside it.
        """
        text = _ascii(picture)
        run = target.parent
        service = {"rPr", "lastRenderedPageBreak"}
        if (
            run is not None
            and run.name == "r"
            and any(
                node is not target and node.name not in service for node in run.children
            )
        ):
            tag = _TAG_RE.match(self._data, run.start)
            assert tag is not None
            # The whole tag, with the namespaces that the run may declare.
            opening, closing = tag[0], b"</" + tag[1] + b">"
            style = run.child("rPr")
            kept = self._data[style.start : style.end] if style else b""
            text = closing + opening + text + closing + opening + kept
        self.edits.append(_Edit(target.start, target.end, text))


# --- The copy --------------------------------------------------------------


@dataclass(frozen=True)
class _Changes:
    """The changed and the new parts of the copy, and the kinds of its marks.

    `charts` holds the file names of the drawn charts.
    """

    parts: dict[str, bytes]
    lost: list[str]
    charts: tuple[str, ...]


def _changes(archive: ZipFile) -> _Changes | None:
    """The changes of the file; None when it holds no chart and no diagram."""
    part = next(
        (
            target
            for _, kind, target in relations(archive, "")
            if kind == "officeDocument"
        ),
        None,
    )
    if part is None:
        return None
    if archive.getinfo(part).file_size > _MAX_PART_BYTES:
        raise ValueError(f"{part} is too large")
    data = archive.read(part)
    if not _HINT_RE.search(data):
        return None
    items: dict[int, _Object] = {}
    for item in filter(None, map(_located, _graphics(data))):
        # The branches of one `AlternateContent` hold the same object.
        items.setdefault((item.target or item.graphic).start, item)
    if not items:
        return None
    editor = _Editor(archive, part, data)
    for item in items.values():
        editor.place(item)
    parts = {part: editor.result()}
    folder, name = posixpath.split(part)
    if editor.pictures:
        links = posixpath.join(folder, "_rels", f"{name}.rels")
        parts[links] = _with_relations(archive.read(links), editor.pictures)
    for content in parts.values():
        expat.ParserCreate(namespace_separator=" ").Parse(content, True)
    for picture, svg in editor.pictures.items():
        parts[posixpath.join(folder, "media", picture)] = svg.encode("utf-8")
    return _Changes(parts, editor.lost, tuple(editor.pictures))


def _with_relations(data: bytes, pictures: dict[str, str]) -> bytes:
    links = "".join(
        f'<Relationship xmlns="{_PACKAGE_RELATIONS}" Id="{name}" '
        f'Type="{_TRANSITIONAL["r"]}/image" Target="media/{name}"/>'
        for name in pictures
    )
    end = data.rindex(b"</")
    return data[:end] + links.encode("ascii") + data[end:]


def _write_copy(source: Path, parts: dict[str, bytes], copy: Path) -> None:
    with ZipFile(source) as archive, ZipFile(copy, "w") as target:
        for name in dict.fromkeys(archive.namelist()):
            if name in parts:
                continue
            entry = ZipInfo(name)
            entry.file_size = archive.getinfo(name).file_size
            with archive.open(name) as read, target.open(entry, "w") as write:
                shutil.copyfileobj(read, write)
        for name, content in parts.items():
            target.writestr(ZipInfo(name), content)


@dataclass(frozen=True)
class PandocInput:
    """The file that pandoc reads, and the names of the charts drawn into it."""

    path: Path
    charts: tuple[str, ...] = ()


@contextmanager
def file_for_pandoc(source: Path, temp_root: Path) -> Iterator[PandocInput]:
    """Yield the file that pandoc reads in place of this Word file.

    It is a copy with the charts as pictures and with marks, removed on exit,
    or the source itself when there is nothing to put in. A failure leaves the
    source too: the text without its charts is worth more than no result.
    """
    with ExitStack() as stack:
        result = PandocInput(source)
        try:
            with ZipFile(source) as archive:
                changes = _changes(archive)
            if changes is not None:
                folder = stack.enter_context(work_dir(temp_root, _WORK_PREFIX))
                _write_copy(source, changes.parts, folder / _COPY_NAME)
                result = PandocInput(folder / _COPY_NAME, changes.charts)
                _warn_of_marks(source, changes.lost)
        except (*_ARCHIVE_ERRORS, expat.ExpatError, ValueError) as error:
            _logger.warning(
                "could not put the charts and diagrams of %s into the text: %s",
                source.name,
                error,
            )
        yield result


def _warn_of_marks(source: Path, lost: list[str]) -> None:
    if not lost:
        return
    counts = [
        f"{lost.count(kind)} {kind}{'s' if lost.count(kind) > 1 else ''}"
        for kind in dict.fromkeys(_KINDS.values())
        if kind in lost
    ]
    _logger.warning(
        "%s: not converted, marked in the text: %s", source.name, ", ".join(counts)
    )
