"""Tests for temp-root selection, the run folder, and the root cleanup."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from raw2md import temp as temp_mod
from raw2md.lock import LockHeldError, RunLock
from raw2md.temp import (
    TempPathError,
    clear_root,
    remove_tree,
    run_folder,
    select_temp_root,
    work_dir,
)


def test_env_override_is_used_and_created(tmp_path: Path) -> None:
    target = tmp_path / "explicit"
    root = select_temp_root(env={"RAW2MD_TMP": str(target)})
    assert root == target.absolute()
    assert root.is_dir()


def test_existing_folder_is_reused(tmp_path: Path) -> None:
    target = tmp_path / "explicit"
    target.mkdir()
    assert select_temp_root(env={"RAW2MD_TMP": str(target)}) == target.absolute()


def test_non_ascii_env_path_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(TempPathError):
        select_temp_root(env={"RAW2MD_TMP": str(tmp_path / "café")})


def test_unwritable_env_path_is_rejected(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="ascii")
    with pytest.raises(TempPathError):
        select_temp_root(env={"RAW2MD_TMP": str(blocker / "under")})


def test_default_temp_dir_when_home_is_ascii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = select_temp_root(env={})
    assert root == (tmp_path / ".raw2md" / "tmp").absolute()


def test_fallback_when_home_is_non_ascii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "папка")
    fallback = tmp_path / "fallback"
    monkeypatch.setattr(temp_mod, "_fallback_root", lambda: fallback)
    assert select_temp_root(env={}) == fallback.absolute()


# --- run folder and root cleanup -------------------------------------------


@pytest.fixture
def warnings_seen(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Iterator[pytest.LogCaptureFixture]:
    """Capture the raw2md warnings, which a configured logger keeps to itself."""
    logger = logging.getLogger("raw2md")
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger="raw2md"):
        yield caplog


def _stopped_run_folder(root: Path, name: str = "run-stopped") -> Path:
    """A run folder whose owner locked it, wrote its record, and died."""
    folder = root / name
    folder.mkdir()
    (folder / "work").mkdir()
    (folder / "work" / "page.tiff").write_bytes(b"x")
    lock = RunLock(folder / "run.lock")
    lock.acquire()
    lock.release()
    return folder


def test_run_folder_is_locked_and_removed_on_exit(tmp_path: Path) -> None:
    with run_folder(tmp_path) as folder:
        assert folder.parent == tmp_path
        assert folder.name.startswith("run-")
        (folder / "staged.pdf").write_bytes(b"x")
        with pytest.raises(LockHeldError):
            RunLock(folder / "run.lock").acquire()
    assert not folder.exists()


def test_run_folder_is_removed_when_the_run_raises(tmp_path: Path) -> None:
    with pytest.raises(KeyboardInterrupt), run_folder(tmp_path) as folder:
        raise KeyboardInterrupt
    assert not folder.exists()


def test_run_folder_in_a_missing_root_is_a_temp_path_error(tmp_path: Path) -> None:
    with (
        pytest.raises(TempPathError, match="could not create a run folder"),
        run_folder(tmp_path / "gone"),
    ):
        pass


def test_clear_root_of_a_missing_root_is_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="raw2md"):
        clear_root(tmp_path / "gone")
    assert "could not list temp folder" in caplog.text


def test_clear_root_keeps_a_live_run_folder(tmp_path: Path) -> None:
    with run_folder(tmp_path) as live:
        clear_root(tmp_path)
        assert (live / "run.lock").is_file()


def test_clear_root_removes_a_stopped_run_folder(tmp_path: Path) -> None:
    stopped = _stopped_run_folder(tmp_path)
    clear_root(tmp_path)
    assert not stopped.exists()


def test_clear_root_does_not_open_a_lock_that_is_a_link(tmp_path: Path) -> None:
    target = tmp_path / "outside.txt"
    target.write_bytes(b"keep me")
    root = tmp_path / "root"
    folder = root / "run-linked"
    folder.mkdir(parents=True)
    try:
        (folder / "run.lock").symlink_to(target)
    except OSError:
        pytest.skip("symlinks are not available")
    clear_root(root)
    assert folder.is_dir()
    assert target.read_bytes() == b"keep me"


@pytest.mark.parametrize("lock_content", [None, b""])
def test_clear_root_keeps_a_run_folder_its_owner_has_not_locked_yet(
    tmp_path: Path, lock_content: bytes | None
) -> None:
    folder = tmp_path / "run-starting"
    folder.mkdir()
    if lock_content is not None:
        (folder / "run.lock").write_bytes(lock_content)
    clear_root(tmp_path)
    assert folder.is_dir()


def test_clear_root_removes_the_old_layout_and_nothing_else(tmp_path: Path) -> None:
    for name in ("raw2md_engine_ab12", "raw2md_djvu_cd34", "raw2md_source_ef56"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "input.pdf").write_bytes(b"x")
    (tmp_path / "raw2md_note.txt").write_text("x", encoding="ascii")
    (tmp_path / ".raw2md-write-test-42").write_text("ok", encoding="ascii")
    (tmp_path / "other").mkdir()
    clear_root(tmp_path)
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [
        ".raw2md-write-test-42",
        "other",
        "raw2md_note.txt",
    ]


def test_a_failed_removal_is_a_warning_with_the_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warnings_seen: pytest.LogCaptureFixture,
) -> None:
    stale = tmp_path / "raw2md_engine_ab12"
    stale.mkdir()

    def refuse(path: Path) -> None:
        raise PermissionError(13, "access denied", str(path))

    monkeypatch.setattr("raw2md.temp.shutil.rmtree", refuse)
    clear_root(tmp_path)
    assert stale.is_dir()
    assert str(stale) in warnings_seen.text
    assert "access denied" in warnings_seen.text


def test_a_folder_already_gone_is_no_warning(
    tmp_path: Path, warnings_seen: pytest.LogCaptureFixture
) -> None:
    remove_tree(tmp_path / "gone")
    assert warnings_seen.records == []


def test_work_dir_is_removed_on_exit(tmp_path: Path) -> None:
    root = tmp_path / "run-x"
    with work_dir(root, "raw2md_djvu_") as folder:
        assert folder.parent == root
        assert folder.name.startswith("raw2md_djvu_")
        (folder / "page.tiff").write_bytes(b"x")
    assert not folder.exists()
