import pytest

import click
from click import OptionConstraint, option_constraint
from click.testing import CliRunner


def _mentions(output, *names):
    """Default messages must reference the options by flag or by parameter name."""
    return all(flag in output or flag.lstrip("-").replace("-", "_") in output for flag in names)


def test_top_level_exports():
    assert click.OptionConstraint is OptionConstraint
    assert click.option_constraint is option_constraint
    assert click.core.OptionConstraint is OptionConstraint
    assert click.decorators.option_constraint is option_constraint


def test_constraint_attributes_and_command_storage():
    c = OptionConstraint("requires", ["tls", "cert"], message="need cert")
    assert c.mode == "requires"
    assert c.params == ("tls", "cert")
    assert isinstance(c.params, tuple)
    assert c.message == "need cert"
    assert OptionConstraint("at_least_one", ["a", "b"]).message is None

    assert click.Command("plain").constraints == []
    cmd = click.Command(
        "stored",
        params=[click.Option(["--a"]), click.Option(["--b"])],
        constraints=[OptionConstraint("mutually_exclusive", ["a", "b"])],
    )
    assert isinstance(cmd.constraints, list)
    assert len(cmd.constraints) == 1
    assert cmd.constraints[0].params == ("a", "b")


def test_constructor_rejects_invalid_mode():
    for bad_mode in ["invalid_mode", "MUTUALLY_EXCLUSIVE", "", "xor"]:
        with pytest.raises(ValueError):
            OptionConstraint(bad_mode, ["a", "b"])


def test_constructor_rejects_bad_parameter_name_lists():
    with pytest.raises(ValueError):
        OptionConstraint("mutually_exclusive", ["only_one"])
    with pytest.raises(ValueError):
        OptionConstraint("required_together", [])
    with pytest.raises(ValueError):
        OptionConstraint("mutually_exclusive", ["a", "a"])
    with pytest.raises(ValueError):
        OptionConstraint("at_least_one", ["a", ""])


def test_unknown_param_name_rejected_on_command_and_decorator():
    with pytest.raises(ValueError):
        click.Command(
            "bad",
            params=[click.Option(["--alpha"])],
            constraints=[OptionConstraint("mutually_exclusive", ["alpha", "missing"])],
        )

    with pytest.raises(ValueError):
        @click.command()
        @option_constraint("at_least_one", "alpha", "ghost")
        @click.option("--alpha", is_flag=True)
        def cli(alpha):
            pass


def test_mutually_exclusive_rejects_two_explicit_options():
    @click.command()
    @option_constraint("mutually_exclusive", "use_json", "use_yaml")
    @click.option("--use-json", is_flag=True)
    @click.option("--use-yaml", is_flag=True)
    def fmt(use_json, use_yaml):
        click.echo(f"{use_json}:{use_yaml}")

    runner = CliRunner()
    assert runner.invoke(fmt, []).exit_code == 0
    assert runner.invoke(fmt, ["--use-json"]).output.strip() == "True:False"
    assert runner.invoke(fmt, ["--use-yaml"]).exit_code == 0

    res = runner.invoke(fmt, ["--use-json", "--use-yaml"])
    assert res.exit_code == 2
    assert _mentions(res.output, "--use-json", "--use-yaml")


def test_mutually_exclusive_ignores_default_values():
    @click.command()
    @option_constraint("mutually_exclusive", "level", "quiet")
    @click.option("--level", type=int, default=3)
    @click.option("--quiet", is_flag=True, default=True)
    def log(level, quiet):
        click.echo(f"{level}:{quiet}")

    runner = CliRunner()
    assert runner.invoke(log, []).output.strip() == "3:True"
    assert runner.invoke(log, ["--level", "5"]).exit_code == 0
    assert runner.invoke(log, ["--quiet"]).exit_code == 0
    assert runner.invoke(log, ["--level", "5", "--quiet"]).exit_code == 2


def test_default_map_values_do_not_count_as_supplied():
    @click.command()
    @option_constraint("mutually_exclusive", "src", "url")
    @click.option("--src")
    @click.option("--url")
    def fetch(src, url):
        click.echo(f"{src}:{url}")

    runner = CliRunner()
    res = runner.invoke(fetch, ["--url", "http://x"], default_map={"src": "local"})
    assert res.exit_code == 0
    assert res.output.strip() == "local:http://x"


def test_required_together_on_command_line():
    @click.command()
    @option_constraint("required_together", "user", "token")
    @click.option("--user")
    @click.option("--token")
    def auth(user, token):
        click.echo(f"{user}:{token}")

    runner = CliRunner()
    assert runner.invoke(auth, []).exit_code == 0
    assert runner.invoke(auth, ["--user", "alice", "--token", "sec"]).exit_code == 0

    res = runner.invoke(auth, ["--user", "alice"])
    assert res.exit_code == 2
    assert _mentions(res.output, "--token")
    assert runner.invoke(auth, ["--token", "sec"]).exit_code == 2


def test_required_together_counts_environment_variables():
    @click.command()
    @option_constraint("required_together", "user", "token")
    @click.option("--user", envvar="APP_USER")
    @click.option("--token", envvar="APP_TOKEN")
    def auth(user, token):
        click.echo(f"{user}:{token}")

    runner = CliRunner()
    ok = runner.invoke(auth, ["--user", "alice"], env={"APP_TOKEN": "sec"})
    assert ok.exit_code == 0
    assert ok.output.strip() == "alice:sec"
    assert runner.invoke(auth, [], env={"APP_USER": "a", "APP_TOKEN": "b"}).exit_code == 0
    assert runner.invoke(auth, [], env={"APP_TOKEN": "sec"}).exit_code == 2


def test_at_least_one_uses_custom_message():
    @click.command()
    @option_constraint("at_least_one", "file_path", "stdin", message="Provide --file-path or --stdin.")
    @click.option("--file-path")
    @click.option("--stdin", is_flag=True)
    def read_cmd(file_path, stdin):
        click.echo("ok")

    runner = CliRunner()
    fail_res = runner.invoke(read_cmd, [])
    assert fail_res.exit_code == 2
    assert "Provide --file-path or --stdin." in fail_res.output
    assert runner.invoke(read_cmd, ["--stdin"]).exit_code == 0
    assert runner.invoke(read_cmd, ["--file-path", "x.txt"]).exit_code == 0


def test_help_works_despite_unsatisfied_constraints():
    @click.command()
    @option_constraint("at_least_one", "alpha", "beta")
    @option_constraint("required_together", "alpha", "beta")
    @click.option("--alpha")
    @click.option("--beta")
    def cmd(alpha, beta):
        click.echo("ran")

    runner = CliRunner()
    help_res = runner.invoke(cmd, ["--help"])
    assert help_res.exit_code == 0
    assert "--alpha" in help_res.output
    assert "ran" not in help_res.output
    assert runner.invoke(cmd, []).exit_code == 2


def test_requires_mode_is_one_directional():
    @click.command()
    @option_constraint("requires", "tls", "cert", "key")
    @click.option("--tls", is_flag=True)
    @click.option("--cert")
    @click.option("--key")
    def serve(tls, cert, key):
        click.echo(f"{tls}:{cert}:{key}")

    runner = CliRunner()
    assert runner.invoke(serve, []).exit_code == 0
    assert runner.invoke(serve, ["--cert", "c.pem"]).exit_code == 0
    assert runner.invoke(serve, ["--tls", "--cert", "c.pem", "--key", "k.pem"]).exit_code == 0

    res = runner.invoke(serve, ["--tls", "--cert", "c.pem"])
    assert res.exit_code == 2
    assert _mentions(res.output, "--key")
    assert runner.invoke(serve, ["--tls"]).exit_code == 2


def test_decorator_order_relative_to_command_and_options():
    @option_constraint("mutually_exclusive", "fast", "safe")
    @click.command()
    @click.option("--fast", is_flag=True)
    @click.option("--safe", is_flag=True)
    def above(fast, safe):
        pass

    @click.command()
    @click.option("--fast", is_flag=True)
    @click.option("--safe", is_flag=True)
    @option_constraint("mutually_exclusive", "fast", "safe")
    def below(fast, safe):
        pass

    runner = CliRunner()
    for cmd in (above, below):
        assert len(cmd.constraints) == 1
        assert runner.invoke(cmd, ["--fast"]).exit_code == 0
        assert runner.invoke(cmd, ["--fast", "--safe"]).exit_code == 2


def test_make_context_raises_usage_error_on_violation():
    cmd = click.Command(
        "direct",
        params=[click.Option(["--a"], is_flag=True), click.Option(["--b"], is_flag=True)],
        constraints=[OptionConstraint("mutually_exclusive", ["a", "b"], message="pick one")],
    )
    with pytest.raises(click.UsageError) as exc_info:
        cmd.make_context("direct", ["--a", "--b"])
    assert exc_info.value.message == "pick one"
    assert exc_info.value.ctx is not None
    assert cmd.make_context("direct", ["--a"]).params == {"a": True, "b": False}


def test_resilient_parsing_skips_constraint_validation():
    cmd = click.Command(
        "direct",
        params=[click.Option(["--a"], is_flag=True), click.Option(["--b"], is_flag=True)],
        constraints=[
            OptionConstraint("mutually_exclusive", ["a", "b"]),
            OptionConstraint("at_least_one", ["a", "b"]),
        ],
    )
    ctx = cmd.make_context("direct", ["--a", "--b"], resilient_parsing=True)
    assert ctx.params == {"a": True, "b": True}
    empty = cmd.make_context("direct", [], resilient_parsing=True)
    assert empty.params == {"a": False, "b": False}
