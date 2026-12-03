"""Requirement IDs for each task spec and the test -> requirement mapping.

IDs are parsed from instruction.md:
    API       section 2 (public API)
    B1, B2.1  section 3 numbered items; sub-bullets get their own ID
    E1        section 4 bullets
    COMPAT    section 5, covered by pass_to_pass rather than feature tests

check_traceability() fails if a test isn't mapped, a mapping points at a test or
ID that doesn't exist, or a B/E requirement has no test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_SECTION_RE = re.compile(r"^## (\d+)\.\s+(.*)$", re.M)
_NUMBERED_RE = re.compile(r"^(\d+)\.\s+(.*)$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


@dataclass(frozen=True)
class Requirement:
    req_id: str
    section: str
    text: str


@dataclass
class TraceabilityCheck:
    task_id: str
    unmapped_tests: list[str] = field(default_factory=list)
    stale_mappings: list[str] = field(default_factory=list)
    unknown_requirement_ids: list[str] = field(default_factory=list)
    uncovered_requirements: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not (
            self.unmapped_tests
            or self.stale_mappings
            or self.unknown_requirement_ids
            or self.uncovered_requirements
        )


def _sections(markdown: str) -> dict[int, tuple[str, str]]:
    matches = list(_SECTION_RE.finditer(markdown))
    out: dict[int, tuple[str, str]] = {}
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(markdown)
        out[int(m.group(1))] = (m.group(2).strip(), markdown[m.end() : end])
    return out


def _summarize(text: str, limit: int = 140) -> str:
    bold = _BOLD_RE.match(text.strip())
    if bold:
        rest = text.strip()[bold.end() :].lstrip(" :").strip()
        text = f"{bold.group(1).rstrip(':')}: {rest}" if rest else bold.group(1)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def extract_requirements(instruction_md: str) -> list[Requirement]:
    """Parse the requirement list out of an instruction.md."""
    sections = _sections(instruction_md)
    reqs: list[Requirement] = []
    if 2 in sections:
        reqs.append(Requirement("API", sections[2][0], "Public API surface: exports, signatures and attributes"))

    if 3 in sections:
        title, body = sections[3]
        parent: tuple[str, str] | None = None
        children: list[str] = []

        def _flush() -> None:
            if parent is None:
                return
            pid, ptext = parent
            if not children:
                reqs.append(Requirement(pid, title, _summarize(ptext)))
            for idx, child in enumerate(children, start=1):
                head = _summarize(ptext, limit=60).split(":")[0]
                reqs.append(Requirement(f"{pid}.{idx}", title, f"{head}: {_summarize(child)}"))

        for line in body.splitlines():
            m = _NUMBERED_RE.match(line)
            if m:
                _flush()
                parent, children = (f"B{m.group(1)}", m.group(2)), []
            elif parent is not None and re.match(r"^\s{2,4}- ", line):
                children.append(line.strip()[2:])
        _flush()

    if 4 in sections:
        title, body = sections[4]
        n = 0
        for line in body.splitlines():
            if line.startswith("- "):
                n += 1
                reqs.append(Requirement(f"E{n}", title, _summarize(line[2:])))

    if 5 in sections:
        reqs.append(Requirement("COMPAT", sections[5][0], "Existing behavior preserved (pass_to_pass regression gate)"))
    return reqs


def load_task_requirements(task_dir: Path) -> list[Requirement]:
    return extract_requirements((task_dir / "instruction.md").read_text(encoding="utf-8"))


def _req_sort_key(req_id: str) -> tuple:
    return (req_id[0], *(int(part) for part in req_id[1:].split(".")))


TEST_REQUIREMENTS: dict[str, dict[str, tuple[str, ...]]] = {
    "task_01": {
        "test_top_level_export_name_and_metavar": ("API",),
        "test_integer_and_plain_byte_inputs": ("B1", "B3.1"),
        "test_decimal_si_units_case_insensitive": ("B3.2",),
        "test_binary_iec_units_case_insensitive": ("B3.3",),
        "test_whitespace_around_and_inside_expression_is_ignored": ("B2",),
        "test_shorthand_units_follow_binary_flag": ("B3.4",),
        "test_fractional_magnitudes_are_rounded_to_int": ("B4",),
        "test_out_of_range_values_fail_without_clamp": ("B5.3",),
        "test_clamp_returns_nearest_bound": ("B5.2",),
        "test_string_bounds_respect_binary_setting_and_attributes": ("API", "B5.1"),
        "test_constructor_rejects_invalid_bounds": ("E1",),
        "test_rejects_bool_and_negative_integers": ("B1", "E2"),
        "test_rejects_malformed_unknown_and_non_finite_strings": ("E2",),
        "test_to_info_dict_fields": ("API",),
        "test_format_bytes_si_and_iec_output": ("B6.1", "B6.2"),
        "test_format_bytes_rejects_invalid_input": ("E3",),
        "test_cli_runner_option_integration": ("API", "B3.4", "B5.3"),
    },
    "task_02": {
        "test_top_level_exports": ("API",),
        "test_constraint_attributes_and_command_storage": ("API",),
        "test_constructor_rejects_invalid_mode": ("E1",),
        "test_constructor_rejects_bad_parameter_name_lists": ("E1",),
        "test_unknown_param_name_rejected_on_command_and_decorator": ("B4.1", "E2"),
        "test_mutually_exclusive_rejects_two_explicit_options": ("B1.1", "E3"),
        "test_mutually_exclusive_ignores_default_values": ("B1.1", "B2.2"),
        "test_default_map_values_do_not_count_as_supplied": ("B2.2",),
        "test_required_together_on_command_line": ("B1.2", "B2.1", "E3"),
        "test_required_together_counts_environment_variables": ("B1.2", "B2.1"),
        "test_at_least_one_uses_custom_message": ("B1.3", "E3"),
        "test_help_works_despite_unsatisfied_constraints": ("B3.2",),
        "test_requires_mode_is_one_directional": ("B1.4", "E3"),
        "test_decorator_order_relative_to_command_and_options": ("API", "B1.1"),
        "test_make_context_raises_usage_error_on_violation": ("B3.1", "E3"),
        "test_resilient_parsing_skips_constraint_validation": ("B3.3",),
    },
    "task_03": {
        "test_exports_and_method_delegation": ("API",),
        "test_rejects_non_command_with_type_error": ("E1",),
        "test_top_level_schema_structure_and_required_order": ("B1.1", "B6.2"),
        "test_description_is_cleaned_help_and_omitted_without_help": ("B1.2",),
        "test_synthetic_help_option_excluded": ("B2.1",),
        "test_scalar_param_type_mapping": ("B3.1", "B3.2", "B3.3", "B3.4"),
        "test_uuid_and_datetime_formats": ("B3.5", "B3.6"),
        "test_choice_string_and_mixed_enums": ("B3.7",),
        "test_int_and_float_range_bounds": ("B3.8",),
        "test_tuple_uses_prefix_items_without_outer_array": ("B3.9", "B4.3"),
        "test_multiple_and_nargs_produce_arrays": ("B4.1", "B4.2"),
        "test_default_values_included_only_when_json_safe": ("B5.2",),
        "test_click_metadata_extensions": ("B5.1", "B5.3", "B5.4", "B5.5"),
        "test_hidden_options_filtered_unless_include_hidden": ("B2.2",),
        "test_group_subcommands_are_recursive_and_respect_hidden": ("B2.2", "B6.1"),
        "test_required_params_do_not_trigger_parsing_and_output_is_serializable": ("B1.1", "E2", "E3"),
    },
    "task_04": {
        "test_command_decorator_aliases_dispatch": ("B1.2", "B2.1"),
        "test_get_aliases_registration_order_and_unknown": ("B1.3",),
        "test_group_decorator_aliases_nested_dispatch": ("B1.2", "B2.2"),
        "test_add_command_with_aliases_and_explicit_name": ("B1.1",),
        "test_get_command_resolves_alias_and_canonical": ("B2.1",),
        "test_resolve_command_returns_canonical_name": ("B2.2",),
        "test_info_name_and_invoked_subcommand_are_canonical": ("B2.2",),
        "test_list_commands_returns_canonical_names_only": ("B3.1",),
        "test_help_lists_aliases_next_to_canonical_name": ("B3.2",),
        "test_help_columns_align_using_full_alias_label": ("B3.2",),
        "test_chained_group_dispatches_aliases": ("B2.3",),
        "test_token_normalize_func_applies_to_aliases": ("B2.1",),
        "test_rejects_blank_or_padded_aliases": ("E1",),
        "test_rejects_duplicate_and_self_aliases": ("E2", "E3"),
        "test_rejects_alias_collisions_with_existing_commands_and_aliases": ("E4", "E5"),
    },
    "task_05": {
        "test_filesystem_diff_defaults_and_fields": ("API", "B1.5"),
        "test_filesystem_diff_has_changes_and_to_dict": ("B1.5", "B1.6"),
        "test_track_filesystem_detects_created_modified_deleted": ("B1.2", "B1.3", "B1.5"),
        "test_nested_paths_use_posix_separators_and_sorted_tuples": ("B1.2", "B1.3"),
        "test_same_size_rewrite_with_identical_mtime_is_modified": ("B1.2",),
        "test_identical_rewrite_and_empty_directories_are_not_changes": ("B1.4",),
        "test_symlinks_are_excluded": ("B1.2",),
        "test_diff_populated_even_when_block_raises": ("B1.3",),
        "test_track_filesystem_missing_or_non_directory_raises": ("E1",),
        "test_track_filesystem_defaults_to_cwd": ("B1.1",),
        "test_result_defaults_and_untracked_invoke": ("API", "B2.2"),
        "test_elapsed_seconds_measures_invocation_time": ("B2.1",),
        "test_invoke_records_fs_changes_on_success": ("B2.3",),
        "test_invoke_records_fs_changes_on_caught_exception": ("B2.3", "E2"),
        "test_invoke_defaults_fs_root_to_cwd_and_validates_root": ("B1.1", "B2.3", "E1"),
        "test_history_disabled_by_default": ("B3.2",),
        "test_history_records_results_in_order_and_clears": ("B3.1", "B3.3"),
    },
}


def check_traceability(
    task_id: str,
    requirements: list[Requirement],
    test_names: list[str],
    mapping: dict[str, tuple[str, ...]] | None = None,
) -> TraceabilityCheck:
    """Check one task's mapping against its requirements and collected tests."""
    mapping = TEST_REQUIREMENTS.get(task_id, {}) if mapping is None else mapping
    known = {r.req_id for r in requirements}
    result = TraceabilityCheck(task_id=task_id)
    result.unmapped_tests = sorted(t for t in test_names if t not in mapping)
    result.stale_mappings = sorted(t for t in mapping if t not in test_names)
    referenced = {rid for t in test_names for rid in mapping.get(t, ())}
    result.unknown_requirement_ids = sorted(referenced - known)
    result.uncovered_requirements = sorted(
        (r.req_id for r in requirements if r.req_id[0] in "BE" and r.req_id not in referenced),
        key=_req_sort_key,
    )
    return result
