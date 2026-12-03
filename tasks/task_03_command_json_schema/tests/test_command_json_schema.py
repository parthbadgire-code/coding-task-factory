import json

import pytest

import click
from click import format_json_schema

DRAFT = "https://json-schema.org/draft/2020-12/schema"


def test_exports_and_method_delegation():
    assert click.format_json_schema is format_json_schema
    assert click.formatting.format_json_schema is format_json_schema

    @click.command(name="tool")
    @click.option("--level", type=int, default=1)
    def tool(level):
        pass

    assert tool.to_json_schema() == format_json_schema(tool)
    assert tool.to_json_schema(include_hidden=True) == format_json_schema(tool, include_hidden=True)


def test_rejects_non_command_with_type_error():
    for bad in ["not-a-command", None, 42, click.Option(["--x"])]:
        with pytest.raises(TypeError):
            format_json_schema(bad)  # type: ignore[arg-type]


def test_top_level_schema_structure_and_required_order():
    @click.command(name="deploy")
    @click.option("--name", required=True)
    @click.option("--region")
    @click.argument("artifact")
    def deploy(name, region, artifact):
        pass

    schema = format_json_schema(deploy)
    assert schema["$schema"] == DRAFT
    assert schema["title"] == "deploy"
    assert schema["type"] == "object"
    assert list(schema["properties"]) == ["name", "region", "artifact"]
    assert schema["required"] == ["name", "artifact"]
    assert "x-click-subcommands" not in schema
    assert format_json_schema(click.Command(None))["title"] == ""


def test_description_is_cleaned_help_and_omitted_without_help():
    @click.command(name="doc")
    def doc():
        """First line.

        Indented details.
        """

    assert format_json_schema(doc)["description"] == "First line.\n\nIndented details."
    assert "description" not in format_json_schema(click.Command("bare"))


def test_synthetic_help_option_excluded():
    @click.command(name="h")
    @click.option("--verbose", is_flag=True)
    def h(verbose):
        pass

    props = format_json_schema(h)["properties"]
    assert list(props) == ["verbose"]
    assert "_click_default_help" not in props
    assert "help" not in props


def test_scalar_param_type_mapping():
    @click.command(name="scalars")
    @click.option("--s", type=str)
    @click.option("--i", type=int)
    @click.option("--f", type=float)
    @click.option("--b", type=bool)
    @click.option("--flag", is_flag=True)
    @click.option("--p", type=click.Path())
    @click.option("--fh", type=click.File())
    def scalars(s, i, f, b, flag, p, fh):
        pass

    props = format_json_schema(scalars)["properties"]
    assert props["s"]["type"] == "string"
    assert props["i"]["type"] == "integer"
    assert props["f"]["type"] == "number"
    assert props["b"]["type"] == "boolean"
    assert props["flag"]["type"] == "boolean"
    assert props["p"]["type"] == "string"
    assert props["fh"]["type"] == "string"
    assert "format" not in props["s"]


def test_uuid_and_datetime_formats():
    @click.command(name="fmt")
    @click.option("--request-id", type=click.UUID)
    @click.option("--at", type=click.DateTime())
    def fmt(request_id, at):
        pass

    props = format_json_schema(fmt)["properties"]
    assert props["request_id"]["type"] == "string"
    assert props["request_id"]["format"] == "uuid"
    assert props["at"]["type"] == "string"
    assert props["at"]["format"] == "date-time"


def test_choice_string_and_mixed_enums():
    @click.command(name="choices")
    @click.option("--env", type=click.Choice(["dev", "prod"]))
    @click.option("--level", type=click.Choice([1, 2, 3]))
    def choices(env, level):
        pass

    props = format_json_schema(choices)["properties"]
    assert props["env"]["type"] == "string"
    assert props["env"]["enum"] == ["dev", "prod"]
    assert props["level"]["enum"] == [1, 2, 3]
    assert "type" not in props["level"]


def test_int_and_float_range_bounds():
    @click.command(name="ranges")
    @click.option("--replicas", type=click.IntRange(1, 10, max_open=True))
    @click.option("--ratio", type=click.FloatRange(0.0, 1.0, min_open=True))
    @click.option("--port", type=click.IntRange(min=1024))
    @click.option("--cap", type=click.FloatRange(max=5.5))
    def ranges(replicas, ratio, port, cap):
        pass

    props = format_json_schema(ranges)["properties"]
    assert props["replicas"]["type"] == "integer"
    assert props["replicas"]["minimum"] == 1
    assert props["replicas"]["exclusiveMaximum"] == 10
    assert "maximum" not in props["replicas"]
    assert props["ratio"]["type"] == "number"
    assert props["ratio"]["exclusiveMinimum"] == 0.0
    assert props["ratio"]["maximum"] == 1.0
    assert props["port"]["minimum"] == 1024
    assert "maximum" not in props["port"] and "exclusiveMaximum" not in props["port"]
    assert props["cap"]["maximum"] == 5.5
    assert "minimum" not in props["cap"] and "exclusiveMinimum" not in props["cap"]


def test_tuple_uses_prefix_items_without_outer_array():
    @click.command(name="geo")
    @click.option("--coord", type=click.Tuple([float, float]))
    @click.option("--entry", type=(str, int), multiple=True)
    def geo(coord, entry):
        pass

    props = format_json_schema(geo)["properties"]
    assert props["coord"]["type"] == "array"
    assert props["coord"]["prefixItems"] == [{"type": "number"}, {"type": "number"}]
    assert props["coord"]["minItems"] == 2
    assert props["coord"]["maxItems"] == 2
    assert "items" not in props["coord"]

    assert props["entry"]["type"] == "array"
    assert props["entry"]["items"]["prefixItems"] == [{"type": "string"}, {"type": "integer"}]


def test_multiple_and_nargs_produce_arrays():
    @click.command(name="batch")
    @click.option("--tag", multiple=True)
    @click.option("--pair", nargs=2, type=int)
    @click.argument("files", nargs=-1)
    def batch(tag, pair, files):
        pass

    props = format_json_schema(batch)["properties"]
    assert props["tag"]["type"] == "array"
    assert props["tag"]["items"] == {"type": "string"}
    assert "minItems" not in props["tag"]
    assert props["pair"]["type"] == "array"
    assert props["pair"]["items"] == {"type": "integer"}
    assert props["pair"]["minItems"] == 2
    assert props["pair"]["maxItems"] == 2
    assert props["files"]["type"] == "array"
    assert props["files"]["items"] == {"type": "string"}
    assert "minItems" not in props["files"]


def test_default_values_included_only_when_json_safe():
    @click.command(name="defaults")
    @click.option("--count", type=int, default=3)
    @click.option("--tag", multiple=True, default=("a", "b"))
    @click.option("--token", default=lambda: "dynamic")
    @click.option("--dry-run", is_flag=True, default=False)
    @click.argument("target")
    def defaults(count, tag, token, dry_run, target):
        pass

    props = format_json_schema(defaults)["properties"]
    assert props["count"]["default"] == 3
    assert props["tag"]["default"] == ["a", "b"]
    assert "default" not in props["token"]
    assert props["dry_run"]["default"] is False
    assert "default" not in props["target"]


def test_click_metadata_extensions():
    @click.command(name="meta")
    @click.option("-n", "--name", help="Service name.", envvar="SVC_NAME")
    @click.option("--token", envvar=["TOKEN", "API_TOKEN"])
    @click.argument("artifact")
    def meta(name, token, artifact):
        pass

    props = format_json_schema(meta)["properties"]
    assert props["name"]["x-click-kind"] == "option"
    assert props["name"]["x-click-opts"] == ["-n", "--name"]
    assert props["name"]["x-click-envvar"] == "SVC_NAME"
    assert props["name"]["description"] == "Service name."
    assert props["token"]["x-click-envvar"] == ["TOKEN", "API_TOKEN"]
    assert "description" not in props["token"]
    assert props["artifact"]["x-click-kind"] == "argument"
    assert props["artifact"]["x-click-opts"] == ["artifact"]
    assert "x-click-envvar" not in props["artifact"]


def test_hidden_options_filtered_unless_include_hidden():
    @click.command(name="h")
    @click.option("--secret", hidden=True)
    @click.option("--shown")
    def h(secret, shown):
        pass

    assert list(format_json_schema(h)["properties"]) == ["shown"]
    assert list(format_json_schema(h, include_hidden=True)["properties"]) == ["secret", "shown"]


def test_group_subcommands_are_recursive_and_respect_hidden():
    @click.group(name="root", help="Root tool.")
    def root():
        pass

    @root.command(name="visible")
    @click.option("--secret", hidden=True)
    @click.option("--shown")
    def visible(secret, shown):
        pass

    @root.command(name="internal", hidden=True)
    def internal():
        pass

    @root.group(name="db")
    def db():
        pass

    @db.command(name="migrate")
    @click.option("--steps", type=int, default=1)
    def migrate(steps):
        pass

    schema = root.to_json_schema()
    subs = schema["x-click-subcommands"]
    assert list(subs) == ["db", "visible"]
    assert subs["visible"]["title"] == "visible"
    assert "secret" not in subs["visible"]["properties"]
    nested = subs["db"]["x-click-subcommands"]["migrate"]
    assert nested["$schema"] == DRAFT
    assert nested["properties"]["steps"]["default"] == 1
    assert "x-click-subcommands" not in nested

    full = root.to_json_schema(include_hidden=True)
    assert list(full["x-click-subcommands"]) == ["db", "internal", "visible"]
    assert "secret" in full["x-click-subcommands"]["visible"]["properties"]


def test_required_params_do_not_trigger_parsing_and_output_is_serializable():
    @click.group(name="cli")
    @click.option("--profile", required=True)
    def cli(profile):
        pass

    @cli.command(name="run")
    @click.argument("job", required=True)
    @click.option("--when", default=lambda: "now")
    def run(job, when):
        pass

    schema = format_json_schema(cli)
    assert schema["required"] == ["profile"]
    assert schema["x-click-subcommands"]["run"]["required"] == ["job"]
    round_trip = json.loads(json.dumps(schema))
    assert round_trip == schema
