"""Non-shipping SDK entry point for the display cards and stored form responses."""
from datetime import datetime, timezone
from typing import Annotated, Any

from hermes_sdk import Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field, WithJsonSchema, create_model

from .card_names import TOOLSET
from .display_cards import display_handler, display_schemas, response_handler, response_schema
from .store import BighelpStore


def _inputs(schema):
    # The shared renderer validates component-specific unions, time, size and
    # provenance. Preserve the schema used for model discovery, including the
    # distinction between an omitted optional key and one passed explicitly.
    parameters = schema["parameters"]
    types = {"string": str, "integer": int, "array": list[Any], "object": dict[str, Any]}
    fields = {}
    for name, spec in parameters["properties"].items():
        field = "schema_name" if name == "schema" else name
        kind = types[spec["type"]]
        if name in parameters.get("required", ()):
            info = Field(alias=name)
        else:
            kind = kind | None
            info = Field(alias=name, default_factory=lambda: None)
        fields[field] = (Annotated[kind, WithJsonSchema(spec)], info)
    return create_model(schema["name"] + "_inputs", __base__=ToolParams, **fields)


def _now():
    return datetime.now(timezone.utc)


def _declare(group, schema, clock, request_id_factory):
    name = schema["name"]
    inputs = _inputs(schema)

    def call(ctx: ToolCall, args: inputs):
        values = args.model_dump(by_alias=True, exclude_unset=True)
        store = None
        if name in {"bighelp_render_form", "bighelp_await_form_response"}:
            if not ctx.session_id:
                return ToolError("A chat is required.")
            path = ctx.services.data_dir / "loopdy.sqlite3"
            policy = ctx.services.policy
            if policy.check_read(path) is not None or policy.check_write(path) is not None:
                return ToolError("Form storage unavailable.")
            store = BighelpStore(path)
        owner = ctx.services.profile
        if name == "bighelp_await_form_response":
            handler = response_handler(store=store, profile=owner, now=clock)
        else:
            handler = display_handler(name, store=store, profile=owner, now=clock,
                                      request_id_factory=request_id_factory)
        return handler(values, session_id=ctx.session_id)

    call.__name__ = name
    call.__doc__ = schema["description"]
    group.tool(call, toolset=TOOLSET)


def cards(clock=_now, request_id_factory=None):
    group = Plugin()
    for schema in (*display_schemas(), response_schema()):
        _declare(group, schema, clock, request_id_factory)
    return group


plugin = Plugin()
plugin.include(cards())
