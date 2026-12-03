import pytest

import click
from click.testing import CliRunner


def _make_cli():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["co", "chk"])
    @click.argument("branch")
    def checkout(branch):
        click.echo(f"checkout:{branch}")

    @cli.command()
    def status():
        click.echo("status")

    return cli


def test_command_decorator_aliases_dispatch():
    cli = _make_cli()
    runner = CliRunner()
    assert runner.invoke(cli, ["checkout", "main"]).output.strip() == "checkout:main"
    assert runner.invoke(cli, ["co", "main"]).output.strip() == "checkout:main"
    assert runner.invoke(cli, ["chk", "dev"]).output.strip() == "checkout:dev"
    assert runner.invoke(cli, ["status"]).output.strip() == "status"


def test_get_aliases_registration_order_and_unknown():
    cli = _make_cli()
    assert cli.get_aliases("checkout") == ("co", "chk")
    assert isinstance(cli.get_aliases("checkout"), tuple)
    assert cli.get_aliases("status") == ()
    assert cli.get_aliases("unknown") == ()
    assert cli.get_aliases("co") == ()


def test_group_decorator_aliases_nested_dispatch():
    @click.group()
    def cli():
        pass

    @cli.group(aliases=["cfg"])
    def config():
        pass

    @config.command(aliases=["ls"])
    @click.pass_context
    def list_items(ctx):
        click.echo(f"{ctx.parent.info_name}/{ctx.info_name}")

    assert isinstance(cli.get_command(click.Context(cli), "cfg"), click.Group)
    assert cli.get_aliases("config") == ("cfg",)
    runner = CliRunner()
    assert runner.invoke(cli, ["cfg", "ls"]).output.strip() == "config/list-items"
    assert runner.invoke(cli, ["config", "list-items"]).output.strip() == "config/list-items"


def test_add_command_with_aliases_and_explicit_name():
    @click.group()
    def cli():
        pass

    @click.command()
    def remove():
        click.echo("removed")

    @click.command()
    def list_files():
        click.echo("listed")

    cli.add_command(remove, aliases=["rm", "del"])
    cli.add_command(list_files, name="lsf", aliases=["lf"])

    assert cli.get_aliases("remove") == ("rm", "del")
    assert cli.get_aliases("lsf") == ("lf",)
    runner = CliRunner()
    assert runner.invoke(cli, ["del"]).output.strip() == "removed"
    assert runner.invoke(cli, ["lf"]).output.strip() == "listed"
    assert runner.invoke(cli, ["lsf"]).output.strip() == "listed"


def test_get_command_resolves_alias_and_canonical():
    cli = _make_cli()
    ctx = click.Context(cli)
    checkout = cli.get_command(ctx, "checkout")
    assert checkout is not None
    assert cli.get_command(ctx, "co") is checkout
    assert cli.get_command(ctx, "chk") is checkout
    assert cli.get_command(ctx, "nope") is None


def test_resolve_command_returns_canonical_name():
    cli = _make_cli()
    ctx = click.Context(cli)
    name, cmd, rest = cli.resolve_command(ctx, ["co", "feature", "--x"])
    assert name == "checkout"
    assert cmd is cli.get_command(ctx, "checkout")
    assert rest == ["feature", "--x"]


def test_info_name_and_invoked_subcommand_are_canonical():
    @click.group()
    @click.pass_context
    def cli(ctx):
        click.echo(f"parent-sees:{ctx.invoked_subcommand}")

    @cli.command(aliases=["co"])
    @click.pass_context
    def checkout(ctx):
        click.echo(f"child:{ctx.info_name}:{ctx.command_path}")

    result = CliRunner().invoke(cli, ["co"], prog_name="git")
    assert result.exit_code == 0
    assert result.output.splitlines() == ["parent-sees:checkout", "child:checkout:git checkout"]


def test_list_commands_returns_canonical_names_only():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["ls", "dir"])
    def list_files():
        pass

    @cli.command(aliases=["st"])
    def status():
        pass

    assert cli.list_commands(click.Context(cli)) == ["list-files", "status"]


def test_help_lists_aliases_next_to_canonical_name():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["ls", "dir"])
    def list_files():
        """List workspace files."""

    @cli.command()
    def status():
        """Show status."""

    help_text = CliRunner().invoke(cli, ["--help"]).output
    assert "list-files (ls, dir)" in help_text
    assert "List workspace files." in help_text
    assert "\n  ls " not in help_text
    assert "\n  dir " not in help_text
    status_line = next(line for line in help_text.splitlines() if "Show status." in line)
    assert status_line.split()[0] == "status"


def test_help_columns_align_using_full_alias_label():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["ls", "dir"])
    def list_files():
        """List workspace files."""

    @cli.command()
    def st():
        """Show status."""

    help_text = CliRunner().invoke(cli, ["--help"]).output
    lines = help_text.splitlines()
    list_line = next(line for line in lines if "List workspace files." in line)
    st_line = next(line for line in lines if "Show status." in line)
    assert list_line.index("List workspace files.") == st_line.index("Show status.")
    assert list_line.index("List workspace files.") > list_line.index("(ls, dir)")


def test_chained_group_dispatches_aliases():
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

    res = CliRunner().invoke(cli, ["b", "t", "build"])
    assert res.exit_code == 0
    assert res.output.splitlines() == ["build", "test", "build"]


def test_token_normalize_func_applies_to_aliases():
    @click.group(context_settings={"token_normalize_func": str.lower})
    def cli():
        pass

    @cli.command(aliases=["co"])
    @click.pass_context
    def checkout(ctx):
        click.echo(ctx.info_name)

    runner = CliRunner()
    assert runner.invoke(cli, ["CO"]).output.strip() == "checkout"
    assert runner.invoke(cli, ["Co"]).output.strip() == "checkout"


def test_rejects_blank_or_padded_aliases():
    @click.group()
    def cli():
        pass

    for bad_aliases in [[""], ["  "], [" pad"], ["pad "], [" pad "]]:
        with pytest.raises(ValueError):
            cli.add_command(click.Command("sample"), aliases=bad_aliases)


def test_rejects_duplicate_and_self_aliases():
    @click.group()
    def cli():
        pass

    with pytest.raises(ValueError):
        cli.add_command(click.Command("sample"), aliases=["dup", "dup"])
    with pytest.raises(ValueError):
        cli.add_command(click.Command("sample"), aliases=["sample"])
    with pytest.raises(ValueError):
        cli.add_command(click.Command("sample"), name="renamed", aliases=["renamed"])


def test_rejects_alias_collisions_with_existing_commands_and_aliases():
    @click.group()
    def cli():
        pass

    @cli.command(aliases=["rm"])
    def remove():
        pass

    @cli.command()
    def info():
        pass

    with pytest.raises(ValueError):
        cli.add_command(click.Command("sample"), aliases=["info"])
    with pytest.raises(ValueError):
        cli.add_command(click.Command("other"), aliases=["rm"])
    with pytest.raises(ValueError):
        cli.add_command(click.Command("rm"))
    assert cli.get_aliases("remove") == ("rm",)
