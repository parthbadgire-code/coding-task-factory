import pytest

import click
from click.testing import CliRunner
from click.types import ByteSize


def test_top_level_export_name_and_metavar():
    assert click.ByteSize is ByteSize
    assert issubclass(ByteSize, click.ParamType)
    assert ByteSize.name == "byte_size"
    param = click.Option(["--size"], type=ByteSize())
    ctx = click.Context(click.Command("app"))
    assert ByteSize().get_metavar(param, ctx) == "BYTES"


def test_integer_and_plain_byte_inputs():
    bs = ByteSize()
    assert bs.convert(0, None, None) == 0
    assert bs.convert(4096, None, None) == 4096
    assert bs.convert("512", None, None) == 512
    assert bs.convert("512B", None, None) == 512
    assert bs.convert("512b", None, None) == 512


def test_decimal_si_units_case_insensitive():
    bs = ByteSize()
    assert bs.convert("2kb", None, None) == 2000
    assert bs.convert("3MB", None, None) == 3 * 1000**2
    assert bs.convert("4Gb", None, None) == 4 * 1000**3
    assert bs.convert("1tB", None, None) == 1000**4
    assert bs.convert("2PB", None, None) == 2 * 1000**5


def test_binary_iec_units_case_insensitive():
    bs = ByteSize()
    assert bs.convert("1KiB", None, None) == 1024
    assert bs.convert("3mib", None, None) == 3 * 1024**2
    assert bs.convert("2GIB", None, None) == 2 * 1024**3
    assert bs.convert("1TiB", None, None) == 1024**4
    assert bs.convert("1pib", None, None) == 1024**5


def test_whitespace_around_and_inside_expression_is_ignored():
    bs = ByteSize()
    assert bs.convert(" 3 MB ", None, None) == 3_000_000
    assert bs.convert("  1.5 MiB", None, None) == round(1.5 * 1024**2)
    assert bs.convert("7 KiB  ", None, None) == 7 * 1024


def test_shorthand_units_follow_binary_flag():
    si = ByteSize(binary=False)
    iec = ByteSize(binary=True)
    assert si.convert("2K", None, None) == 2000
    assert iec.convert("2K", None, None) == 2048
    assert si.convert("1m", None, None) == 1000**2
    assert iec.convert("1m", None, None) == 1024**2
    assert si.convert("1G", None, None) == 1000**3
    assert iec.convert("1g", None, None) == 1024**3
    assert iec.convert("1T", None, None) == 1024**4
    assert iec.convert("1P", None, None) == 1024**5


def test_fractional_magnitudes_are_rounded_to_int():
    bs = ByteSize()
    assert bs.convert("1.5MiB", None, None) == round(1.5 * 1024**2)
    assert bs.convert("2.5KB", None, None) == 2500
    assert bs.convert("0.5KiB", None, None) == 512
    assert bs.convert("1.0004KB", None, None) == 1000
    assert ByteSize(binary=True).convert("1.5K", None, None) == 1536
    assert isinstance(bs.convert("2.5KB", None, None), int)


def test_out_of_range_values_fail_without_clamp():
    bounded = ByteSize(min="1KB", max="1MB")
    assert bounded.clamp is False
    assert bounded.convert("1000", None, None) == 1000
    assert bounded.convert("1000000", None, None) == 1_000_000
    with pytest.raises(click.BadParameter):
        bounded.convert("999B", None, None)
    with pytest.raises(click.BadParameter):
        bounded.convert("1000001", None, None)


def test_clamp_returns_nearest_bound():
    clamped = ByteSize(min="1KB", max="1MB", clamp=True)
    assert clamped.convert("500B", None, None) == 1000
    assert clamped.convert("5MB", None, None) == 1_000_000
    assert clamped.convert("2KB", None, None) == 2000
    only_max = ByteSize(max=2048, clamp=True)
    assert only_max.convert("1GiB", None, None) == 2048


def test_string_bounds_respect_binary_setting_and_attributes():
    bs = ByteSize(min="1K", max="2M", binary=True)
    assert bs.min == 1024
    assert bs.max == 2 * 1024**2
    assert bs.binary is True
    assert ByteSize(min="1K").min == 1000
    assert ByteSize().min is None
    assert ByteSize().max is None


def test_constructor_rejects_invalid_bounds():
    with pytest.raises(ValueError):
        ByteSize(min="2MB", max="1MB")
    with pytest.raises(ValueError):
        ByteSize(min="not-a-size")
    with pytest.raises(ValueError):
        ByteSize(max=-5)
    with pytest.raises(ValueError):
        ByteSize(min="-1KB")


def test_rejects_bool_and_negative_integers():
    bs = ByteSize()
    for bad in [True, False, -1, -4096]:
        with pytest.raises(click.BadParameter):
            bs.convert(bad, None, None)


def test_rejects_malformed_unknown_and_non_finite_strings():
    bs = ByteSize()
    for bad in ["", "   ", "-10MB", "abc", "10XB", "10 K B", "1.2.3MB", "nan", "inf", "-inf"]:
        with pytest.raises(click.BadParameter):
            bs.convert(bad, None, None)


def test_to_info_dict_fields():
    bs = ByteSize(min="1KiB", max="4MiB", binary=True, clamp=True)
    info = bs.to_info_dict()
    assert info["param_type"] == "ByteSize"
    assert info["name"] == "byte_size"
    assert info["min"] == 1024
    assert info["max"] == 4 * 1024**2
    assert info["binary"] is True
    assert info["clamp"] is True


def test_format_bytes_si_and_iec_output():
    assert ByteSize.format_bytes(0) == "0 B"
    assert ByteSize.format_bytes(500) == "500 B"
    assert ByteSize.format_bytes(1000) == "1 KB"
    assert ByteSize.format_bytes(1_500_000) == "1.5 MB"
    assert ByteSize.format_bytes(1_234_567) == "1.23 MB"
    assert ByteSize.format_bytes(1024, binary=True) == "1 KiB"
    assert ByteSize.format_bytes(1536, binary=True) == "1.5 KiB"
    assert ByteSize.format_bytes(3 * 1024**3, binary=True) == "3 GiB"
    assert ByteSize.format_bytes(1000, binary=True) == "1000 B"


def test_format_bytes_rejects_invalid_input():
    for bad in [-1, True, 1.5, "10"]:
        with pytest.raises(ValueError):
            ByteSize.format_bytes(bad)  # type: ignore[arg-type]


def test_cli_runner_option_integration():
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
    assert "--limit" in bad.output

    help_out = runner.invoke(upload, ["--help"]).output
    assert "--limit BYTES" in help_out
