import pytest

import click
from click.shell_completion import (
    BashComplete,
    CompletionItem,
    CompletionPolicy,
    ShellComplete,
    filter_completions,
)


def _items(* pairs):
    return [
        CompletionItem(val, help=hlp) if isinstance(val, str) else val
        for val, hlp in pairs
    ]


def test_policy_validation_errors():
    with pytest.raises(ValueError):
        CompletionPolicy(match_mode="regex")
    with pytest.raises(ValueError):
        CompletionPolicy(limit=0)
    with pytest.raises(ValueError):
        CompletionPolicy(limit=-3)
    with pytest.raises(ValueError):
        CompletionPolicy(limit=True)  # type: ignore[arg-type]


def test_prefix_matching_case_sensitive_and_insensitive():
    items = _items(("Deploy", "Ship app"), ("debug", "Inspect"), ("delete", "Remove"))
    cs = filter_completions(items, "De", match_mode="prefix", case_sensitive=True)
    assert [i.value for i in cs] == ["Deploy"]

    ci = filter_completions(items, "DE", match_mode="prefix", case_sensitive=False)
    assert [i.value for i in ci] == ["Deploy", "debug", "delete"]


def test_substring_tiered_ranking_prefix_ahead_of_substring():
    items = _items(("redeploy", "a"), ("deploy-now", "b"), ("undeploy", "c"))
    res = filter_completions(items, "deploy", match_mode="substring")
    assert [i.value for i in res] == ["deploy-now", "redeploy", "undeploy"]


def test_fuzzy_tiered_ranking():
    items = _items(
        ("git-checkout-branch", None),
        ("gcb-fast", None),
        ("go-cloud-build", None),
        ("unrelated", None),
    )
    res = filter_completions(items, "gcb", match_mode="fuzzy")
    assert [i.value for i in res] == [
        "gcb-fast",
        "git-checkout-branch",
        "go-cloud-build",
    ]


def test_include_help_ranks_after_value_matches():
    items = _items(
        ("prune", "clean cache artifacts"),
        ("cache-clear", "reset state"),
        ("status", "show health"),
    )
    without_help = filter_completions(
        items, "cache", match_mode="substring", include_help=False
    )
    assert [i.value for i in without_help] == ["cache-clear"]

    with_help = filter_completions(
        items, "cache", match_mode="substring", include_help=True
    )
    assert [i.value for i in with_help] == ["cache-clear", "prune"]

    fuzzy_help = filter_completions(
        items, "shh", match_mode="fuzzy", include_help=True
    )
    assert [i.value for i in fuzzy_help] == ["status"]


def test_deduplicate_and_limit():
    items = [
        CompletionItem("build", type="plain", help="first"),
        CompletionItem("build", type="plain", help="duplicate"),
        CompletionItem("build", type="file", help="different-type"),
        CompletionItem("bundle", type="plain", help="second"),
    ]
    deduped = filter_completions(items, "bu", deduplicate=True)
    assert [(i.type, i.value, i.help) for i in deduped] == [
        ("plain", "build", "first"),
        ("file", "build", "different-type"),
        ("plain", "bundle", "second"),
    ]

    capped = filter_completions(items, "bu", deduplicate=True, limit=2)
    assert len(capped) == 2
    assert [i.value for i in capped] == ["build", "build"]
    assert len(filter_completions(items, "bu", deduplicate=True, limit=1)) == 1

    raw_dups = filter_completions(items, "bu", deduplicate=False)
    assert len(raw_dups) == 4


def test_empty_incomplete_preserves_order_with_dedup_and_limit():
    items = _items(("zeta", None), ("alpha", None), ("zeta", None))
    res = filter_completions(items, "", deduplicate=True, limit=2)
    assert [i.value for i in res] == ["zeta", "alpha"]


def test_shell_complete_policy_integration():
    @click.group()
    def cli():
        pass

    @cli.command(name="start-server", help="Boot HTTP worker")
    def start_server():
        pass

    @cli.command(name="stop-server", help="Gracefully halt")
    def stop_server():
        pass

    @cli.command(name="restart-worker", help="Cycle HTTP worker")
    def restart_worker():
        pass

    default_comp = BashComplete(cli, {}, "app", "_APP_COMPLETE")
    assert default_comp.policy is None
    assert [i.value for i in default_comp.get_completions([], "server")] == []

    pol = CompletionPolicy(match_mode="Fuzzy".lower(), case_sensitive=False, include_help=True, limit=2)
    filtered_comp = BashComplete(cli, {}, "app", "_APP_COMPLETE", policy=pol)
    assert isinstance(filtered_comp, ShellComplete)
    got = filtered_comp.get_completions([], "SRV")
    assert [i.value for i in got] == ["start-server", "stop-server"]
