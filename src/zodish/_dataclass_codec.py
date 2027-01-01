"""Build native graphs for standard and validated dataclass codecs."""

from __future__ import annotations

import annotationlib
import builtins
import dataclasses
import inspect
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ._annotations import _DataclassAnnotation, dataclass_type_hints, infer_dataclass_field
from ._boundary import ObjectLayout
from ._codecs import CodecSchema, _codec_item, _CompoundCodecSchema, _json_output_schema_for
from ._core import (
    _UNSET,
    MISSING,
    Schema,
    _field_wire_names,
)
from ._encoding import dataclass_encoder
from ._errors import (
    Issue,
    ValidationError,
    _prefix_issue,
)
from ._native import NativeSchema
from ._validated_dataclasses import _initvar_annotation, _is_initvar_field, marker_for
from .schemas import (
    ArraySchema,
    DiscriminatedUnionSchema,
    IntersectionSchema,
    KeyedRecordSchema,
    MapSchema,
    ObjectSchema,
    RecordSchema,
    SetSchema,
    TupleSchema,
    UnionSchema,
    instance_of,
    lazy,
    object,
    unknown,
)


def _replace_json_class_ref(
    schema: Schema[Any, Any],
    cls: type[Any],
    replacement: Schema[Any, Any],
) -> Schema[Any, Any]:
    """Replace ``instance_of(cls)`` with a recursive JSON ``$ref`` schema."""
    node = schema._node
    if (
        node.kind == "instance"
        and node.args
        and node.args[0] is cls
    ):
        return replacement
    if isinstance(schema, ArraySchema):
        item = _replace_json_class_ref(schema.item, cls, replacement)
        return schema if item is schema.item else replace(schema, item=item)
    if isinstance(schema, SetSchema):
        item = _replace_json_class_ref(schema.item, cls, replacement)
        return schema if item is schema.item else replace(schema, item=item)
    if isinstance(schema, RecordSchema):
        value = _replace_json_class_ref(
            schema.value_schema, cls, replacement,
        )
        return (
            schema
            if value is schema.value_schema
            else replace(schema, value_schema=value)
        )
    if isinstance(schema, KeyedRecordSchema):
        key = _replace_json_class_ref(schema.key_schema, cls, replacement)
        value = _replace_json_class_ref(
            schema.value_schema, cls, replacement,
        )
        return (
            schema
            if key is schema.key_schema and value is schema.value_schema
            else replace(schema, key_schema=key, value_schema=value)
        )
    if isinstance(schema, MapSchema):
        key = _replace_json_class_ref(schema.key_schema, cls, replacement)
        value = _replace_json_class_ref(
            schema.value_schema, cls, replacement,
        )
        return (
            schema
            if key is schema.key_schema and value is schema.value_schema
            else replace(schema, key_schema=key, value_schema=value)
        )
    if isinstance(schema, TupleSchema):
        items = builtins.tuple(
            _replace_json_class_ref(item, cls, replacement)
            for item in schema.items
        )
        rest = (
            None
            if schema._rest is None
            else _replace_json_class_ref(schema._rest, cls, replacement)
        )
        if all(
            new is old
            for new, old in zip(items, schema.items, strict=True)
        ) and rest is schema._rest:
            return schema
        return replace(schema, items=items, _rest=rest)
    if isinstance(schema, UnionSchema):
        options = builtins.tuple(
            _replace_json_class_ref(option, cls, replacement)
            for option in schema.options
        )
        if all(
            new is old
            for new, old in zip(options, schema.options, strict=True)
        ):
            return schema
        return replace(schema, options=options)
    if isinstance(schema, ObjectSchema):
        shape = {
            key: _replace_json_class_ref(value, cls, replacement)
            for key, value in schema.shape.items()
        }
        catchall = (
            None
            if schema._catchall is None
            else _replace_json_class_ref(
                schema._catchall, cls, replacement,
            )
        )
        if (
            all(
                shape[key] is schema.shape[key]
                for key in shape
            )
            and catchall is schema._catchall
        ):
            return schema
        return replace(schema, shape=shape, _catchall=catchall)
    if isinstance(schema, DiscriminatedUnionSchema):
        option_map = {
            key: _replace_json_class_ref(value, cls, replacement)
            for key, value in schema.options.items()
        }
        if all(
            option_map[key] is schema.options[key]
            for key in option_map
        ):
            return schema
        return replace(schema, options=option_map)
    if isinstance(schema, IntersectionSchema):
        left = _replace_json_class_ref(schema.left, cls, replacement)
        right = _replace_json_class_ref(schema.right, cls, replacement)
        return (
            schema
            if left is schema.left and right is schema.right
            else replace(schema, left=left, right=right)
        )
    if schema._inner is not None:
        inner = _replace_json_class_ref(schema._inner, cls, replacement)
        return schema if inner is schema._inner else replace(schema, _inner=inner)
    return schema


def dataclass_codec[DataclassT](
    cls: type[DataclassT],
    *,
    fields: Mapping[str, Schema[Any, Any]] | None = None,
    _stack: builtins.tuple[type[Any], ...] = (),
) -> CodecSchema[DataclassT, dict[str, Any]]:
    """Build an encoded-dictionary ↔ dataclass codec.

    Missing field schemas are inferred from type annotations. Explicit
    entries override inference, including ``Annotated[T, schema]`` metadata.
    Type aliases with ordinary type parameters and defaults are resolved
    recursively. Plain schemas act as validators; codec field schemas supply
    the encoded and decoded forms. Fields with ``init=False`` are ignored.
    """
    if not isinstance(cls, type) or not dataclasses.is_dataclass(cls):
        raise TypeError("dataclass codec expects a dataclass type")
    if cls in _stack:
        raise TypeError(
            "Recursive dataclass annotations are not supported",
        )
    stack = (*_stack, cls)
    if fields is not None and not isinstance(fields, Mapping):
        raise TypeError("Dataclass fields must be a mapping")
    marker = marker_for(cls)
    fields_by_name: Mapping[str, dataclasses.Field[Any]]
    has_default: Mapping[str, bool]
    if marker is None:
        for base in cls.__mro__[1:]:
            if marker_for(base) is not None:
                raise TypeError(
                    "Dataclass codecs do not support subclasses of "
                    "validated dataclasses",
                )
        init_fields = [item for item in dataclasses.fields(cls) if item.init]
        names = builtins.tuple(item.name for item in init_fields)
        stored_names = names
        initvar_names: builtins.tuple[str, ...] = ()
        non_init_names: builtins.tuple[str, ...] = ()
        fields_by_name = {item.name: item for item in init_fields}
        has_default = {
            name: (
                fields_by_name[name].default is not dataclasses.MISSING
                or fields_by_name[name].default_factory
                is not dataclasses.MISSING
            )
            for name in names
        }
    else:
        names = marker.constructor_names
        stored_names = marker.stored_names
        initvar_names = marker.initvar_names
        non_init_names = marker.non_init_names
        fields_by_name = marker.fields
        has_default = marker.has_default
    expected = builtins.set(names)
    try:
        init_signature = inspect.signature(cls.__init__)
    except (NameError, TypeError):
        init_signature = inspect.signature(
            cls.__init__,
            annotation_format=annotationlib.Format.FORWARDREF,
        )
    parameters = {
        name
        for name, parameter in init_signature.parameters.items()
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    parameters.discard("self")
    unsupported = parameters - expected
    if unsupported:
        raise TypeError(
            "Unsupported dataclass init parameters: "
            + ", ".join(sorted(unsupported))
        )
    missing_parameters = expected - parameters
    if missing_parameters:
        raise TypeError(
            "Unsupported dataclass init fields: "
            + ", ".join(sorted(missing_parameters))
        )

    overrides = {} if fields is None else dict(fields)
    provided = builtins.set(overrides)
    unknown_fields = provided - expected
    if unknown_fields:
        raise ValueError(
            "Unknown dataclass field schemas: "
            + ", ".join(sorted(builtins.map(repr, unknown_fields)))
        )
    missing = expected - provided
    hints = (
        (
            dict(marker.hints)
            if marker is not None
            else dataclass_type_hints(cls)
        )
        if missing
        else {}
    )

    recursion_holder: dict[str, Schema[Any, Any]] = {}
    json_holder: dict[str, Any] = {}
    lazy_output: Schema[Any, Any] | None = None
    recursive_codec: CodecSchema[Any, Any] | None = None

    def infer_schemas(
        recursive_schema: CodecSchema[Any, Any] | None,
    ) -> dict[str, Schema[Any, Any]]:
        result: dict[str, Schema[Any, Any]] = {}
        for name in names:
            if name in overrides:
                schema = overrides[name]
            else:
                annotation = hints.get(name, _UNSET)
                if annotation is _UNSET:
                    raise TypeError(
                        f"Cannot infer a schema for field {name!r}",
                    )
                if _is_initvar_field(fields_by_name[name]):
                    annotation = _initvar_annotation(annotation, name)
                context = (
                    _DataclassAnnotation(
                        annotation, bindings=marker.type_bindings,
                    )
                    if marker is not None
                    else None
                )
                schema = infer_dataclass_field(
                    annotation,
                    name,
                    stack=stack,
                    context=context,
                    self_codec=recursive_schema,
                    self_type=cls if recursive_schema is not None else None,
                )
            if not isinstance(schema, Schema):
                raise TypeError(f"Field {name!r} must be a schema")
            if (
                schema._node.kind == "wire"
                and isinstance(schema._inner, CodecSchema)
            ):
                # Retain conversion capabilities as well as the input
                # name when the terminal field marker wraps a codec.
                inner = schema._inner
                input_names = _field_wire_names(schema._node)
                if input_names is None:
                    raise TypeError("Invalid wire names on codec field")
                schema = replace(
                    inner,
                    _node=schema._node,
                    _input_schema=inner.input_schema.wire_names(input_names),
                    _inner=inner,
                )
            result[name] = schema
        return result

    if marker is not None and marker.recursive:
        json_id = f"{cls.__module__}.{cls.__qualname__}"
        lazy_input = lazy(
            lambda: json_holder["input_schema"],
        ).meta({"id": json_id})
        lazy_output = lazy(
            lambda: json_holder["output_json_schema"],
        ).meta({"id": json_id})
        output_placeholder = instance_of(cls)
        recursive_codec = _CompoundCodecSchema[Any, Any](
            lazy(lambda: recursion_holder["decode"])._node,
            _encode_node=lazy(lambda: recursion_holder["encode"])._node,
            _input_schema=lazy_input,
            _output_schema=output_placeholder,
            _json_output_schema=lazy_output,
            _inner=output_placeholder,
        )
    schemas_by_name = infer_schemas(recursive_codec)

    def input_field_schema(name: str) -> Schema[Any, Any]:
        schema = schemas_by_name[name]
        base = (
            schema.input_schema
            if isinstance(schema, CodecSchema)
            else schema
        )
        if has_default[name]:
            return base.nonoptional().optional()
        if base._node.kind == "optional":
            raise ValueError(
                f"Field {name!r} accepts missing input but the dataclass "
                "field has no default"
            )
        # Native validated dataclasses resolve omissions from dataclass
        # defaults only. Plain dataclasses also honor schema defaults.
        return base.nonoptional() if marker is not None else base

    input_schemas: dict[str, Schema[Any, Any]] = {
        name: input_field_schema(name) for name in names
    }
    input_schema = object(input_schemas)
    layout = ObjectLayout(*input_schema._node.args)
    encoded_names = dict(zip(names, layout.input_keys, strict=True))
    encoded_aliases = dict(zip(names, layout.input_aliases, strict=True))
    output_schema: Schema[DataclassT, Any] = instance_of(cls)
    output_shape = {}
    for name in stored_names:
        field_output = _json_output_schema_for(schemas_by_name[name])
        if recursive_codec is not None and lazy_output is not None:
            field_output = _replace_json_class_ref(
                field_output, cls, lazy_output,
            )
        output_shape[name] = (
            field_output.nonoptional()
            if has_default[name]
            else field_output
        )
    output_json_schema = object(output_shape)

    if marker is not None:
        placeholder = unknown()._node
        decode_children: list[NativeSchema] = []
        field_flags: list[int] = []
        field_default_values: list[Any] = []
        field_default_factories: list[Any] = []
        input_names: list[str] = []
        input_aliases: list[builtins.tuple[str, ...]] = []
        for name in names:
            schema = schemas_by_name[name]
            supplied = (
                schema._node
                if isinstance(schema, CodecSchema)
                else input_schemas[name]._node
            )
            input_names.append(encoded_names[name])
            input_aliases.append(encoded_aliases[name])
            guard = marker.annotation_guards[name]
            if guard is not None and (
                name in overrides or marker.guards[name] is not None
            ):
                supplied = NativeSchema(
                    "output_guard",
                    (supplied, guard._node.children[1]),
                    guard._node.args,
                )
            decode_children.append(supplied)
            decode_children.append(
                marker.construction_schemas[name]._node
                if has_default[name]
                else placeholder
            )
            field_flags.append(
                (1 | 4 if has_default[name] else 0)
                | (2 if name in initvar_names else 0)
            )
            field = fields_by_name[name]
            field_default_values.append(
                MISSING
                if field.default is dataclasses.MISSING
                else field.default
            )
            field_default_factories.append(
                None
                if field.default_factory is dataclasses.MISSING
                else field.default_factory
            )
        non_init_default_values: list[Any] = []
        non_init_default_factories: list[Any] = []
        for name in non_init_names:
            decode_children.append(marker.construction_schemas[name]._node)
            field = fields_by_name[name]
            non_init_default_values.append(
                MISSING
                if field.default is dataclasses.MISSING
                else field.default
            )
            non_init_default_factories.append(
                None
                if field.default_factory is dataclasses.MISSING
                else field.default_factory
            )
        decode_node = NativeSchema(
            "dataclass_decode",
            builtins.tuple(decode_children),
            (
                cls,
                builtins.tuple(names),
                builtins.tuple(field_flags),
                builtins.tuple(field_default_values),
                builtins.tuple(field_default_factories),
                builtins.tuple(non_init_names),
                getattr(cls, "__post_init__", None) is not None,
                builtins.tuple(non_init_default_values),
                builtins.tuple(non_init_default_factories),
                builtins.tuple(input_names),
                builtins.tuple(input_aliases),
            ),
        )
    else:
        # Codec fields are validated and converted by the codec itself, so
        # their shape entries only enforce presence. Plain fields are validated
        # by their normal schemas.
        decode_shape: dict[str, Schema[Any, Any]] = {}
        for name in names:
            if isinstance(schemas_by_name[name], CodecSchema):
                field_placeholder = (
                    unknown().optional() if has_default[name] else unknown()
                )
                decode_shape[name] = (
                    field_placeholder.wire_names(encoded_aliases[name])
                    if encoded_aliases[name] != (name,)
                    else field_placeholder
                )
            else:
                decode_shape[name] = input_schemas[name]
        decode_input_schema = object(decode_shape)

        def decode_value(data: dict[str, Any], context: Any) -> DataclassT:
            issues: list[Issue] = []
            for name in names:
                if name not in data:
                    if not has_default[name]:
                        issues.append(Issue("required", "Required", (name,)))
                    continue
                value = data[name]
                schema = schemas_by_name[name]
                if isinstance(schema, CodecSchema):
                    try:
                        data[name] = schema.parse(value, context=context)
                    except ValidationError as error:
                        issues.extend(
                            _prefix_issue(item, encoded_names[name]) for item in error.issues
                        )
            if issues:
                raise ValidationError(issues)
            return cls(**data)

        async def decode_value_async(data: dict[str, Any], context: Any) -> DataclassT:
            issues: list[Issue] = []
            for name in names:
                if name not in data:
                    if not has_default[name]:
                        issues.append(Issue("required", "Required", (name,)))
                    continue
                value = data[name]
                schema = schemas_by_name[name]
                if isinstance(schema, CodecSchema):
                    try:
                        data[name] = await schema.parse_async(value, context=context)
                    except ValidationError as error:
                        issues.extend(
                            _prefix_issue(item, encoded_names[name]) for item in error.issues
                        )
            if issues:
                raise ValidationError(issues)
            return cls(**data)

        decode_async_needed = any(
            isinstance(schema, CodecSchema) and schema._node.has_async
            for schema in schemas_by_name.values()
        )
        decode_transform = NativeSchema(
            "async_context_transform" if decode_async_needed else "context_transform",
            (decode_input_schema._node,),
            (decode_value_async if decode_async_needed else decode_value,),
        )
        # Field callbacks produce paths relative to this dataclass.
        # Restore the enclosing path once, including nested union issues.
        decode_node = _codec_item(NativeSchema(
            "pipe",
            (decode_transform, output_schema._node),
            (),
        ))

    encode_node = dataclass_encoder(cls, stored_names, schemas_by_name, encoded_names)
    result = _CompoundCodecSchema[DataclassT, dict[str, Any]](
        decode_node,
        _encode_node=encode_node,
        _input_schema=input_schema,
        _output_schema=output_schema,
        _json_output_schema=output_json_schema,
        _inner=output_schema,
    )
    if recursive_codec is not None:
        recursion_holder["decode"] = result
        recursion_holder["encode"] = Schema[Any, Any](encode_node)
        json_holder["input_schema"] = input_schema
        json_holder["output_json_schema"] = output_json_schema
    return result
