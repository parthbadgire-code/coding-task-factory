# Task: Configurable `CompletionPolicy` Filtering and Ranking for `ShellComplete`

## 1. Context & Motivation
Interactive CLIs with dozens of subcommands, flags, or dynamic choices often need richer shell-completion UX than exact case-sensitive prefix checks—such as case-insensitive prefix matching, substring/fuzzy matching, matching against option help descriptions, deduplicating repeated items, and capping returned candidates. Adding `CompletionPolicy` and `filter_completions` to `click.shell_completion` (and wiring optional `policy` support into `ShellComplete`) provides deterministic, shell-agnostic completion filtering and ranking.

## 2. Public API Specification
- **Module `click.shell_completion`**:
  - ```python
    class CompletionPolicy:
        def __init__(
            self,
            match_mode: str = "prefix",
            case_sensitive: bool = True,
            include_help: bool = False,
            limit: int | None = None,
            deduplicate: bool = True,
        ) -> None
    ```
    Attributes: `match_mode: str`, `case_sensitive: bool`, `include_help: bool`, `limit: int | None`, `deduplicate: bool`.
  - ```python
    def filter_completions(
        items: Sequence[CompletionItem[Any]],
        incomplete: str,
        *,
        policy: CompletionPolicy | None = None,
        match_mode: str = "prefix",
        case_sensitive: bool = True,
        include_help: bool = False,
        limit: int | None = None,
        deduplicate: bool = True,
    ) -> list[CompletionItem[Any]]
    ```
  - Updated `ShellComplete.__init__`:
    ```python
    def __init__(
        self,
        cli: Command,
        ctx_args: MutableMapping[str, Any],
        prog_name: str,
        complete_var: str,
        policy: CompletionPolicy | None = None,
    ) -> None
    ```
    Stores `self.policy: CompletionPolicy | None`.

## 3. Behavioral Requirements
1. **Policy construction & precedence**:
   - When `policy` is passed to `filter_completions(...)`, `policy` governs behavior; otherwise a `CompletionPolicy` is constructed from the keyword arguments.
2. **Matching modes (`incomplete != ""`)**:
   - Normalize `incomplete`, `str(item.value)`, and `item.help` with `.lower()` when `case_sensitive=False`.
   - `"prefix"`: Matches items whose `value` starts with `incomplete`, or (when `include_help=True` and `item.help` is non-empty) whose `help` starts with `incomplete`.
   - `"substring"`: Matches items where `incomplete` is a substring of `value`, or (when `include_help=True` and `item.help` is non-empty) a substring of `help`.
   - `"fuzzy"`: Matches items where all characters of `incomplete` appear in order as a subsequence of `value`, or (when `include_help=True` and `item.help` is non-empty) as a subsequence of `help`.
   - When `incomplete == ""`, all input items match in their original relative order prior to deduplication and `limit`.
3. **Deterministic tiered ranking (`incomplete != ""`)**:
   - Rank matched items deterministically by `(tier, original_index)`:
     - Tier `0`: `value` starts with `incomplete` (prefix match on `value`).
     - Tier `1`: `incomplete` is a contiguous non-prefix substring of `value` (applicable in `"substring"` and `"fuzzy"` modes).
     - Tier `2`: `incomplete` is a subsequence-only match on `value` (applicable in `"fuzzy"` mode).
     - Tier `3`: matched via `item.help` only when `value` did not match (`include_help=True`).
4. **Deduplication & result cap**:
   - When `deduplicate=True`, preserve only the first ranked occurrence of each `(item.type, str(item.value))` pair.
   - When `limit is not None`, return at most `limit` items (`results[:limit]`).
5. **`ShellComplete` integration**:
   - When `self.policy is None`, `ShellComplete.get_completions(args, incomplete)` delegates directly to `obj.shell_complete(ctx, incomplete)` unchanged.
   - When `self.policy is not None`, `ShellComplete.get_completions(args, incomplete)` queries `obj.shell_complete(ctx, probe)` using `probe = incomplete[0] if (incomplete and not incomplete[0].isalnum()) else ""` (so non-prefix, case-insensitive, substring, and fuzzy candidates are not prematurely discarded by upstream `startswith` checks while still triggering option-flag discovery when `incomplete` begins with `-`), and returns `filter_completions(items, incomplete, policy=self.policy)`.

## 4. Error Handling & Edge Cases
- `CompletionPolicy.__init__` raises `ValueError` if:
  - `match_mode` is not one of `{"prefix", "substring", "fuzzy"}`.
  - `limit` is a `bool`, not an `int` (when not `None`), or `< 1`.

## 5. Backward Compatibility Constraints
- Existing `ShellComplete` subclasses (`BashComplete`, `ZshComplete`, `FishComplete`, `PowerShellComplete`) and `shell_complete(...)` must continue passing all baseline `tests/test_shell_completion.py` and `tests/test_imports.py` tests unchanged.

## 6. Scope Boundaries & Non-Goals
- Do not modify shell completion script templates (`_SOURCE_BASH`, `_SOURCE_ZSH`, `_SOURCE_FISH`, `_SOURCE_POWERSHELL`).
