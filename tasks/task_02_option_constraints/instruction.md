# Task: Declarative Cross-Option Constraints (`OptionConstraint` & `@click.option_constraint`)

## 1. Context & Motivation
Real-world CLIs frequently express dependencies across multiple options (e.g., `--json` and `--yaml` cannot both be passed, `--user` and `--password` must appear together, or `--tls-cert` requires `--tls-key`). Currently, Click developers must implement ad-hoc validation inside callbacks or command bodies. This task adds declarative, reusable cross-parameter validation to `click`.

## 2. Public API Specification
- **Module `click.core`**:
  - `class OptionConstraint`:
    ```python
    class OptionConstraint:
        def __init__(
            self,
            mode: str,
            params: Sequence[str],
            *,
            message: str | None = None,
        ) -> None
    ```
    Attributes: `mode: str`, `params: tuple[str, ...]`, `message: str | None`.
  - `Command.__init__(..., constraints: Sequence[OptionConstraint] | None = None)`:
    Stores `self.constraints: list[OptionConstraint]` (an empty list when `constraints` is `None`).
- **Module `click.decorators`**:
  - ```python
    def option_constraint(
        mode: str,
        *param_names: str,
        message: str | None = None,
    ) -> Callable[[FC], FC]
    ```
    Attaches an `OptionConstraint(mode, param_names, message=message)` to a decorated function or `Command` (working regardless of decorator ordering relative to `@click.command`, `@click.option`, or `@click.argument`).
- **Top-level re-exports (`click/__init__.py`)**:
  - `click.OptionConstraint`
  - `click.option_constraint`

## 3. Behavioral Requirements
1. **Supported constraint modes**:
   - `"mutually_exclusive"`: At most 1 parameter in `params` may be explicitly provided.
   - `"required_together"`: If 1 or more parameters in `params` are explicitly provided, all parameters in `params` must be explicitly provided.
   - `"at_least_one"`: At least 1 parameter in `params` must be explicitly provided.
   - `"requires"`: If the first parameter `params[0]` is explicitly provided, every subsequent parameter `params[1:]` must also be explicitly provided.
2. **Explicitly provided detection**:
   - A parameter counts as supplied if and only if `ctx.get_parameter_source(param_name)` is `ParameterSource.COMMANDLINE` or `ParameterSource.ENVIRONMENT`.
   - Default values (`ParameterSource.DEFAULT` or `ParameterSource.DEFAULT_MAP`) do **not** count as supplied for constraint evaluation.
3. **Evaluation lifecycle**:
   - Constraints are evaluated at the end of `Command.parse_args` after all parameters have been parsed and handled.
   - Eager options such as `--help` and `--version` exit during parameter processing before constraint validation runs, so `--help` always works even when `"at_least_one"` or other constraints are configured.
   - When `ctx.resilient_parsing` is `True` (e.g., shell completion), constraint validation is skipped.
4. **Validation of definitions**:
   - Unknown parameter names referenced by a constraint on a `Command` must be rejected with `ValueError`.

## 4. Error Handling & Edge Cases
- `OptionConstraint(...)` raises `ValueError` if:
  - `mode` is not one of `{"mutually_exclusive", "required_together", "at_least_one", "requires"}`.
  - Fewer than 2 parameter names are provided, or any parameter name is empty/duplicated.
- `Command` raises `ValueError` if a constraint references a parameter name that does not exist on the command.
- On constraint violation at runtime, raise `click.UsageError` (passing `ctx=ctx`). If `message` was supplied on the `OptionConstraint`, use that exact message; otherwise generate a clear default message referencing the violating/missing options.

## 5. Backward Compatibility Constraints
- Commands without `constraints` must behave identically to baseline Click, and `to_info_dict` / help output / light imports must continue passing all baseline tests.

## 6. Scope Boundaries & Non-Goals
- Do not perform cross-command (parent-group to child-subcommand) constraints; constraints apply per `Command` / `Group` parameter set.
