import dataclasses
import datetime as dt
import decimal
import enum
import json
import pathlib
import unittest
from typing import (
    Annotated,
    Literal,
)

from zodish import (
    MISSING,
    Failure,
    Success,
    UnrepresentableError,
    z,
)
from zodish._codecs import AsyncCodecSchema


@dataclasses.dataclass
class _RecursiveNode:
    value: int
    children: list[_RecursiveNode] = dataclasses.field(default_factory=list)


class CodecTests(unittest.TestCase):
    def test_plain_branches_use_one_pass_and_reverse_wire_names(self):
        calls = []

        def accept(value):
            calls.append(value)
            return True

        for optional in (False, True):
            name = z.string().refine(accept)
            field = name.optional() if optional else name
            person = z.object({"first_name": field.wire_names(("firstName", "first"))})
            for schema, wrap in (
                (z.codecs.tuple(person), lambda value: (value,)),
                (z.codecs.union(person, z.integer()), lambda value: value),
            ):
                with self.subTest(optional=optional, kind=schema._node.kind):
                    calls.clear()
                    value = schema.parse(wrap({"first": "Ada"}))
                    self.assertEqual(value, wrap({"first_name": "Ada"}))
                    self.assertEqual(calls, ["Ada"])
                    self.assertEqual(schema.encode(value), wrap({"firstName": "Ada"}))
                    self.assertEqual(calls, ["Ada", "Ada"])

    def test_object_refinement_precedes_wire_conversion(self):
        calls = []

        def accept(name):
            calls.append(name)
            return True

        person = z.object({
            "name": z.string().refine(accept).wire("fullName"),
            "born": z.codecs.iso_date(),
            "numbers": z.set(z.integer()),
            "count": z.codec(z.string(), z.integer().refine(accept), decode=int, encode=str),
        }).refine(
            lambda v: v["name"] == "Ada" and v["born"].year == 1815 and v["numbers"] == {1},
        )
        schema = z.codecs.tuple(person)
        raw = ({"fullName": "Ada", "born": "1815-12-10", "numbers": {1}, "count": "1"},)
        model = schema.parse(raw)
        self.assertEqual(schema.encode(model), ({**raw[0], "numbers": [1]},))
        self.assertEqual(calls, ["Ada", 1, "Ada", 1])
        self.assertIsInstance(schema.safe_encode(({},)), Failure)
        self.assertIsInstance(schema.safe_encode(({**model[0], "name": "Bob"},)), Failure)

    def test_codec_validator_model_guard_preserves_union_fallback(self):
        c = z.codec(
            z.object({"k": z.integer()}),
            z.object({"k": z.integer()}),
            decode=lambda d: d,
            encode=lambda d: d,
        )
        refined = c.refine(lambda d: d["k"] > 0)
        u = z.codecs.union(refined, z.string())

        self.assertEqual(u.parse("hello"), "hello")
        self.assertEqual(u.encode("hello"), "hello")
        self.assertEqual(u.safe_encode("hello"), Success("hello"))
        self.assertEqual(u.encode({"k": 1}), {"k": 1})

        @dataclasses.dataclass
        class Box:
            a: object

        dcodec = z.codecs.dataclass(Box, fields={"a": refined})
        self.assertEqual(dcodec.parse({"a": {"k": 2}}), Box({"k": 2}))
        for bad in ({"k": 0}, {"k": "wrong"}, {}):
            with self.subTest(bad=bad):
                self.assertIsInstance(u.safe_encode(bad), Failure)
        for bad in ("hello", {"k": 0}, {"k": "wrong"}, {}):
            with self.subTest(box_bad=bad):
                self.assertIsInstance(dcodec.safe_encode(Box(bad)), Failure)
        self.assertEqual(dcodec.encode(Box({"k": 2})), {"a": {"k": 2}})

    def test_sync_codec_over_lazy_input_stays_sync(self):
        sync_c = z.codec(
            z.lazy(lambda: z.string()), z.integer(),
            decode=int, encode=str,
        )
        arr = z.codecs.array(sync_c)
        self.assertNotIsInstance(arr, AsyncCodecSchema)
        self.assertEqual(arr.parse(["1", "2"]), [1, 2])
        self.assertEqual(arr.encode([1, 2]), ["1", "2"])
        self.assertEqual(sync_c.optional()._node.kind, "optional")

        @dataclasses.dataclass
        class Holder:
            x: Annotated[object, sync_c]

        codec = z.codecs.dataclass(Holder)
        self.assertEqual(codec.parse({"x": "5"}), Holder(x=5))
        self.assertEqual(codec.encode(Holder(x=5)), {"x": "5"})

    def test_dataclass_nested_aliases_and_collection_encoders(self):
        for decorator in (dataclasses.dataclass, z.dataclass):
            for optional in (False, True):
                with self.subTest(decorator=decorator, optional=optional):
                    name = z.string().optional() if optional else z.string()
                    person = z.object({
                        "first_name": name.wire("firstName"),
                        "born": z.codecs.iso_date(),
                    })

                    @decorator
                    class Customer:
                        profile: dict

                    codec = z.codecs.dataclass(Customer, fields={"profile": person.wire("user")})
                    raw = {"user": {"firstName": "Ada", "born": "1815-12-10"}}
                    value = codec.parse(raw)
                    self.assertEqual(value.profile, {
                        "first_name": "Ada", "born": dt.date(1815, 12, 10),
                    })
                    self.assertEqual(codec.encode(value), raw)
                    if optional:
                        del raw["user"]["firstName"]
                        self.assertEqual(codec.encode(codec.parse(raw)), raw)

    def test_dataclass_relative_issues_survive_nesting(self):
        @dataclasses.dataclass
        class Entry:
            day: Annotated[dt.date, z.codecs.iso_date().wire("when")]

        codec = z.codecs.dataclass(Entry)
        rows = z.object({"rows": z.array(codec)})
        result = rows.safe_parse({"rows": [{"when": "bad"}, {"when": "bad"}, {}]})
        self.assertIsInstance(result, Failure)
        self.assertEqual(
            [issue.path for issue in result.error.issues],
            [("rows", index, "when") for index in range(3)],
        )
        invalid = rows.safe_encode({"rows": [Entry("bad")]})
        self.assertEqual(invalid.error.issues[0].path, ("rows", 0, "day"))
        nested = z.codecs.array(codec).safe_parse([{"when": "bad"}])
        self.assertEqual(nested.error.issues[0].path, (0, "when"))

    def test_constrained_coercions_stay_one_way(self):
        for schema, value in (
            (z.coerce.integer().min(1), 2),
            (z.coerce.number().positive().max(3).nullable(), 2),
            (z.coerce.string().trim().min(1), "x"),
            (z.object({"values": z.coerce.integer().positive().array()}), {"values": [1]}),
        ):
            with self.subTest(schema=schema), self.assertRaisesRegex(TypeError, "reversible"):
                schema.safe_encode(value)
        self.assertEqual(z.integer().min(1).encode(2), 2)
        self.assertEqual(z.coerce.integer().min(1).parse("2"), 2)

    def test_codec_decoding_and_encoding(self):
        integer_text = z.codec(
            z.string().regex(r"^\d+$"),
            z.integer().positive(),
            decode=int,
            encode=str,
        )
        self.assertIsInstance(integer_text, z.CodecSchema)
        self.assertIsInstance(integer_text.input_schema, z.StringSchema)
        self.assertIsInstance(integer_text.output_schema, z.NumberSchema)
        self.assertEqual(integer_text.parse("42"), 42)
        self.assertEqual(integer_text.decode("42"), 42)
        self.assertEqual(integer_text.encode(42), "42")
        self.assertEqual(integer_text.safe_decode("42").data, 42)
        self.assertEqual(integer_text.safe_encode(42).data, "42")

        input_bad = integer_text.safe_decode("x")
        self.assertIsInstance(input_bad, Failure)
        self.assertEqual(input_bad.error.issues[0].code, "invalid_format")
        self.assertEqual(input_bad.error.issues[0].path, ())

        output_bad = z.codec(
            z.string(), z.integer(), decode=lambda value: value, encode=str,
        ).safe_decode("42")
        self.assertIsInstance(output_bad, Failure)
        self.assertEqual(output_bad.error.issues[0].code, "invalid_type")
        self.assertEqual(output_bad.error.issues[0].params, {"expected": "integer"})

        encoded_input_bad = integer_text.safe_encode("42")
        self.assertIsInstance(encoded_input_bad, Failure)
        self.assertEqual(encoded_input_bad.error.issues[0].code, "invalid_type")

        encoded_output_bad = z.codec(
            z.string().starts_with("n:"),
            z.integer(),
            decode=lambda value: int(value[2:]),
            encode=lambda value: str(value),
        ).safe_encode(1)
        self.assertIsInstance(encoded_output_bad, Failure)
        self.assertEqual(encoded_output_bad.error.issues[0].code, "invalid_format")
        self.assertEqual(
            encoded_output_bad.error.issues[0].params["format"], "starts_with",
        )

        required = integer_text.safe_decode()
        self.assertIsInstance(required, Failure)
        self.assertEqual(required.error.issues[0].code, "required")
        with self.assertRaises(TypeError):
            z.codec("not a schema", z.integer(), decode=int, encode=str)
        with self.assertRaises(TypeError):
            z.codec(z.string(), z.integer(), decode=1, encode=str)
        with self.assertRaises(TypeError):
            z.codec(z.string(), z.integer(), decode=int, encode=1)
        with self.assertRaises(ZeroDivisionError):
            z.codec(
                z.string(),
                z.integer(),
                decode=lambda value: 1 / 0,
                encode=str,
            ).safe_decode("x")
        with self.assertRaises(ZeroDivisionError):
            z.codec(
                z.string(),
                z.integer(),
                decode=int,
                encode=lambda value: 1 / 0,
            ).safe_encode(1)

    def test_codec_nesting_and_reverse_encoding(self):
        integer_text = z.codec(
            z.string().regex(r"^\d+$"), z.integer(), decode=int, encode=str,
        )
        schema = z.object({"count": integer_text, "label": z.string()})
        decoded = schema.parse({"count": "3", "label": "x"})
        self.assertEqual(decoded, {"count": 3, "label": "x"})
        self.assertEqual(
            schema.encode(decoded), {"count": "3", "label": "x"},
        )
        bad = schema.safe_encode({"count": "3", "label": "x"})
        self.assertIsInstance(bad, Failure)
        self.assertEqual(bad.error.issues[0].path, ("count",))
        bad_decode = schema.safe_parse({"count": "x", "label": "x"})
        self.assertIsInstance(bad_decode, Failure)
        self.assertEqual(bad_decode.error.issues[0].path, ("count",))
        aggregated = z.object({"a": integer_text, "b": integer_text}).safe_encode(
            {"a": "x", "b": "y"},
        )
        self.assertIsInstance(aggregated, Failure)
        self.assertEqual(
            [issue.path for issue in aggregated.error.issues],
            [("a",), ("b",)],
        )

        optional = z.object({"count": integer_text.optional()})
        self.assertEqual(optional.parse({}), {})
        self.assertEqual(optional.encode({}), {})
        self.assertEqual(optional.encode({"count": 3}), {"count": "3"})
        self.assertEqual(
            z.object({"count": integer_text}).partial().encode({}), {},
        )
        self.assertEqual(
            z.object({"count": integer_text}).required().encode({"count": 3}),
            {"count": "3"},
        )
        self.assertIs(integer_text.optional().encode(MISSING), MISSING)
        self.assertEqual(integer_text.optional().encode(3), "3")
        self.assertIsNone(integer_text.nullable().encode(None))
        self.assertIs(integer_text.nullish().encode(MISSING), MISSING)
        self.assertIsNone(integer_text.nullish().encode(None))

        self.assertEqual(z.array(integer_text).min(2).parse(["1", "2"]), [1, 2])
        self.assertEqual(z.array(integer_text).min(2).encode([1, 2]), ["1", "2"])
        self.assertIsInstance(
            z.array(integer_text).min(2).safe_encode([1]), Failure,
        )
        self.assertEqual(
            z.tuple(integer_text, z.string()).encode((1, "x")), ("1", "x"),
        )
        self.assertEqual(z.record(integer_text).encode({"a": 1}), {"a": "1"})
        keyed = z.record(
            z.codec(z.string(), z.integer(), decode=int, encode=str),
            z.string(),
        )
        self.assertEqual(keyed.encode({1: "x"}), {"1": "x"})
        self.assertEqual(z.union(integer_text, z.string()).encode(1), "1")
        self.assertEqual(z.union(integer_text, z.string()).encode("x"), "x")
        event = z.discriminated_union("kind", {
            "set": z.object({"kind": z.literal("set"), "value": integer_text}),
        })
        self.assertEqual(
            event.encode({"kind": "set", "value": 1}),
            {"kind": "set", "value": "1"},
        )
        both = z.intersection(
            z.object({"n": integer_text}), z.object({"x": z.integer()}),
        )
        self.assertEqual(both.encode({"n": 1, "x": 2}), {"n": "1", "x": 2})
        self.assertEqual(z.object({"a": z.integer()}).encode({"a": 1}), {"a": 1})
        self.assertEqual(z.string().trim().encode("x"), "x")
        self.assertEqual(
            integer_text.meta({"title": "Count"}).encode(1), "1",
        )

        for schema, value in (
            (z.object({"x": z.string().transform(len)}), {"x": "a"}),
            (z.object({"x": z.string().default("x")}), {}),
            (z.object({"x": z.string().catch("x")}), {"x": "x"}),
            (z.array(z.string().transform(len)), ["a"]),
            (z.string().refine(lambda value: True), "x"),
            (z.string().super_refine(lambda value: None), "x"),
            (z.string().overwrite(str.upper), "x"),
            (z.coerce.number(), 1),
            (z.string().stringbool(), "true"),
            (z.preprocess(str, z.string()), "x"),
            (z.string().pipe(z.string()), "x"),
            (z.lazy(lambda: z.string()), "x"),
        ):
            with self.subTest(schema=schema), self.assertRaises(TypeError):
                schema.encode(value)

    def test_builtin_codecs(self):
        iso_date = z.codecs.iso_date()
        self.assertEqual(iso_date.decode("2026-10-20"), dt.date(2026, 10, 20))
        self.assertEqual(iso_date.encode(dt.date(2026, 10, 20)), "2026-10-20")
        for bad in ("2026-02-31", "20-10-2026", ""):
            with self.subTest(value=bad):
                result = iso_date.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "invalid_format")
                self.assertEqual(result.error.issues[0].params["format"], "date")
        self.assertEqual(
            z.codecs.iso_date(message="Bad date").safe_decode("x")
            .error.issues[0].message,
            "Bad date",
        )

        iso_time = z.codecs.iso_time()
        self.assertEqual(iso_time.decode("12:30"), dt.time(12, 30))
        self.assertEqual(iso_time.encode(dt.time(12, 30)), "12:30:00")
        self.assertEqual(
            iso_time.decode("12:30:00Z"),
            dt.time(12, 30, tzinfo=dt.UTC),
        )
        self.assertEqual(
            iso_time.encode(dt.time(12, 30, tzinfo=dt.UTC)),
            "12:30:00+00:00",
        )
        for bad in ("25:00:00", "12:60:00", "12"):
            with self.subTest(value=bad):
                result = iso_time.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].params["format"], "time")

        iso_datetime = z.codecs.iso_datetime()
        self.assertEqual(
            iso_datetime.decode("2026-10-20T12:30:00Z"),
            dt.datetime(2026, 10, 20, 12, 30, tzinfo=dt.UTC),
        )
        self.assertEqual(
            iso_datetime.decode("2026-10-20 12:30:00"),
            dt.datetime(2026, 10, 20, 12, 30),
        )
        self.assertEqual(
            iso_datetime.encode(
                dt.datetime(2026, 10, 20, 12, 30, tzinfo=dt.UTC),
            ),
            "2026-10-20T12:30:00+00:00",
        )
        for bad in ("2026-02-31T12:00:00", "2026-10-20"):
            with self.subTest(value=bad):
                result = iso_datetime.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(
                    result.error.issues[0].params["format"], "date-time",
                )

        decimal_codec = z.codecs.decimal()
        self.assertEqual(
            decimal_codec.decode("1.50"), decimal.Decimal("1.50"),
        )
        self.assertEqual(decimal_codec.encode(decimal.Decimal("1.50")), "1.50")
        self.assertEqual(
            decimal_codec.decode("1e3"), decimal.Decimal("1E+3"),
        )
        for bad in ("NaN", "Infinity", "1_000", "1.2.3", ""):
            with self.subTest(value=bad):
                result = decimal_codec.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].params["format"], "decimal")

        json_text = z.codecs.json_text()
        self.assertEqual(
            json_text.decode('{"a": [1, true, null]}'),
            {"a": [1, True, None]},
        )
        self.assertEqual(
            json_text.encode({"a": [1, True, None]}),
            '{"a": [1, true, null]}',
        )
        invalid_json = json_text.safe_decode('{"a":')
        self.assertIsInstance(invalid_json, Failure)
        self.assertEqual(invalid_json.error.issues[0].code, "invalid_format")
        self.assertEqual(
            invalid_json.error.issues[0].params,
            {"format": "json", "position": 5},
        )
        self.assertEqual(
            z.codecs.json_text(message="Bad JSON").safe_decode("{")
            .error.issues[0].message,
            "Bad JSON",
        )
        nested_json = z.object({"data": json_text}).safe_parse({"data": '{"a":'})
        self.assertIsInstance(nested_json, Failure)
        self.assertEqual(nested_json.error.issues[0].path, ("data",))
        self.assertEqual(
            nested_json.error.issues[0].params["format"], "json",
        )
        non_finite = json_text.safe_decode("NaN")
        self.assertIsInstance(non_finite, Failure)
        self.assertEqual(non_finite.error.issues[0].code, "invalid_type")

        path_codec = z.codecs.path()
        path = pathlib.Path("/tmp/x")
        self.assertEqual(path_codec.decode("/tmp/x"), path)
        relative = path_codec.decode("../x")
        self.assertIsInstance(relative, pathlib.PurePath)
        self.assertNotIsInstance(relative, pathlib.Path)
        self.assertEqual(relative.parts, ("..", "x"))
        self.assertIs(z.path().parse(path), path)
        self.assertEqual(path_codec.encode(path), str(path))
        windows_path = pathlib.PureWindowsPath("/tmp/x")
        self.assertEqual(path_codec.encode(windows_path), str(windows_path))
        self.assertIsInstance(path_codec.safe_decode(1), Failure)

        base64_codec = z.codecs.bytes_base64()
        self.assertEqual(base64_codec.decode("aGVsbG8="), b"hello")
        self.assertEqual(base64_codec.decode(""), b"")
        self.assertEqual(base64_codec.encode(b"hello"), "aGVsbG8=")
        for bad in ("not base64!", "aGVsbG8", "===="):
            with self.subTest(value=bad):
                result = base64_codec.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].params["format"], "base64")
        self.assertEqual(
            z.codecs.bytes_base64(message="Bad base64").safe_decode("!")
            .error.issues[0].message,
            "Bad base64",
        )
        urlsafe = z.codecs.bytes_base64(urlsafe=True)
        self.assertEqual(urlsafe.decode("-_8="), b"\xfb\xff")
        self.assertEqual(urlsafe.encode(b"\xfb\xff"), "-_8=")
        self.assertIsInstance(urlsafe.safe_decode("+/8="), Failure)
        self.assertEqual(
            urlsafe.safe_decode("!").error.issues[0].params["format"],
            "base64url",
        )
        with self.assertRaises(TypeError):
            z.codecs.bytes_base64(urlsafe=1)

        record = z.object({
            "created": iso_datetime,
            "amount": decimal_codec,
            "payload": z.codecs.bytes_base64(),
        })
        decoded = record.parse({
            "created": "2026-10-20T12:30:00Z",
            "amount": "1.50",
            "payload": "aGVsbG8=",
        })
        self.assertEqual(decoded["amount"], decimal.Decimal("1.50"))
        self.assertEqual(decoded["payload"], b"hello")
        self.assertEqual(
            record.encode(decoded),
            {
                "created": "2026-10-20T12:30:00+00:00",
                "amount": "1.50",
                "payload": "aGVsbG8=",
            },
        )

    def test_iso_duration_codec(self):
        duration = z.codecs.iso_duration()
        cases = {
            "PT15M": dt.timedelta(minutes=15),
            "P2W": dt.timedelta(weeks=2),
            "-PT0.5S": dt.timedelta(seconds=-0.5),
            "P1DT2H3M4.5S": dt.timedelta(
                days=1, hours=2, minutes=3, seconds=4.5,
            ),
        }
        for text, expected in cases.items():
            with self.subTest(value=text):
                self.assertEqual(duration.decode(text), expected)
                encoded = duration.encode(expected)
                self.assertEqual(duration.decode(encoded), expected)
        self.assertEqual(duration.encode(dt.timedelta()), "PT0S")
        self.assertEqual(duration.encode(dt.timedelta(days=1)), "P1D")

        for bad in ("P1Y", "P1M", "P", "PT", "15M"):
            with self.subTest(value=bad):
                result = duration.safe_decode(bad)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "invalid_format")
                self.assertEqual(
                    result.error.issues[0].params["format"], "duration",
                )
        self.assertEqual(
            z.codecs.iso_duration(message="Bad duration").safe_decode("x")
            .error.issues[0].message,
            "Bad duration",
        )
        self.assertEqual(
            duration.to_json_schema(io="input"),
            z.string().duration().to_json_schema(io="input"),
        )
        with self.assertRaises(UnrepresentableError):
            duration.to_json_schema(io="output")

    def test_dataclass_codec(self):
        @dataclasses.dataclass(frozen=True)
        class User:
            name: str
            created: dt.datetime
            score: int

        user_codec = z.codecs.dataclass(User, fields={
            "name": z.string().min(1),
            "created": z.codecs.iso_datetime(),
            "score": z.integer().nonnegative(),
        })
        encoded = {
            "name": "Alex",
            "created": "2026-10-20T12:30:00Z",
            "score": 3,
        }
        user = user_codec.decode(encoded)
        self.assertEqual(
            user,
            User("Alex", dt.datetime(2026, 10, 20, 12, 30, tzinfo=dt.UTC), 3),
        )
        self.assertEqual(
            user_codec.encode(user),
            {
                "name": "Alex",
                "created": "2026-10-20T12:30:00+00:00",
                "score": 3,
            },
        )
        self.assertEqual(user_codec.parse(encoded), user)
        self.assertEqual(user_codec.decode({**encoded, "extra": 1}), user)

        missing = user_codec.safe_parse({
            "name": "Alex", "created": "2026-10-20T12:30:00Z",
        })
        self.assertIsInstance(missing, Failure)
        self.assertEqual(missing.error.issues[0].path, ("score",))
        self.assertEqual(missing.error.issues[0].code, "required")

        bad_syntax = user_codec.safe_parse({
            "name": "Alex", "created": "not a date", "score": 3,
        })
        self.assertIsInstance(bad_syntax, Failure)
        self.assertEqual(bad_syntax.error.issues[0].path, ("created",))
        self.assertEqual(bad_syntax.error.issues[0].code, "invalid_format")

        bad_calendar = user_codec.safe_parse({
            "name": "Alex", "created": "2026-02-31T12:00:00", "score": 3,
        })
        self.assertIsInstance(bad_calendar, Failure)
        self.assertEqual(bad_calendar.error.issues[0].path, ("created",))
        self.assertEqual(
            bad_calendar.error.issues[0].params["format"], "date-time",
        )

        @dataclasses.dataclass(frozen=True)
        class Pair:
            a: dt.date
            b: dt.date

        pair_codec = z.codecs.dataclass(Pair, fields={
            "a": z.codecs.iso_date(),
            "b": z.codecs.iso_date(),
        })
        pair_error = pair_codec.safe_parse({
            "a": "2026-02-31", "b": "2026-04-31",
        })
        self.assertIsInstance(pair_error, Failure)
        self.assertEqual(
            [issue.path for issue in pair_error.error.issues],
            [("a",), ("b",)],
        )

        @dataclasses.dataclass
        class Count:
            n: int

        count_codec = z.codecs.dataclass(Count, fields={
            "n": z.codec(z.string(), z.integer(), decode=int, encode=str),
        })
        self.assertEqual(count_codec.encode(Count(3)), {"n": "3"})
        bad_encode = count_codec.safe_encode(Count("x"))
        self.assertIsInstance(bad_encode, Failure)
        self.assertEqual(bad_encode.error.issues[0].path, ("n",))
        self.assertEqual(bad_encode.error.issues[0].code, "invalid_type")

        @dataclasses.dataclass
        class Profile:
            user: User
            label: str

        profile_codec = z.codecs.dataclass(Profile, fields={
            "user": user_codec,
            "label": z.string(),
        })
        profile = profile_codec.parse({"user": encoded, "label": "x"})
        self.assertEqual(profile, Profile(user, "x"))
        self.assertEqual(
            profile_codec.encode(profile),
            {"user": user_codec.encode(user), "label": "x"},
        )

        @dataclasses.dataclass
        class WithInitFalse:
            value: int
            derived: int = dataclasses.field(init=False, default=2)

        init_false = z.codecs.dataclass(WithInitFalse, fields={
            "value": z.integer(),
        })
        self.assertEqual(init_false.decode({"value": 1}), WithInitFalse(1))
        self.assertEqual(init_false.encode(WithInitFalse(1)), {"value": 1})

        @dataclasses.dataclass
        class Empty:
            pass

        empty = z.codecs.dataclass(Empty, fields={})
        self.assertEqual(empty.decode({}), Empty())
        self.assertEqual(empty.encode(Empty()), {})

        @dataclasses.dataclass
        class Settings:
            name: str
            retries: int = 3

        settings_codec = z.codecs.dataclass(Settings, fields={
            "name": z.string(),
            "retries": z.integer(),
        })
        self.assertEqual(settings_codec.parse({"name": "x"}), Settings("x"))
        self.assertEqual(
            settings_codec.parse({"name": "x", "retries": 5}),
            Settings("x", 5),
        )
        self.assertEqual(
            settings_codec.encode(Settings("x")),
            {"name": "x", "retries": 3},
        )
        self.assertEqual(
            settings_codec.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "retries": {"type": "integer"},
                },
                "required": ["name"],
            },
        )
        self.assertEqual(
            settings_codec.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "retries": {"type": "integer"},
                },
                "required": ["name", "retries"],
                "additionalProperties": False,
            },
        )

        @dataclasses.dataclass
        class Tags:
            tags: list[str] = dataclasses.field(default_factory=list)

        tags_codec = z.codecs.dataclass(Tags, fields={
            "tags": z.string().array(),
        })
        self.assertEqual(tags_codec.parse({}), Tags([]))
        self.assertEqual(tags_codec.encode(Tags()), {"tags": []})

        @dataclasses.dataclass
        class Event:
            day: dt.date = dt.date(2026, 1, 1)

        event_codec = z.codecs.dataclass(Event, fields={
            "day": z.codecs.iso_date(),
        })
        self.assertEqual(event_codec.parse({}), Event())
        self.assertEqual(event_codec.encode(Event()), {"day": "2026-01-01"})
        self.assertNotIn("required", event_codec.to_json_schema(io="input"))
        with self.assertRaises(UnrepresentableError):
            event_codec.to_json_schema(io="output")

        @dataclasses.dataclass
        class OptionalField:
            value: str

        with self.assertRaises(ValueError):
            z.codecs.dataclass(OptionalField, fields={
                "value": z.string().optional(),
            })

        @dataclasses.dataclass
        class OptionalDefault:
            value: str | None = None

        optional_default = z.codecs.dataclass(OptionalDefault, fields={
            "value": z.string().optional(),
        })
        self.assertEqual(optional_default.parse({}), OptionalDefault())
        self.assertEqual(
            optional_default.parse({"value": "x"}), OptionalDefault("x"),
        )
        self.assertNotIn(
            "required", optional_default.to_json_schema(io="input"),
        )

        @dataclasses.dataclass
        class SchemaDefault:
            value: str

        schema_default = z.codecs.dataclass(SchemaDefault, fields={
            "value": z.string().default("x"),
        })
        self.assertEqual(schema_default.parse({}), SchemaDefault("x"))

        @dataclasses.dataclass
        class BothDefaults:
            value: int = 3

        both_defaults = z.codecs.dataclass(BothDefaults, fields={
            "value": z.integer().default(7),
        })
        self.assertEqual(both_defaults.parse({}), BothDefaults(3))
        self.assertEqual(
            both_defaults.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {"value": {"type": "integer"}},
            },
        )

        with self.assertRaises(ValueError):
            z.codecs.dataclass(User, fields={
                "name": z.string(),
                "created": z.codecs.iso_datetime(),
                "score": z.integer(),
                "extra": z.string(),
            })
        with self.assertRaises(TypeError):
            z.codecs.dataclass(int, fields={})
        with self.assertRaises(TypeError):
            z.codecs.dataclass(User, fields={
                "name": "bad",
                "created": z.codecs.iso_datetime(),
                "score": z.integer(),
            })

        @dataclasses.dataclass
        class WithInitVar:
            value: int
            extra: dataclasses.InitVar[int]

        with self.assertRaises(TypeError):
            z.codecs.dataclass(WithInitVar, fields={"value": z.integer()})

        self.assertEqual(
            user_codec.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "created": {"type": "string", "format": "date-time"},
                    "score": {"type": "integer", "minimum": 0},
                },
                "required": ["name", "created", "score"],
            },
        )
        with self.assertRaises(UnrepresentableError):
            user_codec.to_json_schema(io="output")

        @dataclasses.dataclass
        class Numeric:
            n: int
            label: str

        numeric_codec = z.codecs.dataclass(Numeric, fields={
            "n": z.integer(),
            "label": z.string(),
        })
        self.assertEqual(
            numeric_codec.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "label": {"type": "string"},
                },
                "required": ["n", "label"],
            },
        )
        self.assertEqual(
            numeric_codec.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "label": {"type": "string"},
                },
                "required": ["n", "label"],
                "additionalProperties": False,
            },
        )

        @dataclasses.dataclass
        class Wrapper:
            item: Numeric

        wrapper_codec = z.codecs.dataclass(Wrapper, fields={
            "item": numeric_codec,
        })
        self.assertEqual(
            wrapper_codec.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "object",
                        "properties": {
                            "n": {"type": "integer"},
                            "label": {"type": "string"},
                        },
                        "required": ["n", "label"],
                        "additionalProperties": False,
                    },
                },
                "required": ["item"],
                "additionalProperties": False,
            },
        )

    def test_dataclass_annotated_schemas(self):
        name_schema = z.string().trim().min(1)

        @dataclasses.dataclass(frozen=True)
        class User:
            name: Annotated[str, "label", name_schema]
            age: Annotated[int, z.integer().min(0)]
            nickname: Annotated[str | None, z.string().nullable()] = None
            count: Annotated[int, z.integer().default(9)] = 3
            ignored: Annotated[int, {"description": "metadata"}] = 1

        codec = z.codecs.dataclass(User)
        user = codec.parse({"name": " Alex ", "age": 0})
        self.assertEqual(user, User("Alex", 0))
        self.assertEqual(codec.encode(user), {
            "name": "Alex", "age": 0, "nickname": None,
            "count": 3, "ignored": 1,
        })
        # Construction remains ordinary dataclass construction.
        self.assertEqual(User("", -1).age, -1)
        failure = codec.safe_parse({"name": "  ", "age": -1})
        self.assertIsInstance(failure, Failure)
        self.assertEqual(
            [issue.path for issue in failure.error.issues],
            [("name",), ("age",)],
        )
        self.assertEqual(
            [issue.code for issue in failure.error.issues],
            ["too_small", "too_small"],
        )
        self.assertIsInstance(codec.safe_parse({"name": "x"}), Failure)
        self.assertIsInstance(codec.safe_parse({"name": "x", "age": None}), Failure)
        self.assertTrue(name_schema.validate("x"))
        self.assertEqual(
            codec.to_json_schema(
                io="input", unrepresentable="any",
            )["properties"]["age"],
            {"type": "integer", "minimum": 0},
        )
        overridden = z.codecs.dataclass(User, fields={"age": z.integer().min(-5)})
        self.assertEqual(overridden.parse({"name": "x", "age": -1}).age, -1)

        @dataclasses.dataclass
        class MissingDefault:
            value: Annotated[int, z.integer().optional()]

        with self.assertRaisesRegex(ValueError, "no default"):
            z.codecs.dataclass(MissingDefault)

    def test_dataclass_type_aliases_and_inline_codecs(self):
        count_codec = z.codec(
            z.string(), z.integer().min(0), decode=int, encode=str,
        )
        type Count = Annotated[int, count_codec]
        type CountAlias = Annotated[Count, "count label"]
        type Counts = list[CountAlias]
        type Key = str
        type MaybeCount = Count | None

        @dataclasses.dataclass(frozen=True)
        class Inner:
            value: Count

        type InnerAlias = Inner

        @dataclasses.dataclass(frozen=True)
        class Payload:
            counts: Counts
            mapping: dict[Key, Count]
            pair: tuple[Count, str]
            inner: InnerAlias
            maybe: MaybeCount = None

        codec = z.codecs.dataclass(Payload)
        encoded = {
            "counts": ["1", "2"], "mapping": {"a": "3"},
            "pair": ("4", "x"), "inner": {"value": "5"}, "maybe": "6",
        }
        value = Payload([1, 2], {"a": 3}, (4, "x"), Inner(5), 6)
        self.assertEqual(codec.parse(encoded), value)
        self.assertEqual(codec.encode(value), encoded)
        self.assertIsNone(codec.parse({**encoded, "maybe": None}).maybe)
        without_maybe = {k: v for k, v in encoded.items() if k != "maybe"}
        self.assertIsNone(codec.parse(without_maybe).maybe)
        self.assertEqual(
            codec.to_json_schema(io="input")["properties"]["counts"]["items"],
            {"type": "string"},
        )
        self.assertEqual(
            codec.to_json_schema(io="output")["properties"]["counts"]["items"],
            {"type": "integer", "minimum": 0},
        )
        failure = codec.safe_parse({
            **encoded, "counts": ["-1"], "mapping": {"a": "-2"},
        })
        self.assertIsInstance(failure, Failure)
        self.assertEqual(
            [issue.path for issue in failure.error.issues],
            [("counts", 0), ("mapping", "a")],
        )
        failure = codec.safe_encode(dataclasses.replace(value, counts=[-1]))
        self.assertIsInstance(failure, Failure)
        self.assertEqual(failure.error.issues[0].path, ("counts", 0))

    def test_dataclass_generic_aliases(self):
        type Age = Annotated[int, z.integer().min(0)]
        type Items[T] = list[T]
        type Matrix[T] = Items[Items[T]]
        type Pair[L, R] = tuple[L, R]
        type Swapped[A, B] = Pair[B, A]
        type Record[K, V] = dict[K, V]
        type Maybe[T] = T | None
        type Labeled[T] = Annotated[T, "label"]
        type Constrained[T] = Annotated[T, z.integer().max(100)]

        @dataclasses.dataclass(frozen=True)
        class Batch:
            values: Items[Age]
            nested: Items[Items[Age]]
            matrix: Matrix[Age]
            pair: Swapped[str, int]
            mapping: Record[str, Age]
            labeled: Labeled[Age]
            constrained: Constrained[int]
            maybe: Maybe[Age] = None

        data = {
            "values": [0, 1], "nested": [[2]], "matrix": [[3]],
            "pair": (4, "x"), "mapping": {"a": 5},
            "labeled": 6, "constrained": 7,
        }
        codec = z.codecs.dataclass(Batch)
        value = Batch([0, 1], [[2]], [[3]], (4, "x"), {"a": 5}, 6, 7)
        self.assertEqual(codec.parse(data), value)
        self.assertEqual(codec.encode(value), {**data, "maybe": None})
        self.assertEqual(codec.parse({**data, "maybe": 8}).maybe, 8)
        self.assertIsNone(codec.parse({**data, "maybe": None}).maybe)
        failure = codec.safe_parse({**data, "nested": [[-1]], "labeled": -2})
        self.assertIsInstance(failure, Failure)
        self.assertEqual(
            [(issue.code, issue.path) for issue in failure.error.issues],
            [("too_small", ("nested", 0, 0)), ("too_small", ("labeled",))],
        )
        json.dumps(failure.error.to_dict())
        for invalid in (None, [True], [-1]):
            with self.subTest(invalid=invalid):
                self.assertIsInstance(codec.safe_parse({**data, "values": invalid}), Failure)
        without_values = {k: v for k, v in data.items() if k != "values"}
        self.assertIsInstance(codec.safe_parse(without_values), Failure)
        self.assertIsInstance(codec.safe_parse({**data, "constrained": 101}), Failure)
        self.assertEqual(
            codec.to_json_schema(io="input")["properties"]["values"]["items"],
            {"type": "integer", "minimum": 0},
        )
        overridden = z.codecs.dataclass(Batch, fields={"values": z.array(z.string())})
        self.assertEqual(overridden.parse({**data, "values": ["x"]}).values, ["x"])

    def test_dataclass_generic_alias_defaults(self):
        type Age = Annotated[int, z.integer().min(0)]
        type Items[T = Age] = list[T]
        type Pair[T, U = T] = tuple[T, U]
        type Bundle[T = Age, U = Items[T], V = Pair[T, U]] = tuple[T, U, V]

        @dataclasses.dataclass(frozen=True)
        class Defaults:
            ages: Items
            names: Items[str]
            pair: Pair[Age]
            bundle: Bundle
            override: Bundle[str, int, bool]

        codec = z.codecs.dataclass(Defaults)
        data = {
            "ages": [1], "names": ["x"], "pair": (2, 3),
            "bundle": (4, [5], (6, [7])), "override": ("x", 8, True),
        }
        value = Defaults([1], ["x"], (2, 3), (4, [5], (6, [7])), ("x", 8, True))
        self.assertEqual(codec.parse(data), value)
        self.assertEqual(codec.encode(value), data)
        failure = codec.safe_parse({**data, "bundle": (4, [-5], (6, [7]))})
        self.assertIsInstance(failure, Failure)
        self.assertEqual(failure.error.issues[0].path, ("bundle", 1, 0))

    def test_dataclass_generic_alias_codecs(self):
        calls = []

        def decode(value):
            calls.append(("decode", value))
            return int(value)

        def encode(value):
            calls.append(("encode", value))
            return str(value)

        type Count = Annotated[int, z.codec(
            z.string(), z.integer().min(0), decode=decode, encode=encode,
        )]
        type Items[T] = list[T]
        type Maybe[T] = T | None
        type Choice[T] = T | bool

        @dataclasses.dataclass(frozen=True)
        class Inner:
            count: Count

        @dataclasses.dataclass(frozen=True)
        class Payload:
            values: Items[Items[Count]]
            children: Items[Inner]
            maybe: Maybe[Count]
            choice: Choice[Count]

        codec = z.codecs.dataclass(Payload)
        data = {
            "values": [["1"]], "children": [{"count": "2"}],
            "maybe": "3", "choice": True,
        }
        value = Payload([[1]], [Inner(2)], 3, True)
        self.assertEqual(codec.parse(data), value)
        self.assertEqual(calls, [("decode", "1"), ("decode", "2"), ("decode", "3")])
        self.assertEqual(codec.encode(value), data)
        self.assertEqual(calls[-3:], [("encode", 1), ("encode", 2), ("encode", 3)])
        self.assertIsNone(codec.parse({**data, "maybe": None}).maybe)
        self.assertEqual(codec.parse({**data, "choice": "4"}).choice, 4)
        for io, expected in (
            ("input", {"type": "string"}),
            ("output", {"type": "integer", "minimum": 0}),
        ):
            self.assertEqual(
                codec.to_json_schema(io=io)["properties"]["values"]["items"]["items"],
                expected,
            )
        failure = codec.safe_encode(dataclasses.replace(value, values=[[-1]]))
        self.assertIsInstance(failure, Failure)
        self.assertEqual(failure.error.issues[0].path, ("values", 0, 0))

    def test_dataclass_annotated_configuration_errors(self):
        first = z.integer().min(0)
        second = z.integer().max(10)
        type Count = Annotated[int, first]
        type Recursive = list[Recursive]
        type Mutual = list[Other]
        type Other = Mutual | None
        type Unresolved = MissingAliasName  # noqa: F821 - lazy unresolved alias
        type Generic[T] = list[T]
        type Two[T, U] = tuple[T, U]
        type Variadic[*Ts] = tuple[*Ts]
        type Parameters[**P] = int
        type GenericRecursive[T] = list[GenericRecursive[T]]
        type Growing[T] = list[Growing[list[T]]]
        type GenericMutual[T] = list[GenericOther[T]]
        type GenericOther[T] = GenericMutual[T] | None
        type Constrained[T] = Annotated[T, second]
        type BadDefault[T = MissingDefaultName] = list[T]  # noqa: F821

        cases = (
            (Annotated[int, first, second], "multiple Annotated schemas"),
            (Annotated[Annotated[int, first], second], "multiple Annotated schemas"),
            (Annotated[Count, second], "multiple Annotated schemas"),
            (Recursive, "Recursive type aliases"),
            (Mutual, "Recursive type aliases"),
            (Unresolved, "Cannot resolve type alias"),
            (Generic, "Missing type argument"),
            (Generic[()], "Missing type argument"),
            (Two[int], "Missing type argument"),
            (Generic[int, str], "Too many type arguments"),
            (Generic[Generic.__type_params__[0]], "Unbound type parameter"),
            (Variadic[int, str], "Variadic type alias parameters"),
            (Parameters[[int]], "Variadic type alias parameters"),
            (GenericRecursive[int], "Recursive type aliases"),
            (Growing[int], "Recursive type aliases"),
            (GenericMutual[int], "Recursive type aliases"),
            (Constrained[Count], "multiple Annotated schemas"),
            (BadDefault, "Cannot resolve type alias"),
        )
        for annotation, message in cases:
            with self.subTest(annotation=annotation):
                cls = dataclasses.make_dataclass("Example", [("value", annotation)])
                with self.assertRaisesRegex(TypeError, message):
                    z.codecs.dataclass(cls)
                # An explicit definition bypasses annotation inference entirely.
                codec = z.codecs.dataclass(cls, fields={"value": z.integer()})
                self.assertEqual(codec.parse({"value": 1}), cls(1))

    def test_dataclass_annotation_inference(self):
        class Color(enum.Enum):
            RED = "red"
            BLUE = "blue"

        @dataclasses.dataclass(frozen=True)
        class Profile:
            name: str
            age: int
            score: float
            active: bool
            created: dt.datetime
            birthday: dt.date
            at: dt.time
            delta: dt.timedelta
            amount: decimal.Decimal
            path: pathlib.Path
            color: Color
            tags: list[str]
            counts: dict[str, int]
            pair: tuple[str, int]
            choice: int | str
            nickname: str | None = None
            grade: Literal["a", "b"] = "a"
            annotated: Annotated[int, "meta"] = 1

        codec = z.codecs.dataclass(Profile)
        value = codec.parse({
            "name": "Alex",
            "age": 30,
            "score": 1.5,
            "active": True,
            "created": dt.datetime(2026, 10, 20, 12, 30),
            "birthday": dt.date(1990, 1, 1),
            "at": dt.time(12, 30),
            "delta": dt.timedelta(days=1),
            "amount": decimal.Decimal("1.5"),
            "path": pathlib.Path("/tmp/x"),
            "color": Color.RED,
            "tags": ["a"],
            "counts": {"x": 1},
            "pair": ("a", 1),
            "choice": 1,
        })
        self.assertEqual(value.nickname, None)
        self.assertEqual(value.grade, "a")
        self.assertEqual(value.annotated, 1)
        self.assertEqual(value.pair, ("a", 1))
        self.assertEqual(value.color, Color.RED)
        encoded = codec.encode(value)
        self.assertEqual(encoded["pair"], ("a", 1))
        self.assertIsInstance(encoded["color"], Color)
        self.assertEqual(codec.parse({**encoded, "choice": "x"}).choice, "x")

        @dataclasses.dataclass
        class Event:
            name: str
            created: dt.datetime

        event = z.codecs.dataclass(Event, fields={
            "created": z.codecs.iso_datetime(),
        })
        parsed = event.parse({
            "name": "launch", "created": "2026-10-20T12:30:00Z",
        })
        self.assertEqual(
            event.encode(parsed),
            {
                "name": "launch",
                "created": "2026-10-20T12:30:00+00:00",
            },
        )

        @dataclasses.dataclass
        class Simple:
            name: str
            count: int = 1

        simple = z.codecs.dataclass(Simple)
        self.assertEqual(
            simple.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["name"],
            },
        )
        self.assertEqual(
            simple.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["name", "count"],
                "additionalProperties": False,
            },
        )

        @dataclasses.dataclass
        class Inner:
            value: int

        inner_codec = z.codecs.dataclass(Inner)
        self.assertEqual(inner_codec.parse({"value": 1}), Inner(1))

        @dataclasses.dataclass
        class Outer:
            inner: Inner

        inferred_outer = z.codecs.dataclass(Outer)
        self.assertEqual(
            inferred_outer.parse({"inner": {"value": 2}}), Outer(Inner(2)),
        )
        self.assertEqual(
            inferred_outer.encode(Outer(Inner(2))),
            {"inner": {"value": 2}},
        )
        explicit_outer = z.codecs.dataclass(Outer, fields={
            "inner": inner_codec,
        })
        self.assertEqual(
            explicit_outer.parse({"inner": {"value": 1}}), Outer(Inner(1)),
        )

        @dataclasses.dataclass
        class Container:
            items: list[Inner]
            mapping: dict[str, Inner]
            maybe: Inner | None = None
            either: Inner | str = "x"
            pair: tuple[Inner, int] = (Inner(0), 0)

        container = z.codecs.dataclass(Container)
        value = container.parse({
            "items": [{"value": 1}, {"value": 2}],
            "mapping": {"a": {"value": 3}},
            "maybe": {"value": 4},
            "either": {"value": 5},
            "pair": [{"value": 6}, 7],
        })
        self.assertEqual(
            container.encode(value),
            {
                "items": [{"value": 1}, {"value": 2}],
                "mapping": {"a": {"value": 3}},
                "maybe": {"value": 4},
                "either": {"value": 5},
                "pair": ({"value": 6}, 7),
            },
        )
        self.assertEqual(
            container.parse({
                "items": [], "mapping": {}, "either": "plain",
            }).either,
            "plain",
        )
        container_output = container.to_json_schema(io="output")
        self.assertEqual(
            container_output["properties"]["items"]["items"]["properties"]["value"],
            {"type": "integer"},
        )
        self.assertIs(
            container_output["properties"]["items"]["items"][
                "additionalProperties"
            ],
            False,
        )
        self.assertEqual(
            container_output["properties"]["maybe"]["anyOf"][1],
            {"type": "null"},
        )

        with self.assertRaises(TypeError):
            z.codecs.dataclass(_RecursiveNode)

        @dataclasses.dataclass
        class IntKeys:
            values: dict[int, str]

        @dataclasses.dataclass
        class VariableTuple:
            values: tuple[int, ...]

        @dataclasses.dataclass
        class Unsupported:
            values: set[str]

        for unsupported in (IntKeys, VariableTuple, Unsupported):
            with self.subTest(dataclass=unsupported), self.assertRaises(TypeError):
                z.codecs.dataclass(unsupported)

    def test_codec_combinators(self):
        int_text = z.codec(
            z.string().regex(r"^\d+$"),
            z.integer(),
            decode=int,
            encode=str,
        )
        array = z.codecs.array(int_text)
        self.assertEqual(array.parse(["1", "2"]), [1, 2])
        self.assertEqual(array.encode([1, 2]), ["1", "2"])
        self.assertEqual(
            array.to_json_schema(io="input")["items"],
            {"type": "string", "pattern": "^\\d+$"},
        )
        self.assertEqual(
            array.to_json_schema(io="output")["items"],
            {"type": "integer"},
        )

        record = int_text.record()
        self.assertEqual(record.parse({"a": "1"}), {"a": 1})
        self.assertEqual(record.encode({"a": 1}), {"a": "1"})
        self.assertEqual(
            record.to_json_schema(io="output")["additionalProperties"],
            {"type": "integer"},
        )

        optional = int_text.optional()
        self.assertIs(optional.parse(), MISSING)
        self.assertEqual(optional.parse("1"), 1)
        self.assertIs(optional.encode(MISSING), MISSING)
        self.assertEqual(optional.encode(1), "1")
        self.assertEqual(
            optional.to_json_schema(io="output"),
            {"type": "integer"},
        )

        nonoptional = optional.nonoptional()
        self.assertIsInstance(nonoptional.safe_parse(), Failure)
        self.assertEqual(nonoptional.parse("1"), 1)

        nullable = int_text.nullable()
        self.assertIsNone(nullable.parse(None))
        self.assertEqual(nullable.parse("1"), 1)
        self.assertIsNone(nullable.encode(None))
        self.assertEqual(nullable.encode(1), "1")

        nullish = int_text.nullish()
        self.assertIsNone(nullish.parse(None))
        self.assertIs(nullish.parse(), MISSING)

        union = z.codecs.union(int_text, z.string())
        self.assertEqual(union.parse("1"), 1)
        self.assertEqual(union.parse("plain"), "plain")
        self.assertEqual(union.encode(1), "1")
        self.assertEqual(union.encode("plain"), "plain")
        self.assertEqual(
            union.to_json_schema(io="output"),
            {"anyOf": [{"type": "integer"}, {"type": "string"}]},
        )

        tuple_codec = z.codecs.tuple(int_text, z.string())
        self.assertEqual(tuple_codec.parse(["1", "plain"]), (1, "plain"))
        self.assertEqual(tuple_codec.encode((1, "plain")), ("1", "plain"))
        self.assertEqual(
            tuple_codec.to_json_schema(io="input")["prefixItems"],
            [
                {"type": "string", "pattern": "^\\d+$"},
                {"type": "string"},
            ],
        )

        aggregated = z.codecs.array(z.codecs.iso_date()).safe_parse([
            "2026-02-31", "2026-04-31",
        ])
        self.assertIsInstance(aggregated, Failure)
        self.assertEqual(
            [issue.path for issue in aggregated.error.issues],
            [(0,), (1,)],
        )

        with self.assertRaises(TypeError):
            z.codecs.array("not a codec")
        with self.assertRaises(TypeError):
            z.codecs.union("not a schema")
        with self.assertRaises(TypeError):
            z.codecs.tuple("not a schema")

    def test_compound_codecs_preserve_validation_context(self):
        expected = object()
        codec = z.codec(
            z.string().refine_with_context(lambda value, context: context is expected),
            z.string(), decode=str, encode=str,
        )
        for schema, value in (
            (z.codecs.array(codec), ["x"]),
            (codec.record(), {"item": "x"}),
            (codec.optional(), "x"),
            (codec.nonoptional(), "x"),
            (codec.nullable(), "x"),
            (codec.nullish(), "x"),
            (z.codecs.tuple(codec), ("x",)),
            (z.codecs.union(codec, z.none()), "x"),
        ):
            with self.subTest(schema=schema):
                self.assertEqual(schema.parse(value, context=expected), value)
                self.assertIsInstance(schema.safe_parse(value, context=object()), Failure)

        @dataclasses.dataclass
        class Row:
            label: Annotated[str, codec]

        self.assertEqual(
            z.adapter(list[Row]).parse([{"label": "x"}], context=expected), [Row("x")],
        )

        @z.dataclass
        class Tree:
            label: Annotated[str, z.string().refine_with_context(
                lambda label, context: label in context,
            )]
            child: Tree | None = None

        value = {"label": "root", "child": {"label": "leaf"}}
        self.assertEqual(Tree.parse(value, context={"root", "leaf"}).child.label, "leaf")
        failure = Tree.safe_parse(value, context={"root"})
        self.assertEqual([issue.path for issue in failure.error.issues], [("child", "label")])

    def test_codec_combinator_metadata(self):
        codec = z.codecs.iso_date().meta({"title": "Date"})
        self.assertEqual(codec.metadata, {"title": "Date"})

        # Collection and composition constructors start empty, matching the
        # plain array/record/union/tuple builders.
        self.assertEqual(z.codecs.array(codec).metadata, {})
        self.assertEqual(codec.record().metadata, {})
        self.assertEqual(z.codecs.union(codec, z.string()).metadata, {})
        self.assertEqual(z.codecs.tuple(codec, z.string()).metadata, {})

        # Wrappers describe the same value and preserve metadata.
        for wrapped in (
            codec.optional(),
            codec.nonoptional(),
            codec.nullable(),
            codec.nullish(),
        ):
            self.assertEqual(wrapped.metadata, {"title": "Date"})

        self.assertEqual(
            z.codecs.array(codec).meta({"title": "Dates"}).metadata,
            {"title": "Dates"},
        )
        self.assertEqual(
            codec.record().meta({"title": "By name"}).metadata,
            {"title": "By name"},
        )

    def test_codec_composition_runs_callbacks_once(self):
        input_calls: list[str] = []
        output_calls: list[str] = []
        decode_calls: list[str] = []
        encode_calls: list[str] = []

        def input_transform(value: str) -> str:
            input_calls.append(value)
            return value + "!"

        def output_transform(value: str) -> str:
            output_calls.append(value)
            return value + "?"

        codec = z.codec(
            z.string().transform(input_transform),
            z.string().transform(output_transform),
            decode=lambda value: (decode_calls.append(value), value)[1],
            encode=lambda value: (encode_calls.append(value), value)[1],
        )

        def reset() -> None:
            for calls in (input_calls, output_calls, decode_calls, encode_calls):
                calls.clear()

        decoded = [
            ("direct", codec, "a", "a!?"),
            ("optional", codec.optional(), "a", "a!?"),
            ("array", z.codecs.array(codec), ["a"], ["a!?"]),
            ("nested", z.codecs.array(codec.optional()), ["a"], ["a!?"]),
            ("record", codec.record(), {"a": "a"}, {"a": "a!?"}),
            ("union", z.codecs.union(codec, z.integer()), "a", "a!?"),
            ("tuple", z.codecs.tuple(codec, z.integer()), ["a", 1], ("a!?", 1)),
            ("nullable", codec.nullable(), "a", "a!?"),
            ("nonoptional", codec.nonoptional(), "a", "a!?"),
        ]
        for name, schema, value, expected in decoded:
            with self.subTest(direction="decode", case=name):
                reset()
                self.assertEqual(schema.parse(value), expected)
                self.assertEqual(input_calls, ["a"])
                self.assertEqual(decode_calls, ["a!"])
                self.assertEqual(output_calls, ["a!"])
                self.assertEqual(encode_calls, [])

        encoded = [
            ("direct", codec, "v", "v?!"),
            ("optional", codec.optional(), "v", "v?!"),
            ("array", z.codecs.array(codec), ["v"], ["v?!"]),
            ("nested", z.codecs.array(codec.optional()), ["v"], ["v?!"]),
            ("record", codec.record(), {"a": "v"}, {"a": "v?!"}),
            ("union", z.codecs.union(codec, z.integer()), "v", "v?!"),
            ("tuple", z.codecs.tuple(codec, z.integer()), ("v", 1), ("v?!", 1)),
            ("nullable", codec.nullable(), "v", "v?!"),
            ("nonoptional", codec.nonoptional(), "v", "v?!"),
        ]
        for name, schema, value, expected in encoded:
            with self.subTest(direction="encode", case=name):
                reset()
                self.assertEqual(schema.encode(value), expected)
                self.assertEqual(output_calls, ["v"])
                self.assertEqual(encode_calls, ["v?"])
                self.assertEqual(input_calls, ["v?"])
                self.assertEqual(decode_calls, [])

        @dataclasses.dataclass
        class Item:
            name: str

        item_codec = z.codecs.dataclass(Item, fields={"name": codec})
        reset()
        self.assertEqual(item_codec.parse({"name": "a"}), Item("a!?"))
        self.assertEqual(input_calls, ["a"])
        self.assertEqual(decode_calls, ["a!"])
        self.assertEqual(output_calls, ["a!"])
        reset()
        self.assertEqual(item_codec.encode(Item("v")), {"name": "v?!"})
        self.assertEqual(output_calls, ["v"])
        self.assertEqual(encode_calls, ["v?"])
        self.assertEqual(input_calls, ["v?"])


if __name__ == "__main__":
    unittest.main()
