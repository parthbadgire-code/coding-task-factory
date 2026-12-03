# Task: `CliRunner` Filesystem Diff Tracking and Invocation History

## 1. Context & Motivation
When testing CLI applications that create, update, or remove files on disk, test authors currently have to manually snapshot directories before and after calling `CliRunner.invoke(...)`. Adding deterministic SHA-256 filesystem diff tracking and opt-in invocation history to `click.testing` makes CLI side-effect assertions concise, reliable, and immune to coarse filesystem mtime granularity.

## 2. Public API Specification
- **Module `click.testing`**:
  - ```python
    @dataclass
    class FilesystemDiff:
        created: tuple[str, ...] = ()
        modified: tuple[str, ...] = ()
        deleted: tuple[str, ...] = ()

        @property
        def has_changes(self) -> bool: ...

        def to_dict(self) -> dict[str, list[str]]: ...
    ```
  - Updated `Result` class:
    - Constructor accepts optional `fs_changes: FilesystemDiff | None = None` and `elapsed_seconds: float = 0.0`.
    - Exposes attributes `result.fs_changes: FilesystemDiff | None` and `result.elapsed_seconds: float`.
  - Updated `CliRunner` class:
    - Constructor:
      ```python
      def __init__(
          self,
          charset: str = "utf-8",
          env: Mapping[str, str | None] | None = None,
          echo_stdin: bool = False,
          catch_exceptions: bool = True,
          capture: CaptureMode = "sys",
          record_history: bool = False,
      ) -> None
      ```
    - Attributes & methods:
      - `runner.record_history: bool`
      - `runner.history: list[Result]`
      - `def clear_history(self) -> None`
      - ```python
        @contextlib.contextmanager
        def track_filesystem(
            self,
            path: str | os.PathLike[str] | None = None,
        ) -> Generator[FilesystemDiff]
        ```
      - Updated `invoke`:
        ```python
        def invoke(
            self,
            cli: Command,
            args: str | Sequence[str] | None = None,
            input: str | bytes | IO[Any] | None = None,
            env: Mapping[str, str | None] | None = None,
            catch_exceptions: bool | None = None,
            color: bool = False,
            record_fs_changes: bool = False,
            fs_root: str | os.PathLike[str] | None = None,
            **extra: Any,
        ) -> Result
        ```

## 3. Behavioral Requirements
1. **Deterministic SHA-256 directory diffing**:
   - `track_filesystem(path=None)` defaults `path` to the current working directory (`Path.cwd()`).
   - Snapshots regular files recursively (excluding symlinks) using POSIX-normalized relative paths (`/` separators) and SHA-256 content digests so in-place rewrites within the same filesystem timestamp tick are detected as `modified`.
   - On context exit (even if an exception such as a `RuntimeError` occurs inside the `with` block, in which case the exception still propagates), populates `created`, `modified`, and `deleted` on the yielded `FilesystemDiff` as sorted `tuple[str, ...]`.
   - A file whose bytes are rewritten with identical content is not reported as `modified`.
   - `FilesystemDiff.has_changes` returns `True` if any of `created`, `modified`, or `deleted` is non-empty, else `False`.
   - `FilesystemDiff.to_dict()` returns `{"created": list(self.created), "modified": list(self.modified), "deleted": list(self.deleted)}`.
2. **`CliRunner.invoke` integration**:
   - Always populates `result.elapsed_seconds` as a non-negative `float` (`>= 0.0`) measured via `time.perf_counter()`.
   - When `record_fs_changes=False` (default), `result.fs_changes` is `None`.
   - When `record_fs_changes=True`, wraps command execution in `track_filesystem(fs_root)` and stores the populated `FilesystemDiff` on `result.fs_changes`.
3. **Invocation history**:
   - When `record_history=True`, every `invoke(...)` call appends its returned `Result` to `runner.history` in chronological order.
   - When `record_history=False` (default), `runner.history` remains empty.
   - `runner.clear_history()` empties `runner.history`.

## 4. Error Handling & Edge Cases
- `track_filesystem(path)` (and `invoke(..., record_fs_changes=True, fs_root=path)`) raises `FileNotFoundError` if `path` does not exist or is not a directory.
- `result.fs_changes` must still be populated accurately when a command exits with a non-zero exit code or a caught exception (`catch_exceptions=True`).

## 5. Backward Compatibility Constraints
- Existing `CliRunner` and `Result` behavior, signatures, and `tests/test_testing.py` must remain 100% compatible.

## 6. Scope Boundaries & Non-Goals
- Do not track directory-only creation/deletion when no files exist inside the directory, and do not follow symlinks outside the root.
