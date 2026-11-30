from pathlib import Path
import pytest

import click
from click.testing import CliRunner, FilesystemDiff


def test_filesystem_diff_dataclass_defaults_and_methods():
    empty = FilesystemDiff()
    assert empty.has_changes is False
    assert empty.to_dict() == {"created": [], "modified": [], "deleted": []}

    changed = FilesystemDiff(created=("a.txt",), modified=("b.txt",), deleted=("c.txt",))
    assert changed.has_changes is True
    assert changed.to_dict() == {
        "created": ["a.txt"],
        "modified": ["b.txt"],
        "deleted": ["c.txt"],
    }


def test_track_filesystem_detects_created_modified_deleted(tmp_path):
    keep = tmp_path / "keep.txt"
    modify = tmp_path / "sub" / "mod.txt"
    delete = tmp_path / "old.txt"
    modify.parent.mkdir()
    keep.write_text("same", encoding="utf-8")
    modify.write_text("v1", encoding="utf-8")
    delete.write_text("bye", encoding="utf-8")

    runner = CliRunner()
    with runner.track_filesystem(tmp_path) as diff:
        assert diff.has_changes is False
        (tmp_path / "new.txt").write_text("hello", encoding="utf-8")
        modify.write_text("v2", encoding="utf-8")
        delete.unlink()

    assert diff.has_changes is True
    assert diff.created == ("new.txt",)
    assert diff.modified == ("sub/mod.txt",)
    assert diff.deleted == ("old.txt",)


def test_track_filesystem_missing_dir_raises(tmp_path):
    runner = CliRunner()
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        with runner.track_filesystem(missing):
            pass


def test_invoke_record_fs_changes_and_elapsed_seconds(tmp_path):
    target = tmp_path / "note.txt"
    target.write_text("initial", encoding="utf-8")

    @click.command()
    @click.option("--fail", is_flag=True)
    def mutate(fail):
        target.write_text("updated", encoding="utf-8")
        (tmp_path / "extra.log").write_text("log", encoding="utf-8")
        if fail:
            raise click.ClickException("boom")

    runner = CliRunner()
    plain = runner.invoke(mutate, [])
    assert plain.fs_changes is None
    assert isinstance(plain.elapsed_seconds, float)
    assert plain.elapsed_seconds >= 0.0

    target.write_text("initial", encoding="utf-8")
    (tmp_path / "extra.log").unlink()

    tracked = runner.invoke(mutate, ["--fail"], record_fs_changes=True, fs_root=tmp_path)
    assert tracked.exit_code == 1
    assert tracked.fs_changes is not None
    assert tracked.fs_changes.created == ("extra.log",)
    assert tracked.fs_changes.modified == ("note.txt",)
    assert tracked.fs_changes.deleted == ()


def test_invoke_defaults_fs_root_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    @click.command()
    def touch():
        Path("cwd_file.txt").write_text("ok", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(touch, [], record_fs_changes=True)
    assert res.exit_code == 0
    assert res.fs_changes is not None
    assert res.fs_changes.created == ("cwd_file.txt",)


def test_runner_history_opt_in_and_clear():
    @click.command()
    @click.argument("name")
    def greet(name):
        click.echo(f"hi {name}")

    default_runner = CliRunner()
    default_runner.invoke(greet, ["a"])
    assert default_runner.history == []

    hist_runner = CliRunner(record_history=True)
    r1 = hist_runner.invoke(greet, ["one"])
    r2 = hist_runner.invoke(greet, ["two"])
    assert hist_runner.history == [r1, r2]
    hist_runner.clear_history()
    assert hist_runner.history == []
