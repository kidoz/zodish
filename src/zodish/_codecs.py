"""Codec schemas and reverse-graph encoding.

Imported at the end of ``zodish.schemas`` so the public module can re-export
``CodecSchema``, ``codec``, ``codec_async``, and ``codecs`` without a
module-load cycle.
"""

from __future__ import annotations

import builtins
import datetime as _datetime
import decimal as _decimal
import json as _json
import pathlib as _pathlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast, overload

from ._core import (
    MISSING,
    Missing,
    Schema,
    _async_callback,
    _brand_argument,
    _has_async_callback,
    _json_issue,
    _message,
    _sync_callback,
)
from ._errors import (
    ErrorMap,
    Failure,
    Issue,
    Success,
)
from ._native import NativeSchema
from .schemas import (
    _BASE64_PATTERN,
    _BASE64URL_PATTERN,
    _DECIMAL_PATTERN,
    _encode_base64,
    _format_iso_duration,
    _parse_base64,
    _parse_decimal,
    _parse_iso_date,
    _parse_iso_datetime,
    _parse_iso_duration,
    _parse_iso_time,
    _parse_path,
    array,
    bytes,
    date,
    datetime,
    decimal,
    json,
    path,
    record,
    string,
    time,
    timedelta,
    tuple,
    union,
)


@dataclass(frozen=True)
class CodecSchema[Out, In = Out](Schema[Out, In, In]):
    """Bidirectional conversion between an encoded and a decoded schema."""

    _encode_node: NativeSchema = field(repr=False, kw_only=True)
    _input_schema: Schema[In, Any] = field(
        repr=False, kw_only=True, compare=False,
    )
    _output_schema: Schema[Out, Any] = field(
        repr=False, kw_only=True, compare=False,
    )

    def _encoder(self) -> NativeSchema:
        # Codec construction already compiled and validated the reverse graph.
        return self._encode_node

    @property
    def input_schema(self) -> Schema[In, Any]:
        return self._input_schema

    @property
    def output_schema(self) -> Schema[Out, Any]:
        return self._output_schema

    def brand[Brand](
        self, newtype: Callable[[Out], Brand],
    ) -> CodecSchema[Brand, In]:
        _brand_argument(newtype)
        return CodecSchema[Brand, In](
            self._node,
            _encode_node=self._encode_node,
            _input_schema=self._input_schema,
            _output_schema=cast(Schema[Brand, Any], self._output_schema),
            _inner=self,
            _meta=self._meta,
        )

    def decode(
        self, value: In | Missing = MISSING, *, error: ErrorMap | None = None,
    ) -> Out:
        """Decode an encoded value; equivalent to ``parse``."""
        return self.parse(value, error=error)

    def safe_decode(
        self, value: In | Missing = MISSING, *, error: ErrorMap | None = None,
    ) -> Success[Out] | Failure:
        return self.safe_parse(value, error=error)

    async def decode_async(
        self, value: In | Missing = MISSING, *, error: ErrorMap | None = None,
    ) -> Out:
        """Decode, awaiting asynchronous codec and schema callbacks."""
        return await self.parse_async(value, error=error)

    async def safe_decode_async(
        self, value: In | Missing = MISSING, *, error: ErrorMap | None = None,
    ) -> Success[Out] | Failure:
        """Catch validation errors from asynchronous decoding only."""
        return await self.safe_parse_async(value, error=error)

    def optional(self) -> CodecSchema[Out | Missing, In | Missing]:
        output_schema = self.output_schema.optional()
        json_output_schema = _json_output_schema_for(self).optional()
        return _compound_codec_type(self)(
            NativeSchema("optional", (self._node,), ()),
            _encode_node=NativeSchema("optional", (self._encode_node,), ()),
            _input_schema=self.input_schema.optional(),
            _output_schema=output_schema,
            _json_output_schema=json_output_schema,
            _inner=output_schema,
            _meta=self._meta,
        )

    def nonoptional(self) -> CodecSchema[Out, In]:
        output_schema = self.output_schema.nonoptional()
        json_output_schema = _json_output_schema_for(self).nonoptional()
        return _compound_codec_type(self)(
            NativeSchema("nonoptional", (self._node,), ()),
            _encode_node=NativeSchema("nonoptional", (self._encode_node,), ()),
            _input_schema=self.input_schema.nonoptional(),
            _output_schema=output_schema,
            _json_output_schema=json_output_schema,
            _inner=output_schema,
            _meta=self._meta,
        )

    def nullable(self) -> CodecSchema[Out | None, In | None]:
        output_schema = self.output_schema.nullable()
        json_output_schema = _json_output_schema_for(self).nullable()
        return _compound_codec_type(self)(
            NativeSchema("nullable", (self._node,), ()),
            _encode_node=NativeSchema("nullable", (self._encode_node,), ()),
            _input_schema=self.input_schema.nullable(),
            _output_schema=output_schema,
            _json_output_schema=json_output_schema,
            _inner=output_schema,
            _meta=self._meta,
        )

    def nullish(
        self,
    ) -> CodecSchema[Out | Missing | None, In | Missing | None]:
        return self.nullable().optional()

    def record(self) -> CodecSchema[dict[str, Out], dict[str, In]]:
        output_schema = record(self.output_schema)
        json_output_schema = record(_json_output_schema_for(self))
        return _compound_codec_type(self)(
            NativeSchema("record", (_codec_item(self._node),), (None,)),
            _encode_node=NativeSchema(
                "record", (_codec_item(self._encode_node),), (None,),
            ),
            _input_schema=record(self.input_schema),
            _output_schema=output_schema,
            _json_output_schema=json_output_schema,
            _inner=output_schema,
        )


@dataclass(frozen=True)
class AsyncCodecSchema[Out, In = Out](CodecSchema[Out, In]):
    """Codec whose decode and/or encode graph contains async callbacks."""

    _json_output_schema: Schema[Any, Any] = field(
        repr=False, kw_only=True, compare=False,
    )

    def brand[Brand](
        self, newtype: Callable[[Out], Brand],
    ) -> AsyncCodecSchema[Brand, In]:
        _brand_argument(newtype)
        return AsyncCodecSchema[Brand, In](
            self._node,
            _encode_node=self._encode_node,
            _input_schema=self._input_schema,
            _output_schema=cast(Schema[Brand, Any], self._output_schema),
            _json_output_schema=self._json_output_schema,
            _inner=self,
            _meta=self._meta,
        )

    def optional(self) -> AsyncCodecSchema[Out | Missing, In | Missing]:
        return cast(AsyncCodecSchema[Out | Missing, In | Missing], super().optional())

    def nonoptional(self) -> AsyncCodecSchema[Out, In]:
        return cast(AsyncCodecSchema[Out, In], super().nonoptional())

    def nullable(self) -> AsyncCodecSchema[Out | None, In | None]:
        return cast(AsyncCodecSchema[Out | None, In | None], super().nullable())

    def nullish(self) -> AsyncCodecSchema[Out | Missing | None, In | Missing | None]:
        return self.nullable().optional()

    def record(self) -> AsyncCodecSchema[dict[str, Out], dict[str, In]]:
        return cast(AsyncCodecSchema[dict[str, Out], dict[str, In]], super().record())


def _compound_codec_type(
    *children: CodecSchema[Any, Any],
) -> type[_CompoundCodecSchema[Any, Any]] | type[AsyncCodecSchema[Any, Any]]:
    if any(
        _has_async_callback(child._node) or _has_async_callback(child._encode_node)
        for child in children
    ):
        return AsyncCodecSchema
    return _CompoundCodecSchema


def _codec_item(node: NativeSchema) -> NativeSchema:
    return NativeSchema("codec_item", (node,), ())


def _array_codec(
    inner: CodecSchema[Any, Any],
) -> CodecSchema[Any, Any]:
    output_schema = array(inner.output_schema)
    # Collection constructors start with empty metadata.
    return _compound_codec_type(inner)(
        NativeSchema("array", (_codec_item(inner._node),), ()),
        _encode_node=NativeSchema("array", (_codec_item(inner._encode_node),), ()),
        _input_schema=array(inner.input_schema),
        _output_schema=output_schema,
        _json_output_schema=array(_json_output_schema_for(inner)),
        _inner=output_schema,
    )


def _union_codec(options: Sequence[Schema[Any, Any]]) -> CodecSchema[Any, Any]:
    if not options:
        raise ValueError("Union codec requires at least one schema")
    if len(options) == 1:
        option = options[0]
        return option if isinstance(option, CodecSchema) else _identity_codec(option)
    branches = [
        option if isinstance(option, CodecSchema) else _identity_codec(option)
        for option in options
    ]
    output_schema = union(*(branch.output_schema for branch in branches))
    # Composition constructors start with empty metadata; no single branch owns
    # the container's title or description.
    return _compound_codec_type(*branches)(
        NativeSchema(
            "union",
            builtins.tuple(branch._node for branch in branches),
            (),
        ),
        _encode_node=NativeSchema(
            "union",
            builtins.tuple(branch._encode_node for branch in branches),
            (),
        ),
        _input_schema=union(*(branch.input_schema for branch in branches)),
        _output_schema=output_schema,
        _json_output_schema=union(
            *(_json_output_schema_for(branch) for branch in branches)
        ),
        _inner=output_schema,
    )


def _tuple_codec(options: Sequence[Schema[Any, Any]]) -> CodecSchema[Any, Any]:
    branches = [
        option if isinstance(option, CodecSchema) else _identity_codec(option)
        for option in options
    ]
    output_schema = tuple(*(branch.output_schema for branch in branches))
    # Composition constructors start with empty metadata; no single branch owns
    # the container's title or description.
    return _compound_codec_type(*branches)(
        NativeSchema(
            "tuple",
            builtins.tuple(_codec_item(branch._node) for branch in branches),
            (None,),
        ),
        _encode_node=NativeSchema(
            "tuple",
            builtins.tuple(_codec_item(branch._encode_node) for branch in branches),
            (None,),
        ),
        _input_schema=tuple(*(branch.input_schema for branch in branches)),
        _output_schema=output_schema,
        _json_output_schema=tuple(
            *(_json_output_schema_for(branch) for branch in branches)
        ),
        _inner=output_schema,
    )


@dataclass(frozen=True)
class _CompoundCodecSchema[Out, In = Out](CodecSchema[Out, In]):
    _json_output_schema: Schema[Any, Any] = field(
        repr=False, kw_only=True, compare=False,
    )


@dataclass(frozen=True)
class _JsonTextSchema(Schema[str, str]):
    """String schema that validates JSON syntax with path-aware issues."""


def _json_text_input(message: str) -> _JsonTextSchema:
    def check(value: str) -> Issue | None:
        try:
            _json.loads(value)
        except ValueError as error:
            return _json_issue(error, message)
        return None

    return _JsonTextSchema(
        NativeSchema(
            "super_refine",
            (NativeSchema("string", (), ()),),
            (check,),
        ),
    )


def codec[Out, In](
    input_schema: Schema[In, Any],
    output_schema: Schema[Out, Any],
    *,
    decode: Callable[[In], Out],
    encode: Callable[[Out], In],
) -> CodecSchema[Out, In]:
    """Build a bidirectional codec between encoded and decoded schemas.

    ``decode`` maps validated encoded input to decoded output; ``encode`` maps
    validated decoded input back to encoded output. Both directions validate
    their result through the corresponding schema.
    """
    if not isinstance(input_schema, Schema) or not isinstance(output_schema, Schema):
        raise TypeError("Codec input and output must be schemas")
    if not callable(decode):
        raise TypeError("decode must be callable")
    if not callable(encode):
        raise TypeError("encode must be callable")
    decode = _sync_callback(decode, "decode callback")
    encode = _sync_callback(encode, "encode callback")

    decode_node = NativeSchema(
        "pipe",
        (
            NativeSchema("transform", (input_schema._node,), (decode,)),
            output_schema._node,
        ),
        (),
    )
    encode_node = NativeSchema(
        "pipe",
        (
            NativeSchema("transform", (output_schema._node,), (encode,)),
            input_schema._node,
        ),
        (),
    )
    return CodecSchema[Out, In](
        decode_node,
        _encode_node=encode_node,
        _input_schema=input_schema,
        _output_schema=output_schema,
        _inner=output_schema,
    )


def codec_async[Out, In](
    input_schema: Schema[In, Any],
    output_schema: Schema[Out, Any],
    *,
    decode: Callable[[In], Awaitable[Out]],
    encode: Callable[[Out], Awaitable[In]],
) -> AsyncCodecSchema[Out, In]:
    """Build a bidirectional codec with asynchronous callbacks."""
    if not isinstance(input_schema, Schema) or not isinstance(output_schema, Schema):
        raise TypeError("Codec input and output must be schemas")
    decode = _async_callback(decode, "decode_async callback")
    encode = _async_callback(encode, "encode_async callback")

    decode_node = NativeSchema(
        "pipe",
        (
            NativeSchema("async_transform", (input_schema._node,), (decode,)),
            output_schema._node,
        ),
        (),
    )
    encode_node = NativeSchema(
        "pipe",
        (
            NativeSchema("async_transform", (output_schema._node,), (encode,)),
            input_schema._node,
        ),
        (),
    )
    return AsyncCodecSchema[Out, In](
        decode_node,
        _encode_node=encode_node,
        _input_schema=input_schema,
        _output_schema=output_schema,
        _json_output_schema=output_schema,
        _inner=output_schema,
    )


def _json_output_schema_for(schema: Schema[Any, Any]) -> Schema[Any, Any]:
    if isinstance(schema, AsyncCodecSchema):
        return schema._json_output_schema
    if isinstance(schema, _CompoundCodecSchema):
        return schema._json_output_schema
    if isinstance(schema, CodecSchema):
        return schema.output_schema
    return schema


def _identity_codec(schema: Schema[Any, Any]) -> CodecSchema[Any, Any]:
    from ._encoding import validator_encoder

    # Plain branches already validate on the way in. Running the forward
    # schema again would read wire aliases from the decoded value.
    return CodecSchema(
        schema._node,
        _encode_node=validator_encoder(schema),
        _input_schema=schema,
        _output_schema=schema,
        _inner=schema,
    )


_decimal_output = decimal
_path_output = path


class _Codecs:
    @staticmethod
    def iso_date(
        *, message: str = "Invalid date",
    ) -> CodecSchema[_datetime.date, str]:
        validated = _message(message, "Invalid date")
        return codec(
            string().date(message=validated),
            date(),
            decode=lambda value: _parse_iso_date(value, validated),
            encode=lambda value: value.isoformat(),
        )

    @staticmethod
    def iso_time(
        *, message: str = "Invalid time",
    ) -> CodecSchema[_datetime.time, str]:
        validated = _message(message, "Invalid time")
        return codec(
            string().time(message=validated),
            time(),
            decode=lambda value: _parse_iso_time(value, validated),
            encode=lambda value: value.isoformat(),
        )

    @staticmethod
    def iso_datetime(
        *, message: str = "Invalid datetime",
    ) -> CodecSchema[_datetime.datetime, str]:
        validated = _message(message, "Invalid datetime")
        return codec(
            string().datetime(message=validated),
            datetime(),
            decode=lambda value: _parse_iso_datetime(value, validated),
            encode=lambda value: value.isoformat(),
        )

    @staticmethod
    def iso_duration(
        *, message: str = "Invalid duration",
    ) -> CodecSchema[_datetime.timedelta, str]:
        validated = _message(message, "Invalid duration")
        return codec(
            string().duration(message=validated),
            timedelta(),
            decode=lambda value: _parse_iso_duration(value, validated),
            encode=_format_iso_duration,
        )

    @staticmethod
    def decimal(
        *, message: str = "Invalid decimal string",
    ) -> CodecSchema[_decimal.Decimal, str]:
        validated = _message(message, "Invalid decimal string")
        return codec(
            string()._regex(_DECIMAL_PATTERN, validated, "decimal"),
            _decimal_output(),
            decode=lambda value: _parse_decimal(value, validated),
            encode=lambda value: str(value),
        )

    @staticmethod
    def json_text(*, message: str = "Invalid JSON") -> CodecSchema[Any, str]:
        validated = _message(message, "Invalid JSON")
        return codec(
            _json_text_input(validated),
            json(),
            decode=lambda value: _json.loads(value),
            encode=lambda value: _json.dumps(value),
        )

    @staticmethod
    def path() -> CodecSchema[_pathlib.PurePath, str]:
        return codec(
            string(),
            _path_output(),
            decode=_parse_path,
            encode=lambda value: str(value),
        )

    @staticmethod
    def bytes_base64(
        *,
        urlsafe: bool = False,
        message: str = "Invalid base64 string",
    ) -> CodecSchema[builtins.bytes, str]:
        if not isinstance(urlsafe, bool):
            raise TypeError("urlsafe must be a boolean")
        validated = _message(message, "Invalid base64 string")
        pattern = _BASE64URL_PATTERN if urlsafe else _BASE64_PATTERN
        format_name = "base64url" if urlsafe else "base64"
        return codec(
            string()._regex(pattern, validated, format_name),
            bytes(),
            decode=lambda value: _parse_base64(value, urlsafe, validated),
            encode=lambda value: _encode_base64(value, urlsafe),
        )

    @staticmethod
    def array[Out, In](
        codec: CodecSchema[Out, In],
    ) -> CodecSchema[list[Out], list[In]]:
        if not isinstance(codec, CodecSchema):
            raise TypeError("array expects a codec")
        result = _array_codec(codec)
        return cast(CodecSchema[list[Out], list[In]], result)

    @staticmethod
    @overload
    def union[A, IA](
        first: Schema[A, IA],
        /,
    ) -> CodecSchema[A, IA]: ...

    @staticmethod
    @overload
    def union[A, B, IA, IB](
        first: Schema[A, IA],
        second: Schema[B, IB],
        /,
    ) -> CodecSchema[A | B, IA | IB]: ...

    @staticmethod
    @overload
    def union[A, B, C, IA, IB, IC](
        first: Schema[A, IA],
        second: Schema[B, IB],
        third: Schema[C, IC],
        /,
    ) -> CodecSchema[A | B | C, IA | IB | IC]: ...

    @staticmethod
    @overload
    def union[A, B, C, D, IA, IB, IC, ID](
        first: Schema[A, IA],
        second: Schema[B, IB],
        third: Schema[C, IC],
        fourth: Schema[D, ID],
        /,
    ) -> CodecSchema[A | B | C | D, IA | IB | IC | ID]: ...

    @staticmethod
    @overload
    def union(*options: Schema[Any, Any]) -> CodecSchema[Any, Any]: ...

    @staticmethod
    def union(
        *options: Schema[Any, Any],
    ) -> CodecSchema[Any, Any]:
        if not all(isinstance(item, Schema) for item in options):
            raise TypeError("union expects schemas")
        return _union_codec(options)

    @staticmethod
    @overload
    def tuple[A, IA](
        first: Schema[A, IA],
        /,
    ) -> CodecSchema[builtins.tuple[A], builtins.tuple[IA]]: ...

    @staticmethod
    @overload
    def tuple[A, B, IA, IB](
        first: Schema[A, IA],
        second: Schema[B, IB],
        /,
    ) -> CodecSchema[builtins.tuple[A, B], builtins.tuple[IA, IB]]: ...

    @staticmethod
    @overload
    def tuple[A, B, C, IA, IB, IC](
        first: Schema[A, IA],
        second: Schema[B, IB],
        third: Schema[C, IC],
        /,
    ) -> CodecSchema[builtins.tuple[A, B, C], builtins.tuple[IA, IB, IC]]: ...

    @staticmethod
    @overload
    def tuple[A, B, C, D, IA, IB, IC, ID](
        first: Schema[A, IA],
        second: Schema[B, IB],
        third: Schema[C, IC],
        fourth: Schema[D, ID],
        /,
    ) -> CodecSchema[builtins.tuple[A, B, C, D], builtins.tuple[IA, IB, IC, ID]]: ...

    @staticmethod
    @overload
    def tuple(*options: Schema[Any, Any]) -> CodecSchema[Any, Any]: ...

    @staticmethod
    def tuple(
        *options: Schema[Any, Any],
    ) -> CodecSchema[Any, Any]:
        if not all(isinstance(item, Schema) for item in options):
            raise TypeError("tuple expects schemas")
        return _tuple_codec(options)

    @staticmethod
    def dataclass[DataclassT](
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
        from ._dataclass_codec import dataclass_codec

        return dataclass_codec(cls, fields=fields, _stack=_stack)
