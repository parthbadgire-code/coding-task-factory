# Task: Native Command Aliases on `click.Group`

## 1. Context & Motivation
CLI tools with rich command trees often expose short aliases for frequently used subcommands (such as `co` for `checkout` or `ls` for `list`). Adding built-in alias support directly to `click.Group` enables clean alias registration, conflict checking, canonical context resolution, and help formatting without fragile `Group` subclasses.

## 2. Public API Specification
- **Module `click.core` (`Group`)**:
  - Updated methods:
    ```python
    def add_command(
        self,
        cmd: Command,
        name: str | None = None,
        aliases: Sequence[str] | None = None,
    ) -> None
    ```
    ```python
    def command(self, *args: Any, **kwargs: Any) -> Callable[[Callable[..., Any]], Command] | Command
    ```
    (accepts `aliases: Sequence[str] | None = None` keyword argument)
    ```python
    def group(self, *args: Any, **kwargs: Any) -> Callable[[Callable[..., Any]], Group] | Group
    ```
    (accepts `aliases: Sequence[str] | None = None` keyword argument)
  - New method:
    ```python
    def get_aliases(self, cmd_name: str) -> tuple[str, ...]
    ```

## 3. Behavioral Requirements
1. **Alias registration**:
   - `Group.add_command(cmd, name=None, aliases=None)` registers the command under its canonical name and associates any provided `aliases` with that canonical name.
   - `@group.command(aliases=[...])` and `@group.group(aliases=[...])` forward `aliases` to `add_command` and do not pass `aliases` into `Command.__init__`.
   - `Group.get_aliases(cmd_name)` returns a `tuple[str, ...]` of aliases for `cmd_name` in registration order (or `()` if the command has no aliases or is unknown).
2. **Command lookup & canonical resolution**:
   - `Group.get_command(ctx, cmd_name)` returns the target `Command` when `cmd_name` is either a canonical name or a registered alias (and respects `ctx.token_normalize_func` via `resolve_command`).
   - `Group.resolve_command(ctx, args)` returns `(canonical_name, cmd, remaining_args)` even when invoked via an alias, ensuring `ctx.invoked_subcommand` and the subcommand's `ctx.info_name` reflect the canonical command name.
   - `Group.resolve_command` also works in `Group(chain=True)` mode when chained commands are invoked by aliases.
3. **Help & listing integration**:
   - `Group.list_commands(ctx)` returns only canonical command names (aliases are not duplicated as separate top-level rows).
   - `Group.format_commands(ctx, formatter)` displays aliases alongside the canonical command name in the `Commands` help section as `<canonical> (<alias1>, <alias2>)` while preserving proper column alignment (`limit` calculation uses the full formatted label length).

## 4. Error Handling & Edge Cases
Raise `ValueError` in `Group.add_command` when:
- Any alias is not a non-empty string or contains leading/trailing/only whitespace.
- Duplicate aliases appear in the same `aliases` sequence.
- An alias is identical to the command's canonical name.
- An alias collides with an already-registered canonical command name or an already-registered alias.
- A new command's canonical name collides with an already-registered alias.

## 5. Backward Compatibility Constraints
- Groups that do not pass `aliases` must behave identically to baseline Click (`self.commands` keys, `list_commands`, `format_commands`, `resolve_command`, and `to_info_dict`).

## 6. Scope Boundaries & Non-Goals
- Do not automatically synthesize aliases (e.g., prefix matching); only explicitly registered aliases are resolved.
