import pytest

import click
from click.testing import CliRunner


def test_command_and_group_aliases_dispatch_and_canonical_info_name():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["co", "chk"])
    @click.argument("branch")
    @click.pass_context
    def checkout(ctx, branch):
        click.echo(f"{ctx.info_name}:{ctx.parent.invoked_subcommand}:{branch}")

    @cli.group(aliases=["cfg"])
    @click.pass_context
    def config(ctx):
        pass

    @config.command(aliases=["ls"])
    @click.pass_context
    def list_items(ctx):
        click.echo(f"{ctx.parent.info_name}/{ctx.info_name}")

    assert cli.get_aliases("checkout") == ("co", "chk")
    assert cli.get_aliases("config") == ("cfg",)
    assert cli.get_aliases("unknown") == ()

    runner = CliRunner()
    assert runner.invoke(cli, ["co", "main"]).output.strip() == "checkout:checkout:main"
    assert runner.invoke(cli, ["chk", "dev"]).output.strip() == "checkout:checkout:dev"
    assert runner.invoke(cli, ["cfg", "ls"]).output.strip() == "config/list-items"


def test_list_commands_canonical_and_help_formatting():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["ls", "dir"])
    def list_files():
        """List workspace files."""

    @cli.command()
    def status():
        """Show status."""

    ctx = click.Context(cli)
    assert cli.list_commands(ctx) == ["list-files", "status"]

    help_text = CliRunner().invoke(cli, ["--help"]).output
    assert "list-files (ls, dir)" in help_text
    assert "List workspace files." in help_text
    assert "\n  ls " not in help_text


def test_add_command_aliases_and_chained_group():
    @click.group(chain=True)
    def cli():
        pass

    @click.command()
    def build():
        click.echo("build")

    @click.command()
    def test():
        click.echo("test")

    cli.add_command(build, aliases=["b"])
    cli.add_command(test, aliases=["t"])

    res = CliRunner().invoke(cli, ["b", "t"])
    assert res.exit_code == 0
    assert res.output.splitlines() == ["build", "test"]


def test_alias_validation_and_collision_errors():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["rm"])
    def remove():
        pass

    @cli.command()
    def info():
        pass

    for bad_aliases in [
        [""],
        ["  "],
        [" pad "],
        ["dup", "dup"],
        ["sample"],
        ["info"],
        ["rm"],
    ]:
        with pytest.raises(ValueError):
            @click.command()
            def sample():
                pass

            cli.add_command(sample, aliases=bad_aliases)

    with pytest.raises(ValueError):
        @click.command(name="rm")
        def conflicting_canonical():
            pass

        cli.add_command(conflicting_canonical)
