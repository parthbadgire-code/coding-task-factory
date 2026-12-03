import os
import time
from pathlib import Path

import pytest

import click
from click.testing import CliRunner, FilesystemDiff, Result


def test_filesystem_diff_defaults_and_fields():
    empty = FilesystemDiff()
    assert empty.created == ()
    assert empty.modified == ()
    assert empty.deleted == ()
    assert empty.has_changes is False
    assert FilesystemDiff(created=("a",)) == FilesystemDiff(created=("a",))


def test_filesystem_diff_has_changes_and_to_dict():
    for kwargs in ({"created": ("a.txt",)}, {"modified": ("b.txt",)}, {"deleted": ("c.txt",)}):
        assert FilesystemDiff(**kwargs).has_changes is True

    changed = FilesystemDiff(created=("a.txt",), modified=("b.txt", "d.txt"), deleted=("c.txt",))
    as_dict = changed.to_dict()
    assert as_dict == {
        "created": ["a.txt"],
        "modified": ["b.txt", "d.txt"],
        "deleted": ["c.txt"],
    }
    assert all(isinstance(v, list) for v in as_dict.values())
    assert FilesystemDiff().to_dict() == {"created": [], "modified": [], "deleted": []}


def test_track_filesystem_detects_created_modified_deleted(tmp_path):
    keep = tmp_path / "keep.txt"
    modify = tmp_path / "mod.txt"
    delete = tmp_path / "old.txt"
    keep.write_text("same", encoding="utf-8")
    modify.write_text("v1", encoding="utf-8")
    delete.write_text("bye", encoding="utf-8")

    runner = CliRunner()
    with runner.track_filesystem(tmp_path) as diff:
        assert isinstance(diff, FilesystemDiff)
        assert diff.has_changes is False
        (tmp_path / "new.txt").write_text("hello", encoding="utf-8")
        modify.write_text("v2", encoding="utf-8")
        delete.unlink()

    assert diff.created == ("new.txt",)
    assert diff.modified == ("mod.txt",)
    assert diff.deleted == ("old.txt",)
    assert diff.has_changes is True


def test_nested_paths_use_posix_separators_and_sorted_tuples(tmp_path):
    runner = CliRunner()
    with runner.track_filesystem(str(tmp_path)) as diff:
        (tmp_path / "pkg" / "sub").mkdir(parents=True)
        (tmp_path / "pkg" / "sub" / "z.txt").write_text("z", encoding="utf-8")
        (tmp_path / "pkg" / "b.txt").write_text("b", encoding="utf-8")
        (tmp_path / "a.txt").write_text("a", encoding="utf-8")

    assert diff.created == ("a.txt", "pkg/b.txt", "pkg/sub/z.txt")
    assert isinstance(diff.created, tuple)


def test_same_size_rewrite_with_identical_mtime_is_modified(tmp_path):
    target = tmp_path / "data.bin"
    target.write_bytes(b"AAAA")
    stat = target.stat()

    runner = CliRunner()
    with runner.track_filesystem(tmp_path) as diff:
        target.write_bytes(b"BBBB")
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert target.stat().st_mtime_ns == stat.st_mtime_ns
    assert diff.modified == ("data.bin",)
    assert diff.created == ()


def test_identical_rewrite_and_empty_directories_are_not_changes(tmp_path):
    same = tmp_path / "same.txt"
    same.write_text("unchanged", encoding="utf-8")

    runner = CliRunner()
    with runner.track_filesystem(tmp_path) as diff:
        same.write_text("unchanged", encoding="utf-8")
        (tmp_path / "empty_dir").mkdir()

    assert diff.has_changes is False
    assert diff.to_dict() == {"created": [], "modified": [], "deleted": []}


def test_symlinks_are_excluded(tmp_path):
    outside = tmp_path / "outside"
    root = tmp_path / "root"
    outside.mkdir()
    root.mkdir()
    (outside / "target.txt").write_text("t", encoding="utf-8")

    runner = CliRunner()
    with runner.track_filesystem(root) as diff:
        (root / "link.txt").symlink_to(outside / "target.txt")
        (root / "real.txt").write_text("r", encoding="utf-8")

    assert diff.created == ("real.txt",)


def test_diff_populated_even_when_block_raises(tmp_path):
    runner = CliRunner()
    with pytest.raises(RuntimeError):
        with runner.track_filesystem(tmp_path) as diff:
            (tmp_path / "partial.txt").write_text("p", encoding="utf-8")
            raise RuntimeError("boom")

    assert diff.created == ("partial.txt",)


def test_track_filesystem_missing_or_non_directory_raises(tmp_path):
    runner = CliRunner()
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    for bad in (tmp_path / "does_not_exist", a_file):
        with pytest.raises(FileNotFoundError):
            with runner.track_filesystem(bad):
                pass


def test_track_filesystem_defaults_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    with runner.track_filesystem() as diff:
        Path("here.txt").write_text("h", encoding="utf-8")
    assert diff.created == ("here.txt",)


def test_result_defaults_and_untracked_invoke():
    @click.command()
    def noop():
        click.echo("ok")

    runner = CliRunner()
    direct = Result(
        runner=runner,
        stdout_bytes=b"",
        stderr_bytes=b"",
        output_bytes=b"",
        return_value=None,
        exit_code=0,
        exception=None,
    )
    assert direct.fs_changes is None
    assert direct.elapsed_seconds == 0.0

    plain = runner.invoke(noop, [])
    assert plain.exit_code == 0
    assert plain.fs_changes is None


def test_elapsed_seconds_measures_invocation_time():
    @click.command()
    def slow():
        time.sleep(0.05)

    result = CliRunner().invoke(slow, [])
    assert isinstance(result.elapsed_seconds, float)
    assert result.elapsed_seconds >= 0.05
    assert result.elapsed_seconds < 30


def test_invoke_records_fs_changes_on_success(tmp_path):
    (tmp_path / "note.txt").write_text("initial", encoding="utf-8")

    @click.command()
    def mutate():
        (tmp_path / "note.txt").write_text("updated", encoding="utf-8")
        (tmp_path / "extra.log").write_text("log", encoding="utf-8")

    result = CliRunner().invoke(mutate, [], record_fs_changes=True, fs_root=tmp_path)
    assert result.exit_code == 0
    assert isinstance(result.fs_changes, FilesystemDiff)
    assert result.fs_changes.created == ("extra.log",)
    assert result.fs_changes.modified == ("note.txt",)
    assert result.fs_changes.deleted == ()


def test_invoke_records_fs_changes_on_caught_exception(tmp_path):
    (tmp_path / "victim.txt").write_text("v", encoding="utf-8")

    @click.command()
    @click.option("--crash", is_flag=True)
    def mutate(crash):
        (tmp_path / "victim.txt").unlink()
        if crash:
            raise ValueError("unexpected")
        raise click.ClickException("boom")

    runner = CliRunner()
    handled = runner.invoke(mutate, [], record_fs_changes=True, fs_root=tmp_path)
    assert handled.exit_code == 1
    assert handled.fs_changes.deleted == ("victim.txt",)

    (tmp_path / "victim.txt").write_text("v", encoding="utf-8")
    crashed = runner.invoke(mutate, ["--crash"], record_fs_changes=True, fs_root=tmp_path)
    assert crashed.exit_code == 1
    assert isinstance(crashed.exception, ValueError)
    assert crashed.fs_changes.deleted == ("victim.txt",)


def test_invoke_defaults_fs_root_to_cwd_and_validates_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    @click.command()
    def touch():
        Path("cwd_file.txt").write_text("ok", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(touch, [], record_fs_changes=True)
    assert res.exit_code == 0
    assert res.fs_changes.created == ("cwd_file.txt",)

    with pytest.raises(FileNotFoundError):
        runner.invoke(touch, [], record_fs_changes=True, fs_root=tmp_path / "missing")


def test_history_disabled_by_default():
    @click.command()
    def hello():
        click.echo("hi")

    runner = CliRunner()
    assert runner.record_history is False
    assert runner.history == []
    runner.invoke(hello, [])
    assert runner.history == []


def test_history_records_results_in_order_and_clears():
    @click.command()
    @click.argument("name")
    def greet(name):
        if name == "bad":
            raise click.ClickException("nope")
        click.echo(f"hi {name}")

    runner = CliRunner(record_history=True)
    assert runner.record_history is True
    r1 = runner.invoke(greet, ["one"])
    r2 = runner.invoke(greet, ["bad"])
    r3 = runner.invoke(greet, ["two"])
    assert runner.history == [r1, r2, r3]
    assert runner.history[1].exit_code == 1
    runner.clear_history()
    assert runner.history == []
    r4 = runner.invoke(greet, ["three"])
    assert runner.history == [r4]
