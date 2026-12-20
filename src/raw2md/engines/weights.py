"""The weights of the engine: one pinned revision of the raw2md-models repository.

The files keep the layout of the repository under `paths.models_dir()`. A stamp
file there names the revision of the files on disk. The check reads the disk
only, so a complete folder of the pinned revision makes no network request. A
new revision comes with a new raw2md release.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

REPO_ID = "MikeDolg/raw2md-models"

# The full commit hash: a branch name would let the files change under a release.
REVISION = "a1fab9f5184f3f773de715d4be213c3e5988a052"

STAMP_NAME = "revision"

# The checkpoint folders of the engine and their files, as each manifest.json
# lists them.
_CHECKPOINTS: dict[str, tuple[str, ...]] = {
    "layout/docling-heron-2026_02_09": (
        ".gitattributes",
        "LICENSE",
        "README.md",
        "config.json",
        "docling_heron_400.png",
        "manifest.json",
        "model.safetensors",
        "preprocessor_config.json",
    ),
    "layout/pp-doclayoutv4-2026_12_03": (
        ".gitattributes",
        "LICENSE",
        "README.md",
        "config.json",
        "inference.yml",
        "manifest.json",
        "model.safetensors",
        "preprocessor_config.json",
    ),
    "ocr_error_detection/surya-2025_02_18": (
        ".gitattributes",
        "README.md",
        "config.json",
        "manifest.json",
        "model.safetensors",
        "special_tokens_map.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.txt",
    ),
    "table_recognition/table-transformer-1.1-all-2023_11_18": (
        ".gitattributes",
        "LICENSE",
        "README.md",
        "config.json",
        "manifest.json",
        "model.safetensors",
        "preprocessor_config.json",
    ),
    "text_detection/surya-2025_05_07": (
        ".gitattributes",
        "README.md",
        "config.json",
        "manifest.json",
        "model.safetensors",
        "preprocessor_config.json",
        "training_args.bin",
    ),
    # The checkpoint keeps the images and the evaluation records of its model
    # card, which the engine does not read.
    "text_recognition/xiaomi-ocr-0-2026_10_29": (
        ".gitattributes",
        "LICENSE",
        "README.md",
        "chat_template.jinja",
        "config.json",
        "manifest.json",
        "model.safetensors",
        "processor_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
    ),
}

# The Hub counts the downloads of a repository by the requests for a root
# config.json, so the first download of each installation fetches it.
COUNTER_FILE = "config.json"

# The license travels with the weights it governs.
FILES: tuple[str, ...] = (
    COUNTER_FILE,
    "DATALAB_MODEL_LICENSE",
    *(f"{folder}/{name}" for folder, names in _CHECKPOINTS.items() for name in names),
)


class WeightsError(Exception):
    """The weights could not be downloaded."""


def stamp_revision(weights_dir: Path) -> str | None:
    """The revision that the stamp names, or None without a stamp."""
    try:
        return (weights_dir / STAMP_NAME).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def missing_files(weights_dir: Path) -> tuple[str, ...]:
    """The files to download, in the order of `FILES`.

    A stamp of another revision makes every file stale. The download then
    skips the unchanged ones by their checksum.
    """
    if stamp_revision(weights_dir) != REVISION:
        return FILES
    return tuple(name for name in FILES if not (weights_dir / name).is_file())


def _require_pinned(weights_dir: Path, name: str) -> None:
    """Fail when the file on disk is not the pinned revision.

    With the Hub unreachable, the download returns an existing file of any
    revision instead of failing. Its metadata record names the real revision.
    """
    from huggingface_hub._local_folder import read_download_metadata

    record = read_download_metadata(weights_dir, name)
    if record is None or record.commit_hash != REVISION:
        raise WeightsError(
            f"cannot confirm that {name} is at revision {REVISION} of {REPO_ID}: "
            "the Hub may be unreachable"
        )


def fetch(weights_dir: Path, names: Sequence[str]) -> None:
    """Download `names` at the pinned revision, then stamp the folder.

    Raises `WeightsError` when a download fails. The stamp is written only
    after every file arrived, so an interrupted run resumes at the next check.
    """
    from huggingface_hub import hf_hub_download

    # The lazy export names the HTTP client of every major version of the Hub.
    from huggingface_hub.utils import httpx  # type: ignore[attr-defined]

    try:
        weights_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            hf_hub_download(REPO_ID, name, revision=REVISION, local_dir=weights_dir)
            _require_pinned(weights_dir, name)
        (weights_dir / STAMP_NAME).write_text(REVISION + "\n", encoding="utf-8")
    # A transport failure of the HTTP client is its HTTPError, not an OSError;
    # the Hub errors derive from it. The Xet backend raises RuntimeError.
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        raise WeightsError(
            f"cannot download the engine weights from {REPO_ID} "
            f"into {weights_dir}: {exc}"
        ) from exc
