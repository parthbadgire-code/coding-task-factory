import pytest

import click
from click import OptionConstraint, option_constraint
from click.testing import CliRunner


def test_exports_and_constructor_validation():
    assert click.OptionConstraint is OptionConstraint
    assert click.option_constraint is option_constraint

    with pytest.raises(ValueError):
        OptionConstraint("invalid_mode", ["a", "b"])
    with pytest.raises(ValueError):
        OptionConstraint("mutually_exclusive", ["only_one"])
    with pytest.raises(ValueError):
        OptionConstraint("mutually_exclusive", ["a", "a"])
    with pytest.raises(ValueError):
        OptionConstraint("mutually_exclusive", ["a", " "])


def test_unknown_param_name_raises_value_error():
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


def test_mutually_exclusive_enforced_and_ignores_defaults():
    @click.command()
    @option_constraint("mutually_exclusive", "use_json", "use_yaml")
    @click.option("--use-json", is_flag=True, default=False)
    @click.option("--use-yaml", is_flag=True, default=True)
    def fmt(use_json, use_yaml):
        click.echo(f"{use_json}:{use_yaml}")

    runner = CliRunner()
    assert runner.invoke(fmt, []).exit_code == 0
    assert runner.invoke(fmt, ["--use-json"]).exit_code == 0
    assert runner.invoke(fmt, ["--use-yaml"]).exit_code == 0

    res = runner.invoke(fmt, ["--use-json", "--use-yaml"])
    assert res.exit_code == 2
    assert "mutually exclusive" in res.output.lower()


def test_required_together_with_envvars():
    @click.command()
    @option_constraint("required_together", "user", "token")
    @click.option("--user", envvar="APP_USER")
    @click.option("--token", envvar="APP_TOKEN")
    def auth(user, token):
        click.echo(f"{user}:{token}")

    runner = CliRunner()
    assert runner.invoke(auth, []).exit_code == 0
    assert runner.invoke(auth, ["--user", "alice", "--token", "sec"]).exit_code == 0
    assert runner.invoke(auth, ["--user", "alice"], env={"APP_TOKEN": "sec"}).exit_code == 0

    fail_cli = runner.invoke(auth, ["--user", "alice"])
    assert fail_cli.exit_code == 2

    fail_env = runner.invoke(auth, [], env={"APP_TOKEN": "sec"})
    assert fail_env.exit_code == 2


def test_at_least_one_and_help_bypass():
    @click.command()
    @option_constraint("at_least_one", "file_path", "stdin", message="Provide --file-path or --stdin.")
    @click.option("--file-path")
    @click.option("--stdin", is_flag=True)
    def read_cmd(file_path, stdin):
        click.echo("ok")

    runner = CliRunner()
    help_res = runner.invoke(read_cmd, ["--help"])
    assert help_res.exit_code == 0

    fail_res = runner.invoke(read_cmd, [])
    assert fail_res.exit_code == 2
    assert "Provide --file-path or --stdin." in fail_res.output

    assert runner.invoke(read_cmd, ["--stdin"]).exit_code == 0


def test_requires_mode_and_decorator_ordering():
    @click.command()
    @click.option("--tls", is_flag=True)
    @click.option("--cert")
    @click.option("--key")
    @option_constraint("requires", "tls", "cert", "key")
    def serve(tls, cert, key):
        click.echo(f"{tls}:{cert}:{key}")

    runner = CliRunner()
    assert runner.invoke(serve, []).exit_code == 0
    assert runner.invoke(serve, ["--cert", "c.pem"]).exit_code == 0
    assert runner.invoke(serve, ["--tls", "--cert", "c.pem", "--key", "k.pem"]).exit_code == 0

    fail_res = runner.invoke(serve, ["--tls", "--cert", "c.pem"])
    assert fail_res.exit_code == 2


def test_direct_parse_args_raises_usage_error_and_respects_resilient_parsing():
    cmd = click.Command(
        "direct",
        params=[click.Option(["--a"], is_flag=True), click.Option(["--b"], is_flag=True)],
        constraints=[OptionConstraint("mutually_exclusive", ["a", "b"])],
    )
    with pytest.raises(click.UsageError):
        cmd.make_context("direct", ["--a", "--b"])

    ctx = cmd.make_context("direct", ["--a", "--b"], resilient_parsing=True)
    assert ctx.params["a"] is True
