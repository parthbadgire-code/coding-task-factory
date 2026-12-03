# Task: Structured JSON Schema Introspection (`format_json_schema` & `Command.to_json_schema`)

## 1. Context & Motivation
Tooling, agent frameworks, and documentation pipelines often need a machine-readable JSON Schema description of a Click CLI command hierarchy. Adding `format_json_schema` and `Command.to_json_schema` provides deterministic Draft 2020-12 JSON Schema generation directly from Click's existing `Command`, `Group`, `Parameter`, and `ParamType` definitions.

## 2. Public API Specification
- **Module `click.formatting`**:
  - ```python
    def format_json_schema(
        cmd: Command,
        *,
        include_hidden: bool = False,
    ) -> dict[str, Any]
    ```
- **Module `click.core`**:
  - Method on `Command`:
    ```python
    def to_json_schema(self, *, include_hidden: bool = False) -> dict[str, Any]
    ```
- **Top-level re-export (`click/__init__.py`)**:
  - `click.format_json_schema`

## 3. Behavioral Requirements
1. **Top-level schema structure**:
   - Returns a JSON-serializable `dict` with:
     - `"$schema"`: `"https://json-schema.org/draft/2020-12/schema"`
     - `"title"`: `cmd.name or ""`
     - `"type"`: `"object"`
     - `"properties"`: `dict[str, dict[str, Any]]` keyed by `param.name`
     - `"required"`: `list[str]` of required parameter names (in parameter order)
   - If `cmd.help` is non-empty, include `"description"` (dedented via `inspect.cleandoc(cmd.help)`).
2. **Parameter filtering**:
   - Exclude Click's automatic synthetic help option (`_click_default_help`).
   - Exclude options with `hidden=True` and subcommands with `hidden=True` unless `include_hidden=True`.
3. **ParamType mapping**:
   - `STRING`, `Path`, `File`, `UnprocessedParamType`, or unknown custom types -> `{"type": "string"}`
   - `INT` -> `{"type": "integer"}`
   - `FLOAT` -> `{"type": "number"}`
   - `BOOL` -> `{"type": "boolean"}`
   - `UUID` -> `{"type": "string", "format": "uuid"}`
   - `DateTime` -> `{"type": "string", "format": "date-time"}`
   - `Choice` -> `{"type": "string", "enum": list(ptype.choices)}` (or `{"enum": list(ptype.choices)}` if choices contain non-string items)
   - `IntRange` / `FloatRange` -> `{"type": "integer"}` / `{"type": "number"}` with `"minimum"` / `"exclusiveMinimum"` (when `min_open=True`) if `min is not None`, and `"maximum"` / `"exclusiveMaximum"` (when `max_open=True`) if `max is not None`.
   - `Tuple` -> `{"type": "array", "prefixItems": [...], "minItems": len(types), "maxItems": len(types)}`.
4. **Multiplicity (`multiple` / `nargs`)**:
   - When `param.multiple` is `True` or `param.nargs > 1` or `param.nargs == -1`, wrap the item schema as `{"type": "array", "items": item_schema}`.
   - If `not param.multiple` and `param.nargs > 1`, also include `"minItems": param.nargs` and `"maxItems": param.nargs`.
   - **`Tuple` exception**: a `Tuple` type already sets `param.nargs` to its arity, and its schema already describes that arity via `prefixItems`. A non-`multiple` `Tuple` parameter is therefore **not** wrapped (its property is the `Tuple` schema itself). A `Tuple` parameter with `multiple=True` is wrapped as `{"type": "array", "items": <tuple schema>}` without `minItems`/`maxItems`.
5. **Parameter metadata extensions**:
   - Include `"description": param.help` if `param.help` is set.
   - Include `"default"` when `param.default` is not `UNSET`, not callable, and JSON-compatible (converting `tuple` defaults to `list`).
   - Include `"x-click-kind"`: `"argument"` for `Argument` instances and `"option"` for `Option` instances.
   - Include `"x-click-opts"`: `list(param.opts)` if `param.opts` is non-empty.
   - Include `"x-click-envvar"`: `param.envvar` (string or list of strings) if `param.envvar is not None`.
6. **Subcommands (`Group`)**:
   - When `cmd` is a `Group`, include `"x-click-subcommands"`: a mapping from subcommand name (ordered via `list_commands(ctx)`) to its recursively generated `format_json_schema(sub_cmd, include_hidden=include_hidden)` schema.
   - Commands that are not a `Group` do not include the `"x-click-subcommands"` key.

## 4. Error Handling & Edge Cases
- `format_json_schema(cmd)` must raise `TypeError` if `cmd` is not an instance of `click.Command`.
- Ensure output is always cleanly serializable with `json.dumps(...)` (no `UNSET` sentinels or callable defaults leaking into the schema).
- Must not trigger `MissingParameter` or parsing errors on commands that have `required=True` options or arguments.

## 5. Backward Compatibility Constraints
- Must preserve existing `HelpFormatter`, `Command.to_info_dict()`, and `tests/test_imports.py` light-import restrictions.

## 6. Scope Boundaries & Non-Goals
- Do not modify `--help` text output or add new CLI flags to `Command`.
