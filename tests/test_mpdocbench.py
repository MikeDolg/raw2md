"""Tests for the MPDocBench runner under benchmarks/mpdocbench/scripts/."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pypdfium2
import pypdfium2.raw as pdfium_raw
import pytest
import yaml
from mpdocbench import cli, convert, fetch, pdfs, report, scoring
from mpdocbench.pins import (
    BenchmarkError,
    DataDir,
    Document,
    Pins,
    RunDir,
    dump_yaml,
    load_pins,
    read_annotation,
    select_documents,
    system_name,
)
from PIL import Image

_HEADER = """---
raw2md_version: 0.1.0
source: done.pdf
engine: marker
inspection: none
post: none
converted_at: 2026-09-18
source_hash: fX3kQ9wLm2Rt7vBn0sYd4Hc8JpZe6Ua1Gi5KoNq_T2w
status: ok
---
"""
_COLORS = [(220, 30, 30), (30, 220, 30), (30, 30, 220), (220, 220, 30)]


def _jpeg(index: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), _COLORS[index % len(_COLORS)]).save(
        buffer, format="JPEG", quality=90
    )
    return buffer.getvalue()


def _entry(name: str, pages: list[int], language: str = "english") -> dict[str, Any]:
    return {
        "page_info": {
            "image_path": f"{name}.pdf",
            "images_list": [f"images/{name}/page_{n}.jpg" for n in pages],
            "page_attribute": {"language": language, "data_source": "book"},
        }
    }


def _annotation(path: Path, entries: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def _pages(images: Path, name: str, count: int) -> list[bytes]:
    folder = images / name
    folder.mkdir(parents=True)
    written = []
    for number in range(1, count + 1):
        data = _jpeg(number)
        (folder / f"page_{number}.jpg").write_bytes(data)
        written.append(data)
    return written


def _pins(**changes: Any) -> Pins:
    return replace(load_pins(), **changes)


# --- pins and annotation -------------------------------------------------------


def test_the_shipped_pins_load_and_name_known_metrics() -> None:
    pins = load_pins()
    assert pins.dataset_documents == 420
    assert len(pins.slidevqa_decks) == 11
    for element, names in pins.metrics.items():
        assert all(pins.aggregate(element, name) for name in names)


def test_read_annotation_takes_one_language_and_sorts_by_name(tmp_path: Path) -> None:
    path = _annotation(
        tmp_path / "a.json",
        [
            _entry("b_eng", [1]),
            _entry("a_chn", [1, 2], "chinese"),
            _entry("a_eng", [2, 1]),
        ],
    )
    assert [d.name for d in read_annotation(path)] == ["a_chn", "a_eng", "b_eng"]
    english = read_annotation(path, "english")
    assert [d.name for d in english] == ["a_eng", "b_eng"]
    assert english[0].pages == ("page_2.jpg", "page_1.jpg")
    assert [d.name for d in read_annotation(path, "chinese")] == ["a_chn"]


def test_read_annotation_refuses_a_document_named_twice(tmp_path: Path) -> None:
    path = _annotation(tmp_path / "a.json", [_entry("doc", [1]), _entry("doc", [2])])
    with pytest.raises(BenchmarkError, match="twice"):
        read_annotation(path)


# --- fetch ---------------------------------------------------------------------


def _archive(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return path


def test_extract_pages_applies_the_renames_and_skips_foreign_members(
    tmp_path: Path,
) -> None:
    archive = _archive(
        tmp_path / "data.zip",
        {
            "images/doc/page_1.jpg": b"one",
            "images/typo/paeg_1.jpg": b"two",
            "images/.DS_Store": b"junk",
            "images/../escape.jpg": b"out",
        },
    )
    images = tmp_path / "images"
    count = fetch.extract_pages(archive, images, {"typo/paeg_1.jpg": "typo/page_1.jpg"})
    assert count == 2
    assert (images / "doc" / "page_1.jpg").read_bytes() == b"one"
    assert (images / "typo" / "page_1.jpg").read_bytes() == b"two"
    assert not (images / "typo" / "paeg_1.jpg").exists()
    assert not (tmp_path / "escape.jpg").exists()


def test_download_archive_refuses_bytes_that_miss_the_pin(tmp_path: Path) -> None:
    source = _archive(tmp_path / "source.zip", {"images/doc/page_1.jpg": b"x"})
    data = DataDir(tmp_path / "data")
    data.root.mkdir()
    pins = _pins(dataset_url=source.as_uri(), dataset_sha256="0" * 64)
    with pytest.raises(BenchmarkError, match="hashes to"):
        fetch.download_archive(pins, data)
    assert not list(data.root.iterdir())


def test_download_archive_keeps_bytes_that_match_the_pin(tmp_path: Path) -> None:
    source = _archive(tmp_path / "source.zip", {"images/doc/page_1.jpg": b"x"})
    data = DataDir(tmp_path / "data")
    data.root.mkdir()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    pins = _pins(dataset_url=source.as_uri(), dataset_sha256=digest)
    assert fetch.download_archive(pins, data).read_bytes() == source.read_bytes()


def test_missing_documents_names_a_document_short_of_one_page(tmp_path: Path) -> None:
    images = tmp_path / "images"
    _pages(images, "whole", 2)
    _pages(images, "short", 1)
    documents = [
        Document("whole", ("page_1.jpg", "page_2.jpg"), "english"),
        Document("short", ("page_1.jpg", "page_2.jpg"), "english"),
        Document("absent", ("page_1.jpg",), "english"),
    ]
    assert fetch.missing_documents(images, documents) == ["short", "absent"]


def test_needs_archive_when_an_archive_page_is_gone_after_extraction(
    tmp_path: Path,
) -> None:
    images = tmp_path / "images"
    _pages(images, "book", 2)
    deck = next(iter(load_pins().slidevqa_decks))
    pins = _pins(dataset_sha256="a" * 64)
    documents = [
        Document("book", ("page_1.jpg", "page_2.jpg"), "english"),
        Document(deck, ("page_1.jpg",), "english"),
    ]
    record = {"archive_sha256": "a" * 64}
    assert not fetch.needs_archive(record, pins, images, documents)
    assert fetch.needs_archive({"archive_sha256": "b" * 64}, pins, images, documents)
    (images / "book" / "page_2.jpg").unlink()
    assert fetch.needs_archive(record, pins, images, documents)


class _Column:
    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def to_pylist(self) -> list[Any]:
        return self._values

    def __getitem__(self, index: int) -> Any:
        value = self._values[index]
        return type("Cell", (), {"as_py": lambda _self: value})()


class _Table:
    def __init__(self, columns: dict[str, list[Any]]) -> None:
        self._columns = columns
        self.column_names = list(columns)

    def column(self, name: str) -> _Column:
        return _Column(self._columns[name])


def test_collect_decks_takes_the_first_row_of_a_deck_in_page_order() -> None:
    table = _Table(
        {
            "deck_url": ["u-other", "u-deck", "u-deck"],
            "page_10": [None, {"bytes": b"p10"}, None],
            "page_2": [None, {"bytes": b"p2"}, {"bytes": b"later"}],
            "page_1": [None, {"bytes": b"p1"}, {"bytes": b"later"}],
        }
    )
    deck = Document("deck", ("page_1.jpg", "page_2.jpg"), "english")
    assert fetch.collect_decks([table], {"u-deck": deck}) == {"deck": [b"p1", b"p2"]}


def test_collect_decks_stops_at_the_first_empty_page() -> None:
    table = _Table(
        {
            "deck_url": ["u"],
            "page_1": [{"bytes": b"p1"}],
            "page_2": [None],
            "page_3": [None],
        }
    )
    deck = Document("deck", ("page_1.jpg", "page_2.jpg", "page_3.jpg"), "english")
    assert fetch.collect_decks([table], {"u": deck}) == {"deck": [b"p1"]}


# --- build ---------------------------------------------------------------------


def _embedded(pdf_path: Path) -> list[bytes]:
    document = pypdfium2.PdfDocument(pdf_path)
    try:
        return [
            bytes(
                next(page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_IMAGE])).get_data(
                    decode_simple=False
                )
            )
            for page in document
        ]
    finally:
        document.close()


def test_build_keeps_the_page_bytes_in_annotation_order(tmp_path: Path) -> None:
    images = tmp_path / "images"
    written = _pages(images, "doc", 3)
    document = Document("doc", ("page_3.jpg", "page_1.jpg", "page_2.jpg"), "english")
    assert pdfs.build([document], images, tmp_path / "pdfs", []) == ["doc"]
    assert _embedded(tmp_path / "pdfs" / "doc.pdf") == [
        written[2],
        written[0],
        written[1],
    ]


def test_build_is_reproducible(tmp_path: Path) -> None:
    images = tmp_path / "images"
    _pages(images, "doc", 2)
    document = Document("doc", ("page_1.jpg", "page_2.jpg"), "english")
    pdfs.build([document], images, tmp_path / "first", [])
    pdfs.build([document], images, tmp_path / "second", [])
    assert (tmp_path / "first" / "doc.pdf").read_bytes() == (
        tmp_path / "second" / "doc.pdf"
    ).read_bytes()


def test_build_skips_the_missing_and_drops_a_stale_input(tmp_path: Path) -> None:
    images = tmp_path / "images"
    _pages(images, "doc", 1)
    out = tmp_path / "pdfs"
    out.mkdir()
    (out / "other_language.pdf").write_bytes(b"stale")
    documents = [
        Document("doc", ("page_1.jpg",), "english"),
        Document("gone", ("page_1.jpg",), "english"),
    ]
    assert pdfs.build(documents, images, out, ["gone"]) == ["doc"]
    assert sorted(path.name for path in out.iterdir()) == ["doc.pdf"]


def test_build_refuses_a_page_that_fetch_did_not_report(tmp_path: Path) -> None:
    images = tmp_path / "images"
    _pages(images, "doc", 1)
    document = Document("doc", ("page_1.jpg", "page_2.jpg"), "english")
    with pytest.raises(BenchmarkError, match=r"page_2\.jpg"):
        pdfs.build([document], images, tmp_path / "pdfs", [])


# --- convert -------------------------------------------------------------------


def test_raw2md_command_adds_the_llm_stages_only_when_asked(tmp_path: Path) -> None:
    run = RunDir(tmp_path)
    plain = convert.raw2md_command(run, None)
    assert plain[1:] == ["-o", str(run.outputs), "-d", "-s", "-e", "raw2md-engine"]
    assert convert.raw2md_command(run, "gemini")[-4:] == [
        "-i",
        "gemini",
        "-p",
        "gemini",
    ]


def _built_run(tmp_path: Path, **record: Any) -> RunDir:
    run = RunDir(tmp_path / "run")
    run.pdfs.mkdir(parents=True)
    (run.pdfs / "doc.pdf").write_bytes(b"%PDF")
    dump_yaml(run.record, {"language": "english", **record})
    return run


def _fake_subprocess(returncode: int) -> SimpleNamespace:
    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, returncode)

    return SimpleNamespace(run=run)


def test_convert_adds_a_session_to_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _built_run(tmp_path)
    monkeypatch.setattr(convert, "subprocess", _fake_subprocess(1))
    monkeypatch.setattr(convert, "gpu_name", lambda: "Test GPU")
    record = convert.convert(run, None)
    assert record["command"] == "raw2md <pdf> -d -s -e raw2md-engine"
    assert record["gpu"] == "Test GPU"
    assert [session["exit_code"] for session in record["sessions"]] == [1]
    convert.convert(run, None)
    assert len(yaml.safe_load(run.record.read_text(encoding="utf-8"))["sessions"]) == 2


def test_convert_stops_on_an_exit_code_that_converted_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _built_run(tmp_path)
    monkeypatch.setattr(convert, "subprocess", _fake_subprocess(3))
    with pytest.raises(BenchmarkError, match="missing dependency"):
        convert.convert(run, None)


def test_convert_refuses_a_second_variant_in_one_run(tmp_path: Path) -> None:
    run = _built_run(tmp_path, llm=None, sessions=[{"minutes": 1.0}])
    with pytest.raises(BenchmarkError, match="one variant"):
        convert.convert(run, "gemini")


def test_convert_refuses_a_run_without_inputs(tmp_path: Path) -> None:
    with pytest.raises(BenchmarkError, match="build first"):
        convert.convert(RunDir(tmp_path), None)


# --- score ---------------------------------------------------------------------

# Stands in for the harness: it reads its config, and writes an aggregate that
# is the same for every folder.
_FAKE_SCORER = """
import json, pathlib, sys, yaml
config = yaml.safe_load(open(sys.argv[2], encoding="utf-8"))
folder = pathlib.Path(config["end2end_eval"]["dataset"]["prediction"]["data_path"])
value = 0.5
out = pathlib.Path("result") / folder.name
out.mkdir(parents=True)
print("Time out for plain text match of a.pdf, match_gt2pred_simple will be used.")
json.dump({
    "text_block": {"all": {"Edit_dist": {"edit_whole": 9, "ALL_page_avg": value}}},
    "table": {"all": {"TEDS": {"all": value}}},
}, open(out / "metric_result.json", "w", encoding="utf-8"))
"""


def _write_blocks(outputs: Path, document: str, pages: list[dict[str, Any]]) -> None:
    path = outputs / f"{document}.debug" / "engine" / "blocks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pages), encoding="utf-8")


def _block(page_id: int, block_id: int, bbox: list[float]) -> dict[str, Any]:
    return {"page_id": page_id, "block_id": block_id, "polygon": {"bbox": bbox}}


def _page(
    page_id: int, bbox: list[float], children: list[dict[str, Any]], block_id: int = 99
) -> dict[str, Any]:
    return {**_block(page_id, block_id, bbox), "children": children}


def _scorable(tmp_path: Path) -> tuple[Pins, DataDir, RunDir]:
    pins = _pins(
        metrics={"text_block": ["Edit_dist"], "table": ["TEDS"], "head": ["HeadTEDS"]},
        metrics_off={"table_relation.Relation_F1": "no merged table"},
    )
    data = DataDir(tmp_path / "data")
    harness = data.harness(pins)
    harness.mkdir(parents=True)
    (harness / "pdf_validation.py").write_text(_FAKE_SCORER, encoding="utf-8")
    _annotation(
        data.annotation(pins),
        [_entry("done", [1, 2]), _entry("failed", [1]), _entry("gone", [1])],
    )
    dump_yaml(data.record, {"missing": ["gone"], "missing_reason": "gated"})
    run = RunDir(tmp_path / "run")
    run.outputs.mkdir(parents=True)
    (run.outputs / "done.md").write_text(_HEADER + "result\n", encoding="utf-8")
    _write_blocks(run.outputs, "done", [])
    dump_yaml(
        run.record,
        {
            "language": "english",
            "raw2md": "0.1.0",
            "command": "raw2md <pdf> -d -s -e marker",
            "llm": None,
            "sessions": [{"minutes": 2.0}, {"minutes": 3.0}],
        },
    )
    return pins, data, run


def test_score_writes_one_number_per_metric(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    result = scoring.score(pins, data, run, Path(sys.executable))
    assert result["scores"]["text_block.Edit_dist"] == 0.5
    assert result["scores"]["head.HeadTEDS"] == "n/a"
    assert result["scores"]["table_relation.Relation_F1"] == "n/a"
    documents = result["documents"]
    assert (documents["annotated"], documents["missing"], documents["failed"]) == (
        3,
        1,
        1,
    )
    assert documents["scored"] == 1
    assert documents["pages_scored"] == 2
    assert documents["missing_reason"] == "gated"
    assert documents["failed_list"] == ["failed"]
    assert documents["comparable_with_leaderboard"] is False
    assert result["time"]["conversion_minutes"] == 5.0
    assert any("fell back" in note for note in result["notes"])
    assert yaml.safe_load(run.results.read_text(encoding="utf-8")) == result


def test_copy_per_sample_files_skips_a_file_the_scorer_did_not_write(
    tmp_path: Path,
) -> None:
    result_dir = tmp_path / "result"
    result_dir.mkdir()
    (result_dir / "run_quick_match_text_block_per_page_edit.json").write_text(
        "{}", encoding="utf-8"
    )
    (result_dir / "run_quick_match_table_per_table_TEDS.json").write_text(
        "[]", encoding="utf-8"
    )
    (result_dir / "metric_result.json").write_text("{}", encoding="utf-8")
    target = tmp_path / "scoring"
    target.mkdir()
    copied = scoring.copy_per_sample_files(result_dir, target)
    assert copied == [
        "run_quick_match_text_block_per_page_edit.json",
        "run_quick_match_table_per_table_TEDS.json",
    ]
    assert sorted(path.name for path in target.iterdir()) == sorted(copied)


def test_copy_per_sample_files_removes_a_file_of_an_earlier_scoring(
    tmp_path: Path,
) -> None:
    result_dir = tmp_path / "result"
    result_dir.mkdir()
    target = tmp_path / "scoring"
    target.mkdir()
    (target / "old_per_sample_CDM.json").write_text("[]", encoding="utf-8")
    (target / "metric_result.json").write_text("{}", encoding="utf-8")
    assert scoring.copy_per_sample_files(result_dir, target) == []
    assert [path.name for path in target.iterdir()] == ["metric_result.json"]


def test_score_keeps_the_per_sample_files_of_the_scorer(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    harness = data.harness(pins)
    (harness / "pdf_validation.py").write_text(
        _FAKE_SCORER
        + 'open(out / "run_table_per_table_TEDS.json", "w", encoding="utf-8")'
        + '.write("[1]")\n',
        encoding="utf-8",
    )
    scoring.score(pins, data, run, Path(sys.executable))
    kept = run.scoring / "run_table_per_table_TEDS.json"
    assert kept.read_text(encoding="utf-8") == "[1]"
    assert not (run.scoring / "run_text_block_per_page_edit.json").exists()


def test_rename_images_names_a_link_by_its_box_on_the_page() -> None:
    pages = [
        _page(0, [0, 0, 100, 200], []),
        _page(1, [10, 20, 110, 220], [_block(1, 4, [60, 70, 110, 120])]),
    ]
    body = "text ![cap](doc/_page_1_Picture_4.jpeg) end"
    assert (
        scoring.rename_images(body, pages)
        == "text ![cap](doc/page2_500_250_1000_500.jpeg) end"
    )


def test_rename_images_clamps_the_box_to_the_page() -> None:
    pages = [_page(0, [0, 0, 100, 100], [_block(0, 1, [-5, 0, 130, 100])])]
    assert (
        scoring.rename_images("![](d/_page_0_Figure_1.png)", pages)
        == "![](d/page1_0_0_1000_1000.png)"
    )


def test_rename_images_keeps_a_link_it_cannot_resolve() -> None:
    pages = [_page(0, [0, 0, 100, 100], [_block(0, 1, [0, 0, 50, 50])])]
    body = (
        "![](d/_page_0_Picture_7.jpeg) ![](d/figure.png) ![](d/_page_3_Picture_1.png)"
    )
    assert scoring.rename_images(body, pages) == body


def test_rename_images_skips_the_page_node_that_shares_the_block_id() -> None:
    pages = [_page(0, [0, 0, 100, 100], [_block(0, 5, [0, 0, 50, 50])], block_id=5)]
    assert (
        scoring.rename_images("![](d/_page_0_Picture_5.jpeg)", pages)
        == "![](d/page1_0_0_500_500.jpeg)"
    )


def test_score_refuses_a_document_without_engine_blocks(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    (run.outputs / "done.debug" / "engine" / "blocks.json").unlink()
    with pytest.raises(BenchmarkError, match="done has no"):
        scoring.score(pins, data, run, Path(sys.executable))


def test_score_strips_the_header_of_the_result(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    scoring.score(pins, data, run, Path(sys.executable))
    folder = run.scoring / "predictions" / "run"
    assert (folder / "done.md").read_text(encoding="utf-8") == "result\n"
    assert sorted(path.name for path in folder.iterdir()) == ["done.md"]


def test_score_refuses_cdm_without_the_toolchain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins, data, run = _scorable(tmp_path)
    pins = replace(pins, metrics={**pins.metrics, "display_formula": ["CDM"]})
    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(BenchmarkError, match="skip-metric CDM"):
        scoring.score(pins, data, run, Path(sys.executable))
    result = scoring.score(pins, data, run, Path(sys.executable), ["CDM"])
    assert result["scores"]["display_formula.CDM"] == "n/a"
    assert "CDM" not in result["scores"]
    assert "| `display_formula`, CDM ↑ | n/a |" in report.render([result], pins)


def test_score_counts_the_stub_of_an_interrupted_conversion_as_failed(
    tmp_path: Path,
) -> None:
    pins, data, run = _scorable(tmp_path)
    (run.outputs / "failed.md").write_text(
        _HEADER.replace("status: ok", "status: in_progress"), encoding="utf-8"
    )
    documents = scoring.score(pins, data, run, Path(sys.executable))["documents"]
    assert documents["failed_list"] == ["failed"]
    assert documents["scored"] == 1


def test_score_counts_only_the_documents_a_trial_run_chose(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    record = yaml.safe_load(run.record.read_text(encoding="utf-8"))
    dump_yaml(run.record, {**record, "documents": ["done"]})
    documents = scoring.score(pins, data, run, Path(sys.executable))["documents"]
    assert (documents["annotated"], documents["missing"], documents["failed"]) == (
        1,
        0,
        0,
    )
    assert documents["chosen"] == ["done"]


def _whole_set_run(tmp_path: Path) -> tuple[Pins, DataDir, RunDir]:
    pins, data, run = _scorable(tmp_path)
    _annotation(
        data.annotation(pins),
        [
            _entry("done", [1, 2]),
            _entry("failed", [1]),
            _entry("gone", [1]),
            _entry("other", [1], "chinese"),
        ],
    )
    record = yaml.safe_load(run.record.read_text(encoding="utf-8"))
    dump_yaml(run.record, {**record, "language": "all"})
    return pins, data, run


def test_score_narrows_a_whole_set_run_to_a_language(tmp_path: Path) -> None:
    pins, data, run = _whole_set_run(tmp_path)
    result = scoring.score(pins, data, run, Path(sys.executable), language="english")
    assert result["language"] == "english"
    assert result["documents"]["annotated"] == 3
    assert result["documents"]["comparable_with_leaderboard"] is False
    assert any("whole set" in note for note in result["notes"])
    saved = yaml.safe_load(run.results_for("english").read_text(encoding="utf-8"))
    assert saved == result
    assert not run.results.exists()
    config = yaml.safe_load(
        (run.scoring / "english" / "config.yaml").read_text(encoding="utf-8")
    )
    assert config["end2end_eval"]["dataset"]["filter"] == {"language": "english"}
    assert (run.scoring / "english" / "predictions" / "run-english").is_dir()


def test_score_narrows_a_whole_set_run_to_the_chinese_half(tmp_path: Path) -> None:
    pins, data, run = _whole_set_run(tmp_path)
    (run.outputs / "other.md").write_text(_HEADER + "result\n", encoding="utf-8")
    _write_blocks(run.outputs, "other", [])
    result = scoring.score(pins, data, run, Path(sys.executable), language="chinese")
    assert result["language"] == "chinese"
    assert result["documents"]["annotated"] == 1
    assert run.results_for("chinese") == run.root / "results-chinese.yaml"
    saved = yaml.safe_load(run.results_for("chinese").read_text(encoding="utf-8"))
    assert saved == result
    config = yaml.safe_load(
        (run.scoring / "chinese" / "config.yaml").read_text(encoding="utf-8")
    )
    assert config["end2end_eval"]["dataset"]["filter"] == {"language": "chinese"}


def test_score_keeps_the_whole_set_apart_from_its_subset(tmp_path: Path) -> None:
    pins, data, run = _whole_set_run(tmp_path)
    scoring.score(pins, data, run, Path(sys.executable), language="english")
    whole = scoring.score(pins, data, run, Path(sys.executable))
    assert whole["language"] == "all"
    assert whole["documents"]["annotated"] == 4
    assert run.results.is_file()
    assert run.results_for("english").is_file()
    assert (run.scoring / "english" / "config.yaml").is_file()


def test_score_refuses_to_narrow_what_is_not_the_whole_set(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    with pytest.raises(BenchmarkError, match="only a run of the whole set"):
        scoring.score(pins, data, run, Path(sys.executable), language="all")
    pins, data, run = _whole_set_run(tmp_path / "trial")
    record = yaml.safe_load(run.record.read_text(encoding="utf-8"))
    dump_yaml(run.record, {**record, "documents": ["done"]})
    with pytest.raises(BenchmarkError, match="chosen documents"):
        scoring.score(pins, data, run, Path(sys.executable), language="english")


def test_cli_score_names_the_subset_result(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pins, data, run = _whole_set_run(tmp_path)
    monkeypatch.setattr(cli, "load_pins", lambda: pins)
    arguments = ["--data", str(data.root), "--run", str(run.root)]
    code = cli.main(
        [
            "score",
            *arguments,
            "--scorer-python",
            sys.executable,
            "--language",
            "english",
        ]
    )
    assert code == 0
    assert f"result written to {run.results_for('english')}" in capsys.readouterr().out


def test_select_documents_refuses_a_name_outside_the_set() -> None:
    documents = [Document("a", (), "english"), Document("b", (), "english")]
    assert select_documents(documents, None) == documents
    assert [d.name for d in select_documents(documents, ["b"])] == ["b"]
    with pytest.raises(BenchmarkError, match="no document named"):
        select_documents(documents, ["c"])


def test_active_metrics_turns_one_metric_off_per_element() -> None:
    pins = _pins(
        metrics={
            "table": ["TEDS"],
            "table_relation": ["Relation_F1"],
            "text": ["Relation_F1"],
        },
        metrics_off={"table_relation.Relation_F1": "html only"},
    )
    assert scoring.active_metrics(pins) == {"table": ["TEDS"], "text": ["Relation_F1"]}


def test_scorer_config_filters_by_language_only_for_a_subset(tmp_path: Path) -> None:
    def config(language: str, annotation: Path) -> dict[str, Any]:
        return scoring.scorer_config(
            {"table": ["TEDS"]},
            annotation=annotation,
            predictions=tmp_path,
            match_method="m",
            language=language,
        )

    whole = config("all", tmp_path / "a.json")
    assert "filter" not in whole["end2end_eval"]["dataset"]
    english = config("english", tmp_path / "a.json")
    assert english["end2end_eval"]["dataset"]["filter"] == {"language": "english"}
    with pytest.raises(BenchmarkError, match="absolute"):
        config("all", Path("a.json"))


def test_count_llm_requests_reads_the_debug_traffic(tmp_path: Path) -> None:
    trace = tmp_path / "doc.debug" / "llm"
    trace.mkdir(parents=True)
    (trace / "post.txt").write_text(
        "-- request (1)\nbody\n-- request (2)\n", encoding="utf-8"
    )
    documents = [Document("doc", (), "english"), Document("none", (), "english")]
    assert scoring.count_llm_requests(tmp_path, documents) == 2


def test_scores_take_the_aggregates_of_the_leaderboard() -> None:
    pins = load_pins()
    edit = {"edit_whole": 0.9, "ALL_page_avg": 0.1, "edit_sample_avg": 0.3}
    metric_result = {
        "text_block": {"all": {"Edit_dist": edit}},
        "merged_text_block": {"all": {"Edit_dist": edit}},
        "reading_order": {"all": {"Edit_dist": edit}},
        "display_formula": {"all": {"CDM": {"all": 0.5}}},
        "table": {"all": {"TEDS": {"all": 0.5}}},
        "merged_table": {"all": {"TEDS": {"all": 0.5}}},
        "figure": {"all": {"FigureF1": {"all": 0.5}}},
        "head": {"all": {"HeadTEDS": {"all": 0.5}}},
    }
    scores = scoring.headline_scores(metric_result, pins, pins.metrics)
    assert scores["text_block.Edit_dist"] == 0.1
    assert scores["merged_text_block.Edit_dist"] == 0.3
    assert scores["reading_order.Edit_dist"] == 0.1
    # the mean of 90, 70, 90, and five times 50
    assert scoring.overall_score(scores, pins) == 62.5


def test_overall_follows_the_leaderboard_formula() -> None:
    pins = load_pins()
    values = {
        "text_block.Edit_dist": 0.20,
        "merged_text_block.Edit_dist": 0.30,
        "display_formula.CDM": 0.70,
        "table.TEDS": 0.60,
        "merged_table.TEDS": 0.50,
        "figure.FigureF1": 0.40,
        "reading_order.Edit_dist": 0.10,
        "head.HeadTEDS": 0.80,
    }
    # eight points on the 0-100 scale, mean 67.5
    assert scoring.overall_score(values, pins) == 67.5


def test_overall_reproduces_a_published_leaderboard_row() -> None:
    # One row of the scorer README table: Overall 80.70. The table gives edit
    # distances as fractions and the other metrics on a 0-100 scale.
    row = {
        "text_block.Edit_dist": 0.048,
        "merged_text_block.Edit_dist": 0.152,
        "display_formula.CDM": 0.8714,
        "table.TEDS": 0.8387,
        "merged_table.TEDS": 0.8309,
        "figure.FigureF1": 0.7499,
        "reading_order.Edit_dist": 0.106,
        "head.HeadTEDS": 0.4711,
    }
    overall = scoring.overall_score(row, load_pins())
    assert isinstance(overall, float)
    assert abs(overall - 80.70) < 0.01


def test_overall_is_unavailable_when_one_key_is() -> None:
    pins = load_pins()
    values: dict[str, Any] = dict.fromkeys(pins.overall, 0.5)
    values["display_formula.CDM"] = scoring.NOT_AVAILABLE
    assert scoring.overall_score(values, pins) == scoring.NOT_AVAILABLE
    assert scoring.overall_score({}, pins) == scoring.NOT_AVAILABLE


# --- report and CLI ------------------------------------------------------------


def test_report_prints_one_row_per_metric_with_its_direction(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    result = scoring.score(pins, data, run, Path(sys.executable))
    table = report.render([result], pins)
    assert "1 of 3 documents scored (1 missing, 1 failed)." in table
    assert "| `text_block`, Edit_dist ↓ | 0.500 |" in table
    assert "| `head`, HeadTEDS ↑ | n/a |" in table
    assert table.rstrip().endswith("| Overall ↑ | n/a |")


def test_report_prints_overall_with_two_decimals() -> None:
    result = {
        "raw2md": "1",
        "command": "c",
        "language": "all",
        "scored_at": "2026-01-01",
        "documents": {"scored": 1, "annotated": 1, "missing": 0, "failed": 0},
        "scores": {"text_block.Edit_dist": 0.1},
        "overall": 69.3,
    }
    table = report.render([result], load_pins())
    assert table.rstrip().endswith("| Overall ↑ | 69.30 |")


def test_report_puts_each_result_in_its_own_column(tmp_path: Path) -> None:
    pins, data, run = _scorable(tmp_path)
    scored = scoring.score(pins, data, run, Path(sys.executable))
    whole, english = {**scored, "language": "all"}, {**scored, "language": "english"}
    table = report.render([whole, english], pins)
    assert ("| Element, metric | Whole set | English |") in table
    assert "| `text_block`, Edit_dist ↓ | 0.500 | 0.500 |" in table
    assert table.count("documents scored") == 2


def test_cli_report_reads_a_result_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pins, data, run = _scorable(tmp_path)
    scoring.score(pins, data, run, Path(sys.executable))
    assert cli.main(["report", str(run.results)]) == 0
    assert "| Element, metric | raw2md |" in capsys.readouterr().out


def test_cli_build_asks_for_fetch_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        ["build", "--data", str(tmp_path / "d"), "--run", str(tmp_path / "r")]
    )
    assert code == 1
    assert "run fetch first" in capsys.readouterr().err


def test_system_name_takes_the_distribution_name_over_the_kernel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "platform.freedesktop_os_release",
        lambda: {"NAME": "Ubuntu", "PRETTY_NAME": "Ubuntu 22.04.5 LTS"},
    )
    monkeypatch.setattr("platform.platform", lambda: "Linux-6.8.0-generic-x86_64")
    assert system_name() == "Ubuntu 22.04.5 LTS"


def test_system_name_falls_back_to_the_platform_without_os_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing() -> dict[str, str]:
        raise OSError("no os-release file")

    monkeypatch.setattr("platform.freedesktop_os_release", missing)
    monkeypatch.setattr("platform.platform", lambda: "Windows-10-10.0.19045-SP0")
    assert system_name() == "Windows-10-10.0.19045-SP0"
