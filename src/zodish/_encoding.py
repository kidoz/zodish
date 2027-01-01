"""Compile reverse graphs for schema methods, compound codecs and dataclasses."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from ._boundary import ObjectLayout
from ._codecs import CodecSchema, _codec_item
from ._core import Schema
from ._native import NativeSchema
from .schemas import (
    _CONSTRAINT_KINDS,
    ArraySchema,
    DiscriminatedUnionSchema,
    IntersectionSchema,
    KeyedRecordSchema,
    MapSchema,
    ObjectSchema,
    RecordSchema,
    SetSchema,
    TupleSchema,
    TypedObjectSchema,
    UnionSchema,
)


_SCALARS = frozenset({
    "string", "number", "integer", "boolean", "unknown", "none",
    "exact_instance", "json", "native_enum", "literal", "enum", "instance",
})
_SCALAR_OPERATIONS = _CONSTRAINT_KINDS | {"trim", "lower", "upper"}
_VALIDATORS = frozenset({
    "refine", "super_refine", "context_refine", "context_super_refine",
    "async_refine", "async_super_refine", "async_context_refine",
    "async_context_super_refine", "overwrite", "async_overwrite",
})


def _irreversible(value: Any) -> Any:
    raise TypeError("Schema has no reversible encoder")


def validator_encoder(schema: Schema[Any, Any]) -> NativeSchema:
    """Plain codec components validate once, even when they have no conversion."""
    try:
        return encode_node_for(schema, phase="component")
    except _NoEncoder:
        # Keep decoding available. Report an unsupported conversion only
        # when this encoder is used, before running its forward callbacks.
        return NativeSchema("preprocess", (schema._node,), (_irreversible,))


def dataclass_encoder(
    cls: type[Any],
    names: Sequence[str],
    fields: Mapping[str, Schema[Any, Any]],
    wire_names: Mapping[str, str],
) -> NativeSchema:
    """Use one field traversal for both standard and validated dataclasses."""
    children = tuple(_codec_item(validator_encoder(fields[name])) for name in names)
    return NativeSchema(
        "dataclass_encode", children,
        (cls, tuple(names), tuple(wire_names[name] for name in names)),
    )


class _NoEncoder(TypeError):
    def __init__(self) -> None:
        super().__init__("Schema has no reversible encoder")


type _Phase = Literal["standalone", "component", "model", "wire"]


def encode_node_for(
    schema: Schema[Any, Any], *, phase: _Phase = "standalone",
) -> NativeSchema:
    """Compile the whole graph. An outer constraint cannot hide a one-way child."""
    def child(item: Schema[Any, Any]) -> NativeSchema:
        return encode_node_for(item, phase=phase)

    node = schema._node
    if isinstance(schema, CodecSchema):
        # A codec owns both validation and conversion. A surrounding model
        # validator needs its decoded value, never a second decode.
        if phase == "model":
            return _codec_model_guard(schema.output_schema._node)
        return schema._encode_node
    if schema._inner is not None and node is schema._inner._node:
        return child(schema._inner)
    if isinstance(schema, (ArraySchema, SetSchema)):
        constraints = []
        while node.kind in _CONSTRAINT_KINDS:
            constraints.append(node)
            node = node.children[0]
        kind = "array"
        if isinstance(schema, SetSchema):
            kind = "set" if phase == "model" else "set_encode"
        result = NativeSchema(kind, (child(schema.item),), ())
        for constraint in reversed(constraints):
            result = NativeSchema(constraint.kind, (result,), constraint.args)
        return result
    if isinstance(schema, (ObjectSchema, TypedObjectSchema)):
        catchall = None if schema._catchall is None else child(schema._catchall)
        layout = ObjectLayout(*node.args).reversed(catchall)
        if phase == "model":
            layout = layout._replace(keys=layout.input_keys)
        return NativeSchema(
            "object", tuple(child(field) for field in schema.shape.values()), layout,
        )
    if isinstance(schema, (KeyedRecordSchema, MapSchema)):
        return NativeSchema("record", (child(schema.value_schema),), (child(schema.key_schema),))
    if isinstance(schema, RecordSchema):
        return NativeSchema("record", (child(schema.value_schema),), (None,))
    if isinstance(schema, TupleSchema):
        rest = None if schema._rest is None else child(schema._rest)
        return NativeSchema("tuple", tuple(child(item) for item in schema.items), (rest,))
    if isinstance(schema, UnionSchema):
        return NativeSchema("union", tuple(child(option) for option in schema.options), ())
    if isinstance(schema, DiscriminatedUnionSchema):
        return NativeSchema(
            "discriminated_union", tuple(child(item) for item in schema.options.values()),
            (schema.key, tuple(schema.options)),
        )
    if isinstance(schema, IntersectionSchema):
        return NativeSchema("intersection", (child(schema.left), child(schema.right)), ())

    if schema._inner is not None:
        if node.kind == "wire":
            return child(schema._inner)
        if node.kind in ("optional", "nullable", "nonoptional", "required_output"):
            return NativeSchema(node.kind, (child(schema._inner),), ())
        # Dataclass fields and identity branches accept ordinary validators
        # on both sides. Standalone encode still rejects these wrappers.
        if phase != "standalone" and node.kind in {
            "default", "default_factory", "async_default_factory",
        }:
            return NativeSchema(node.kind, (child(schema._inner),), node.args)
        if phase != "standalone" and node.kind in _VALIDATORS:
            if phase == "wire":
                return child(schema._inner)
            if phase == "component" and _needs_conversion(schema._inner):
                # Run validators on model keys, sets and decoded children.
                # Only this case needs separate validation and conversion.
                model = encode_node_for(schema, phase="model")
                wire = encode_node_for(schema._inner, phase="wire")
                return NativeSchema("pipe", (model, wire), ())
            return NativeSchema(node.kind, (child(schema._inner),), node.args)

    base = node
    while base.kind in _SCALAR_OPERATIONS:
        base = base.children[0]
    if base.kind in _SCALARS:
        return node
    raise _NoEncoder()


def _needs_conversion(schema: Schema[Any, Any]) -> bool:
    """Scalar checks preserve the representation seen by outer validators."""
    while schema._inner is not None and not isinstance(schema, CodecSchema):
        schema = schema._inner
    return isinstance(schema, (
        CodecSchema, ArraySchema, SetSchema, ObjectSchema, TypedObjectSchema,
        KeyedRecordSchema, MapSchema, RecordSchema, TupleSchema, UnionSchema,
        DiscriminatedUnionSchema, IntersectionSchema,
    ))


def _codec_model_guard(node: NativeSchema) -> NativeSchema:
    """Check decoded types and container shapes without replaying user callbacks.

    Full codec output validation runs once in the wire phase. The model guard
    keeps structure checks strong enough that outer model callbacks never run
    on wrong-shaped union branch values (which would raise TypeError/KeyError).
    """
    memo: dict[int, NativeSchema] = {}
    unknown_node = NativeSchema("unknown", (), ())

    def guard(target: NativeSchema) -> NativeSchema:
        cached = memo.get(id(target))
        if cached is not None:
            return cached
        kind = target.kind
        if kind in _VALIDATORS or kind in (
            "wire", "default", "default_factory", "async_default_factory",
        ):
            result = guard(target.children[0])
        elif kind in ("optional", "nullable", "nonoptional", "required_output"):
            result = NativeSchema(kind, (guard(target.children[0]),), ())
        elif kind == "object":
            layout = ObjectLayout(*target.args)
            catchall = (
                None if layout.catchall is None else guard(layout.catchall)
            )
            guard_layout = ObjectLayout(
                layout.keys,
                layout.policy,
                catchall,
                layout.keys,
                tuple((key,) for key in layout.keys),
            )
            result = NativeSchema(
                "object",
                tuple(guard(child) for child in target.children),
                tuple(guard_layout),
            )
        elif kind in ("array", "set"):
            result = NativeSchema(kind, (guard(target.children[0]),), ())
        elif kind == "tuple":
            rest = target.args[0]
            rest_guard = guard(rest) if isinstance(rest, NativeSchema) else None
            result = NativeSchema(
                "tuple",
                tuple(guard(child) for child in target.children),
                (rest_guard,),
            )
        elif kind == "record":
            result = NativeSchema(
                "record", (guard(target.children[0]),), (None,),
            )
        elif kind == "union":
            result = NativeSchema(
                "union", tuple(guard(child) for child in target.children), (),
            )
        elif kind in _SCALARS:
            result = target
        elif kind in _SCALAR_OPERATIONS:
            result = guard(target.children[0])
        else:
            result = unknown_node
        memo[id(target)] = result
        return result

    return guard(node)
