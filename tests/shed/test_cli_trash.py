"""Recovery and storage boundaries for the guarded trash command."""

import errno
import os
import re
import stat
from pathlib import Path

import pytest

from roboz.runtime import EventPipe
from roboz.shed.models import ActionVerdict, ApplyPatch, GuardStatus
from roboz.shed.sandbox import PermissionPolicy, Sandbox
from roboz.shed.tools.apply_patch import get_apply_patch
from roboz.shed.tools.cli_commands import FileCommand, get_run_file_command


def _run(root, *tokens, **options):
    options.setdefault("default_verdict", ActionVerdict.allow)
    options.setdefault("base", root)
    entry, guard, execute, _ = get_run_file_command(**options)
    return execute(guard(entry(FileCommand(value=list(tokens)), []), []), []).value


def _trash(root, *paths, **options):
    options.setdefault("tool_data_dir", root / "tool-data")
    return _run(root, ("trash", "CMD"), *((path, "PTH") for path in paths), **options)


def test_cleanup_recovers_all_22_superseded_evaluations(tmp_path):
    sandbox = Sandbox(tmp_path, scope="evals")
    charts = sandbox.project / "evaluations"
    charts.mkdir(parents=True)
    for index in range(30):
        prefix = "old" if index < 22 else "keep"
        (charts / f"{prefix}-{index}.json").write_text(str(index))

    result = _trash(
        tmp_path, "projects/evals/evaluations/old-*.json",
        tool_data_dir=sandbox.tool_data_dir,
        **sandbox.permissions().tool_options(EventPipe()),
    )

    assert "Moved 22 entries" in result and "Permission prompt" not in result
    assert {p.name for p in charts.iterdir()} == {f"keep-{i}.json" for i in range(22, 30)}
    batch, = (tmp_path / "tool-data/trash").iterdir()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{6}Z-[a-f0-9]{8}", batch.name)
    assert str(batch) in result
    recovered = batch / charts.relative_to(tmp_path)
    for index in range(22):
        assert (recovered / f"old-{index}.json").read_text() == str(index)


@pytest.mark.parametrize("second", ["absent", "first", "tree/child", "../outside", "."])
def test_invalid_batch_keeps_all_sources(tmp_path, second):
    (tmp_path / "first").touch()
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree/child").touch()
    result = _trash(tmp_path, "first", "tree", second)
    assert result.startswith("Overall: failure")
    assert (tmp_path / "first").exists() and (tmp_path / "tree/child").exists()


def test_policy_requires_resolved_storage_inside_its_base(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    link = tmp_path / "link"
    link.symlink_to(data, target_is_directory=True)
    for path in (Path("data"), data / ".." / "data", link, tmp_path, tmp_path.parent / "other"):
        with pytest.raises(ValueError, match="tool_data_dir"):
            PermissionPolicy(base=tmp_path, tool_data_dir=path)


@pytest.mark.parametrize("location", ["tool-data", "tool-data/trash"])
def test_storage_cannot_be_redirected_after_binding(tmp_path, location):
    (tmp_path / "keep").touch()
    entry, guard, execute, _ = get_run_file_command(
        base=tmp_path, default_verdict=ActionVerdict.allow, tool_data_dir=tmp_path / "tool-data"
    )
    link = tmp_path / location
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(tmp_path)
    command = FileCommand(value=[("trash", "CMD"), ("keep", "PTH")])
    assert "Symlink" in execute(guard(entry(command, []), []), []).value
    assert (tmp_path / "keep").exists()


def test_trash_needs_storage_but_other_commands_remain_available(tmp_path):
    (tmp_path / "keep").touch()
    assert "tool_data_dir" in _trash(tmp_path, "keep", tool_data_dir=None)
    assert "Overall: success" in _run(tmp_path, ("touch", "CMD"), ("new", "PTH"))
    assert (tmp_path / "keep").exists()


def test_partial_move_reports_recovery_and_stops_without_unlinking(tmp_path, monkeypatch):
    for name in ("first", "second", "third"):
        (tmp_path / name).touch()
    rename = Path.rename

    def fail_second(source, destination):
        if source.name == "second":
            raise OSError(errno.EXDEV, "cross-device rename")
        return rename(source, destination)

    monkeypatch.setattr(Path, "rename", fail_second)
    result = _trash(tmp_path, "first", "second", "third")
    batch, = (tmp_path / "tool-data/trash").iterdir()
    assert "Moved 1 of 3" in result and str(batch) in result and "cross-device" in result
    assert (batch / "first").exists()
    assert (tmp_path / "second").exists() and (tmp_path / "third").exists()


@pytest.mark.parametrize("relative", ["trash/batch/note", "index"])
def test_even_permissive_tools_cannot_change_tool_storage(tmp_path, relative):
    data = tmp_path / "state/tool-data"
    saved = data / relative
    saved.parent.mkdir(parents=True)
    saved.write_text("original")
    for tokens in (
        [("tee", "CMD"), ("changed", "ARG"), (str(saved), "PTH")],
        [("mv", "CMD"), (str(saved), "PTH"), ("other", "PTH")],
        [("touch", "CMD"), ("state/tool-data/new", "PTH")],
        [("rm", "CMD"), ("-rf", "FLG"), ("state/tool-data", "PTH")],
        [("rm", "CMD"), ("-rf", "FLG"), ("state", "PTH")],
        [("rm", "CMD"), (f"/{saved}", "PTH")],
        [("trash", "CMD"), (str(saved), "PTH")],
    ):
        assert "Protected tool storage" in _run(tmp_path, *tokens, tool_data_dir=data)
    entry, guard, _ = get_apply_patch(
        base=tmp_path, default_verdict=ActionVerdict.allow, tool_data_dir=data
    )
    patch = ApplyPatch(path=str(saved), old_string="", new_string="changed", replace_all=False)
    assert guard(entry(patch, []), []).status == GuardStatus.DENIED
    assert saved.read_text() == "original"


def test_cross_device_batch_fails_before_first_move(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.touch()
    second.touch()
    lstat = os.lstat

    def different_device(path, *args, **kwargs):
        result = lstat(path, *args, **kwargs)
        if Path(path) == second:
            fields = list(result)
            fields[stat.ST_DEV] += 1
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(os, "lstat", different_device)
    result = _trash(tmp_path, "first", "second")
    assert "Cross-filesystem" in result
    assert first.exists() and second.exists()
