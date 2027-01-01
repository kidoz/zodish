"""Async codec and dataclass composition tests."""

import asyncio
import dataclasses
import unittest
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from zodish import MISSING, Failure, Issue, ValidationError, z


class AsyncCodecTests(unittest.IsolatedAsyncioTestCase):
    async def test_plain_dataclass_resolves_lazy_async_field_once(self):
        calls = []

        async def positive(value):
            calls.append(value)
            return int(value) > 0

        field = z.codec(
            z.lazy(lambda: z.string().refine_async(positive)),
            z.integer(), decode=int, encode=str,
        )

        @dataclass
        class Entry:
            count: int

        codec = z.codecs.dataclass(Entry, fields={"count": field.wire("n")})
        self.assertEqual(await codec.parse_async({"n": "5"}), Entry(5))
        result = await z.array(codec).safe_parse_async([{"n": "0"}])
        self.assertEqual(result.error.issues[0].path, (0, "n"))
        self.assertEqual(calls, ["5", "0"])

    async def test_refine_async_sees_model_keys_when_encoding(self):
        calls = []

        async def accept(person):
            calls.append(person["name"])
            return True

        person = z.object({"name": z.string().wire("fullName")}).refine_async(accept)
        schema = z.codecs.tuple(person)
        raw = ({"fullName": "Ada"},)
        self.assertEqual(await schema.encode_async(await schema.parse_async(raw)), raw)
        self.assertEqual(calls, ["Ada", "Ada"])

    async def test_annotated_object_field_round_trip(self):
        profile_schema = z.object({"first_name": z.string().optional().wire("firstName")})
        raw = {"profile": {"firstName": "Ada"}}
        for decorator in (dataclass, z.dataclass):
            with self.subTest(decorator=decorator):
                @decorator
                class Customer:
                    profile: Annotated[dict, profile_schema]

                codec = z.codecs.dataclass(Customer)
                value = codec.parse(raw)
                self.assertEqual(value.profile, {"first_name": "Ada"})
                self.assertEqual(codec.encode(value), raw)
                self.assertEqual(await codec.encode_async(await codec.parse_async(raw)), raw)

    async def test_nested_alias_encoding_and_codec_paths(self):
        calls = []

        async def convert(value):
            await asyncio.sleep(0)
            calls.append(value)
            return value

        inner = z.codec_async(z.string(), z.string(), decode=convert, encode=convert)
        profile = z.object({"first_name": inner.optional().wire("firstName")})
        raw = {"firstName": "Ada"}
        decoded = {"first_name": "Ada"}
        schema = z.codecs.tuple(profile)
        self.assertEqual(await schema.parse_async([raw]), (decoded,))
        self.assertEqual(await schema.encode_async((decoded,)), (raw,))
        self.assertEqual(calls, ["Ada", "Ada"])

        for decorator in (dataclass, z.dataclass):
            with self.subTest(decorator=decorator):
                @decorator
                class Customer:
                    profile: dict

                codec = z.codecs.dataclass(Customer, fields={"profile": profile})
                value = await codec.parse_async({"profile": raw})
                self.assertEqual(value.profile, decoded)
                self.assertEqual(await codec.encode_async(value), {"profile": raw})

        with self.assertRaisesRegex(TypeError, "reversible"):
            await z.coerce.integer().min(1).encode_async(2)

    async def test_plain_dataclass_union_issues_after_suspension(self):
        async def reject(value):
            await asyncio.sleep(0)
            raise ValidationError([Issue("custom", "bad", ("detail",))])

        codec = z.codec_async(z.string(), z.string(), decode=reject, encode=reject)

        @dataclass
        class Row:
            field: Annotated[str, z.codecs.union(codec, z.integer()).wire("wireField")]

        schema = z.array(z.codecs.dataclass(Row))
        for result, key in (
            (await schema.safe_parse_async([{"wireField": "x"}] * 2), "wireField"),
            (await schema.safe_encode_async([Row("x")] * 2), "field"),
        ):
            self.assertIsInstance(result, Failure)
            self.assertEqual(len(result.error.issues), 2)
            for index, issue in enumerate(result.error.issues):
                self.assertEqual(issue.path, (index, key))
                self.assertEqual(issue.branches[0][0].path, (index, key, "detail"))
                self.assertEqual(issue.branches[1][0].path, (index, key))

    async def test_async_codec_decode_and_encode(self):
        decode_calls = []
        encode_calls = []

        async def decode(value):
            decode_calls.append(value)
            await asyncio.sleep(0)
            return int(value)

        async def encode(value):
            encode_calls.append(value)
            await asyncio.sleep(0)
            return str(value)

        codec = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=encode,
        )
        self.assertEqual(await codec.decode_async("3"), 3)
        self.assertEqual(await codec.parse_async("4"), 4)
        self.assertEqual(await codec.encode_async(5), "5")
        self.assertEqual(decode_calls, ["3", "4"])
        self.assertEqual(encode_calls, [5])

        # Input schema failure skips decode; output schema failure is reported.
        self.assertIsInstance(await codec.safe_decode_async(1), Failure)
        self.assertEqual(decode_calls, ["3", "4"])

        async def bad_decode(value):
            return "not an integer"

        bad_output = z.codec_async(
            z.string(), z.integer(), decode=bad_decode, encode=encode,
        )
        output_failure = await bad_output.safe_decode_async("x")
        self.assertIsInstance(output_failure, Failure)
        self.assertEqual(output_failure.error.issues[0].code, "invalid_type")

        async def reject(value):
            raise ValidationError([])

        rejected = z.codec_async(
            z.string(), z.integer(), decode=reject, encode=encode,
        )
        rejected_failure = await rejected.safe_decode_async("x")
        self.assertIsInstance(rejected_failure, Failure)
        self.assertEqual(rejected_failure.error.issues[0].path, ())

        with self.assertRaisesRegex(TypeError, "parse_async"):
            codec.decode("1")
        with self.assertRaisesRegex(TypeError, "parse_async"):
            codec.encode(1)

        async def generator(value):
            yield value

        invalid_builders = [
            lambda: z.codec_async(
                "not a schema", z.integer(), decode=decode, encode=encode,
            ),
            lambda: z.codec_async(
                z.string(), z.integer(), decode=1, encode=encode,
            ),
            lambda: z.codec_async(
                z.string(), z.integer(), decode=decode, encode=1,
            ),
            lambda: z.codec_async(
                z.string(), z.integer(), decode=generator, encode=encode,
            ),
            lambda: z.codec_async(
                z.string(), z.integer(), decode=decode, encode=generator,
            ),
        ]
        for build in invalid_builders:
            with self.subTest(build=build), self.assertRaises(TypeError):
                build()

        def returns_value(value):
            return value

        non_awaitable = z.codec_async(
            z.string(), z.integer(), decode=returns_value, encode=encode,
        )
        with self.assertRaisesRegex(TypeError, "awaitable"):
            await non_awaitable.decode_async("1")

    async def test_async_codec_composition_and_wrappers(self):
        async def decode(value):
            try:
                return int(value)
            except ValueError:
                raise ValidationError([
                    Issue("custom", "not an integer", ()),
                ]) from None

        async def encode(value):
            return str(value)

        codec = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=encode,
        )
        self.assertEqual(codec.input_schema.parse("1"), "1")
        self.assertEqual(codec.output_schema.parse(1), 1)

        object_schema = z.object({"value": codec, "name": z.string()})
        self.assertEqual(
            await object_schema.parse_async({"value": "2", "name": "x"}),
            {"value": 2, "name": "x"},
        )
        self.assertEqual(
            await object_schema.encode_async({"value": 2, "name": "x"}),
            {"value": "2", "name": "x"},
        )

        optional = codec.optional()
        self.assertEqual(await optional.decode_async(MISSING), MISSING)
        self.assertEqual(await optional.encode_async(MISSING), MISSING)
        self.assertEqual(await optional.decode_async("3"), 3)
        self.assertEqual(await optional.encode_async(3), "3")

        nullable = codec.nullable()
        self.assertIsNone(await nullable.decode_async(None))
        self.assertIsNone(await nullable.encode_async(None))

        record_codec = codec.record()
        self.assertEqual(await record_codec.decode_async({"a": "4"}), {"a": 4})
        self.assertEqual(
            await record_codec.encode_async({"a": 4}), {"a": "4"},
        )

        array_codec = z.codecs.array(codec)
        self.assertEqual(await array_codec.decode_async(["5", "6"]), [5, 6])
        self.assertEqual(await array_codec.encode_async([5, 6]), ["5", "6"])

        union_codec = z.codecs.union(codec, z.string())
        self.assertEqual(await union_codec.decode_async("7"), 7)
        self.assertEqual(await union_codec.decode_async("text"), "text")
        self.assertEqual(await union_codec.encode_async(7), "7")
        self.assertEqual(
            await union_codec.encode_async("text"), "text",
        )

        tuple_codec = z.codecs.tuple(codec, z.string())
        self.assertEqual(
            await tuple_codec.decode_async(["8", "x"]), (8, "x"),
        )
        self.assertEqual(
            await tuple_codec.encode_async((8, "x")), ("8", "x"),
        )

    async def test_async_codec_combinator_metadata(self):
        async def decode(value):
            return int(value)

        async def encode(value):
            return str(value)

        codec = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=encode,
        ).meta({"title": "Async"})
        self.assertEqual(codec.metadata, {"title": "Async"})

        self.assertEqual(z.codecs.array(codec).metadata, {})
        self.assertEqual(codec.record().metadata, {})
        self.assertEqual(z.codecs.union(codec, z.string()).metadata, {})
        self.assertEqual(z.codecs.tuple(codec, z.string()).metadata, {})

        for wrapped in (
            codec.optional(),
            codec.nonoptional(),
            codec.nullable(),
            codec.nullish(),
        ):
            self.assertEqual(wrapped.metadata, {"title": "Async"})

        self.assertEqual(
            z.codecs.array(codec).meta({"title": "Items"}).metadata,
            {"title": "Items"},
        )

    async def test_validated_dataclass_rejects_async_field(self):
        async def bump(value):
            return value + 1

        with self.assertRaises(TypeError):
            @z.dataclass
            class AsyncField:
                value: Annotated[int, z.integer().transform_async(bump)]

    async def test_validated_dataclass_async_construction(self):
        calls: list[int] = []

        async def positive(value: int) -> bool:
            calls.append(value)
            return value > 0

        @z.dataclass(async_fields=True)
        class Item:
            value: Annotated[int, z.integer().refine_async(positive)]
            label: str = "item"

        with self.assertRaises(TypeError):
            Item(value=1)
        item = await Item.acreate(value=1)
        self.assertEqual(item.value, 1)
        self.assertEqual(item.label, "item")
        self.assertEqual(calls, [1])
        with self.assertRaises(ValidationError):
            await Item.acreate(value=-1)
        with self.assertRaises(TypeError):
            await Item.acreate()
        with self.assertRaises(TypeError):
            await Item.acreate(value=1, extra=2)
        parsed_encoded = await Item.parse_async({"value": 2})
        self.assertEqual(parsed_encoded.value, 2)
        with self.assertRaises(ValidationError):
            await Item.parse_async({"value": -1})

        async def accept(value: object) -> bool:
            return True

        @z.dataclass(async_fields=True)
        class Guarded:
            value: Annotated[int, z.unknown().refine_async(accept)]

        self.assertEqual((await Guarded.acreate(value=1)).value, 1)
        with self.assertRaisesRegex(TypeError, "produced str"):
            await Guarded.acreate(value="wrong")

        @z.dataclass
        class Child(Item):
            extra: int = 0

        child = await Child.acreate(value=2)
        self.assertEqual(child.extra, 0)
        with self.assertRaises(TypeError):
            Child(value=2)

        @z.dataclass(async_fields=True)
        class SyncAllowed:
            value: int

        self.assertEqual(SyncAllowed(value=1).value, 1)
        self.assertEqual((await SyncAllowed.acreate(value=2)).value, 2)

        @z.dataclass
        class SyncValue:
            value: int

        self.assertEqual((await SyncValue.acreate(value=3)).value, 3)

        DynamicAsync = z.create_model("DynamicAsync", {
            "value": z.integer().refine_async(positive),
        }, async_fields=True)
        with self.assertRaises(TypeError):
            DynamicAsync(value=1)
        self.assertEqual(
            (await DynamicAsync.acreate(value=1)).value, 1,
        )

        @z.dataclass(async_fields=True, frozen=True, slots=True)
        class FrozenAsync:
            value: Annotated[int, z.integer().refine_async(positive)]

        frozen_async = await FrozenAsync.acreate(value=1)
        self.assertEqual(frozen_async.value, 1)
        self.assertFalse(hasattr(frozen_async, "__dict__"))

        with self.assertRaises(TypeError):
            @z.dataclass(async_fields=True, validate_assignment=True)
            class InvalidAssignment:
                value: Annotated[int, z.integer().refine_async(positive)]

        async def bump(value: int) -> int:
            return value + 1

        with self.assertRaises(TypeError):
            @z.dataclass(async_fields=True)
            class InvalidTransform:
                value: Annotated[int, z.integer().transform_async(bump)]

    async def test_validated_dataclass_native_async_differential(self):
        async def positive(value: int) -> bool:
            return value > 0

        def sync_positive(value: int) -> bool:
            return value > 0

        @z.dataclass(async_fields=True)
        class AsyncItem:
            value: Annotated[int, z.integer().refine_async(positive)]
            label: str = "item"

        @z.dataclass
        class SyncItem:
            value: Annotated[int, z.integer().refine(sync_positive)]
            label: str = "item"

        async_codec = z.codecs.dataclass(AsyncItem)
        sync_codec = z.codecs.dataclass(SyncItem)
        self.assertEqual(async_codec._node.kind, "dataclass_decode")
        self.assertEqual(async_codec._encode_node.kind, "dataclass_encode")
        self.assertTrue(async_codec._node.has_async)
        self.assertFalse(sync_codec._node.has_async)

        async_value = await async_codec.decode_async({"value": 2})
        sync_value = sync_codec.decode({"value": 2})
        self.assertEqual((async_value.value, async_value.label), (2, "item"))
        self.assertEqual((sync_value.value, sync_value.label), (2, "item"))
        self.assertEqual(
            await async_codec.encode_async(async_value),
            sync_codec.encode(sync_value),
        )

        async_failure = await async_codec.safe_decode_async({"value": -1})
        sync_failure = sync_codec.safe_decode({"value": -1})
        self.assertIsInstance(async_failure, Failure)
        self.assertIsInstance(sync_failure, Failure)
        self.assertEqual(
            [
                (issue.code, issue.message, issue.path)
                for issue in async_failure.error.issues
            ],
            [
                (issue.code, issue.message, issue.path)
                for issue in sync_failure.error.issues
            ],
        )
        multi = await async_codec.safe_decode_async({"value": -1, "label": 5})
        self.assertIsInstance(multi, Failure)
        self.assertEqual(
            [(issue.code, issue.path) for issue in multi.error.issues],
            [("custom", ("value",)), ("invalid_type", ("label",))],
        )
        corrupted = await AsyncItem.acreate(value=2)
        object.__setattr__(corrupted, "value", -1)
        encode_failure = await async_codec.safe_encode_async(corrupted)
        self.assertIsInstance(encode_failure, Failure)
        self.assertEqual(
            [issue.path for issue in encode_failure.error.issues],
            [("value",)],
        )

    async def test_validated_dataclass_async_output_guard(self):
        async def accept(value: str) -> bool:
            return True

        @z.dataclass(async_fields=True)
        class Guarded:
            value: int
            label: Annotated[str, z.string().refine_async(accept)] = "x"

        codec = z.codecs.dataclass(Guarded, fields={
            "value": z.codec(
                z.unknown(), z.unknown(), decode=lambda v: v, encode=lambda v: v,
            ),
        })
        self.assertEqual(codec._node.kind, "dataclass_decode")
        self.assertTrue(codec._node.has_async)
        decoded = await codec.decode_async({"value": 1})
        self.assertEqual((decoded.value, decoded.label), (1, "x"))
        with self.assertRaises(TypeError) as caught:
            await codec.decode_async({"value": "wrong"})
        self.assertIn("produced str", str(caught.exception))

    async def test_validated_dataclass_async_callback_counts(self):
        calls: list[str] = []

        async def decode_count(value: int) -> int:
            calls.append("decode")
            return value + 1

        async def encode_count(value: int) -> int:
            calls.append("encode")
            return value

        @z.dataclass
        class Counted:
            value: int
            scale: dataclasses.InitVar[int] = 1
            doubled: int = dataclasses.field(init=False, default=0)

            def __post_init__(self, scale: int) -> None:
                calls.append("post_init")
                object.__setattr__(self, "doubled", self.value * scale)

        codec = z.codecs.dataclass(Counted, fields={
            "value": z.codec_async(
                z.integer(), z.integer(), decode=decode_count, encode=encode_count,
            ),
        })
        self.assertEqual(codec._node.kind, "dataclass_decode")
        self.assertTrue(codec._node.has_async)
        value = await codec.decode_async({"value": 1, "scale": 2})
        self.assertEqual((value.value, value.doubled), (2, 4))
        self.assertEqual(calls, ["decode", "post_init"])
        encoded = await codec.encode_async(value)
        self.assertEqual(calls, ["decode", "post_init", "encode"])
        self.assertEqual(encoded, {"value": 2})
        defaulted = await codec.decode_async({"value": 3})
        self.assertEqual((defaulted.value, defaulted.doubled), (4, 4))
        self.assertEqual(calls, ["decode", "post_init", "encode", "decode", "post_init"])

    async def test_validated_dataclass_async_recursive_native(self):
        async def non_empty(value: str) -> bool:
            return bool(value)

        @z.dataclass(async_fields=True)
        class Tree:
            name: Annotated[str, z.string().refine_async(non_empty)]
            child: Tree | None = None

        codec = z.codecs.dataclass(Tree)
        self.assertEqual(codec._node.kind, "dataclass_decode")
        self.assertTrue(codec._node.has_async)
        value = await codec.decode_async({"name": "a", "child": {"name": "b"}})
        self.assertEqual(value.child.name, "b")
        self.assertEqual(
            await codec.encode_async(value),
            {"name": "a", "child": {"name": "b", "child": None}},
        )
        failure = await codec.safe_decode_async({"name": "a", "child": {"name": ""}})
        self.assertIsInstance(failure, Failure)
        self.assertEqual(
            [issue.path for issue in failure.error.issues],
            [("child", "name")],
        )

        @z.dataclass
        class SyncTree:
            name: str
            child: SyncTree | None = None

        sync_codec = z.codecs.dataclass(SyncTree)
        self.assertEqual(sync_codec._node.kind, "dataclass_decode")
        sync_value = sync_codec.decode({"name": "a", "child": {"name": "b"}})
        self.assertEqual(sync_value.child.name, "b")
        async_value = await sync_codec.decode_async({"name": "a", "child": {"name": "b"}})
        self.assertEqual(async_value, sync_value)
        self.assertEqual(
            await sync_codec.encode_async(async_value),
            sync_codec.encode(sync_value),
        )

    async def test_validated_dataclass_recursive_async_codec(self):
        async def decode(value: str) -> int:
            return int(value)

        async def encode(value: int) -> str:
            return str(value)

        @z.dataclass
        class Node:
            value: Annotated[int, z.codec_async(
                z.string().regex(r"^\d+$"),
                z.integer(),
                decode=decode,
                encode=encode,
            )]
            child: Node | None = None

        node = await Node.parse_async({
            "value": "1",
            "child": {"value": "2", "child": None},
        })
        self.assertEqual(node.value, 1)
        self.assertEqual(node.child.value, 2)
        self.assertEqual(
            await Node.encode_async(node),
            {"value": "1", "child": {"value": "2", "child": None}},
        )
        self.assertIsInstance(await Node.safe_parse_async({}), Failure)
        with self.assertRaises(TypeError):
            Node.parse({"value": "1"})
        with self.assertRaises(ValidationError) as caught:
            await Node.parse_async({
                "value": "1",
                "child": {"value": "not-an-integer"},
            })
        self.assertEqual(caught.exception.issues[0].path, ("child", "value"))

        codec = z.codecs.dataclass(Node)
        decoded = await codec.decode_async({"value": "3"})
        self.assertEqual(decoded.value, 3)
        self.assertEqual(
            await codec.encode_async(decoded), {"value": "3", "child": None},
        )

        output_schema = Node.to_json_schema()
        self.assertEqual(
            output_schema["properties"]["value"]["type"], "integer",
        )
        self.assertTrue(
            output_schema["properties"]["child"]["anyOf"][0]["$ref"].startswith(
                "#/$defs/",
            ),
        )
        input_schema = Node.to_json_schema(io="input")
        self.assertEqual(
            input_schema["properties"]["value"]["type"], "string",
        )

    async def test_validated_dataclass_async_codec_decode(self):
        calls: list[str] = []

        async def decode(value):
            calls.append(value)
            return datetime.fromisoformat(value)

        async def encode(value):
            return value.isoformat()

        @z.dataclass
        class Event:
            created: Annotated[datetime, z.codec_async(
                z.string(), z.datetime(), decode=decode, encode=encode,
            )]

        direct = Event(created=datetime(2026, 10, 20, 12, 30))
        self.assertEqual(direct.created, datetime(2026, 10, 20, 12, 30))
        with self.assertRaises(ValidationError):
            Event(created="2026-10-20T12:30:00")

        codec = z.codecs.dataclass(Event)
        parsed = await codec.parse_async({
            "created": "2026-10-20T12:30:00",
        })
        self.assertEqual(parsed.created, datetime(2026, 10, 20, 12, 30))
        self.assertEqual(calls, ["2026-10-20T12:30:00"])
        self.assertEqual(
            await codec.encode_async(parsed),
            {"created": "2026-10-20T12:30:00"},
        )

        @z.dataclass
        class Outer:
            event: Event

        nested = await z.codecs.dataclass(Outer).parse_async({
            "event": {"created": "2026-10-20T12:30:00"},
        })
        self.assertEqual(
            nested.event.created, datetime(2026, 10, 20, 12, 30),
        )

    async def test_validated_dataclass_classmethods_async(self):
        @z.dataclass
        class User:
            name: str

        parsed = await User.parse_async({"name": "Alex"})
        self.assertEqual(parsed.name, "Alex")
        self.assertTrue(
            (await User.safe_parse_async({"name": "Alex"})).success,
        )
        self.assertFalse((await User.safe_parse_async({})).success)
        self.assertTrue(await User.validate_async({"name": "Alex"}))
        self.assertEqual(
            (await User.parse_json_async('{"name": "Alex"}')).name,
            "Alex",
        )
        self.assertTrue(
            (await User.safe_parse_json_async('{"name": "Alex"}')).success,
        )
        self.assertEqual(
            await User.encode_async(User("Alex")), {"name": "Alex"},
        )
        self.assertTrue(
            (await User.safe_encode_async(User("Alex"))).success,
        )

        async def decode(value):
            return datetime.fromisoformat(value)

        async def encode(value):
            return value.isoformat()

        @z.dataclass
        class Event:
            created: Annotated[datetime, z.codec_async(
                z.string(), z.datetime(), decode=decode, encode=encode,
            )]

        event = await Event.parse_async({
            "created": "2026-10-20T12:30:00",
        })
        self.assertEqual(event.created, datetime(2026, 10, 20, 12, 30))
        self.assertEqual(
            await Event.encode_async(event),
            {"created": "2026-10-20T12:30:00"},
        )

    async def test_async_encoding_and_reversibility(self):
        async def decode(value):
            return int(value)

        async def encode(value):
            return str(value)

        codec = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=encode,
        )
        self.assertEqual(await codec.encode_async(9), "9")
        self.assertIsInstance(await codec.safe_encode_async("bad"), Failure)

        sync_codec = z.codec(
            z.string(), z.integer(), decode=int, encode=str,
        )
        self.assertEqual(await sync_codec.decode_async("10"), 10)
        self.assertEqual(await sync_codec.encode_async(10), "10")

        plain = z.object({"value": z.integer()})
        self.assertEqual(
            await plain.encode_async({"value": 10}), {"value": 10},
        )

        async def wrong_encode(value):
            return value

        bad_encoder = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=wrong_encode,
        )
        bad_failure = await bad_encoder.safe_encode_async(1)
        self.assertIsInstance(bad_failure, Failure)
        self.assertEqual(bad_failure.error.issues[0].code, "invalid_type")

        async def reject_encode(value):
            raise ValidationError([])

        rejected_encoder = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=reject_encode,
        )
        rejected_failure = await rejected_encoder.safe_encode_async(1)
        self.assertIsInstance(rejected_failure, Failure)
        self.assertEqual(rejected_failure.error.issues[0].code, "custom")

        async def explode(value):
            raise RuntimeError("encode callback failed")

        exploding = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=explode,
        )
        with self.assertRaisesRegex(RuntimeError, "encode callback failed"):
            await exploding.encode_async(1)

        with self.assertRaises(TypeError):
            await z.string().refine_async(lambda value: True).encode_async("x")
        with self.assertRaises(TypeError):
            await z.string().transform(str.upper).encode_async("x")

    async def test_async_dataclass_codec(self):
        @dataclass(frozen=True)
        class User:
            name: str
            value: int

        async def decode(value):
            if value == "bad":
                raise ValidationError([])
            return int(value)

        async def encode(value):
            return str(value)

        field_codec = z.codec_async(
            z.string(), z.integer(), decode=decode, encode=encode,
        )
        user_codec = z.codecs.dataclass(User, fields={
            "name": z.string(),
            "value": field_codec,
        })
        encoded = {"name": "x", "value": "3"}
        user = User("x", 3)

        self.assertEqual(await user_codec.decode_async(encoded), user)
        self.assertEqual(await user_codec.encode_async(user), encoded)
        self.assertEqual(await user_codec.parse_async(encoded), user)
        output_schema = z.to_json_schema(user_codec, io="output")
        self.assertEqual(
            output_schema["properties"]["value"], {"type": "integer"},
        )
        self.assertEqual(
            z.to_json_schema(user_codec.optional(), io="output"),
            output_schema,
        )
        self.assertEqual(
            z.to_json_schema(z.codecs.array(user_codec), io="output"),
            {"type": "array", "items": output_schema},
        )

        failure = await user_codec.safe_decode_async({
            "name": "x", "value": "bad",
        })
        self.assertIsInstance(failure, Failure)
        self.assertEqual(failure.error.issues[0].path, ("value",))

        with self.assertRaisesRegex(TypeError, "parse_async"):
            user_codec.decode(encoded)
        with self.assertRaisesRegex(TypeError, "parse_async"):
            user_codec.encode(user)

        @dataclass(frozen=True)
        class Outer:
            user: User

        outer_codec = z.codecs.dataclass(Outer, fields={"user": user_codec})
        outer = Outer(user)
        self.assertEqual(
            await outer_codec.decode_async({"user": encoded}), outer,
        )
        self.assertEqual(
            await outer_codec.encode_async(outer), {"user": encoded},
        )

        async def nonempty(value):
            return bool(value)

        @dataclass(frozen=True)
        class PlainAsync:
            name: str

        plain_codec = z.codecs.dataclass(PlainAsync, fields={
            "name": z.string().refine_async(nonempty),
        })
        plain = PlainAsync("x")
        self.assertEqual(
            await plain_codec.decode_async({"name": "x"}), plain,
        )
        self.assertEqual(
            await plain_codec.encode_async(plain), {"name": "x"},
        )

        @dataclass(frozen=True)
        class Defaulted:
            value: int = 0

        defaulted = z.codecs.dataclass(Defaulted, fields={
            "value": field_codec,
        })
        self.assertEqual(
            await defaulted.decode_async({}), Defaulted(0),
        )
        self.assertEqual(
            await defaulted.encode_async(Defaulted(0)), {"value": "0"},
        )


if __name__ == "__main__":
    unittest.main()
