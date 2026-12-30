"""Score a converted run and write its result.

The scorer reads the final body `<doc>.md` of each document. It reads the box
of a figure out of the image file name, so the copy of the body it gets names
each image by its place on the page.

The scorer lives in its own environment and is not importable from here, so it
runs as a subprocess of the interpreter `--scorer-python` names, from its own
folder: it writes its output to `./result`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mpdocbench.pins import (
    BenchmarkError,
    DataDir,
    Document,
    Pins,
    RunDir,
    dump_yaml,
    load_yaml,
    read_annotation,
    select_documents,
    system_name,
)
from raw2md.header import ResultStatus, strip_own_header

NOT_AVAILABLE = "n/a"

_METRIC_RESULT = "metric_result.json"
# The scorer writes one file per metric next to the aggregate, with a score for
# each page, table, formula, heading, or document. A metric that is off leaves
# no file.
_PER_SAMPLE_PATTERNS = (
    "*_per_page_edit.json",
    "*_per_table_TEDS.json",
    "*_per_sample_CDM.json",
    "*_per_sample_HeadTEDS.json",
    "*_per_doc_FigureF1.json",
)
_CONFIG = "config.yaml"
_LOG = "scorer.log"
# What the scorer prints when a text match runs past its 30 seconds and falls
# back to a simpler algorithm. It says so nowhere else, and a text score with
# many fallbacks is a different measurement.
_FALLBACK_MARK = "match_gt2pred_simple will be used"
_REQUEST_MARK = "-- request ("

# CDM renders every formula through these, and it reports a missing toolchain
# as a zero score rather than as an error.
_CDM = "CDM"
_CDM_TOOLS = ("xelatex", "magick")


@dataclass(frozen=True)
class Census:
    annotated: list[Document]
    missing: list[str]  # not fetched
    failed: list[str]  # fetched, but raw2md left no finished body
    scored: list[Document]


def take_census(
    annotated: Sequence[Document], missing: Sequence[str], outputs: Path
) -> Census:
    """Sort the annotated documents into missing, failed, and scored."""
    absent = set(missing)
    failed, scored = [], []
    for document in annotated:
        if document.name in absent:
            continue
        if _finished(outputs, document.name):
            scored.append(document)
        else:
            failed.append(document.name)
    return Census(
        annotated=list(annotated),
        missing=[doc.name for doc in annotated if doc.name in absent],
        failed=failed,
        scored=scored,
    )


def _finished(outputs: Path, document: str) -> bool:
    """The body exists, and it is not the stub of a conversion.

    raw2md writes an `in_progress` stub at the result name before it converts,
    so an interrupted run leaves a result file with no body behind.
    """
    body = outputs / f"{document}.md"
    if not body.is_file():
        return False
    text = body.read_text(encoding="utf-8")
    header, _ = strip_own_header(text)
    return header is None or header.status is not ResultStatus.IN_PROGRESS


# raw2md names an image after the engine block: `_page_<page>_<Type>_<block>`.
_IMAGE_LINK = re.compile(
    r"(!\[[^\]]*\]\()([^)\s]*/)?_page_(\d+)_[A-Za-z]+_(\d+)(\.\w+)(\))"
)
_SCALE = 1000  # the scorer reads coordinates as thousandths of the page


def _find_block(node: Mapping[str, Any], page_id: int, block_id: int) -> Any:
    """The block below `node` with this page and block id, or None."""
    for child in node.get("children") or ():
        if child.get("page_id") == page_id and child.get("block_id") == block_id:
            return child
        found = _find_block(child, page_id, block_id)
        if found is not None:
            return found
    return None


def _page_node(pages: Sequence[Mapping[str, Any]], page_id: int) -> Any:
    return next((page for page in pages if page.get("page_id") == page_id), None)


def _scorer_image_name(
    pages: Sequence[Mapping[str, Any]], page_id: int, block_id: int
) -> str | None:
    """`page<N>_<x1>_<y1>_<x2>_<y2>` of a block, or None when it has no block."""
    page = _page_node(pages, page_id)
    if page is None:
        return None
    block = _find_block(page, page_id, block_id)
    if block is None:
        return None
    left, top, right, bottom = page["polygon"]["bbox"]
    width, height = right - left, bottom - top
    x1, y1, x2, y2 = block["polygon"]["bbox"]
    box = [
        (x1 - left) / width,
        (y1 - top) / height,
        (x2 - left) / width,
        (y2 - top) / height,
    ]
    coordinates = [min(_SCALE, max(0, round(value * _SCALE))) for value in box]
    return f"page{page_id + 1}_" + "_".join(str(value) for value in coordinates)


def rename_images(body: str, pages: Sequence[Mapping[str, Any]]) -> str:
    """Name each image link of the body by the box of its engine block.

    A link whose name does not parse, or whose block is gone, stays as it is.
    """

    def replace_link(match: re.Match[str]) -> str:
        head, folder, page_id, block_id, extension, tail = match.groups()
        name = _scorer_image_name(pages, int(page_id), int(block_id))
        if name is None:
            return match.group(0)
        return f"{head}{folder or ''}{name}{extension}{tail}"

    return _IMAGE_LINK.sub(replace_link, body)


def _engine_pages(outputs: Path, document: str) -> list[Mapping[str, Any]]:
    path = outputs / f"{document}.debug" / "engine" / "blocks.json"
    if not path.is_file():
        raise BenchmarkError(
            f"{document} has no {path.relative_to(outputs)}; convert with -d,"
            f" because the scorer reads the box of a figure from the image name"
        )
    pages: list[Mapping[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return pages


def layout_predictions(
    outputs: Path, folder: Path, documents: Sequence[Document]
) -> None:
    """Copy the body of each document into `folder`, named as the scorer reads it."""
    # A folder left from an earlier attempt would hand the scorer bodies that
    # this scoring never chose.
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for document in documents:
        text = (outputs / f"{document.name}.md").read_text(encoding="utf-8")
        # The body carries raw2md's YAML header, which the scorer would read
        # as body text.
        _, body = strip_own_header(text)
        body = rename_images(body, _engine_pages(outputs, document.name))
        (folder / f"{document.name}.md").write_text(
            body, encoding="utf-8", newline="\n"
        )


def active_metrics(pins: Pins) -> dict[str, list[str]]:
    """Every pinned metric that no key of `metrics_off` turns off.

    A key names a metric, or one element of it as `<element>.<metric>`: the same
    metric can be measurable on one element and not on another.
    """
    active = {
        element: [
            name
            for name in names
            if name not in pins.metrics_off
            and f"{element}.{name}" not in pins.metrics_off
        ]
        for element, names in pins.metrics.items()
    }
    return {element: names for element, names in active.items() if names}


def check_cdm_environment(metrics: Mapping[str, Sequence[str]]) -> None:
    if not any(_CDM in names for names in metrics.values()):
        return
    missing = [tool for tool in _CDM_TOOLS if shutil.which(tool) is None]
    if missing:
        raise BenchmarkError(
            f"{_CDM} needs {', '.join(missing)} on PATH and would otherwise score"
            f" every formula as zero; build the scorer environment or pass"
            f" --skip-metric {_CDM}"
        )


def scorer_config(
    metrics: Mapping[str, Sequence[str]],
    *,
    annotation: Path,
    predictions: Path,
    match_method: str,
    language: str,
) -> dict[str, Any]:
    # The scorer resolves these from its own folder, and a relative path that
    # lands on nothing scores as an aggregate over an empty set.
    for role, path in (("annotation", annotation), ("prediction", predictions)):
        if not path.is_absolute():
            raise BenchmarkError(f"the {role} path {path} has to be absolute")
    dataset: dict[str, Any] = {
        "dataset_name": "end2end_dataset",
        "ground_truth": {"data_path": str(annotation)},
        "prediction": {"data_path": str(predictions)},
        "match_method": match_method,
    }
    if language != "all":
        dataset["filter"] = {"language": language}
    return {
        "end2end_eval": {
            "metrics": {
                element: {"metric": list(names)} for element, names in metrics.items()
            },
            "dataset": dataset,
        }
    }


def run_scorer(
    harness: Path, scorer_python: Path, config: Path, save_name: str, log: Path
) -> Path:
    """Run the harness on one prediction folder and return its aggregate output.

    Standard output goes to the log: it is the only place the scorer names a
    text match that fell back. The progress bar on standard error stays on the
    terminal.
    """
    result_dir = harness / "result" / save_name
    if result_dir.exists():
        shutil.rmtree(result_dir)
    # A redirected stream takes the encoding of the system, not of the file,
    # and the scorer prints Chinese element names.
    environment = dict(os.environ, PYTHONIOENCODING="utf-8")
    with log.open("w", encoding="utf-8") as stream:
        completed = subprocess.run(
            [str(scorer_python), "pdf_validation.py", "--config", str(config)],
            cwd=harness,
            check=False,
            stdout=stream,
            env=environment,
        )
    if completed.returncode != 0:
        raise BenchmarkError(
            f"the scorer exited with {completed.returncode} on {save_name}"
        )
    metric_path = result_dir / _METRIC_RESULT
    if not metric_path.is_file():
        raise BenchmarkError(f"the scorer wrote no {_METRIC_RESULT} for {save_name}")
    return metric_path


def copy_per_sample_files(result_dir: Path, scoring_dir: Path) -> list[str]:
    """Copy the per-sample score files of the scorer into `scoring_dir`.

    Returns the names copied. A file that the scorer did not write is skipped.
    A file of an earlier scoring that the scorer did not write again is removed,
    so the folder matches the aggregate beside it.
    """
    copied = []
    for pattern in _PER_SAMPLE_PATTERNS:
        for stale in scoring_dir.glob(pattern):
            stale.unlink()
        for path in sorted(result_dir.glob(pattern)):
            shutil.copyfile(path, scoring_dir / path.name)
            copied.append(path.name)
    return copied


def headline_scores(
    metric_result: Mapping[str, Any], pins: Pins, active: Mapping[str, Sequence[str]]
) -> dict[str, Any]:
    """One number per `<element>.<metric>`: the aggregate `headline` names.

    A metric turned off, or one the scorer found no sample for, reads `n/a`.
    """
    scores: dict[str, Any] = {}
    for element, names in pins.metrics.items():
        for name in names:
            key = f"{element}.{name}"
            value = metric_result.get(element, {}).get("all", {}).get(name, {})
            aggregate = pins.aggregate(element, name)
            number = value.get(aggregate) if isinstance(value, dict) else None
            if name not in active.get(element, ()) or not isinstance(
                number, int | float
            ):
                scores[key] = NOT_AVAILABLE
            else:
                scores[key] = round(float(number), 4)
    # A key without an element (`CDM`) turns a pinned metric off, and that
    # metric already has its rows above.
    for key in pins.metrics_off:
        if "." in key:
            scores.setdefault(key, NOT_AVAILABLE)
    return scores


def overall_score(scores: Mapping[str, Any], pins: Pins) -> float | str:
    """The leaderboard Overall: the mean of the pinned keys on a 0-100 scale.

    An edit distance counts as `1 - x`. One key that reads `n/a` makes the
    whole Overall `n/a`, because a mean over fewer keys is another number.
    """
    points: list[float] = []
    for key in pins.overall:
        number = scores.get(key, NOT_AVAILABLE)
        if not isinstance(number, int | float):
            return NOT_AVAILABLE
        metric = key.rsplit(".", 1)[1]
        points.append((1 - number if metric in pins.lower_is_better else number) * 100)
    return round(sum(points) / len(points), 2)


def count_fallbacks(log: Path) -> int:
    return sum(
        1
        for line in log.read_text(encoding="utf-8").splitlines()
        if _FALLBACK_MARK in line
    )


def count_llm_requests(outputs: Path, documents: Sequence[Document]) -> int:
    """Requests the run spent on these documents, counted in the debug traffic."""
    total = 0
    for document in documents:
        for trace in sorted((outputs / f"{document.name}.debug" / "llm").glob("*.txt")):
            total += sum(
                1
                for line in trace.read_text(encoding="utf-8").splitlines()
                if line.startswith(_REQUEST_MARK)
            )
    return total


def build_result(
    pins: Pins,
    *,
    run_record: Mapping[str, Any],
    census: Census,
    scores: Mapping[str, Any],
    fallbacks: int,
    llm_requests: int,
    scoring_minutes: float,
    missing_reason: str | None,
) -> dict[str, Any]:
    """The result of one run: what ran, on what, over which documents, the scores."""
    language = str(run_record["language"])
    sessions = run_record.get("sessions") or []
    notes = [
        f"{key} is {NOT_AVAILABLE}: {reason}."
        for key, reason in sorted(pins.metrics_off.items())
    ]
    if fallbacks:
        notes.append(
            f"The text match fell back to the simple algorithm"
            f" on {fallbacks} documents."
        )
    return {
        "benchmark": "MPDocBench-Parse",
        "raw2md": run_record.get("raw2md"),
        "command": run_record.get("command"),
        "llm": run_record.get("llm"),
        "language": language,
        "scored_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "pins": {
            "upstream_commit": pins.upstream_commit,
            "dataset_sha256": pins.dataset_sha256,
            "slidevqa_revision": pins.slidevqa_revision,
        },
        "machine": {
            "gpu": run_record.get("gpu"),
            "conversion_platform": run_record.get("platform"),
            "scoring_cpus": os.cpu_count(),
            "scoring_platform": system_name(),
        },
        "time": {
            "conversion_minutes": round(sum(float(s["minutes"]) for s in sessions), 1),
            "scoring_minutes": round(scoring_minutes, 1),
        },
        "documents": {
            "annotated": len(census.annotated),
            "missing": len(census.missing),
            "failed": len(census.failed),
            "scored": len(census.scored),
            "pages_scored": sum(len(doc.pages) for doc in census.scored),
            # The leaderboard counts every document of the benchmark.
            "chosen": run_record.get("documents"),
            "comparable_with_leaderboard": language == "all"
            and len(census.scored) == pins.dataset_documents,
            "missing_reason": missing_reason if census.missing else None,
            "missing_list": census.missing,
            "failed_list": census.failed,
        },
        "llm_requests": llm_requests,
        "scores": dict(scores),
        "overall": overall_score(scores, pins),
        "notes": notes,
    }


def score(
    pins: Pins,
    data: DataDir,
    run: RunDir,
    scorer_python: Path,
    skip_metrics: Sequence[str] = (),
    language: str | None = None,
) -> dict[str, Any]:
    """Score a run and write `results.yaml`. Return it.

    A run of the whole set also scores one language subset: the documents of
    that language were converted already, so the subset needs no conversion.
    Its result goes to `results-<language>.yaml`, and its scorer folders stay
    apart from those of the whole set.
    """
    if not data.record.is_file():
        raise BenchmarkError(f"{data.root} holds no fetch.yaml; run fetch first")
    if not run.record.is_file() or not load_yaml(run.record).get("sessions"):
        raise BenchmarkError(f"{run.root} holds no conversion; run convert first")
    fetched = load_yaml(data.record)
    run_record = load_yaml(run.record)
    converted = str(run_record["language"])
    language = language or converted
    narrowed = language != converted
    if narrowed and (converted != "all" or run_record.get("documents")):
        raise BenchmarkError(
            f"{run.root} converted {converted!r}"
            f"{' for chosen documents' if run_record.get('documents') else ''};"
            f" only a run of the whole set narrows to {language!r}"
        )
    run_record = {**run_record, "language": language}
    prefix = f"{run.root.name}-{language}" if narrowed else run.root.name
    scoring_root = run.scoring / language if narrowed else run.scoring
    harness = data.harness(pins).resolve()
    annotation = data.annotation(pins).resolve()

    pins_used = pins
    if skip_metrics:
        off = dict(pins.metrics_off)
        for name in skip_metrics:
            off.setdefault(name, "the scoring session skipped it")
        pins_used = replace(pins, metrics_off=off)
    active = active_metrics(pins_used)
    check_cdm_environment(active)

    chosen = run_record.get("documents")
    census = take_census(
        select_documents(read_annotation(annotation, language), chosen),
        fetched.get("missing") or [],
        run.outputs,
    )
    if not census.scored:
        raise BenchmarkError(f"{run.outputs} holds no finished document body")

    started = time.monotonic()
    # The scorer names its output folder after the prediction folder, so the
    # name carries the run: two runs scored from one clone would otherwise
    # overwrite each other's output.
    scoring_dir = scoring_root.resolve()
    # A fixed parent keeps the copies apart from the output of a narrowed
    # scoring, whose folder is named after the language.
    predictions = scoring_dir / "predictions" / prefix
    layout_predictions(run.outputs, predictions, census.scored)
    print(f"scoring {len(census.scored)} documents", flush=True)
    config = scoring_dir / _CONFIG
    dump_yaml(
        config,
        scorer_config(
            active,
            annotation=annotation,
            predictions=predictions,
            match_method=pins.match_method,
            language=language,
        ),
    )
    log = scoring_dir / _LOG
    metric_path = run_scorer(harness, scorer_python, config, predictions.name, log)
    shutil.copyfile(metric_path, scoring_dir / _METRIC_RESULT)
    copy_per_sample_files(metric_path.parent, scoring_dir)
    scores = headline_scores(
        json.loads(metric_path.read_text(encoding="utf-8")), pins_used, active
    )

    result = build_result(
        pins_used,
        run_record=run_record,
        census=census,
        scores=scores,
        fallbacks=count_fallbacks(log),
        llm_requests=count_llm_requests(run.outputs, census.scored),
        scoring_minutes=(time.monotonic() - started) / 60,
        missing_reason=fetched.get("missing_reason"),
    )
    if narrowed:
        result["notes"].append(
            f"Scored from a conversion of the whole set: conversion_minutes"
            f" covers every document, not only the {language} ones."
        )
    dump_yaml(run.results_for(language) if narrowed else run.results, result)
    return result
