import json
import pytest

import click
from click import format_json_schema


def test_exports_and_type_error():
    assert click.format_json_schema is format_json_schema
    with pytest.raises(TypeError):
        format_json_schema("not-a-command")  # type: ignore[arg-type]


def test_basic_scalar_and_range_and_choice_types():
    @click.command(name="deploy", help="Deploy a service.")
    @click.option("--name", type=str, required=True, help="Service name.", envvar="SVC_NAME")
    @click.option("--replicas", type=click.IntRange(1, 10, max_open=True), default=2)
    @click.option("--ratio", type=click.FloatRange(0.0, 1.0, min_open=True))
    @click.option("--env", type=click.Choice(["dev", "prod"]), default="dev")
    @click.option("--dry-run", is_flag=True, default=False)
    @click.option("--request-id", type=click.UUID)
    @click.option("--at", type=click.DateTime())
    @click.argument("artifact", type=click.Path())
    def deploy(name, replicas, ratio, env, dry_run, request_id, at, artifact):
        pass

    schema = deploy.to_json_schema()
    assert schema == format_json_schema(deploy)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["title"] == "deploy"
    assert schema["description"] == "Deploy a service."
    assert schema["type"] == "object"
    assert schema["required"] == ["name", "artifact"]

    props = schema["properties"]
    assert "_click_default_help" not in props
    assert props["name"]["type"] == "string"
    assert props["name"]["x-click-kind"] == "option"
    assert props["name"]["x-click-opts"] == ["--name"]
    assert props["name"]["x-click-envvar"] == "SVC_NAME"
    assert props["name"]["description"] == "Service name."

    assert props["replicas"] == {
        "type": "integer",
        "minimum": 1,
        "exclusiveMaximum": 10,
        "default": 2,
        "x-click-kind": "option",
        "x-click-opts": ["--replicas"],
    }
    assert props["ratio"]["type"] == "number"
    assert props["ratio"]["exclusiveMinimum"] == 0.0
    assert props["ratio"]["maximum"] == 1.0
    assert props["env"]["enum"] == ["dev", "prod"]
    assert props["dry_run"]["type"] == "boolean"
    assert props["request_id"]["format"] == "uuid"
    assert props["at"]["format"] == "date-time"
    assert props["artifact"]["x-click-kind"] == "argument"

    json.dumps(schema)


def test_tuple_multiple_and_nargs_arrays_and_callable_default():
    @click.command(name="batch")
    @click.option("--coord", type=click.Tuple([float, float]))
    @click.option("--tag", multiple=True, default=("a", "b"))
    @click.option("--pair", nargs=2, type=int)
    @click.option("--token", default=lambda: "dynamic")
    def batch(coord, tag, pair, token):
        pass

    props = batch.to_json_schema()["properties"]
    assert props["coord"]["type"] == "array"
    assert props["coord"]["prefixItems"] == [{"type": "number"}, {"type": "number"}]
    assert props["coord"]["minItems"] == 2
    assert props["coord"]["maxItems"] == 2

    assert props["tag"]["type"] == "array"
    assert props["tag"]["items"] == {"type": "string"}
    assert props["tag"]["default"] == ["a", "b"]

    assert props["pair"] == {
        "type": "array",
        "items": {"type": "integer"},
        "minItems": 2,
        "maxItems": 2,
        "x-click-kind": "option",
        "x-click-opts": ["--pair"],
    }
    assert "default" not in props["token"]


def test_hidden_filtering_and_group_subcommands():
    @click.group(name="root")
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

    default_schema = root.to_json_schema()
    assert list(default_schema["x-click-subcommands"].keys()) == ["visible"]
    assert "secret" not in default_schema["x-click-subcommands"]["visible"]["properties"]
    assert "shown" in default_schema["x-click-subcommands"]["visible"]["properties"]

    full_schema = root.to_json_schema(include_hidden=True)
    assert sorted(full_schema["x-click-subcommands"].keys()) == ["internal", "visible"]
    assert "secret" in full_schema["x-click-subcommands"]["visible"]["properties"]
