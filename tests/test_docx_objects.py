"""The charts and diagrams of a Word file reach the text as pictures or marks."""

from __future__ import annotations

import base64
import io
import logging
import re
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from conftest import make_run_config
from docx_chart_xml import (
    CATEGORY_AXES,
    OFFICE_RELATION,
    RELATIONS_NS,
    chart,
    group,
    series,
    title,
)

from raw2md.cleaner import clean, clean_in_place
from raw2md.cleaning.options import CleanOptions
from raw2md.engines import (
    ConversionError,
    ConversionResult,
    ConvertOptions,
    EngineRegistry,
    PandocEngine,
    docx_objects,
)
from raw2md.engines.docx_objects import PandocInput, file_for_pandoc
from raw2md.header import ConversionMethod, ResultStatus, strip_own_header
from raw2md.mdtext.lines import is_lost_object_line
from raw2md.pipeline import RunContext, process_file
from raw2md.queue import QueueItem

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006"
_CHARTEX = "http://schemas.microsoft.com/office/drawing/2014/chartex"
_ROOT = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    f' xmlns:wp="{_DRAWING}/wordprocessingDrawing" xmlns:a="{_DRAWING}/main"'
    f' xmlns:pic="{_DRAWING}/picture" xmlns:c="{_DRAWING}/chart"'
    f' xmlns:dgm="{_DRAWING}/diagram" xmlns:r="{OFFICE_RELATION}"'
    ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    ' xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"'
    ' xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'
    f' xmlns:cx="{_CHARTEX}"'
    ' xmlns:v="urn:schemas-microsoft-com:vml" mc:Ignorable="w14">'
)
_COLUMNS = '<c:barDir val="col"/><c:grouping val="clustered"/>'
_FLOW = chart(
    group("barChart", series("Flow", [12, 15, 9]), settings=_COLUMNS) + CATEGORY_AXES,
    head=title("Pump flow"),
)
_RADAR = chart(
    group("radarChart", series("Flow", [12, 15, 9])) + CATEGORY_AXES,
    head=title("Расход [max] *by* month"),
)
_STEPS = (
    f'<cx:chartSpace xmlns:cx="{_CHARTEX}" xmlns:a="{_DRAWING}/main"><cx:chartData>'
    '<cx:data id="0"><cx:numDim type="val"><cx:lvl ptCount="1"><cx:pt idx="0">5'
    "</cx:pt></cx:lvl></cx:numDim></cx:data></cx:chartData><cx:chart><cx:title>"
    "<cx:tx><cx:rich><a:p><a:r><a:t>Cost steps</a:t></a:r></a:p></cx:rich></cx:tx>"
    '</cx:title><cx:plotArea><cx:plotAreaRegion><cx:series layoutId="waterfall">'
    '<cx:dataId val="0"/></cx:series></cx:plotAreaRegion><cx:axis id="0"/>'
    "</cx:plotArea></cx:chart></cx:chartSpace>"
)
_RELATIONS = {
    "rId1": ("chart", "charts/chart1.xml"),
    "rId2": ("chart", "charts/chart2.xml"),
    "rId3": ("image", "media/photo.png"),
    "rId4": ("chartEx", "charts/chartEx1.xml"),
}


def _text(text: str) -> str:
    return f'<w:t xml:space="preserve">{escape(text)}</w:t>'


def _run(*content: str) -> str:
    return f"<w:r><w:rPr><w:noProof/></w:rPr>{''.join(content)}</w:r>"


def _paragraph(*content: str, style: str = "") -> str:
    settings = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f'<w:p w14:paraId="00000001">{settings}{"".join(content)}</w:p>'


def _graphic(uri: str, content: str) -> str:
    return (
        f'<a:graphic><a:graphicData uri="{uri}">{content}</a:graphicData></a:graphic>'
    )


def _inline(
    graphic: str, size: str = 'cx="3810000" cy="1905000"', alt: str = ""
) -> str:
    return (
        f"<w:drawing><wp:inline><wp:extent {size}/>"
        f'<wp:docPr id="1" name="a &gt; b > c" descr={quoteattr(alt)}/>'
        f"<wp:cNvGraphicFramePr/>{graphic}</wp:inline></w:drawing>"
    )


def _chart_graphic(relation: str = "rId1") -> str:
    return _graphic(f"{_DRAWING}/chart", f'<c:chart r:id="{relation}"/>')


def _chart(relation: str = "rId1", **options: str) -> str:
    return _inline(_chart_graphic(relation), **options)


_DIAGRAM = _inline(_graphic(f"{_DRAWING}/diagram", '<dgm:relIds r:dm="rId9"/>'))
_PHOTO = _inline(
    _graphic(
        f"{_DRAWING}/picture",
        '<pic:pic><pic:blipFill><a:blip r:embed="rId3"/></pic:blipFill></pic:pic>',
    )
)
_WATERFALL = _inline(
    _graphic(
        _CHARTEX,
        '<cx:chart r:id="rId4"/>',
    )
)


def _alternate(choice: str, fallback: str, requires: str = "cx1") -> str:
    return (
        f'<mc:AlternateContent><mc:Choice xmlns:cx1="urn:x" Requires="{requires}">'
        f"{choice}</mc:Choice><mc:Fallback>{fallback}</mc:Fallback>"
        "</mc:AlternateContent>"
    )


def _docx(
    folder: Path, *body: str, root: str = _ROOT, extra: dict[str, bytes] | None = None
) -> Path:
    links = "".join(
        f'<Relationship Id="{key}" Type="{OFFICE_RELATION}/{kind}" Target="{target}"/>'
        for key, (kind, target) in _RELATIONS.items()
    )
    parts: dict[str, str | bytes] = {
        "_rels/.rels": (
            f'<Relationships xmlns="{RELATIONS_NS}"><Relationship Id="rId1" '
            f'Type="{OFFICE_RELATION}/officeDocument" Target="/word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f"{root}<w:body>{''.join(body)}</w:body></w:document>"
        ),
        "word/_rels/document.xml.rels": (
            f'<Relationships xmlns="{RELATIONS_NS}">{links}</Relationships>'
        ),
        "word/charts/chart1.xml": _FLOW,
        "word/charts/chart2.xml": _RADAR,
        "word/charts/chartEx1.xml": _STEPS,
        "word/media/photo.png": _PNG,
        **(extra or {}),
    }
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "doc.docx"
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return source


def _convert(
    tmp_path: Path, source: Path, *, extract_media: bool = True
) -> ConversionResult:
    engine = PandocEngine(tmp_path / "temp")
    if not engine.available():
        pytest.skip("pandoc is not available")
    return engine.convert(
        source, tmp_path / "media", ConvertOptions(extract_media=extract_media)
    )


def _blocks(result: ConversionResult) -> list[str]:
    """The blocks of the body, with a picture shown as its name and its size."""
    body = re.sub(
        r'<img src="[^"]*?/([^/"]+)"[^>]*?style="([^"]*)"[^>]*>',
        r"<\1 \2>",
        result.body,
    )
    body = re.sub(r"!\[[^\]]*\]\([^)]*?/([^/)]+)\)", r"<\1>", body)
    return body.strip().split("\n\n")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    ]


_CAPTION = _paragraph(_run(_text("Figure 1. Flow of the pump.")), style="Caption")
_PICTURE = "<chart1.svg width:4.16667in;height:2.08333in>"


def _text_box(content: str) -> str:
    """A text box as Word writes it: the content stands in both branches."""
    box = f"<w:txbxContent>{content}</w:txbxContent>"
    shape = _graphic(
        "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        f"<wps:wsp><wps:txbx>{box}</wps:txbx></wps:wsp>",
    )
    return _alternate(
        _inline(shape),
        f"<w:pict><v:shape><v:textbox>{box}</v:textbox></v:shape></w:pict>",
        "wps",
    )


def _shape_group(graphic: str) -> str:
    frame = (
        '<wpg:wgp><wpg:graphicFrame><wpg:xfrm><a:off x="0" y="0"/>'
        f'<a:ext cx="3810000" cy="1905000"/></wpg:xfrm>{graphic}'
        "</wpg:graphicFrame></wpg:wgp>"
    )
    uri = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
    return _inline(_graphic(uri, frame), size='cx="9525000" cy="9525000"')


def _parts(path: Path) -> dict[str, bytes]:
    with ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# --- Pictures ---


def test_a_chart_is_a_picture_of_its_size_in_its_place(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_text("Before."))),
        _paragraph(_run(_chart())),
        _CAPTION,
    )

    result = _convert(tmp_path, source)

    assert _blocks(result) == ["Before.", _PICTURE, "Figure 1. Flow of the pump."]
    assert result.media == ("media/chart1.svg",)
    assert result.charts == result.media
    svg = (tmp_path / "media/media/chart1.svg").read_text(encoding="utf-8")
    assert 'width="400" height="200"' in svg
    assert "Pump flow" in svg
    assert _warnings(caplog) == []


def test_two_references_to_a_chart_share_the_picture(tmp_path: Path) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_chart())),
        _paragraph(_run(_text("Between."))),
        _paragraph(_run(_chart())),
    )

    result = _convert(tmp_path, source)

    assert _blocks(result) == [_PICTURE, "Between.", _PICTURE]
    assert result.media == ("media/chart1.svg",)


def test_a_chart_shares_its_run_with_text_and_another_chart(tmp_path: Path) -> None:
    small = _chart(size='cx="1905000" cy="1905000"')
    source = _docx(
        tmp_path,
        _paragraph(
            _run(_text("left "), _chart(), _text(" middle "), small, _text(" end"))
        ),
    )

    result = _convert(tmp_path, source)

    assert _blocks(result) == [
        f"left {_PICTURE} middle <chart2.svg width:2.08333in;height:2.08333in> end"
    ]


def test_a_split_run_keeps_the_namespaces_that_it_declares(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    after = '<w:t q:id="1">After.</w:t>'
    run = _run(_chart(), after).replace("<w:r>", '<w:r xmlns:q="urn:q">')
    source = _docx(tmp_path, _paragraph(run))

    result = _convert(tmp_path, source)

    assert result.media == ("media/chart1.svg",)
    assert _warnings(caplog) == []


def test_the_description_of_a_chart_stays_with_the_picture(tmp_path: Path) -> None:
    source = _docx(tmp_path, _paragraph(_run(_chart(alt='Flow "A" < B & C'))))

    body = _convert(tmp_path, source).body

    assert 'alt="Flow &quot;A&quot; &lt; B &amp; C"' in body


def test_a_taken_picture_name_is_not_reused(tmp_path: Path) -> None:
    extra = {"word/media/Chart1.SVG": b"<svg/>", "media/chart2.svg": b"<svg/>"}
    source = _docx(
        tmp_path, _paragraph(_run(_chart())), _paragraph(_run(_PHOTO)), extra=extra
    )

    with file_for_pandoc(source, tmp_path / "temp") as given:
        parts = _parts(given.path)
        assert given.charts == ("chart3.svg",)

    assert parts["word/media/Chart1.SVG"] == b"<svg/>"
    assert parts["media/chart2.svg"] == b"<svg/>"
    assert b"Pump flow" in parts["word/media/chart3.svg"]


def test_a_picture_name_is_not_the_id_of_a_relationship(tmp_path: Path) -> None:
    source = _docx(tmp_path, _paragraph(_run(_chart())))
    parts = _parts(source)
    links = "word/_rels/document.xml.rels"
    taken = (
        f'<Relationship Id="chart1.svg" Type="{OFFICE_RELATION}/image" '
        'Target="media/photo.png"/></Relationships>'
    )
    parts[links] = parts[links].replace(b"</Relationships>", taken.encode())
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)

    with file_for_pandoc(source, tmp_path / "temp") as given:
        copy = _parts(given.path)

    assert copy[links].count(b'Id="chart1.svg"') == 1
    assert b"Pump flow" in copy["word/media/chart2.svg"]


def test_a_chart_in_a_group_stands_ahead_of_its_paragraph(tmp_path: Path) -> None:
    group_with_chart = _alternate(_shape_group(_chart_graphic()), "<w:pict/>", "wpg")
    source = _docx(tmp_path, _paragraph(_run(_text("Text.")), _run(group_with_chart)))

    assert _blocks(_convert(tmp_path, source)) == [_PICTURE, "Text."]


def test_a_chart_is_drawn_when_the_root_declares_no_drawing_prefix(
    tmp_path: Path,
) -> None:
    drawing = _chart().replace(
        "<w:drawing>",
        _ROOT.replace("<w:document", "<w:drawing").replace(' mc:Ignorable="w14"', ""),
    )
    root = _ROOT.partition(" xmlns:wp=")[0] + ">"
    body = f"<w:p><w:r>{drawing}</w:r></w:p>"

    assert _blocks(_convert(tmp_path, _docx(tmp_path, body, root=root))) == [_PICTURE]


def test_a_chart_of_a_strict_file_is_drawn(tmp_path: Path) -> None:
    root = re.sub(
        r"http://schemas\.openxmlformats\.org/(\w+)/2006/(?!markup)",
        r"http://purl.oclc.org/ooxml/\1/",
        _ROOT,
    )
    chart_drawing = _chart().replace(_DRAWING, "http://purl.oclc.org/ooxml/drawingml")
    source = _docx(tmp_path, _paragraph(_run(chart_drawing)), root=root)

    assert _blocks(_convert(tmp_path, source)) == [_PICTURE]


# --- Marks ---


def test_a_chart_of_another_type_is_a_mark_with_its_title(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_chart("rId2"))),
        _paragraph(_run(_text("After."))),
        _paragraph(_run(_DIAGRAM)),
    )

    result = _convert(tmp_path, source)

    assert _blocks(result) == [
        r"[chart not converted: Расход (max) \*by\* month]",
        "After.",
        "[diagram not converted]",
    ]
    assert result.media == ()
    assert _warnings(caplog) == [
        "doc.docx: not converted, marked in the text: 1 chart, 1 diagram"
    ]


def test_a_mark_does_not_join_the_text_of_its_paragraph(tmp_path: Path) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_text("Figure 1. ")), _run(_DIAGRAM), _run(_text("Flow."))),
    )

    assert _blocks(_convert(tmp_path, source)) == [
        "[diagram not converted]",
        "Figure 1. Flow.",
    ]


def test_a_chart_without_its_part_is_a_mark(tmp_path: Path) -> None:
    source = _docx(tmp_path, _paragraph(_run(_chart("rId77"))))

    assert _blocks(_convert(tmp_path, source)) == ["[chart not converted]"]


def test_a_newer_chart_type_is_one_mark_in_place_of_its_fallback_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    note = _paragraph(_run(_text("This chart is not available in your version.")))
    source = _docx(
        tmp_path,
        _paragraph(
            _run(
                _alternate(
                    _WATERFALL,
                    "<w:pict><v:rect><v:textbox><w:txbxContent>"
                    f"{note}</w:txbxContent></v:textbox></v:rect></w:pict>",
                )
            )
        ),
        _paragraph(_run(_text("After."))),
    )

    assert _blocks(_convert(tmp_path, source)) == [
        "[chart not converted: Cost steps]",
        "After.",
    ]
    assert _warnings(caplog) == ["doc.docx: not converted, marked in the text: 1 chart"]


def test_the_fallback_picture_of_a_newer_chart_type_stays(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _docx(tmp_path, _paragraph(_run(_alternate(_WATERFALL, _PHOTO))))

    result = _convert(tmp_path, source)

    assert result.media == ("media/photo.png",)
    assert result.charts == ()
    assert _blocks(result) == ["<photo.png width:4.16667in;height:2.08333in>"]
    assert _warnings(caplog) == []


def test_the_fallback_picture_keeps_the_namespaces_of_its_wrappers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    picture = _PHOTO.replace("<w:drawing>", '<w:drawing q:id="1">')
    wrapped = _alternate(_WATERFALL, picture).replace(
        "<mc:Fallback>", '<mc:Fallback xmlns:q="urn:q">'
    )
    source = _docx(
        tmp_path, _paragraph(_run(wrapped)), _paragraph(_run(_chart("rId1")))
    )

    result = _convert(tmp_path, source)

    assert sorted(result.media) == ["media/chart1.svg", "media/photo.png"]
    assert _warnings(caplog) == []


def test_an_object_of_a_text_box_is_counted_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _docx(
        tmp_path,
        _paragraph(
            _run(
                _text_box(
                    _paragraph(_run(_text("Inside."))) + _paragraph(_run(_DIAGRAM))
                )
            )
        ),
    )

    with file_for_pandoc(source, tmp_path / "temp") as given:
        text = _parts(given.path)["word/document.xml"]

    assert text.count(b"[diagram not converted]") == 2
    assert text.count(b"Inside.") == 2
    assert _warnings(caplog) == [
        "doc.docx: not converted, marked in the text: 1 diagram"
    ]


def test_an_object_in_a_table_cell_stays_in_the_cell(tmp_path: Path) -> None:
    def cell(content: str) -> str:
        return f"<w:tc>{_paragraph(_run(content))}</w:tc>"

    source = _docx(
        tmp_path,
        "<w:tbl><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>"
        f"<w:tr>{cell(_text('one'))}{cell(_text('two'))}</w:tr>"
        f"<w:tr>{cell(_chart())}{cell(_DIAGRAM)}</w:tr></w:tbl>",
    )

    last = _blocks(_convert(tmp_path, source))[-1].splitlines()[-1]

    assert last == f"| {_PICTURE} | [diagram not converted] |"


def test_a_deleted_object_leaves_no_mark(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    deleted = f'<w:del w:id="1" w:author="A">{_run(_DIAGRAM)}</w:del>'
    source = _docx(tmp_path, _paragraph(_run(_text("Text.")), deleted))

    with file_for_pandoc(source, tmp_path / "temp") as given:
        assert given == PandocInput(source)
    assert _warnings(caplog) == []


_NUMBERING = (
    '<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
    '2006/main"><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
    '<w:numFmt w:val="bullet"/><w:lvlText w:val="-"/></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'
)


@pytest.mark.parametrize("place", ["paragraphs", "list", "cell"])
def test_cleaning_keeps_each_mark_that_the_warning_counts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, place: str
) -> None:
    paragraph = _paragraph(_run(_DIAGRAM))
    item = (
        '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
        f"</w:pPr>{_run(_DIAGRAM)}</w:p>"
    )
    table = (
        "<w:tbl><w:tblGrid><w:gridCol/></w:tblGrid>"
        f"<w:tr><w:tc>{_paragraph(_run(_text('one')))}</w:tc></w:tr>"
        f"<w:tr><w:tc>{paragraph * 3}</w:tc></w:tr></w:tbl>"
    )
    content = {"paragraphs": paragraph * 3, "list": item * 3, "cell": table}
    source = _docx(
        tmp_path, content[place], extra={"word/numbering.xml": _NUMBERING.encode()}
    )
    body = _convert(tmp_path, source).body

    cleaned = clean(body, CleanOptions(method=ConversionMethod.PANDOC))

    assert _warnings(caplog) == [
        "doc.docx: not converted, marked in the text: 3 diagrams"
    ]
    assert cleaned.count("[diagram not converted]") == 3
    marked = [
        part.strip(" |")
        for line in cleaned.splitlines()
        for part in line.split("<br>")
        if "not converted" in part
    ]
    assert len(marked) == 3
    assert all(is_lost_object_line(part) for part in marked)


@pytest.mark.parametrize("relation", ["rId1", "rId2"])
def test_cleaning_keeps_a_picture_and_a_mark(tmp_path: Path, relation: str) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_text("Before."))),
        _paragraph(_run(_chart(relation))),
        _paragraph(_run(_DIAGRAM)),
        _CAPTION,
    )
    body = _convert(tmp_path, source).body
    options = CleanOptions(method=ConversionMethod.PANDOC)

    once = clean_in_place(body, options)
    again = clean_in_place(once, CleanOptions(method=ConversionMethod.CLEAN))

    assert once == body
    assert again == body


# --- The rest of the file ---


def test_the_text_around_the_objects_does_not_change(tmp_path: Path) -> None:
    text = [
        _paragraph(_run(_text(f"Line {number} > <b> & \u0436."))) for number in range(4)
    ]
    objects = [
        _paragraph(_run(_chart())),
        _paragraph(_run(_DIAGRAM)),
        _paragraph(_run(_alternate(_WATERFALL, "<w:pict/>"))),
    ]
    mixed = [part for pair in zip(text, objects, strict=False) for part in pair]

    plain = _blocks(_convert(tmp_path, _docx(tmp_path / "plain", *text)))
    result = _blocks(_convert(tmp_path, _docx(tmp_path / "mixed", *mixed, text[3])))

    assert result == [
        plain[0],
        _PICTURE,
        plain[1],
        "[diagram not converted]",
        plain[2],
        "[chart not converted: Cost steps]",
        plain[3],
    ]


def test_the_copy_changes_only_the_edited_parts(tmp_path: Path) -> None:
    source = _docx(
        tmp_path, _paragraph(_run(_text("Before."))), _paragraph(_run(_chart()))
    )
    before = _parts(source)

    with file_for_pandoc(source, tmp_path / "temp") as given:
        after = _parts(given.path)

    edited = {"word/document.xml", "word/_rels/document.xml.rels"}
    assert after.keys() == before.keys() | {"word/media/chart1.svg"}
    assert {name for name in before if before[name] != after[name]} == edited
    assert b'mc:Ignorable="w14"' in after["word/document.xml"]


def test_the_same_file_gives_the_same_copy(tmp_path: Path) -> None:
    source = _docx(tmp_path, _paragraph(_run(_chart())), _paragraph(_run(_DIAGRAM)))

    copies = []
    for _ in range(2):
        with file_for_pandoc(source, tmp_path / "temp") as given:
            copies.append(given.path.read_bytes())

    assert copies[0] == copies[1]


def test_a_file_without_objects_is_read_without_a_copy(tmp_path: Path) -> None:
    source = _docx(tmp_path, _paragraph(_run(_text("Text."))), _paragraph(_run(_PHOTO)))

    with file_for_pandoc(source, tmp_path / "temp") as given:
        assert given == PandocInput(source)
    assert not (tmp_path / "temp").exists()


def test_without_images_a_chart_leaves_no_picture_and_no_mark(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _docx(
        tmp_path,
        _paragraph(_run(_text("Text."))),
        _paragraph(_run(_chart())),
        _paragraph(_run(_DIAGRAM)),
    )

    result = _convert(tmp_path, source, extract_media=False)

    assert result.body.strip() == "Text."
    assert result.media == ()
    assert _warnings(caplog) == []
    assert not (tmp_path / "temp").exists()


# --- Failures ---


def test_broken_xml_after_the_edits_leaves_the_source(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _docx(
        tmp_path, _paragraph(_run(_text("Text."))), _paragraph(_run(_DIAGRAM))
    )
    monkeypatch.setattr(docx_objects, "escape", lambda _text: "<broken")

    with file_for_pandoc(source, tmp_path / "temp") as given:
        assert given == PandocInput(source)

    (warning,) = _warnings(caplog)
    assert warning.startswith("could not put the charts and diagrams of doc.docx")


def test_a_failed_copy_leaves_the_source(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object) -> None:
        raise OSError("no space left")

    source = _docx(tmp_path, _paragraph(_run(_chart())))
    monkeypatch.setattr(docx_objects, "_write_copy", fail)

    with file_for_pandoc(source, tmp_path / "temp") as given:
        assert given == PandocInput(source)

    assert list((tmp_path / "temp").iterdir()) == []
    (warning,) = _warnings(caplog)
    assert warning.endswith("no space left")


def test_the_copy_is_removed_after_a_pandoc_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies: list[Path] = []

    def fail(path: Path, *_args: object) -> str:
        assert path.is_file()
        copies.append(path)
        raise ConversionError("pandoc failed")

    source = _docx(tmp_path, _paragraph(_run(_chart())))
    monkeypatch.setattr("raw2md.engines.pandoc._folded_tree", fail)

    with pytest.raises(ConversionError, match="pandoc failed"):
        _convert(tmp_path, source)

    assert copies != [source]
    assert list((tmp_path / "temp").iterdir()) == []


# --- The whole run ---


def test_a_run_writes_the_picture_beside_the_result(tmp_path: Path) -> None:
    engine = PandocEngine(tmp_path / "temp")
    if not engine.available():
        pytest.skip("pandoc is not available")
    text = [
        _paragraph(_run(_text(f"The pump moves the water of tank {n}.")))
        for n in range(1, 9)
    ]
    source = _docx(
        tmp_path,
        *text,
        _paragraph(_run(_chart())),
        _paragraph(_run(_PHOTO)),
        _paragraph(_run(_chart("rId2"))),
    )
    context = RunContext(
        config=make_run_config(source),
        registry=EngineRegistry([engine]),
        log_stream=None,
        progress_stream=io.StringIO(),
    )

    result = process_file(QueueItem(source=source, include_extension=False), context)

    _, body = strip_own_header((tmp_path / "doc.md").read_text(encoding="utf-8"))
    assert result.status is ResultStatus.OK
    assert re.findall(r'src="([^"]*)"', body) == [
        "doc/Chart_1.svg",
        "doc/Picture_2.png",
    ]
    assert "\n[chart not converted: " in body
    names = {path.name for path in (tmp_path / "doc").iterdir()}
    assert names == {"Chart_1.svg", "Picture_2.png"}
    assert (tmp_path / "doc/Picture_2.png").read_bytes() == _PNG
