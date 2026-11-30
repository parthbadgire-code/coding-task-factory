import pytest

import click
from click.testing import CliRunner
from click.types import ByteSize


def test_top_level_export_and_metavar():
    assert click.ByteSize is ByteSize
    param = click.Option(["--size"], type=ByteSize())
    ctx = click.Context(click.Command("app"))
    assert ByteSize().get_metavar(param, ctx) == "BYTES"


def test_parse_si_and_iec_units_case_insensitive():
    bs = ByteSize()
    assert bs.convert(0, None, None) == 0
    assert bs.convert(4096, None, None) == 4096
    assert bs.convert("512B", None, None) == 512
    assert bs.convert("2kb", None, None) == 2000
    assert bs.convert(" 3 MB ", None, None) == 3_000_000
    assert bs.convert("1.5MiB", None, None) == round(1.5 * 1024 * 1024)
    assert bs.convert("2GiB", None, None) == 2 * 1024**3


def test_shorthand_binary_vs_decimal_flag():
    si = ByteSize(binary=False)
    iec = ByteSize(binary=True)
    assert si.convert("2K", None, None) == 2000
    assert iec.convert("2K", None, None) == 2048
    assert si.convert("1.5M", None, None) == 1_500_000
    assert iec.convert("1.5M", None, None) == round(1.5 * 1024**2)


def test_bounds_and_clamping_with_string_limits():
    bounded = ByteSize(min="1KB", max="1MB", clamp=False)
    assert bounded.convert("1000", None, None) == 1000
    assert bounded.convert("1000000", None, None) == 1_000_000

    with pytest.raises(click.BadParameter):
        bounded.convert("999B", None, None)
    with pytest.raises(click.BadParameter):
        bounded.convert("1000001", None, None)

    clamped = ByteSize(min="1KB", max="1MB", clamp=True)
    assert clamped.convert("500B", None, None) == 1000
    assert clamped.convert("5MB", None, None) == 1_000_000


def test_invalid_constructor_bounds_raise_value_error():
    with pytest.raises(ValueError):
        ByteSize(min="2MB", max="1MB")
    with pytest.raises(ValueError):
        ByteSize(min="not-a-size")
    with pytest.raises(ValueError):
        ByteSize(max=-5)


def test_invalid_inputs_raise_bad_parameter():
    bs = ByteSize()
    for bad in ["", "   ", "-10MB", "abc", "10XB", "nan", "inf", True, -1]:
        with pytest.raises(click.BadParameter):
            bs.convert(bad, None, None)


def test_to_info_dict_fields():
    bs = ByteSize(min="1KiB", max="4MiB", binary=True, clamp=True)
    info = bs.to_info_dict()
    assert info["name"] == "byte_size"
    assert info["min"] == 1024
    assert info["max"] == 4 * 1024**2
    assert info["binary"] is True
    assert info["clamp"] is True


def test_format_bytes_helper():
    assert ByteSize.format_bytes(0) == "0 B"
    assert ByteSize.format_bytes(500) == "500 B"
    assert ByteSize.format_bytes(1000) == "1 KB"
    assert ByteSize.format_bytes(1024, binary=True) == "1 KiB"
    assert ByteSize.format_bytes(1_500_000) == "1.5 MB"
    assert ByteSize.format_bytes(1536, binary=True) == "1.5 KiB"

    with pytest.raises(ValueError):
        ByteSize.format_bytes(-1)
    with pytest.raises(ValueError):
        ByteSize.format_bytes(True)  # type: ignore[arg-type]


def test_cli_runner_integration():
    @click.command()
    @click.option("--limit", type=click.ByteSize(min="1KiB", max="10MiB", binary=True))
    def upload(limit):
        click.echo(f"bytes={limit}")

    runner = CliRunner()
    ok = runner.invoke(upload, ["--limit", "2M"])
    assert ok.exit_code == 0
    assert ok.output.strip() == f"bytes={2 * 1024**2}"

    bad = runner.invoke(upload, ["--limit", "512B"])
    assert bad.exit_code == 2
    assert "BYTES" in runner.invoke(upload, ["--help"]).output
