# Task: Implement `click.ByteSize` Parameter Type

## 1. Context & Motivation
Command-line tools frequently accept size limits, buffer capacities, or quota thresholds such as `--max-upload 25MiB` or `--cache-size 512MB`. Adding a first-class `ByteSize` parameter type to `click.types` (and re-exporting it from `click`) gives CLI authors declarative parsing, unit normalization, range enforcement, and human-readable formatting consistent with `IntRange` and `FloatRange`.

## 2. Public API Specification
- **Module**: `click.types`
- **Top-level re-export**: `click.ByteSize` (`from click.types import ByteSize as ByteSize` in `click/__init__.py`)
- **Class**: `class ByteSize(ParamType)`
  - Class attribute: `name = "byte_size"`
  - Constructor:
    ```python
    def __init__(
        self,
        min: int | str | None = None,
        max: int | str | None = None,
        binary: bool = False,
        clamp: bool = False,
    ) -> None
    ```
  - Attributes stored on instance: `min: int | None`, `max: int | None`, `binary: bool`, `clamp: bool`.
  - Methods:
    - `get_metavar(self, param: Parameter, ctx: Context) -> str | None`: returns `"BYTES"`.
    - `to_info_dict(self) -> dict[str, Any]`: extends `super().to_info_dict()` with `"min"`, `"max"`, `"binary"`, and `"clamp"`.
    - `convert(self, value: Any, param: Parameter | None, ctx: Context | None) -> int`
    - `@staticmethod def format_bytes(num_bytes: int, binary: bool = False) -> str`

## 3. Behavioral Requirements
1. **Integer inputs**: Non-boolean `int` values `>= 0` are accepted directly as byte counts.
2. **String inputs**: Leading and trailing whitespace around the expression and whitespace between the number and unit are ignored (e.g. `" 1.5 MiB "`).
3. **Supported units (case-insensitive)**:
   - Unadorned numbers or `"B"` -> multiplier `1`.
   - Decimal SI units: `"KB"` (`1000`), `"MB"` (`1000**2`), `"GB"` (`1000**3`), `"TB"` (`1000**4`), `"PB"` (`1000**5`).
   - Binary IEC units: `"KiB"` (`1024`), `"MiB"` (`1024**2`), `"GiB"` (`1024**3`), `"TiB"` (`1024**4`), `"PiB"` (`1024**5`).
   - Single-letter shorthand units (`"K"`, `"M"`, `"G"`, `"T"`, `"P"`): use base `1024` when `binary=True`, and base `1000` when `binary=False`.
4. **Fractional magnitudes**: Decimal numbers such as `"1.5MiB"` or `"2.5KB"` must be multiplied by the unit multiplier and converted to an integer via `round(...)`.
5. **Bounds & clamping**:
   - `min` and `max` passed to `__init__` may be `int`, `str` (parsed using the same rules and the instance's `binary` setting), or `None`.
   - When `clamp=True` and a parsed value is below `min`, return `min`; when above `max`, return `max`.
   - When `clamp=False`, values outside `[min, max]` must fail conversion.
6. **Formatting helper (`ByteSize.format_bytes`)**:
   - Formats a non-negative integer `num_bytes` into a compact human-readable string using IEC units (`B`, `KiB`, `MiB`, `GiB`, `TiB`, `PiB`) when `binary=True` or SI units (`B`, `KB`, `MB`, `GB`, `TB`, `PB`) when `binary=False`.
   - `0` formats as `"0 B"`. Exact multiples format without trailing `.0` (e.g., `"1024"` with `binary=True` -> `"1 KiB"`), while non-integers format with up to 2 decimal places with trailing zeros stripped (e.g., `"1.5 MiB"`).

## 4. Error Handling & Edge Cases
- In `__init__`: if `min` or `max` is invalid (cannot be parsed or negative) or if both are set with `min > max`, raise `ValueError`.
- In `convert`: reject `bool` values, negative integers, negative string values, non-finite floats (`nan`/`inf`), empty strings, malformed numbers, unknown units, and out-of-range values (when `clamp=False`) by calling `self.fail(..., param, ctx)` (which raises `click.BadParameter`).
- In `format_bytes`: raise `ValueError` if `num_bytes` is a `bool`, not an `int`, or `< 0`.

## 5. Backward Compatibility Constraints
- Existing `ParamType` subclasses (`IntRange`, `FloatRange`, `Choice`, etc.) and `click` top-level import constraints (`tests/test_imports.py`) must remain completely intact without new heavy top-level stdlib imports.

## 6. Scope Boundaries & Non-Goals
- Do not add bit-rate units (`bps`, `kbps`) or negative byte offsets.
- Do not modify `convert_type` automatic type guessing for built-in Python types.
