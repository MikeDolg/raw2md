"""Temp-path selection and the run folder for conversions.

raw2md-engine breaks on non-ASCII paths through its dependencies, so every source is
staged in an ASCII, writable temp folder. The root is, in order: the
`RAW2MD_TMP` environment variable; `tmp/` inside `~/.raw2md` when its absolute
path is ASCII; a fixed fallback (`/tmp/raw2md` on Linux, `C:\\raw2md-tmp` on
Windows). A root that is non-ASCII or not writable stops the run before
conversion. Only the temp folder carries this constraint.

Each run works in its own `run-*` folder under the root and holds
an OS lock on `run.lock` inside it, so a later run can tell a stopped run's
folder from a live one even when several users share the root.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from raw2md.lock import LockError, LockHeldError, RunLock
from raw2md.paths import default_temp_dir

_logger = logging.getLogger("raw2md")

_TMP_ENV = "RAW2MD_TMP"
_RUN_PREFIX = "run-"
_RUN_LOCK_NAME = "run.lock"
# Work folders that an older raw2md made directly in the root.
_LEGACY_PREFIX = "raw2md_"


class TempPathError(Exception):
    """The chosen temp root is non-ASCII or not writable."""


def _fallback_root() -> Path:
    if sys.platform == "win32":
        return Path("C:/raw2md-tmp")
    return Path("/tmp/raw2md")  # noqa: S108 -- the ASCII fallback root


def _is_ascii(path: Path) -> bool:
    return str(path.absolute()).isascii()


def select_temp_root(env: Mapping[str, str] | None = None) -> Path:
    """Return the validated, absolute temp root, creating it if needed.

    Raises `TempPathError` when the chosen path is non-ASCII or not writable.
    """
    environ = os.environ if env is None else env
    explicit = environ.get(_TMP_ENV)
    if explicit:
        candidate = Path(explicit)
    else:
        default = default_temp_dir()
        # An explicit choice is taken as-is and validated below.
        candidate = default if _is_ascii(default) else _fallback_root()

    root = candidate.absolute()
    if not str(root).isascii():
        raise TempPathError(f"temp path is not ASCII: {root}")
    _ensure_writable(root)
    return root


def _ensure_writable(root: Path) -> None:
    probe = root / f".raw2md-write-test-{os.getpid()}"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="ascii")
        probe.unlink()
    except OSError as error:
        raise TempPathError(f"temp path is not writable: {root} ({error})") from error


def remove_tree(path: Path) -> None:
    """Delete `path` with its content; a failure is a warning with the path.

    A folder that is already gone counts as removed: two cleanups may race.
    """
    try:
        shutil.rmtree(path)
    except OSError as error:
        if path.exists():
            _logger.warning("could not remove temp folder %s: %s", path, error)


@contextmanager
def work_dir(root: Path, prefix: str) -> Iterator[Path]:
    """Yield a new folder under `root`, removed by `remove_tree` on exit."""
    root.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
    try:
        yield path
    finally:
        remove_tree(path)


@contextmanager
def run_folder(root: Path) -> Iterator[Path]:
    """Yield this run's own folder under `root`, locked until the exit.

    On exit the lock is released before the folder is removed: Windows does
    not delete a file with an open descriptor.
    """
    try:
        path = Path(tempfile.mkdtemp(prefix=_RUN_PREFIX, dir=root))
    except OSError as error:
        raise TempPathError(
            f"could not create a run folder in {root} ({error})"
        ) from error
    lock = RunLock(path / _RUN_LOCK_NAME)
    try:
        lock.acquire()
    except (OSError, LockError) as error:
        remove_tree(path)
        raise TempPathError(
            f"could not lock the run folder {path} ({error})"
        ) from error
    try:
        yield path
    finally:
        try:
            lock.release()
        finally:
            remove_tree(path)


def clear_root(root: Path) -> None:
    """Remove the folders that stopped runs left in `root`.

    Call it under the run lock. A `run-*` folder goes only when its lock can be
    taken. The old layout's `raw2md_*` folders go without a check. A failure is
    a warning, and the run goes on.
    """
    try:
        entries = sorted(root.iterdir())
    except OSError as error:
        _logger.warning("could not list temp folder %s: %s", root, error)
        return
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        if entry.name.startswith(_LEGACY_PREFIX):
            remove_tree(entry)
        elif entry.name.startswith(_RUN_PREFIX):
            _clear_run_folder(entry)


def _clear_run_folder(folder: Path) -> None:
    """Remove a `run-*` folder whose owner no longer holds its lock.

    The owner creates `run.lock` and locks it in two calls, and writes its
    record only after the lock. A missing or empty file can mean an owner
    between the two calls, so such a folder stays.
    """
    lock_path = folder / _RUN_LOCK_NAME
    if lock_path.is_symlink():
        return
    try:
        if lock_path.stat().st_size == 0:
            return
    except FileNotFoundError:
        return
    except OSError as error:
        _logger.warning("could not read temp lock %s: %s", lock_path, error)
        return
    lock = RunLock(lock_path)
    try:
        lock.acquire()
    except LockHeldError:
        return
    except OSError as error:
        if folder.exists():
            _logger.warning("could not lock temp folder %s: %s", folder, error)
        return
    try:
        lock.release()
    finally:
        remove_tree(folder)
