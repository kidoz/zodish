import copy
import dataclasses
import datetime as dt
import decimal
import enum
import inspect
import json
import math
import pathlib
import pickle
import unittest
from typing import (
    Annotated,
    Any,
    ClassVar,
    NewType,
    NotRequired,
    Required,
    TypedDict,
    get_args,
    get_type_hints,
)

from zodish import (
    MISSING,
    Failure,
    Issue,
    Schema,
    Success,
    UnrepresentableError,
    ValidationError,
    to_json_schema,
    z,
)


class SchemaTests(unittest.TestCase):
    def test_numeric_coercion_uses_ascii_decimal_tokens(self):
        for schema in (z.coerce.integer(), z.coerce.number()):
            self.assertEqual(schema.parse("\u2003+010\t"), 10)
            self.assertIs(type(schema.parse("-000")), int)
            for token in (
                "1_000", "\u0661\u0660", "\uff10.\uff15", "0x10", "+", "--1", "1 0", "1e\u0662",
            ):
                with self.subTest(schema=schema, token=token):
                    issue, = schema.safe_parse(token).error.issues
                    self.assertEqual(issue.code, "invalid_type")
        for token, value in ((".5", 0.5), ("2.", 2.0), ("-1.5e+2", -150.0), ("3E-2", 0.03)):
            with self.subTest(token=token):
                self.assertEqual(z.coerce.number().parse(token), value)
                self.assertIsInstance(z.coerce.integer().safe_parse(token), Failure)
        for token in ("1e", ".", "1..2", "2e9999", "-Infinity", "+NaN"):
            with self.subTest(token=token):
                self.assertIsInstance(z.coerce.number().safe_parse(token), Failure)

    def test_email_domain_labels(self):
        email = z.string().email()
        for address in ("a.b+tag@xn--bcher-kva.example", "USER@" + "a" * 63 + ".com"):
            self.assertEqual(email.parse(address), address)
        for address in (
            "user@example.com,evil", "user@a_b.com", "user@-bad.com", "user@bad-.com",
            "user@a..com", "user@" + "a" * 64 + ".com", "user@é.com", "a..b@example.com",
        ):
            with self.subTest(address=address):
                issue, = email.safe_parse(address).error.issues
                self.assertEqual((issue.code, issue.params["format"]), ("invalid_format", "email"))

    def test_catch_snapshots_constants_and_enum_snapshots_choices(self):
        source = [{"a": [1]}]
        schema = z.integer().catch(source)
        source[0]["a"].append(2)
        first = schema.parse("bad")
        self.assertEqual(first, [{"a": [1]}])
        first.clear()
        self.assertEqual(schema.parse(), [{"a": [1]}])
        self.assertEqual(z.integer().catch(lambda: source).parse("bad"), [{"a": [1, 2]}])
        choices = ["first", "second"]
        enum_schema = z.enum(choices)
        choices[0] = "later"
        self.assertEqual(enum_schema.parse("first"), "first")
        self.assertIsInstance(enum_schema.safe_parse("later"), Failure)
        with self.assertRaises(TypeError):
            z.literal([])
        with self.assertRaises(TypeError):
            z.enum([[]])

    def test_error_display_escapes_keys_and_preserves_structured_paths(self):
        key = "é\n\r\t\x1b\u2028b"
        display = r"é\n\r\t\x1b\u2028b"
        schema = z.object({"age": z.integer()}).strict()
        for mapper in (None, lambda issue: issue.message):
            for materialize in (False, True):
                with self.subTest(mapper=mapper, materialize=materialize):
                    error = schema.safe_parse({"age": "x", key: 1}, error=mapper).error
                    if materialize:
                        self.assertEqual(error.issues[1].path, (key,))
                    lines = ["age: Expected integer", f"{display}: Unrecognized key"]
                    self.assertEqual(str(error), "; ".join(lines))
                    self.assertEqual(error.prettify(), "\n".join(lines))
                    self.assertEqual(error.to_dict()["issues"][1]["path"], [key])

    def test_builtin_formats_reject_trailing_newlines(self):
        cases = (
            (z.string().email(), "a@example.com"),
            (z.string().url(), "https://example.com"),
            (z.string().http_url(), "https://example.com"),
            (z.string().uuid(), "123e4567-e89b-12d3-a456-426614174000"),
            (z.string().date(), "2026-10-23"),
            (z.string().time(), "12:30:00Z"),
            (z.string().datetime(), "2026-10-23T12:30:00Z"),
            (z.string().ipv4(), "127.0.0.1"),
            (z.string().hostname(), "example.com"),
            (z.string().hex(), "abcd"),
            (z.string().duration(), "PT1H"),
            (z.string().ulid(), "01ARZ3NDEKTSV4RRFFQ69G5FAV"),
            (z.string().cuid(), "cjld2cjxh0000qzrmn831i7rn"),
            (z.string().cuid2(), "tz4a98xxat96iws9zmbrgj3a"),
            (z.string().nanoid(), "V1StGXR8_Z5jdHi6B-myT"),
            (z.string().jwt(), "header.payload.signature"),
            (z.string().e164(), "+14155552671"),
            (z.string().base64(), "aGVsbG8="),
            (z.string().base64url(), "aGVsbG8"),
        )
        for schema, value in cases:
            with self.subTest(value=value):
                self.assertEqual(schema.parse(value), value)
                for ending in ("\n", "\r\n"):
                    result = schema.safe_parse(value + ending)
                    self.assertIsInstance(result, Failure)
                    self.assertEqual(result.error.issues[0].code, "invalid_format")
        # User-supplied patterns continue to use Python's re.search contract.
        self.assertEqual(z.string().regex("^abc$").parse("abc\n"), "abc\n")

    def test_unpadded_base64url_codec(self):
        codec = z.codecs.bytes_base64(urlsafe=True)
        for encoded, decoded in (
            ("", b""), ("Zg", b"f"), ("Zg==", b"f"),
            ("Zm8", b"fo"), ("Zm8=", b"fo"), ("Zm9v", b"foo"),
            ("aGVsbG8", b"hello"), ("-_8", b"\xfb\xff"),
        ):
            with self.subTest(encoded=encoded):
                self.assertEqual(codec.decode(encoded), decoded)
                self.assertEqual(codec.decode(codec.encode(decoded)), decoded)
        for value in ("Z", "Zg=", "Zg===", "Zg\n", "+/8="):
            with self.subTest(value=value):
                result = codec.safe_decode(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].params["format"], "base64url")

    def test_typed_and_branded_structures_encode(self):
        class Fields(TypedDict):
            count: int
            label: NotRequired[str]

        codec = z.codec(z.string(), z.integer(), decode=int, encode=str)
        typed = z.typed_object(Fields, {
            "count": codec.wire("countValue"),
            "label": z.string().optional(),
        }).strict()
        self.assertEqual(typed.encode({"count": 3}), {"countValue": "3"})
        self.assertEqual(typed.parse(typed.encode({"count": 3})), {"count": 3})
        self.assertIsInstance(typed.safe_encode({}), Failure)
        self.assertIsInstance(typed.safe_encode({"count": "bad"}), Failure)
        brand = NewType("Payload", dict)
        array_brand = NewType("Items", list)
        for base, marker, value in (
            (z.object({"count": codec}), brand, {"count": 3}),
            (typed, brand, {"count": 3}),
            (codec.array().min(1), array_brand, [1, 2]),
        ):
            with self.subTest(schema=type(base).__name__):
                branded = base.brand(marker).describe("Branded")
                self.assertEqual(branded.encode(value), base.encode(value))
                self.assertEqual(branded.parse(branded.encode(value)), value)
                self.assertEqual(
                    branded.to_json_schema(io="input"),
                    {**base.to_json_schema(io="input"), "description": "Branded"},
                )
        self.assertIsInstance(codec.array().min(1).brand(array_brand).safe_encode([]), Failure)

    def test_validated_dataclass_classvars_are_not_fields(self):
        @z.dataclass
        class Base:
            version: ClassVar[int] = 1
            value: int

        @z.dataclass
        class Child(Base):
            label: ClassVar[str] = "model"

        for cls in (Base, Child):
            with self.subTest(cls=cls):
                value = cls(value=2)
                self.assertEqual(value.version, 1)
                self.assertEqual(cls.encode(value), {"value": 2})
                self.assertEqual(cls.parse({"value": 3}).value, 3)
                self.assertEqual(set(inspect.signature(cls).parameters), {"value"})
                self.assertEqual(set(cls.to_json_schema()["properties"]), {"value"})
                with self.assertRaises(ValidationError):
                    cls(value="bad")

    def test_container_schemas_are_hashable(self):
        schema = z.object({"name": z.string()})
        self.assertIsInstance(hash(schema), int)
        described = schema.describe("User")
        self.assertEqual(schema, described)
        self.assertEqual(hash(schema), hash(described))
        self.assertIsInstance(
            hash(z.discriminated_union("kind", {"a": z.string()})), int,
        )

    def test_primitives_are_strict(self):
        cases = [
            (z.string(), "a", [1, True, None]),
            (z.integer(), 42, [42.0, True, "42"]),
            (z.number(), 42.5, [True, "42", math.nan, math.inf, -math.inf]),
            (z.boolean(), True, [1, "true", None]),
            (z.none(), None, [0, False]),
        ]
        for schema, good, bad_values in cases:
            with self.subTest(schema=schema, good=good):
                self.assertEqual(schema.parse(good), good)
                for bad in bad_values:
                    self.assertIsInstance(schema.safe_parse(bad), Failure)
                self.assertIsInstance(schema.safe_parse(), Failure)
        self.assertEqual(z.number().parse(10**1000), 10**1000)

    def test_safe_parse_discriminates_success_and_failure(self):
        good = z.string().safe_parse("hello")
        bad = z.string().safe_parse(7)
        self.assertIsInstance(good, Success)
        self.assertTrue(good.success)
        self.assertEqual(good.data, "hello")
        self.assertFalse(bad.success)
        self.assertIsInstance(bad.error, ValidationError)
        self.assertEqual(bad.error.issues[0].code, "invalid_type")
        self.assertIs(bad.error.issues, bad.error.issues)

    def test_parse_json(self):
        schema = z.object({
            "id": z.integer().positive(),
            "name": z.string().min(1).max(64),
            "tags": z.string().array(),
        })
        expected = {"id": 1, "name": "Alex", "tags": ["admin"]}
        raw = b'{"id":1,"name":"Alex","tags":["admin"],"extra":true}'
        self.assertEqual(schema.parse_json(raw), expected)
        self.assertEqual(schema.parse_json(raw.decode()), expected)
        self.assertEqual(schema.parse_json(bytearray(raw)), expected)
        self.assertTrue(schema.validate_json(raw))
        self.assertIsInstance(schema.safe_parse_json(b"not json"), Failure)

        invalid = schema.safe_parse_json(b'{"id":0,"name":"","tags":[]}')
        self.assertIsInstance(invalid, Failure)
        self.assertEqual(
            [(issue.code, issue.path) for issue in invalid.error.issues],
            [("too_small", ("id",)), ("too_small", ("name",))],
        )
        with self.assertRaises(ValidationError) as caught:
            schema.parse_json(b'{"id":')
        issue = caught.exception.issues[0]
        self.assertEqual(issue.code, "invalid_format")
        self.assertEqual(issue.params["format"], "json")
        self.assertEqual(issue.params["position"], 6)

        self.assertEqual(z.boolean().parse_json(b"true"), True)
        self.assertIsNone(z.none().parse_json(b"null"))
        self.assertEqual(z.integer().parse_json(str(10**100).encode()), 10**100)
        self.assertEqual(
            z.object({"x": z.integer().default(1)}).parse_json(b"{}"),
            {"x": 1},
        )
        self.assertEqual(z.integer().nullable().parse_json(b"null"), None)
        self.assertEqual(z.integer().optional().nonoptional().parse_json(b"1"), 1)
        for field in (
            z.integer().optional(), z.integer().nullish(), z.integer().optional().nullable(),
            z.integer().optional().nonoptional(), z.integer().default(42), z.integer().catch(0),
        ):
            with self.subTest(field=field):
                wrapped = z.object({"x": field}).strict()
                ordinary = wrapped.safe_parse({})
                decoded = wrapped.safe_parse_json(b"{}")
                if isinstance(ordinary, Failure):
                    self.assertEqual(decoded.error.to_dict(), ordinary.error.to_dict())
                else:
                    self.assertEqual(decoded.data, ordinary.data)
        self.assertEqual(z.string().regex("^a+$").parse_json(b'"aaa"'), "aaa")
        self.assertIsInstance(
            z.string().regex("^a+$").safe_parse_json(b'"b"'), Failure,
        )
        self.assertEqual(z.string().transform(str.upper).parse_json(b'"a"'), "A")

        self.assertEqual(z.integer().min(1).max(3).parse_json(b"2"), 2)
        self.assertEqual(z.integer().gt(1).lt(3).parse_json(b"2"), 2)
        huge_bound = 10**100
        self.assertEqual(
            z.integer().min(huge_bound).parse_json(str(huge_bound + 1).encode()),
            huge_bound + 1,
        )
        self.assertEqual(z.integer().multiple_of(3).parse_json(b"9"), 9)
        self.assertIsInstance(z.integer().multiple_of(3).safe_parse_json(b"8"), Failure)
        self.assertEqual(z.literal("a").parse_json(b'"a"'), "a")
        self.assertEqual(z.literal(1).parse_json(b"1"), 1)
        self.assertEqual(z.literal(None).parse_json(b"null"), None)
        self.assertEqual(z.enum(["a", "b"]).parse_json(b'"b"'), "b")
        self.assertIsInstance(z.literal(1).safe_parse_json(b"true"), Failure)
        self.assertEqual(z.enum([1.5]).parse_json(b"1.5"), 1.5)
        self.assertEqual(
            z.object({
                "x": z.integer(),
                "note": z.string().optional(),
            }).parse_json(b'{"x":1}'),
            {"x": 1},
        )
        self.assertEqual(
            z.object({
                "x": z.integer(),
                "note": z.string().optional(),
            }).parse_json(b'{"x":1,"extra":2}'),
            {"x": 1},
        )
        self.assertIsInstance(
            z.object({
                "x": z.integer(),
                "note": z.string().optional(),
            }).safe_parse_json(b'{"x":1,"note":null}'),
            Failure,
        )
        strict = z.object({"x": z.integer()}).strict()
        self.assertEqual(strict.parse_json(b'{"x":1}'), {"x": 1})
        strict_bad = strict.safe_parse_json(b'{"x":1,"extra":2}')
        self.assertIsInstance(strict_bad, Failure)
        self.assertEqual(strict_bad.error.issues[0].path, ("extra",))
        with self.assertRaises(TypeError):
            schema.parse_json(1)  # type: ignore[arg-type]

    def test_string_chain_is_ordered_and_immutable(self):
        base = z.string()
        trimmed = base.trim().min(2).max(4).lower()
        self.assertEqual(trimmed.parse(" AB "), "ab")
        self.assertEqual(base.parse(" AB "), " AB ")
        self.assertIsInstance(trimmed.safe_parse(" a "), Failure)
        self.assertEqual(z.string().upper().parse("ab"), "AB")
        self.assertIsInstance(z.string().regex(r"^a+$").safe_parse("b"), Failure)
        self.assertEqual(z.string().email().parse("alex@example.com"), "alex@example.com")
        for bad in ("alex", "a@b", "a @b.com", "a@b.com\n"):
            self.assertIsInstance(z.string().email().safe_parse(bad), Failure)

    def test_number_constraints(self):
        schema = z.number().min(1).max(10).int()
        self.assertEqual(schema.parse(3.0), 3.0)
        for bad in (0, 11, 1.5):
            self.assertIsInstance(schema.safe_parse(bad), Failure)
        self.assertIsInstance(z.integer().positive().safe_parse(0), Failure)
        self.assertEqual(z.integer().nonnegative().parse(0), 0)

        bounded = z.integer().gt(1).gte(2).lt(10).lte(9)
        for good in (2, 9):
            self.assertEqual(bounded.parse(good), good)
        for bad in (1, 10):
            self.assertIsInstance(bounded.safe_parse(bad), Failure)
        self.assertEqual(z.number().gt(0).lt(1).parse(0.5), 0.5)
        self.assertEqual(z.number().gte(0).lte(1).parse(0), 0)

        multiples = z.integer().multiple_of(3)
        for good in (-6, 0, 9):
            self.assertEqual(multiples.parse(good), good)
        for bad in (1, 10):
            self.assertIsInstance(multiples.safe_parse(bad), Failure)
        self.assertEqual(z.number().multiple_of(0.1).parse(0.3), 0.3)
        self.assertIsInstance(z.number().multiple_of(0.1).safe_parse(0.35), Failure)
        huge = 10**1000
        self.assertEqual(z.integer().multiple_of(2.0).parse(huge), huge)
        self.assertIsInstance(z.integer().multiple_of(3).safe_parse(huge + 1), Failure)

        at_i64_limit = z.integer().multiple_of(float(2**63))
        self.assertEqual(at_i64_limit.parse(2**63), 2**63)
        self.assertEqual(at_i64_limit.parse(2 * 2**63), 2 * 2**63)
        for bad in (2**63 - 1, 2**63 + 1024, 3 * 2**63 + 1):
            self.assertIsInstance(at_i64_limit.safe_parse(bad), Failure)
        float_divisor = int(1e300)
        beyond_i64 = z.integer().multiple_of(1e300)
        self.assertEqual(beyond_i64.parse(2 * float_divisor), 2 * float_divisor)
        self.assertIsInstance(
            beyond_i64.safe_parse(2 * float_divisor + 1), Failure,
        )

    def test_validation_errors_and_issues_pickle(self):
        error = z.string().safe_parse(1).error
        restored = pickle.loads(pickle.dumps(error))
        self.assertEqual(
            [(issue.code, issue.message) for issue in restored.issues],
            [(issue.code, issue.message) for issue in error.issues],
        )
        self.assertEqual(error.args, ("Validation failed",))

        issue = Issue("custom", "x", params={"values": [1]})
        self.assertEqual(pickle.loads(pickle.dumps(issue)), issue)
        self.assertEqual(copy.deepcopy(issue), issue)
        self.assertEqual(copy.deepcopy(error).issues, error.issues)

    def test_issue_hashing_uses_core_fields(self):
        issue = Issue("custom", "x", params={"values": [1]})
        same = Issue("custom", "x", params={"values": [1]})
        self.assertEqual(issue, same)
        self.assertEqual(hash(issue), hash(same))
        self.assertIsInstance(hash(issue), int)

    def test_issue_path_and_branches_are_tuples(self):
        issue = Issue("custom", "x", path=["a", 1])
        self.assertEqual(issue.path, ("a", 1))
        self.assertEqual(issue, Issue("custom", "x", path=("a", 1)))
        nested = Issue("custom", "y")
        parent = Issue("custom", "x", branches=[[nested]])
        self.assertEqual(parent.branches, ((nested,),))

    def test_builders_reject_non_schema_arguments(self):
        async def passthrough(value):
            return value

        cases = (
            ("union", lambda: z.union(z.string(), 1)),
            ("or_", lambda: z.string().or_(1)),
            ("pipe", lambda: z.string().pipe(1)),
            ("array", lambda: z.array(1)),
            ("tuple", lambda: z.tuple(z.string(), 1)),
            ("preprocess", lambda: z.preprocess(str, 1)),
            ("preprocess_async", lambda: z.preprocess_async(passthrough, 1)),
        )
        for name, build in cases:
            with self.subTest(builder=name), self.assertRaises(TypeError):
                build()

    def test_structured_issues_and_params(self):
        cases = [
            (z.string().min(3), "ab", "too_small",
             {"minimum": 3, "inclusive": True, "origin": "string"}),
            (z.string().max(3), "abcd", "too_big",
             {"maximum": 3, "inclusive": True, "origin": "string"}),
            (z.integer().min(18), 12, "too_small",
             {"minimum": 18, "inclusive": True, "origin": "number"}),
            (z.integer().max(18), 19, "too_big",
             {"maximum": 18, "inclusive": True, "origin": "number"}),
            (z.integer().gt(18), 18, "too_small",
             {"minimum": 18, "inclusive": False, "origin": "number"}),
            (z.integer().lt(18), 18, "too_big",
             {"maximum": 18, "inclusive": False, "origin": "number"}),
            (z.integer().multiple_of(3), 10, "not_multiple_of",
             {"divisor": 3, "origin": "number"}),
            (z.number().positive(), 0, "too_small",
             {"minimum": 0, "inclusive": False, "origin": "number"}),
            (z.number().int(), 1.5, "invalid_type", {"expected": "integer"}),
            (z.string().email(), "bad", "invalid_format", {"format": "email"}),
            (z.string().starts_with("ab"), "xab", "invalid_format",
             {"format": "starts_with", "prefix": "ab"}),
            (z.string().ends_with("bc"), "abx", "invalid_format",
             {"format": "ends_with", "suffix": "bc"}),
            (z.string().includes("bc"), "axc", "invalid_format",
             {"format": "includes", "substring": "bc"}),
            (z.string().ipv6(), "127.0.0.1", "invalid_format", {"format": "ipv6"}),
            (z.string().regex(r"^a+$"), "b", "invalid_format", {"format": "regex"}),
            (z.literal("a"), "b", "invalid_value", {"values": ("a",)}),
            (z.enum(["a", "b"]), "c", "invalid_value", {"values": ("a", "b")}),
            (z.integer().array().min(2), [1], "too_small",
             {"minimum": 2, "inclusive": True, "origin": "array"}),
            (z.tuple(z.integer()), [], "invalid_length", {"expected": 1}),
            (z.object({}), [], "invalid_type", {"expected": "dict with string keys"}),
            (z.record(z.integer()), {1: 1}, "invalid_key", {"expected": "string"}),
        ]
        for schema, value, code, params in cases:
            with self.subTest(code=code):
                result = schema.safe_parse(value)
                self.assertIsInstance(result, Failure)
                issue = result.error.issues[0]
                self.assertEqual(issue.code, code)
                self.assertEqual(issue.params, params)
                json.dumps(issue.to_dict())
        result = z.string().safe_parse()
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].code, "required")

    def test_message_overrides(self):
        cases = [
            (z.string().min(3, message="Too short"), "ab", "Too short"),
            (z.string().max(3, message="Too long"), "abcd", "Too long"),
            (z.string().email(message="Bad email"), "x", "Bad email"),
            (z.string().regex(r"^a+$", "Only a"), "b", "Only a"),
            (z.string().starts_with("a", message="Prefix"), "b", "Prefix"),
            (z.string().ends_with("a", message="Suffix"), "b", "Suffix"),
            (z.string().includes("a", message="Substring"), "b", "Substring"),
            (z.string().ipv6(message="Bad IPv6"), "x", "Bad IPv6"),
            (z.integer().min(5, message="Too small"), 4, "Too small"),
            (z.integer().max(5, message="Too big"), 6, "Too big"),
            (z.integer().gt(5, message="Greater"), 5, "Greater"),
            (z.integer().lt(5, message="Less"), 5, "Less"),
            (z.integer().multiple_of(2, message="Even only"), 3, "Even only"),
            (z.integer().positive(message="Positive only"), 0, "Positive only"),
            (z.integer().nonnegative(message="Nonnegative only"), -1, "Nonnegative only"),
            (z.number().int(message="Integer only"), 1.5, "Integer only"),
            (z.integer().array().min(2, message="Need two"), [1], "Need two"),
            (z.integer().array().max(1, message="Too many"), [1, 2], "Too many"),
            (z.integer().array().nonempty(message="Empty"), [], "Empty"),
        ]
        for schema, value, message in cases:
            with self.subTest(message=message):
                result = schema.safe_parse(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].message, message)

    def test_enum_reports_one_invalid_value_issue(self):
        result = z.enum(["a", "b"]).safe_parse("c")
        self.assertIsInstance(result, Failure)
        self.assertEqual(len(result.error.issues), 1)
        issue = result.error.issues[0]
        self.assertEqual(issue.code, "invalid_value")
        self.assertEqual(issue.params["values"], ("a", "b"))
        self.assertEqual(issue.message, "Expected one of: 'a', 'b'")
        for schema, value in (
            (z.enum([True]), 1),
            (z.enum([1]), True),
            (z.enum([1]), 1.0),
        ):
            self.assertIsInstance(schema.safe_parse(value), Failure)

    def test_string_formats(self):
        cases = (
            (z.string().url(), "https://example.com/path?q=1", "uri"),
            (
                z.string().uuid(),
                "123e4567-e89b-12d3-a456-426614174000",
                "uuid",
            ),
            (z.string().date(), "2026-10-20", "date"),
            (z.string().time(), "12:30:00", "time"),
            (z.string().datetime(), "2026-10-20T12:30:00Z", "date-time"),
            (z.string().ipv4(), "192.168.0.1", "ipv4"),
            (z.string().ipv6(), "2001:db8::1", "ipv6"),
            (z.string().ipv6(), "::ffff:192.0.2.1", "ipv6"),
            (z.string().hostname(), "example.com", "hostname"),
        )
        for schema, value, format_name in cases:
            with self.subTest(format=format_name):
                self.assertEqual(schema.parse(value), value)
                self.assertEqual(
                    schema.to_json_schema(),
                    {"type": "string", "format": format_name},
                )
        invalid = (
            (z.string().url(), "example.com"),
            (z.string().uuid(), "123e4567"),
            (z.string().date(), "20-10-2026"),
            (z.string().time(), "1230"),
            (z.string().datetime(), "2026-10-20"),
            (z.string().ipv4(), "999.1.1.1"),
            (z.string().ipv6(), "192.168.0.1"),
            (z.string().ipv6(), "gggg::1"),
            (z.string().ipv6(), "[::1]"),
            (z.string().hostname(), "-bad.com"),
        )
        for schema, value in invalid:
            with self.subTest(value=value):
                result = schema.safe_parse(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "invalid_format")
        self.assertEqual(
            z.string().url(message="Bad URL").safe_parse("x").error.issues[0].message,
            "Bad URL",
        )

    def test_string_calendar_dates(self):
        valid = (
            (z.string().date(), "2024-02-29"),
            (z.string().date(), "2000-02-29"),
            (z.string().datetime(), "2024-02-29T23:59:59Z"),
        )
        for schema, value in valid:
            with self.subTest(value=value):
                self.assertEqual(schema.parse(value), value)

        invalid = (
            (z.string().date(), "2026-02-29"),
            (z.string().date(), "2026-04-31"),
            (z.string().date(), "1900-02-29"),
            (z.string().date(), "0000-01-01"),
            (z.string().datetime(), "2026-02-29T12:00:00Z"),
        )
        for schema, value in invalid:
            with self.subTest(value=value):
                result = schema.safe_parse(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "invalid_format")

    def test_additional_string_formats(self):
        cases = (
            (z.string().ulid(), "01ARZ3NDEKTSV4RRFFQ69G5FAV", "ulid"),
            (z.string().cuid(), "cjld2cjxh0000qzrmn831i7rn", "cuid"),
            (z.string().cuid2(), "tz4a98xxat96iws9zmbrgj3a", "cuid2"),
            (z.string().nanoid(), "V1StGXR8_Z5jdHi6B-myT", "nanoid"),
            (
                z.string().jwt(),
                "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature",
                "jwt",
            ),
            (z.string().e164(), "+14155552671", "e164"),
        )
        for schema, value, format_name in cases:
            with self.subTest(format=format_name):
                self.assertEqual(schema.parse(value), value)
                self.assertEqual(
                    schema.to_json_schema(),
                    {"type": "string", "format": format_name},
                )

        invalid = (
            (z.string().ulid(), "01ARZ3NDEKTSV4RRFFQ69G5FA"),
            (z.string().ulid(), "81ARZ3NDEKTSV4RRFFQ69G5FAV"),
            (z.string().cuid(), "not-a-cuid"),
            (z.string().cuid2(), "1notacuid2"),
            (z.string().nanoid(), "short"),
            (z.string().jwt(), "only.two"),
            (z.string().e164(), "14155552671"),
            (z.string().e164(), "+0123"),
        )
        for schema, value in invalid:
            with self.subTest(value=value):
                result = schema.safe_parse(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "invalid_format")

        for schema, value in (
            (z.string().base64(), "aGVsbG8="),
            (z.string().base64url(), "aGVsbG8"),
        ):
            with self.subTest(value=value):
                self.assertEqual(schema.parse(value), value)
                self.assertEqual(
                    schema.to_json_schema(),
                    {"type": "string", "pattern": schema._node.args[0].pattern},
                )
        for schema, value in (
            (z.string().base64(), "not base64!"),
            (z.string().base64url(), "a+b/"),
        ):
            with self.subTest(value=value):
                self.assertIsInstance(schema.safe_parse(value), Failure)

    def test_set_and_map(self):
        values = z.set(z.integer().positive())
        self.assertEqual(values.parse({1, 2}), {1, 2})
        self.assertEqual(values.unwrap().parse(3), 3)

        wrong_type = values.safe_parse([1, 2])
        self.assertIsInstance(wrong_type, Failure)
        self.assertEqual(wrong_type.error.issues[0].code, "invalid_type")
        self.assertEqual(wrong_type.error.issues[0].params["expected"], "set")

        bad_item = values.safe_parse({0})
        self.assertIsInstance(bad_item, Failure)
        self.assertEqual(bad_item.error.issues[0].path, (0,))

        missing = values.safe_parse()
        self.assertIsInstance(missing, Failure)
        self.assertEqual(missing.error.issues[0].code, "required")

        collapsed = z.set(z.integer().transform(lambda value: value % 2))
        self.assertEqual(collapsed.parse({1, 3, 4}), {0, 1})
        self.assertEqual(
            z.object({"values": values}).parse({"values": {1, 2}}),
            {"values": {1, 2}},
        )
        with self.assertRaises(TypeError):
            z.set(z.integer().transform(lambda value: [value])).parse({1})

        mutable = {1, 2}

        def mutate(value):
            mutable.clear()
            return True

        self.assertEqual(
            z.set(z.integer().refine(mutate)).parse(mutable), {1, 2},
        )

        mapping = z.map(z.string().min(1), z.integer())
        self.assertEqual(mapping.parse({"a": 1}), {"a": 1})
        self.assertEqual(mapping.unwrap().parse(2), 2)
        bad_key = mapping.safe_parse({"": 1})
        self.assertIsInstance(bad_key, Failure)
        self.assertEqual(bad_key.error.issues[0].code, "too_small")
        bad_value = mapping.safe_parse({"a": "x"})
        self.assertIsInstance(bad_value, Failure)
        self.assertEqual(bad_value.error.issues[0].path, ("a",))
        self.assertIsInstance(mapping.safe_parse([("a", 1)]), Failure)
        self.assertIsInstance(mapping.safe_parse(), Failure)

        with self.assertRaises(TypeError):
            z.set("bad")
        with self.assertRaises(TypeError):
            z.map("bad", z.integer())
        with self.assertRaises(TypeError):
            z.map(z.string(), "bad")

        self.assertEqual(
            z.set(z.integer()).min(1).max(3).to_json_schema(),
            {
                "type": "array",
                "items": {"type": "integer"},
                "uniqueItems": True,
                "minItems": 1,
                "maxItems": 3,
            },
        )
        self.assertEqual(
            z.map(z.string(), z.integer()).to_json_schema(),
            {
                "type": "object",
                "propertyNames": {"type": "string"},
                "additionalProperties": {"type": "integer"},
            },
        )

        encoded_set = z.set(z.integer()).encode({1, 2})
        self.assertIsInstance(encoded_set, list)
        self.assertEqual(set(encoded_set), {1, 2})
        self.assertEqual(
            z.map(z.string(), z.integer()).encode({"a": 1}), {"a": 1},
        )
        codec = z.codec(z.string(), z.integer(), decode=int, encode=str)
        self.assertEqual(
            set(z.set(codec).encode({1, 2})), {"1", "2"},
        )
        self.assertEqual(
            z.map(z.string(), codec).encode({"a": 1}), {"a": "1"},
        )
        with self.assertRaises(TypeError):
            z.set(z.integer().transform(lambda value: value + 1)).encode({1})
        with self.assertRaises(TypeError):
            z.map(
                z.string(), z.integer().transform(lambda value: value + 1),
            ).encode({"a": 1})

    def test_set_and_bytes_lengths(self):
        values = z.set(z.integer()).min(2).max(3)
        self.assertEqual(values.parse({1, 2}), {1, 2})
        too_small = values.safe_parse({1})
        self.assertIsInstance(too_small, Failure)
        self.assertEqual(too_small.error.issues[0].code, "too_small")
        self.assertEqual(too_small.error.issues[0].params, {
            "minimum": 2, "inclusive": True, "origin": "set",
        })
        too_big = values.safe_parse({1, 2, 3, 4})
        self.assertIsInstance(too_big, Failure)
        self.assertEqual(too_big.error.issues[0].code, "too_big")
        self.assertEqual(too_big.error.issues[0].params, {
            "maximum": 3, "inclusive": True, "origin": "set",
        })
        self.assertEqual(z.set(z.string()).length(2).parse({"a", "b"}), {"a", "b"})
        self.assertIsInstance(z.set(z.string()).length(2).safe_parse({"a"}), Failure)
        with self.assertRaises(ValueError):
            z.set(z.integer()).min(-1)

        data = z.bytes().min(2).max(3)
        self.assertEqual(data.parse(b"ab"), b"ab")
        too_small = data.safe_parse(b"a")
        self.assertIsInstance(too_small, Failure)
        self.assertEqual(too_small.error.issues[0].params, {
            "minimum": 2, "inclusive": True, "origin": "bytes",
        })
        too_big = data.safe_parse(b"abcd")
        self.assertIsInstance(too_big, Failure)
        self.assertEqual(too_big.error.issues[0].params, {
            "maximum": 3, "inclusive": True, "origin": "bytes",
        })
        exact = z.bytes().length(2)
        self.assertEqual(exact.parse(b"ab"), b"ab")
        self.assertEqual(exact.encode(b"ab"), b"ab")
        with self.assertRaises(ValueError):
            z.bytes().length(1.5)  # type: ignore[arg-type]

    def test_wire_names(self):
        schema = z.object({
            "user_name": z.string().min(1).wire("userName"),
            "created_at": z.codecs.iso_datetime().wire("createdAt"),
        }).strict()
        value = schema.parse({
            "userName": "Alex", "createdAt": "2026-10-21T12:00:00",
        })
        self.assertEqual(value, {
            "user_name": "Alex",
            "created_at": dt.datetime(2026, 10, 21, 12, 0),
        })
        self.assertEqual(schema.encode(value), {
            "userName": "Alex", "createdAt": "2026-10-21T12:00:00",
        })
        self.assertEqual(
            schema.parse_json('{"userName": "Alex", "createdAt": "2026-10-21T12:00:00"}'),
            value,
        )
        wrong = schema.safe_parse({
            "user_name": "Alex", "createdAt": "2026-10-21T12:00:00",
        })
        self.assertIsInstance(wrong, Failure)
        self.assertIn(
            "unrecognized_key", [issue.code for issue in wrong.error.issues],
        )
        path_failure = z.object({
            "user_name": z.string().min(3).wire("userName"),
        }).safe_parse({"userName": "x"})
        self.assertIsInstance(path_failure, Failure)
        self.assertEqual(path_failure.error.issues[0].path, ("userName",))

        stripped = z.object({"name": z.string().wire("displayName")})
        self.assertEqual(stripped.parse({"displayName": "Alex", "name": "x"}), {
            "name": "Alex",
        })
        passthrough = stripped.passthrough()
        self.assertEqual(
            passthrough.parse({"displayName": "Alex", "name": "shadow"}),
            {"name": "Alex"},
        )
        self.assertEqual(
            passthrough.parse({"displayName": "Alex", "extra": 1}),
            {"name": "Alex", "extra": 1},
        )
        catchall = z.object({
            "name": z.string().wire("displayName"),
        }).catchall(z.integer())
        self.assertEqual(
            catchall.parse({"displayName": "Alex", "extra": 1}),
            {"name": "Alex", "extra": 1},
        )
        self.assertEqual(
            catchall.parse({"displayName": "Alex", "name": 2}),
            {"name": "Alex"},
        )

        optional = z.object({
            "name": z.string().wire("displayName").optional(),
        })
        self.assertEqual(optional.parse({}), {})
        self.assertEqual(optional.parse({"displayName": "Alex"}), {"name": "Alex"})
        self.assertEqual(
            z.object({
                "name": z.string().optional().wire("displayName"),
            }).parse({"displayName": "Alex"}),
            {"name": "Alex"},
        )
        partial = z.object({
            "name": z.string().min(2).wire("displayName"),
        }).partial()
        self.assertEqual(partial.parse({}), {})
        self.assertEqual(partial.parse({"displayName": "Alex"}), {"name": "Alex"})
        self.assertEqual(partial.keyof().parse("name"), "name")
        self.assertIsInstance(partial.keyof().safe_parse("displayName"), Failure)

        with self.assertRaises(TypeError):
            z.string().wire(1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            z.string().wire("a").wire("b")
        with self.assertRaises(ValueError):
            z.object({
                "a": z.string().wire("x"), "b": z.string().wire("x"),
            })
        with self.assertRaises(ValueError):
            z.object({"a": z.string().wire("b"), "b": z.string()})
        with self.assertRaises(ValueError):
            z.discriminated_union("kind", {
                "a": z.object({"kind": z.string().wire("type")}),
            })

        codec = z.codec(z.string().min(1), z.integer(), decode=int, encode=str)
        wired_codec = z.object({"count": codec.wire("countValue")})
        self.assertEqual(wired_codec.parse({"countValue": "3"}), {"count": 3})
        self.assertEqual(wired_codec.encode({"count": 3}), {"countValue": "3"})

        plain = z.object({
            "user_name": z.string().wire("userName"),
            "age": z.integer().wire("userAge"),
        })
        self.assertEqual(plain.to_json_schema(io="input"), {
            "type": "object",
            "properties": {
                "userName": {"type": "string"},
                "userAge": {"type": "integer"},
            },
            "required": ["userName", "userAge"],
        })
        self.assertEqual(plain.to_json_schema(io="output"), {
            "type": "object",
            "properties": {
                "user_name": {"type": "string"},
                "age": {"type": "integer"},
            },
            "required": ["user_name", "age"],
            "additionalProperties": False,
        })

        class User(TypedDict):
            user_name: str

        typed = z.typed_object(User, {
            "user_name": z.string().optional().wire("userName"),
        })
        required = typed.safe_parse({})
        self.assertIsInstance(required, Failure)
        self.assertEqual(required.error.issues[0].code, "required")
        self.assertEqual(required.error.issues[0].path, ("user_name",))

    def test_typed_object_and_brand(self):
        class User(TypedDict):
            name: str
            age: int
            nickname: NotRequired[str]

        schema = z.typed_object(User, {
            "name": z.string().min(1),
            "age": z.integer().gte(0),
        })
        self.assertIsInstance(schema, z.TypedObjectSchema)
        self.assertEqual(
            schema.parse({"name": "Alex", "age": 30}),
            {"name": "Alex", "age": 30},
        )
        self.assertEqual(
            schema.safe_parse({"name": "", "age": 30}).error.issues[0].code,
            "too_small",
        )
        self.assertEqual(
            to_json_schema(schema),
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "age": {"type": "integer", "minimum": 0},
                },
                "required": ["name", "age"],
                "additionalProperties": False,
            },
        )

        strict = schema.strict()
        self.assertIsInstance(strict, z.TypedObjectSchema)
        self.assertIsInstance(
            strict.safe_parse({"name": "Alex", "age": 30, "extra": 1}),
            Failure,
        )
        self.assertIsInstance(schema.partial(), z.ObjectSchema)
        self.assertEqual(schema.required().parse({"name": "Alex", "age": 30}), {
            "name": "Alex", "age": 30,
        })

        class Partial(TypedDict, total=False):
            name: str

        self.assertEqual(z.typed_object(Partial, {}).parse({}), {})

        class Mixed(TypedDict, total=False):
            id: Required[int]
            name: str

        mixed = z.typed_object(Mixed, {"id": z.integer()})
        self.assertEqual(mixed.parse({"id": 1}), {"id": 1})

        with self.assertRaises(TypeError):
            z.typed_object(dict, {})
        with self.assertRaises(ValueError):
            z.typed_object(User, {"name": z.string()})
        with self.assertRaises(ValueError):
            z.typed_object(User, {
                "name": z.string(),
                "age": z.integer(),
                "extra": z.string(),
            })
        with self.assertRaises(TypeError):
            z.typed_object(User, {"name": "bad", "age": z.integer()})

        UserId = NewType("UserId", int)
        base = z.integer().positive()
        branded = base.brand(UserId)
        self.assertEqual(branded.parse(3), 3)
        self.assertIsInstance(branded.safe_parse(0), Failure)
        self.assertIs(branded.unwrap(), base)
        with self.assertRaises(TypeError):
            z.integer().brand("bad")
        with self.assertRaises(TypeError):
            z.integer().brand(lambda value: value)

        codec = z.codec(z.string(), z.integer(), decode=int, encode=str)
        branded_codec = codec.brand(UserId)
        self.assertEqual(branded_codec.decode("3"), 3)
        self.assertEqual(branded_codec.encode(3), "3")

    def test_typed_object_required_output(self):
        class User(TypedDict, total=False):
            age: Required[int]
            nickname: str

        field = z.integer().optional()
        schema = z.typed_object(User, {
            "age": field, "nickname": z.string().optional(),
        }).describe("User")
        for value in ({}, {"age": MISSING}):
            failure = schema.safe_parse(value)
            self.assertIsInstance(failure, Failure)
            self.assertEqual(
                [(issue.code, issue.path) for issue in failure.error.issues],
                [("required", ("age",))],
            )
        self.assertEqual(schema.parse({"age": 1}), {"age": 1})
        self.assertEqual(schema.parse({"age": 1, "nickname": "x"}), {
            "age": 1, "nickname": "x",
        })
        self.assertIsInstance(schema.safe_parse({"age": None}), Failure)
        self.assertIs(field.parse(), MISSING)
        self.assertEqual(z.object({"age": field}).parse({}), {})
        self.assertEqual(schema.partial().parse({}), {})
        self.assertEqual(schema.extend({"age": field}).parse({}), {})
        for rebuilt in (
            schema.strict(), schema.strip(), schema.passthrough(), schema.catchall(z.integer()),
        ):
            with self.subTest(policy=rebuilt.unknown_keys):
                self.assertIsInstance(rebuilt, z.TypedObjectSchema)
                self.assertEqual(rebuilt.metadata, {"description": "User"})
                self.assertIsInstance(rebuilt.safe_parse({}), Failure)
                self.assertEqual(rebuilt.parse({"age": 1}), {"age": 1})

        defaults = z.typed_object(User, {"age": z.integer().default(7)})
        self.assertEqual(defaults.parse({}), {"age": 7})
        self.assertEqual(defaults.strict().parse({}), {"age": 7})
        factory_calls = []
        factory = z.typed_object(User, {
            "age": z.integer().default_factory(lambda: factory_calls.append(1) or 8),
        })
        self.assertEqual(factory.parse({}), {"age": 8})
        self.assertEqual(factory_calls, [1])
        self.assertEqual(factory.parse({"age": 9}), {"age": 9})
        self.assertEqual(factory_calls, [1])
        self.assertEqual(
            z.typed_object(User, {"age": z.integer().nullable()}).parse({"age": None}),
            {"age": None},
        )
        transformed = z.typed_object(User, {
            "age": z.integer().transform(lambda _: MISSING),
        })
        self.assertIsInstance(transformed.safe_parse({"age": 1}), Failure)
        nested = z.object({"user": schema, "label": z.string()})
        failure = nested.safe_parse({"user": {}, "label": 1})
        self.assertEqual(
            [(issue.code, issue.path) for issue in failure.error.issues],
            [("required", ("user", "age")), ("invalid_type", ("label",))],
        )
        json.dumps(failure.error.to_dict())
        for data in ('{}', '{"age": 1}', '{"age": null}'):
            parsed_json = schema.safe_parse_json(data)
            parsed_python = schema.safe_parse(json.loads(data))
            if isinstance(parsed_python, Failure):
                self.assertEqual(parsed_json.error.to_dict(), parsed_python.error.to_dict())
            else:
                self.assertEqual(parsed_json.data, parsed_python.data)

    def test_typed_object_postponed_key_qualifiers(self):
        namespace = {"__name__": __name__}
        exec(
            "from __future__ import annotations\n"
            "from typing import Annotated, NotRequired, Required, TypedDict\n"
            "class Mixed(TypedDict, total=False):\n"
            "    age: Required[int]\n"
            "    nullable: Annotated[Required[int | None], 'metadata']\n"
            "    nickname: NotRequired[str]\n"
            "    unresolved: MissingValueType\n"
            "class Total(TypedDict):\n"
            "    age: int\n"
            "    nickname: NotRequired[str]\n",
            namespace,
        )
        schema = z.typed_object(namespace["Mixed"], {
            "age": z.integer().optional(),
            "nullable": z.integer().nullable().optional(),
        })
        failure = schema.safe_parse({})
        self.assertEqual([issue.path for issue in failure.error.issues], [
            ("age",), ("nullable",),
        ])
        self.assertEqual(schema.parse({"age": 1, "nullable": None}), {
            "age": 1, "nullable": None,
        })
        self.assertEqual(
            z.typed_object(namespace["Total"], {"age": z.integer()}).parse({"age": 1}),
            {"age": 1},
        )
        with self.assertRaisesRegex(ValueError, "missing required keys"):
            z.typed_object(namespace["Mixed"], {"nullable": z.integer().nullable()})

    def test_typed_object_required_output_json_schema(self):
        class Count(TypedDict):
            value: int

        cases = (
            (z.integer().optional(), False),
            (z.integer().optional().nullable(), False),
            (z.integer().default(1), True),
            (z.integer().optional().default(1), True),
            (z.integer().default(1).optional(), False),
            (z.union(z.integer().optional(), z.integer().default(1)), False),
            (z.union(z.integer().default(1), z.integer().optional()), True),
        )
        for field, accepts_missing in cases:
            with self.subTest(field=field):
                schema = z.typed_object(Count, {"value": field})
                result = schema.safe_parse({})
                if accepts_missing:
                    self.assertEqual(result.data, {"value": 1})
                else:
                    self.assertIsInstance(result, Failure)
                for target in ("draft-2020-12", "openapi-3.0"):
                    output = schema.to_json_schema(io="output", target=target)
                    self.assertEqual(output["required"], ["value"])
                    input_schema = schema.to_json_schema(io="input", target=target)
                    self.assertEqual(
                        input_schema.get("required", []),
                        [] if accepts_missing else ["value"],
                    )
        field = z.integer().min(0).default(5).describe("Count")
        schema = z.typed_object(Count, {"value": field})
        self.assertEqual(schema.to_json_schema()["properties"]["value"], {
            "type": "integer", "minimum": 0, "default": 5, "description": "Count",
        })
        codec = z.codec(z.string(), z.integer().min(0), decode=int, encode=str)
        schema = z.typed_object(Count, {"value": codec})
        self.assertEqual(schema.parse({"value": "2"}), {"value": 2})
        self.assertEqual(schema.to_json_schema(io="input")["properties"]["value"], {
            "type": "string",
        })
        self.assertEqual(schema.to_json_schema(io="output")["properties"]["value"], {
            "type": "integer", "minimum": 0,
        })

    def test_string_predicates(self):
        schema = z.string().starts_with("ab").ends_with("yz").includes("cd")
        self.assertEqual(schema.parse("abcdyz"), "abcdyz")
        for value in ("xabcdyz", "abcdy", "abyz", ""):
            with self.subTest(value=value):
                self.assertIsInstance(schema.safe_parse(value), Failure)
        self.assertEqual(z.string().trim().starts_with("a").parse(" a "), "a")
        self.assertEqual(z.string().upper().ends_with("B").parse("ab"), "AB")
        self.assertEqual(z.string().includes("").parse("anything"), "anything")
        self.assertEqual(z.string().starts_with("😀").parse("😀x"), "😀x")
        self.assertEqual(z.string().includes("é").parse("xéy"), "xéy")
        result = z.string().starts_with("ab").safe_parse("xab")
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].message, "Must start with 'ab'")

    def test_config_formats(self):
        duration = z.string().duration()
        for value in ("PT15M", "P1D", "P2W", "-PT0.5S", "P1DT2H3M4.5S"):
            self.assertEqual(duration.parse(value), value)
        for value in ("P", "P1Y", "P1M", "PT", "15M", "P1.5D", "P1WT1H"):
            result = duration.safe_parse(value)
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].code, "invalid_format")
            self.assertEqual(result.error.issues[0].params["format"], "duration")

        http_url = z.string().http_url()
        for value in ("http://example.com", "HTTPS://EXAMPLE.COM/x"):
            self.assertEqual(http_url.parse(value), value)
        for value in ("ftp://example.com", "http://", "example.com", "http://a b"):
            result = http_url.safe_parse(value)
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].params["format"], "http_url")

        hex_schema = z.string().hex()
        for value in ("deadBEEF", "0", "abc"):
            self.assertEqual(hex_schema.parse(value), value)
        for value in ("", "xyz", "12 34", "0x12"):
            result = hex_schema.safe_parse(value)
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].params["format"], "hex")

        cidrv4 = z.string().cidrv4()
        for value in ("10.0.0.0/8", "0.0.0.0/0", "192.168.1.1/32"):
            self.assertEqual(cidrv4.parse(value), value)
        for value in (
            "10.0.0.0", "10.0.0.0/33", "10.0.0.01/8",
            "10.0.0.0/08", "10.0.0.0/8/9",
        ):
            result = cidrv4.safe_parse(value)
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].code, "invalid_format")
            self.assertEqual(result.error.issues[0].params["format"], "cidrv4")

        cidrv6 = z.string().cidrv6()
        for value in ("2001:db8::/32", "::/0", "::1/128", "::ffff:192.0.2.0/120"):
            self.assertEqual(cidrv6.parse(value), value)
        for value in ("2001:db8::", "::/129", "gg::/1", "::/0128"):
            result = cidrv6.safe_parse(value)
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].params["format"], "cidrv6")

        self.assertEqual(
            z.string().cidrv4(message="Bad CIDR").safe_parse("x")
            .error.issues[0].message,
            "Bad CIDR",
        )
        self.assertEqual(cidrv4.encode("10.0.0.0/8"), "10.0.0.0/8")
        self.assertEqual(
            cidrv4.to_json_schema(), {"type": "string", "format": "cidrv4"},
        )
        self.assertEqual(
            cidrv6.to_json_schema(), {"type": "string", "format": "cidrv6"},
        )
        for schema in (duration, http_url, hex_schema):
            self.assertIn("pattern", schema.to_json_schema())

    def test_python_scalars(self):
        day = dt.date(2026, 10, 20)
        moment = dt.datetime(2026, 10, 20, 12, 30)
        clock = dt.time(12, 30)
        delta = dt.timedelta(days=1)
        amount = decimal.Decimal("1.50")
        self.assertEqual(z.date().parse(day), day)
        self.assertIsInstance(z.date().safe_parse(moment), Failure)
        self.assertIsInstance(z.date().safe_parse("2026-10-20"), Failure)
        self.assertEqual(z.datetime().parse(moment), moment)
        self.assertIsInstance(z.datetime().safe_parse(day), Failure)
        self.assertEqual(z.time().parse(clock), clock)
        self.assertIsInstance(z.time().safe_parse(moment), Failure)
        self.assertEqual(z.timedelta().parse(delta), delta)
        self.assertEqual(z.decimal().parse(amount), amount)
        self.assertIsInstance(z.decimal().safe_parse(1.5), Failure)
        self.assertEqual(z.bytes().parse(b"abc"), b"abc")
        self.assertIsInstance(z.bytes().safe_parse(bytearray(b"abc")), Failure)
        path = pathlib.Path("/tmp/example")
        self.assertEqual(z.path().parse(path), path)
        self.assertEqual(
            z.path().parse(pathlib.PurePath("x")), pathlib.PurePath("x"),
        )
        self.assertIsInstance(z.path().safe_parse("/tmp/example"), Failure)

        payload = {"a": [1, True, None, 1.5, "x"]}
        self.assertEqual(z.json().parse(payload), payload)
        for bad in ({1: "x"}, {1, 2}, float("nan"), object()):
            self.assertIsInstance(z.json().safe_parse(bad), Failure)
        cyclic = []
        cyclic.append(cyclic)
        with self.assertRaises(RecursionError):
            z.json().safe_parse(cyclic)

        class Color(enum.Enum):
            RED = "red"
            BLUE = "blue"

        self.assertIs(z.native_enum(Color).parse(Color.RED), Color.RED)
        self.assertIsInstance(z.native_enum(Color).safe_parse("red"), Failure)
        self.assertEqual(
            z.native_enum(Color).to_json_schema(),
            {"enum": ["red", "blue"]},
        )
        with self.assertRaises(TypeError):
            z.native_enum("not an enum")
        with self.assertRaises(ValueError):
            class Empty(enum.Enum):
                pass

            z.native_enum(Empty)

    def test_coercion(self):
        self.assertEqual(z.coerce.string().parse("x"), "x")
        self.assertEqual(z.coerce.string().parse(3), "3")
        self.assertEqual(z.coerce.string().parse(3.5), "3.5")
        for bad in (True, None, [1]):
            self.assertIsInstance(z.coerce.string().safe_parse(bad), Failure)

        self.assertEqual(z.coerce.number().parse("3"), 3)
        self.assertEqual(z.coerce.number().parse("3.5"), 3.5)
        self.assertEqual(z.coerce.number().parse(" 42 "), 42)
        self.assertEqual(z.coerce.number().parse(3), 3)
        self.assertEqual(z.coerce.number().parse(3.5), 3.5)
        huge = "1" + "0" * 1000
        self.assertEqual(z.coerce.number().parse(huge), int(huge))
        for bad in (True, None, "x", "nan", "inf", ""):
            self.assertIsInstance(z.coerce.number().safe_parse(bad), Failure)

        self.assertEqual(z.coerce.integer().parse("3"), 3)
        self.assertEqual(z.coerce.integer().parse(3), 3)
        self.assertEqual(z.coerce.integer().parse(3.0), 3)
        for bad in ("3.5", 3.5, True, None):
            self.assertIsInstance(z.coerce.integer().safe_parse(bad), Failure)

        for value, expected in (
            (True, True),
            (False, False),
            (1, True),
            (0, False),
            ("true", True),
            ("FALSE", False),
            (" yes ", True),
        ):
            with self.subTest(value=value):
                self.assertIs(z.coerce.boolean().parse(value), expected)
        for bad in (2, None, "maybe"):
            self.assertIsInstance(z.coerce.boolean().safe_parse(bad), Failure)

        self.assertIsInstance(z.coerce.number().safe_parse(), Failure)
        self.assertEqual(z.coerce.number().min(5).parse("10"), 10)
        self.assertIsInstance(z.coerce.number().min(5).safe_parse("3"), Failure)
        self.assertEqual(z.coerce.number().default(5).parse(), 5)
        self.assertEqual(
            z.coerce.number().meta({"title": "Number"}).metadata["title"],
            "Number",
        )

    def test_stringbool(self):
        schema = z.string().stringbool()
        self.assertIs(schema.parse("true"), True)
        self.assertIs(schema.parse("FALSE"), False)
        self.assertIs(schema.parse("1"), True)
        self.assertIs(schema.parse("0"), False)
        self.assertIs(z.string().trim().stringbool().parse(" yes "), True)
        for bad in ("maybe", "2", ""):
            self.assertIsInstance(schema.safe_parse(bad), Failure)
        self.assertIsInstance(schema.safe_parse(), Failure)
        result = schema.safe_parse("maybe")
        self.assertEqual(result.error.issues[0].code, "invalid_value")
        self.assertEqual(
            result.error.issues[0].params["values"],
            ("true", "1", "yes", "on", "false", "0", "no", "off"),
        )

        custom = z.string().stringbool(
            truthy=("Y",), falsy=("N",), case_sensitive=True,
        )
        self.assertIs(custom.parse("Y"), True)
        self.assertIs(custom.parse("N"), False)
        self.assertIsInstance(custom.safe_parse("y"), Failure)
        insensitive = z.string().stringbool(truthy=("Y",), falsy=("N",))
        self.assertIs(insensitive.parse("y"), True)
        self.assertEqual(
            z.string().stringbool(message="Not a boolean").safe_parse("x").error
            .issues[0].message,
            "Not a boolean",
        )
        with self.assertRaises(ValueError):
            z.string().stringbool(truthy=("a",), falsy=("A",))
        with self.assertRaises(ValueError):
            z.string().stringbool(truthy=(), falsy=("no",))
        with self.assertRaises(TypeError):
            z.string().stringbool(truthy=(1,))
        with self.assertRaises(TypeError):
            z.string().stringbool(case_sensitive=1)

    def test_discriminated_union(self):
        schema = z.discriminated_union("kind", {
            "created": z.object({"kind": z.literal("created"), "id": z.integer()}),
            "deleted": z.object({
                "kind": z.literal("deleted"),
                "id": z.integer(),
                "reason": z.string(),
            }),
        })
        self.assertEqual(
            schema.parse({"kind": "created", "id": 1}),
            {"kind": "created", "id": 1},
        )
        self.assertEqual(
            schema.parse({"kind": "deleted", "id": 2, "reason": "gone"}),
            {"kind": "deleted", "id": 2, "reason": "gone"},
        )

        unknown = schema.safe_parse({"kind": "unknown", "id": 3})
        self.assertIsInstance(unknown, Failure)
        issue = unknown.error.issues[0]
        self.assertEqual(issue.code, "invalid_value")
        self.assertEqual(issue.path, ("kind",))
        self.assertEqual(issue.params, {"values": ("created", "deleted")})

        missing = schema.safe_parse({"id": 4})
        self.assertIsInstance(missing, Failure)
        self.assertEqual(missing.error.issues[0].code, "required")
        self.assertEqual(missing.error.issues[0].path, ("kind",))

        non_dict = schema.safe_parse([])
        self.assertIsInstance(non_dict, Failure)
        self.assertEqual(non_dict.error.issues[0].code, "invalid_type")
        self.assertEqual(
            non_dict.error.issues[0].params, {"expected": "dict with string keys"},
        )

        bad_branch = schema.safe_parse({"kind": "created", "id": "bad"})
        self.assertIsInstance(bad_branch, Failure)
        self.assertEqual(bad_branch.error.issues[0].path, ("id",))

        nested = z.object({"event": schema}).safe_parse({
            "event": {"kind": "deleted", "id": 2},
        })
        self.assertIsInstance(nested, Failure)
        self.assertEqual(nested.error.issues[0].path, ("event", "reason"))

        self.assertIsInstance(schema.safe_parse({"kind": True, "id": 1}), Failure)
        single = z.discriminated_union("kind", {
            "a": z.object({"kind": z.literal("a")}),
        })
        self.assertEqual(single.parse({"kind": "a"}), {"kind": "a"})
        stripped = z.discriminated_union("kind", {
            "a": z.object({"id": z.integer()}),
        })
        self.assertEqual(stripped.parse({"kind": "a", "id": 1}), {"id": 1})

        for fn in (
            lambda: z.discriminated_union(1, {"a": z.object({})}),
            lambda: z.discriminated_union("kind", {}),
            lambda: z.discriminated_union("kind", {1: z.object({})}),
            lambda: z.discriminated_union("kind", {"a": "not a schema"}),
        ):
            with self.subTest(fn=fn), self.assertRaises((TypeError, ValueError)):
                fn()

    def test_fallbacks_nonoptional_and_overwrite(self):
        self.assertEqual(z.integer().catch(0).parse("bad"), 0)
        self.assertEqual(z.integer().catch(0).parse(1), 1)
        self.assertEqual(z.string().catch("x").parse(), "x")
        self.assertEqual(z.integer().catch(lambda: 5).parse("bad"), 5)
        self.assertEqual(
            z.integer().refine(lambda value: value > 0, "positive").catch(0).parse(-1),
            0,
        )
        self.assertEqual(
            z.object({"x": z.integer().catch(0)}).parse({}), {"x": 0},
        )
        fallback = []
        schema = z.array(z.integer()).catch(fallback)
        first = schema.parse("bad")
        first.append(1)
        self.assertEqual(fallback, [])
        self.assertEqual(schema.parse("bad"), [])
        with self.assertRaises(ZeroDivisionError):
            z.integer().transform(lambda value: 1 / 0).catch(0).safe_parse(1)

        self.assertIsInstance(
            z.string().optional().nonoptional().safe_parse(), Failure,
        )
        self.assertEqual(z.string().optional().nonoptional().parse("x"), "x")
        self.assertEqual(z.string().overwrite(str.upper).parse("ab"), "AB")
        with self.assertRaises(ZeroDivisionError):
            z.integer().overwrite(lambda value: 1 / 0).safe_parse(1)

    def test_object_required_and_keyof(self):
        base = z.object({
            "a": z.string().optional(),
            "b": z.string().default("x"),
        }).meta({"title": "Record"})
        required = base.required()
        self.assertEqual(required.metadata["title"], "Record")
        self.assertIsInstance(required.safe_parse({}), Failure)
        self.assertEqual(
            required.parse({"a": "a", "b": "b"}), {"a": "a", "b": "b"},
        )
        self.assertEqual(base.required().partial().parse({}), {})

        keyof = z.object({"a": z.integer(), "b": z.string()}).keyof()
        self.assertEqual(keyof.parse("a"), "a")
        bad = keyof.safe_parse("c")
        self.assertIsInstance(bad, Failure)
        self.assertEqual(bad.error.issues[0].code, "invalid_value")
        self.assertEqual(bad.error.issues[0].params, {"values": ("a", "b")})
        with self.assertRaises(ValueError):
            z.object({}).keyof()

    def test_exact_length(self):
        self.assertEqual(z.string().length(2).parse("ab"), "ab")
        for bad in ("a", "abc"):
            self.assertIsInstance(z.string().length(2).safe_parse(bad), Failure)
        self.assertEqual(z.array(z.integer()).length(1).parse([1]), [1])
        for bad in ([], [1, 2]):
            self.assertIsInstance(
                z.array(z.integer()).length(1).safe_parse(bad), Failure,
            )
        result = z.string().length(2, message="Exactly two").safe_parse("a")
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].message, "Exactly two")
        with self.assertRaises(ValueError):
            z.string().length(-1)

    def test_unwrap_and_validate(self):
        base = z.string()
        self.assertIs(base.optional().unwrap(), base)
        self.assertIs(base.nullable().unwrap(), base)
        self.assertIs(base.default("x").unwrap(), base)
        self.assertIs(base.nonoptional().unwrap(), base)
        self.assertIs(base.catch("x").unwrap(), base)
        self.assertIs(base.overwrite(str.upper).unwrap(), base)
        self.assertIs(base.transform(str.upper).unwrap(), base)
        self.assertIs(base.array().unwrap(), base)
        self.assertIs(z.record(base).unwrap(), base)
        with self.assertRaises(TypeError):
            base.unwrap()
        self.assertTrue(z.integer().validate(1))
        self.assertFalse(z.integer().validate("x"))
        self.assertFalse(z.integer().validate())
        with self.assertRaises(ZeroDivisionError):
            z.integer().transform(lambda value: 1 / 0).validate(1)

    def test_intersection(self):
        left = z.object({"a": z.string()})
        right = z.object({"b": z.integer()})
        schema = z.intersection(left, right)
        self.assertEqual(
            schema.parse({"a": "x", "b": 1}), {"a": "x", "b": 1},
        )
        both = schema.safe_parse({"a": 1, "b": "x"})
        self.assertIsInstance(both, Failure)
        self.assertEqual([i.path for i in both.error.issues], [("a",), ("b",)])
        one = schema.safe_parse({"a": "x", "b": "x"})
        self.assertIsInstance(one, Failure)
        self.assertEqual([i.path for i in one.error.issues], [("b",)])
        missing = schema.safe_parse()
        self.assertIsInstance(missing, Failure)
        self.assertEqual(missing.error.issues[0].code, "required")
        self.assertIs(schema.optional().parse(), MISSING)

        nested = z.intersection(
            z.object({"profile": z.object({"a": z.string()})}),
            z.object({"profile": z.object({"b": z.integer()})}),
        )
        self.assertEqual(
            nested.parse({"profile": {"a": "x", "b": 1}}),
            {"profile": {"a": "x", "b": 1}},
        )
        precedence = z.intersection(
            z.object({"x": z.string().transform(lambda value: "left")}),
            z.object({"x": z.string().transform(lambda value: "right")}),
        )
        self.assertEqual(precedence.parse({"x": "value"}), {"x": "right"})

        non_dict = z.intersection(z.string(), z.string()).safe_parse("x")
        self.assertIsInstance(non_dict, Failure)
        self.assertEqual(
            non_dict.error.issues[0].code, "invalid_intersection_types",
        )

        self.assertEqual(
            z.object({"a": z.string()}).and_(
                z.object({"b": z.integer()}),
            ).parse({"a": "x", "b": 1}),
            {"a": "x", "b": 1},
        )
        self.assertIs(schema.left, left)
        self.assertIs(schema.right, right)
        decorated = schema.meta({"title": "Both"})
        self.assertEqual(decorated.metadata["title"], "Both")
        self.assertIs(decorated.left, left)
        with self.assertRaises(TypeError):
            z.intersection("left", "right")
        with self.assertRaises(TypeError):
            left.and_("bad")

    def test_error_helpers(self):
        schema = z.object({
            "name": z.string().min(3),
            "tags": z.string().array(),
            "profile": z.object({"age": z.integer().positive()}),
        })
        result = schema.safe_parse({
            "name": "x", "tags": ["ok", 1], "profile": {"age": 0},
        })
        self.assertIsInstance(result, Failure)
        error = result.error
        self.assertEqual(error.flatten(), {
            "form_errors": [],
            "field_errors": {
                "name": ["Must contain at least 3 characters"],
                "tags": ["Expected string"],
                "profile": ["Must be positive"],
            },
        })
        tree = error.treeify()
        self.assertEqual(
            tree["properties"]["name"]["errors"],
            ["Must contain at least 3 characters"],
        )
        self.assertEqual(
            tree["properties"]["tags"]["items"][1]["errors"],
            ["Expected string"],
        )
        self.assertEqual(
            tree["properties"]["profile"]["properties"]["age"]["errors"],
            ["Must be positive"],
        )
        pretty = error.prettify().splitlines()
        self.assertIn("name: Must contain at least 3 characters", pretty)
        self.assertIn("tags.1: Expected string", pretty)
        self.assertIn("profile.age: Must be positive", pretty)
        with self.assertRaises(TypeError):
            error.issues[0].params["minimum"] = 0

    def test_parse_error_map(self):
        calls: list[str] = []

        def explain(issue):
            calls.append(issue.message)
            if issue.code == "too_small" and issue.path == ("age",):
                return f"Age must be at least {issue.params['minimum']}."
            return issue.message

        schema = z.object({
            "age": z.integer().min(18),
            "name": z.string().min(1),
        })
        result = schema.safe_parse({"age": 12, "name": ""}, error=explain)
        self.assertIsInstance(result, Failure)
        self.assertEqual(calls, [])

        self.assertEqual(
            [issue.message for issue in result.error.issues],
            ["Age must be at least 18.", "Must contain at least 1 characters"],
        )
        self.assertEqual(
            calls, ["Must be at least 18", "Must contain at least 1 characters"],
        )
        self.assertEqual(
            result.error.flatten()["field_errors"]["age"],
            ["Age must be at least 18."],
        )
        self.assertEqual(
            result.error.to_dict()["issues"][0]["message"],
            "Age must be at least 18.",
        )
        self.assertIn(
            "name: Must contain at least 1 characters",
            result.error.prettify(),
        )
        self.assertEqual(len(calls), 2)

        raised_calls: list[str] = []

        def raised(issue):
            raised_calls.append(issue.code)
            return "mapped"

        with self.assertRaises(ValidationError) as caught:
            z.string().parse(1, error=raised)
        self.assertEqual(raised_calls, [])
        self.assertEqual(str(caught.exception), "<root>: mapped")
        self.assertEqual(raised_calls, ["invalid_type"])

        json_calls: list[str] = []

        def json_error(issue):
            json_calls.append(issue.code)
            return "Bad JSON"

        json_result = z.string().safe_parse_json("not json", error=json_error)
        self.assertIsInstance(json_result, Failure)
        self.assertEqual(json_calls, [])
        self.assertEqual(json_result.error.issues[0].code, "invalid_format")
        self.assertEqual(json_result.error.issues[0].message, "Bad JSON")
        self.assertEqual(json_calls, ["invalid_format"])

        codec = z.codec(
            z.string().regex(r"^\d+$"), z.integer(), decode=int, encode=str,
        )
        codec_result = codec.safe_decode("x", error=lambda issue: "digits only")
        self.assertEqual(codec_result.error.issues[0].message, "digits only")

        with self.assertRaises(TypeError):
            z.string().safe_parse("x", error=1)  # type: ignore[arg-type]

    def test_parse_error_map_failures(self):
        non_string = z.string().safe_parse(
            1, error=lambda issue: 1,  # type: ignore[arg-type,return-value]
        )
        self.assertIsInstance(non_string, Failure)
        with self.assertRaises(TypeError):
            _ = non_string.error.issues

        def broken(issue):
            raise RuntimeError(issue.code)

        failed = z.string().safe_parse(1, error=broken)
        self.assertIsInstance(failed, Failure)
        with self.assertRaises(RuntimeError):
            _ = failed.error.issues

        def branch_message(issue):
            return f"mapped:{issue.code}"

        union = z.union(z.string().min(5), z.integer().min(10))
        union_result = union.safe_parse(3, error=branch_message)
        self.assertIsInstance(union_result, Failure)
        issue = union_result.error.issues[0]
        self.assertEqual(issue.message, "mapped:invalid_union")
        self.assertEqual(
            {branch.message for items in issue.branches for branch in items},
            {"mapped:invalid_type", "mapped:too_small"},
        )

    def test_metadata_is_immutable_and_propagates(self):
        base = z.string()
        name = base.meta({"title": "Name", "examples": ["Alex"]})
        self.assertEqual(name.metadata, {"title": "Name", "examples": ["Alex"]})
        self.assertEqual(z.string().metadata, {})
        self.assertEqual(name, base)
        self.assertEqual(hash(name), hash(base))
        with self.assertRaises(TypeError):
            name.metadata["title"] = "Other"

        described = name.describe("Display name")
        self.assertEqual(described.metadata["title"], "Name")
        self.assertEqual(described.metadata["description"], "Display name")
        merged = name.meta({"title": "Full name", "deprecated": False})
        self.assertEqual(merged.metadata["title"], "Full name")
        self.assertEqual(merged.metadata["examples"], ["Alex"])
        self.assertFalse(merged.metadata["deprecated"])

        for schema in (
            name.trim().min(1),
            name.refine(lambda value: bool(value)),
            name.super_refine(lambda value: None),
            name.transform(str.upper),
            name.overwrite(str.upper),
            name.pipe(z.string()),
            name.optional(),
            name.nonoptional(),
            name.nullable(),
            name.nullish(),
            name.default("x"),
            name.default_factory(lambda: "x"),
            name.catch("x"),
            name.length(1),
            z.preprocess(str, name),
        ):
            with self.subTest(schema=schema):
                self.assertEqual(schema.metadata["title"], "Name")

        tags = z.string().array().meta({"title": "Tags"})
        self.assertEqual(tags.min(1).metadata["title"], "Tags")
        age = z.integer().meta({"title": "Age"})
        self.assertEqual(age.positive().metadata["title"], "Age")

        obj = z.object({"name": name}).meta({"title": "Person"})
        self.assertEqual(z.object({"name": name}).metadata, {})
        for schema in (
            obj.strict(),
            obj.strip(),
            obj.passthrough(),
            obj.extend({"age": z.integer()}),
            obj.pick("name"),
            obj.omit("name"),
            obj.partial(),
        ):
            with self.subTest(schema=schema):
                self.assertEqual(schema.metadata["title"], "Person")

        self.assertEqual(name.array().metadata, {})
        self.assertEqual(name.or_(z.integer()).metadata, {})

        for fn in (
            lambda: z.string().meta("bad"),
            lambda: z.string().meta({1: "x"}),
            lambda: z.string().describe(1),
        ):
            with self.subTest(fn=fn), self.assertRaises(TypeError):
                fn()

    def test_child_schema_references_are_retained(self):
        item = z.string().meta({"title": "Tag"})
        array = z.array(item)
        self.assertIs(array.item, item)
        self.assertEqual(array.item.metadata["title"], "Tag")
        self.assertEqual(array.metadata, {})
        self.assertIs(array.min(1).item, item)

        record = z.record(item)
        self.assertIs(record.value_schema, item)
        self.assertEqual(record.value_schema.metadata["title"], "Tag")

        tuple_schema = z.tuple(item, z.integer())
        self.assertIs(tuple_schema.items[0], item)
        self.assertEqual(tuple_schema.items[0].metadata["title"], "Tag")

        union_schema = z.union(item, z.integer())
        self.assertIs(union_schema.options[0], item)
        self.assertEqual(union_schema.options[0].metadata["title"], "Tag")
        self.assertIs(item.or_(z.integer()).options[0], item)

        option = z.object({"kind": z.literal("a")}).meta({"title": "A"})
        discriminated = z.discriminated_union("kind", {"a": option})
        self.assertIs(discriminated.options["a"], option)
        self.assertEqual(discriminated.options["a"].metadata["title"], "A")
        self.assertEqual(discriminated.metadata, {})
        self.assertEqual(discriminated.key, "kind")
        with self.assertRaises(TypeError):
            discriminated.options["b"] = option

        decorated = z.array(item).meta({"title": "Tags"})
        self.assertIs(decorated.item, item)
        self.assertEqual(decorated.metadata["title"], "Tags")
        decorated_union = z.union(item, z.integer()).meta({"title": "Choice"})
        self.assertIs(decorated_union.options[0], item)
        decorated_discriminated = discriminated.meta({"title": "Event"})
        self.assertIs(decorated_discriminated.options["a"], option)

    def test_optional_is_not_nullable(self):
        optional = z.string().optional()
        self.assertIs(optional.parse(), MISSING)
        self.assertIsInstance(optional.safe_parse(None), Failure)
        nullable = z.string().nullable()
        self.assertIsNone(nullable.parse(None))
        self.assertIsInstance(nullable.safe_parse(), Failure)
        self.assertIs(z.string().nullish().parse(), MISSING)
        self.assertIsNone(z.string().nullish().parse(None))

    def test_defaults_are_validated_fresh_and_missing_only(self):
        default = ["a"]
        schema = z.string().array().default(default)
        first = schema.parse()
        first.append("b")
        default.append("c")
        self.assertEqual(schema.parse(), ["a"])
        self.assertEqual(default, ["a", "c"])
        self.assertIsInstance(schema.safe_parse(None), Failure)
        self.assertIsInstance(z.integer().positive().default(-1).safe_parse(), Failure)
        self.assertEqual(z.string().trim().default(" x ").parse(), "x")
        calls = []
        factory_schema = z.integer().default_factory(lambda: len(calls.append(1) or calls))
        self.assertEqual(factory_schema.parse(100), 100)
        self.assertEqual(calls, [])
        self.assertEqual(factory_schema.parse(), 1)

    def test_defaults_are_inputs_for_transformed_schemas(self):
        schema = z.string().transform(len)
        self.assertEqual(schema.default("abc").parse(), 3)
        self.assertIsInstance(schema.default(0).safe_parse(), Failure)
        self.assertEqual(schema.default_factory(lambda: "abcd").parse(), 4)
        self.assertIsInstance(schema.default_factory(lambda: 0).safe_parse(), Failure)

    def test_object_policies_and_omitted_properties(self):
        schema = z.object({
            "name": z.string(), "note": z.string().optional(),
            "role": z.enum(["user", "admin"]).default("user"),
        })
        self.assertEqual(
            schema.parse({"name": "Alex"}),
            {"name": "Alex", "role": "user"},
        )
        self.assertEqual(
            schema.parse({"name": "Alex", "extra": 1}),
            {"name": "Alex", "role": "user"},
        )
        self.assertEqual(schema.passthrough().parse({"name": "Alex", "extra": 1})["extra"], 1)
        bad = schema.strict().safe_parse({"name": "Alex", "extra": 1})
        self.assertEqual(bad.error.issues[0].path, ("extra",))
        self.assertEqual(bad.error.issues[0].code, "unrecognized_key")
        self.assertEqual(bad.error.issues[0].params, {"keys": ("extra",)})
        self.assertIsInstance(schema.safe_parse({"name": "Alex", "note": None}), Failure)
        self.assertIsInstance(z.object({}).safe_parse({1: "a"}), Failure)
        self.assertEqual(
            schema.strict().strip().parse({"name": "Alex", "x": 1}),
            {"name": "Alex", "role": "user"},
        )
        replaced = z.object({"a": z.integer(), "b": z.integer()}).strict()
        result = replaced.safe_parse({"a": 1, "c": 2})
        self.assertEqual(
            [(issue.code, issue.path) for issue in result.error.issues],
            [("required", ("b",)), ("unrecognized_key", ("c",))],
        )
        wide = z.object({f"k{index}": z.integer() for index in range(6)})
        self.assertEqual(
            wide.parse({f"k{index}": index for index in range(6)}),
            {f"k{index}": index for index in range(6)},
        )
        self.assertIsInstance(wide.safe_parse({"k0": 1}), Failure)

    def test_nested_issues_accumulate_and_serialize(self):
        schema = z.object({"users": z.object({
            "name": z.string().min(1), "age": z.integer().positive(),
        }).array()})
        result = schema.safe_parse({"users": [{"name": "", "age": -1}, {}]})
        self.assertEqual([i.path for i in result.error.issues], [
            ("users", 0, "name"), ("users", 0, "age"),
            ("users", 1, "name"), ("users", 1, "age"),
        ])
        payload = json.loads(json.dumps(result.error.to_dict()))
        self.assertEqual(payload["issues"][0]["path"], ["users", 0, "name"])
        self.assertIn("users.0.name", str(result.error))

    def test_object_structural_methods_do_not_mutate(self):
        shape = {"a": z.string()}
        base = z.object(shape).strict()
        shape["b"] = z.integer()
        self.assertEqual(base.parse({"a": "a"}), {"a": "a"})
        with self.assertRaises(TypeError):
            base.shape["b"] = z.integer()
        extended = base.extend({"b": z.integer()})
        self.assertEqual(extended.parse({"a": "a", "b": 2}), {"a": "a", "b": 2})
        self.assertEqual(extended.pick("b").parse({"b": 2}), {"b": 2})
        self.assertEqual(extended.omit("b").parse({"a": "a"}), {"a": "a"})
        self.assertEqual(extended.partial().parse({}), {})
        self.assertEqual(extended.partial("a").parse({"b": 2}), {"b": 2})
        self.assertIsInstance(extended.partial("a").safe_parse({}), Failure)
        self.assertIsInstance(extended.partial().safe_parse({"b": None}), Failure)
        with self.assertRaises(KeyError):
            base.pick("missing")
        with self.assertRaises(KeyError):
            extended.partial("missing")
        self.assertIsInstance(base.safe_parse({"a": "a", "b": 2}), Failure)

    def test_collections(self):
        self.assertEqual(z.integer().array().nonempty().max(2).parse([1]), [1])
        self.assertIsInstance(z.integer().array().min(1).safe_parse([]), Failure)
        self.assertIsInstance(z.integer().array().safe_parse((1,)), Failure)
        self.assertEqual(z.tuple(z.string(), z.integer()).parse(["x", 1]), ("x", 1))
        self.assertIsInstance(z.tuple(z.string()).safe_parse([]), Failure)
        bad = z.tuple(z.string(), z.integer()).safe_parse([1, "x"])
        self.assertEqual([i.path for i in bad.error.issues], [(0,), (1,)])
        self.assertEqual(z.record(z.integer()).parse({"a": 1}), {"a": 1})
        self.assertIsInstance(z.record(z.integer()).safe_parse({1: 1}), Failure)
        bad = z.record(z.integer()).safe_parse({"a": "a", "b": "b"})
        self.assertEqual([i.path for i in bad.error.issues], [("a",), ("b",)])

    def test_object_catchall(self):
        schema = z.object({"a": z.string()}).catchall(z.integer())
        self.assertEqual(
            schema.parse({"a": "x", "extra": 1}),
            {"a": "x", "extra": 1},
        )
        bad = schema.safe_parse({"a": "x", "extra": "bad"})
        self.assertIsInstance(bad, Failure)
        self.assertEqual(bad.error.issues[0].code, "invalid_type")
        self.assertEqual(bad.error.issues[0].path, ("extra",))
        invalid_key = schema.safe_parse({"a": "x", 1: 2})
        self.assertIsInstance(invalid_key, Failure)
        self.assertEqual(invalid_key.error.issues[0].code, "invalid_key")

        self.assertIsInstance(
            schema.strict().safe_parse({"a": "x", "extra": 1}), Failure,
        )
        self.assertEqual(
            schema.passthrough().parse({"a": "x", "extra": "unchanged"})["extra"],
            "unchanged",
        )
        self.assertNotIn("extra", schema.strip().parse({"a": "x", "extra": 1}))
        self.assertEqual(
            schema.extend({"b": z.string()}).parse({"a": "x", "b": "y", "extra": 2}),
            {"a": "x", "b": "y", "extra": 2},
        )
        self.assertEqual(schema.partial().parse({"extra": 2}), {"extra": 2})

        decorated = schema.meta({"title": "Catchall"})
        self.assertEqual(decorated.metadata["title"], "Catchall")
        self.assertEqual(
            decorated.required().parse({"a": "x", "b": 1}), {"a": "x", "b": 1},
        )

        with self.assertRaises(TypeError):
            schema.catchall("bad")
        with self.assertRaises(ValueError):
            z.object({}, unknown_keys="catchall")
        with self.assertRaises(ValueError):
            z.object({}, unknown_keys="strict", catchall=z.integer())
        with self.assertRaises(TypeError):
            z.object({}, catchall="bad")

    def test_record_key_schemas(self):
        schema = z.record(z.string().min(1), z.integer())
        self.assertEqual(schema.parse({"a": 1}), {"a": 1})
        bad_key = schema.safe_parse({"": 1})
        self.assertIsInstance(bad_key, Failure)
        self.assertEqual(bad_key.error.issues[0].code, "too_small")
        bad_value = schema.safe_parse({"a": "x"})
        self.assertIsInstance(bad_value, Failure)
        self.assertEqual(bad_value.error.issues[0].path, ("a",))

        ints = z.record(z.integer(), z.string())
        self.assertEqual(ints.parse({1: "a"}), {1: "a"})
        self.assertIsInstance(ints.safe_parse({"1": "a"}), Failure)

        transformed = z.record(z.string().transform(str.upper), z.integer())
        self.assertEqual(transformed.parse({"a": 1}), {"A": 1})
        transformed_bad = transformed.safe_parse({"a": "x"})
        self.assertIsInstance(transformed_bad, Failure)
        self.assertEqual(transformed_bad.error.issues[0].path, ("A",))

        values = z.record(z.enum(["a", "b"]), z.integer())
        self.assertEqual(values.parse({"a": 1, "b": 2}), {"a": 1, "b": 2})
        self.assertIsInstance(values.safe_parse({"c": 1}), Failure)

        legacy = z.record(z.integer())
        legacy_bad = legacy.safe_parse({1: 1})
        self.assertIsInstance(legacy_bad, Failure)
        self.assertEqual(legacy_bad.error.issues[0].code, "invalid_key")

        with self.assertRaises(TypeError):
            z.record("bad", z.integer())
        with self.assertRaises(TypeError):
            z.record(z.string(), "bad")

    def test_tuple_rest(self):
        schema = z.tuple(z.string()).rest(z.integer())
        self.assertEqual(schema.parse(["a", 1, 2]), ("a", 1, 2))
        self.assertEqual(schema.parse(("a",)), ("a",))
        short = schema.safe_parse([])
        self.assertIsInstance(short, Failure)
        self.assertEqual(short.error.issues[0].code, "too_small")
        bad = schema.safe_parse(["a", "b"])
        self.assertIsInstance(bad, Failure)
        self.assertEqual(bad.error.issues[0].path, (1,))

        fixed = z.tuple(z.string())
        self.assertEqual(fixed.parse(["a"]), ("a",))
        self.assertIsInstance(fixed.safe_parse(["a", "b"]), Failure)
        self.assertEqual(z.tuple().rest(z.integer()).parse([1, 2]), (1, 2))

        decorated = schema.meta({"title": "Tuple"})
        self.assertEqual(decorated.metadata["title"], "Tuple")
        with self.assertRaises(TypeError):
            schema.rest("bad")

    def test_literal_enum_union(self):
        self.assertIsInstance(z.literal(1).safe_parse(True), Failure)
        self.assertIsInstance(z.literal(1).safe_parse(1.0), Failure)
        self.assertEqual(z.literal(None).parse(None), None)
        self.assertEqual(z.enum(["a", "b"]).parse("b"), "b")
        self.assertEqual(z.string().or_(z.integer()).parse(1), 1)
        schema = z.object({"value": z.union(z.string(), z.integer())})
        bad = schema.safe_parse({"value": None})
        issue = bad.error.issues[0]
        self.assertEqual(issue.code, "invalid_union")
        self.assertEqual(len(issue.branches), 2)
        self.assertEqual(issue.branches[0][0].path, ("value",))
        json.dumps(bad.error.to_dict())

    def test_transform_refine_pipe_and_preprocess(self):
        schema = z.string().trim().transform(len).pipe(z.integer().min(2))
        self.assertEqual(schema.parse(" abc "), 3)
        self.assertIsInstance(schema.safe_parse("a"), Failure)
        self.assertEqual(z.preprocess(str, z.string()).parse(42), "42")
        pair = z.object({"a": z.integer(), "b": z.integer()}).refine(
            lambda v: v["a"] < v["b"], "a must be less than b",
        )
        self.assertIsInstance(pair.safe_parse({"a": 3, "b": 2}), Failure)
        self.assertIs(type(pair), Schema)
        with self.assertRaises(ValueError):
            z.string().transform(int).safe_parse("oops")
        with self.assertRaises(ZeroDivisionError):
            z.integer().refine(lambda v: 1 / v > 0).safe_parse(0)

    def test_typed_output_and_instance(self):
        @dataclasses.dataclass
        class User:
            name: str
        schema = z.object({"name": z.string()}).transform(lambda v: User(**v))
        user = schema.parse({"name": "Alex"})
        self.assertEqual(user, User("Alex"))
        self.assertIs(z.instance_of(User).parse(user), user)
        self.assertIsInstance(z.instance_of(User).safe_parse({}), Failure)

    def test_recursive_schema(self):
        node: Schema[dict[str, Any]] = z.lazy(lambda: z.object({
            "name": z.string(), "children": node.array().default([]),
        }))
        self.assertEqual(node.parse({"name": "a", "children": [{"name": "b"}]}), {
            "name": "a", "children": [{"name": "b", "children": []}],
        })

    def test_unknown_required_and_mutable_copy(self):
        self.assertIsNone(z.unknown().parse(None))
        self.assertIsInstance(z.object({"x": z.unknown()}).safe_parse({}), Failure)
        raw = {"items": [1, 2]}
        parsed = z.object({"items": z.integer().array()}).parse(raw)
        parsed["items"].append(3)
        self.assertEqual(raw["items"], [1, 2])
        raw = {"extra": {"a": []}}
        parsed = z.object({}).passthrough().parse(raw)
        parsed["extra"]["a"].append(1)
        self.assertEqual(raw, {"extra": {"a": []}})

    def test_invalid_schema_configuration(self):
        for fn in (
            lambda: z.union(), lambda: z.enum([]), lambda: z.literal([]),
            lambda: z.literal(math.nan), lambda: z.string().min(-1),
            lambda: z.string().max(True), lambda: z.integer().min(math.inf),
            lambda: z.integer().gt(True), lambda: z.integer().lt(math.inf),
            lambda: z.integer().multiple_of(0),
            lambda: z.integer().multiple_of(-1),
            lambda: z.integer().multiple_of(math.inf),
            lambda: z.integer().multiple_of(True),
            lambda: z.string().starts_with(1),
            lambda: z.string().ends_with(None),
            lambda: z.string().includes(b"x"),
            lambda: z.string().ipv6(message=1),
            lambda: z.object({}, unknown_keys="invalid"),
            lambda: z.object({"x": "not a schema"}),
            lambda: z.enum([object()]),
            lambda: z.string().min(1, message=1),
            lambda: z.string().refine(lambda value: True, message=1),
            lambda: z.string().refine(lambda value: True, path="bad"),
            lambda: z.string().refine(lambda value: True, path=("a", True)),
        ):
            with self.subTest(fn=fn), self.assertRaises((TypeError, ValueError)):
                fn()

    def test_annotation_adapter(self):
        self.assertEqual(z.adapter(list[int]).parse([1, 2]), [1, 2])
        self.assertEqual(z.adapter(dict[str, int]).parse({"a": 1}), {"a": 1})
        self.assertEqual(z.adapter(set[int]).parse({1, 2}), {1, 2})
        self.assertIsNone(z.adapter(int | None).parse(None))
        self.assertIsInstance(z.adapter(list[int]).safe_parse([1, "bad"]), Failure)
        self.assertEqual(
            z.adapter(list[int]).to_json_schema(),
            {"type": "array", "items": {"type": "integer"}},
        )

        date_adapter = z.adapter(Annotated[dt.date, z.codecs.iso_date()])
        self.assertEqual(date_adapter.parse("2024-02-29"), dt.date(2024, 2, 29))
        self.assertEqual(date_adapter.encode(dt.date(2024, 2, 29)), "2024-02-29")

        @z.dataclass
        class AdapterUser:
            name: str

        parsed = z.adapter(list[AdapterUser]).parse([{"name": "Alex"}])
        self.assertEqual(parsed, [AdapterUser("Alex")])
        with self.assertRaises(TypeError):
            z.adapter(tuple[int, ...])

    def test_validate_call(self):
        @z.validate_call
        def total(
            value: int,
            *values: int,
            scale: int = 1,
            **extra: int,
        ) -> int:
            return (value + sum(values) + sum(extra.values())) * scale

        self.assertEqual(total(1, 2, 3, scale=2, other=4), 20)
        self.assertEqual(total.__name__, "total")
        self.assertEqual(list(inspect.signature(total).parameters), [
            "value", "values", "scale", "extra",
        ])
        with self.assertRaises(ValidationError) as caught:
            total("bad", 1, "also bad", scale=2, other="bad")
        self.assertEqual(
            [issue.path for issue in caught.exception.issues],
            [("value",), ("values", 1), ("extra", "other")],
        )
        with self.assertRaises(TypeError):
            total()

        @z.validate_call
        def invalid_return() -> int:
            return "bad"

        with self.assertRaises(ValidationError) as caught:
            invalid_return()
        self.assertEqual(caught.exception.issues[0].path, ())

    def test_validate_call_uses_bound_names_even_with_wire_markers(self):
        @z.validate_call
        def find(user_id: Annotated[int, z.integer().default(1).wire("userId")]):
            return user_id

        self.assertEqual(find(42), 42)
        with self.assertRaises(ValidationError) as caught:
            find(user_id="bad")
        self.assertEqual(caught.exception.issues[0].path, ("user_id",))

        @z.validate_call
        def pair(
            a: Annotated[int, z.integer().wire("b")],
            b: Annotated[int, z.integer().wire_names(("a", "other"))],
            *,
            data: Annotated[dict, z.object({"value": z.integer().wire("v")})],
        ):
            return a, b, data

        self.assertEqual(pair(1, 2, data={"v": 3}), (1, 2, {"value": 3}))

    def test_validate_call_returns_decoded_dataclasses(self):
        @dataclasses.dataclass
        class Point:
            x: int

        instance = Point(3)

        @z.validate_call
        def point() -> Point:
            return instance

        @z.validate_call
        def points(value) -> list[Point | None]:
            return value

        self.assertIs(point(), instance)
        self.assertIs(points([None, instance])[1], instance)
        with self.assertRaises(ValidationError) as caught:
            points([{"x": 3}])
        self.assertEqual(caught.exception.issues[0].path, (0,))

    def test_validation_context(self):
        def matches(value, expected):
            return value == expected

        schema = z.string().refine_with_context(matches)
        self.assertEqual(schema.parse("x", context="x"), "x")
        self.assertIsInstance(schema.safe_parse("x", context="y"), Failure)
        self.assertTrue(schema.validate("x", context="x"))
        self.assertEqual(
            z.string().transform_with_context(
                lambda value, context: (value, context),
            ).parse_json('"value"', context={"tenant": 1}),
            ("value", {"tenant": 1}),
        )
        self.assertIsNone(
            z.string().transform_with_context(lambda _, context: context).parse("x"),
        )

        def contextual_issue(value, context):
            if value != context:
                return Issue("custom", "Context mismatch", ("field",))
            return None

        result = z.string().super_refine_with_context(
            contextual_issue,
        ).safe_parse("x", context="y")
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].path, ("field",))

        @z.dataclass
        class ContextModel:
            value: Annotated[str, z.string().refine_with_context(matches)]

        parsed = ContextModel.parse({"value": "x"}, context="x")
        self.assertEqual(parsed.value, "x")
        self.assertTrue(ContextModel.validate({"value": "x"}, context="x"))
        parsed_json = ContextModel.parse_json('{"value": "x"}', context="x")
        self.assertEqual(parsed_json.value, "x")

        failure = RuntimeError("boom")
        def raise_context_error(*_):
            raise failure
        with self.assertRaises(RuntimeError) as caught:
            z.string().refine_with_context(raise_context_error).safe_parse("x")
        self.assertIs(caught.exception, failure)

    def test_wire_name_aliases(self):
        schema = z.object({
            "name": z.string().wire_names(("displayName", "name")),
            "age": z.integer().optional(),
        }).strict()
        for data in ({"displayName": "Alex"}, {"name": "Alex"}):
            with self.subTest(data=data):
                self.assertEqual(schema.parse(data), {"name": "Alex"})
        self.assertEqual(schema.encode({"name": "Alex"}), {"displayName": "Alex"})
        self.assertEqual(schema.parse_json('{"name": "Alex"}'), {"name": "Alex"})
        self.assertEqual(
            schema.to_json_schema()["properties"],
            {"name": {"type": "string"}, "age": {"type": "integer"}},
        )
        with self.assertRaises(UnrepresentableError):
            schema.to_json_schema(io="input")
        self.assertEqual(schema.to_json_schema(io="input", unrepresentable="any"), {})

        calls = 0
        def increment(value):
            nonlocal calls
            calls += 1
            return value

        duplicate_schema = z.object({
            "name": z.string().transform(increment).wire_names(
                ("displayName", "name"),
            ),
            "age": z.integer(),
        })
        result = duplicate_schema.safe_parse({
            "displayName": "Alex", "name": "Other", "age": "bad",
        })
        self.assertIsInstance(result, Failure)
        self.assertEqual(calls, 0)
        self.assertEqual(
            [(issue.code, issue.path) for issue in result.error.issues],
            [("duplicate_key", ("displayName",)), ("invalid_type", ("age",))],
        )
        self.assertEqual(
            result.error.issues[0].params["keys"],
            ("displayName", "name"),
        )

        defaulted = z.object({
            "name": z.string().default("unknown").wire_names(
                ("displayName", "name"),
            ),
        })
        self.assertEqual(defaulted.parse({}), {"name": "unknown"})
        for names in ((), "name", b"name", ("a", "a"), ("a", 1)):
            with self.subTest(names=names), self.assertRaises((TypeError, ValueError)):
                z.string().wire_names(names)
        with self.assertRaises(ValueError):
            z.object({
                "a": z.string().wire("shared"),
                "b": z.string().wire_names(("other", "shared")),
            })

        @z.dataclass
        class AliasUser:
            name: Annotated[str, z.string().wire_names(("displayName", "name"))]

        for data in ({"displayName": "Alex"}, {"name": "Alex"}):
            with self.subTest(data=data):
                self.assertEqual(AliasUser.parse(data), AliasUser("Alex"))
        self.assertEqual(AliasUser.encode(AliasUser("Alex")), {"displayName": "Alex"})
        duplicate = AliasUser.safe_parse({"displayName": "Alex", "name": "Other"})
        self.assertIsInstance(duplicate, Failure)
        self.assertEqual(duplicate.error.issues[0].code, "duplicate_key")

        @dataclasses.dataclass
        class PlainUser:
            name: str

        plain_codec = z.codecs.dataclass(
            PlainUser,
            fields={"name": z.string().wire_names(("displayName", "name"))},
        )
        self.assertEqual(plain_codec.decode({"name": "Alex"}), PlainUser("Alex"))
        self.assertEqual(plain_codec.encode(PlainUser("Alex")), {"displayName": "Alex"})
        duplicate = plain_codec.safe_decode({"displayName": "Alex", "name": "Other"})
        self.assertIsInstance(duplicate, Failure)
        self.assertEqual(duplicate.error.issues[0].code, "duplicate_key")

    def test_dataclass_input_requiredness_follows_constructor(self):
        @z.dataclass
        class Model:
            value: Annotated[int, z.integer().default(2).wire("v")]
            count: Annotated[int, z.integer().default(3)] = 4

        for target in ("draft-2020-12", "openapi-3.0"):
            exported = Model.to_json_schema(io="input", target=target)
            self.assertEqual(exported["required"], ["v"])
            self.assertNotIn("default", exported["properties"]["v"])
        self.assertFalse(Model.safe_parse({}).success)
        self.assertEqual(Model.parse({"v": 7}), Model(7, 4))

    def test_model_validator(self):
        events = []

        @z.dataclass
        class Period:
            start: int
            end: int

            def __post_init__(self):
                events.append("post_init")

            @z.model_validator
            def check_order(self) -> None:
                events.append("validator")
                if self.end < self.start:
                    raise ValidationError([
                        Issue("custom", "end must not precede start", ("end",)),
                    ])

        self.assertEqual(Period(1, 2), Period(start=1, end=2))
        self.assertEqual(events, ["post_init", "validator", "post_init", "validator"])
        events.clear()
        parsed = Period.parse({"start": 1, "end": 2})
        self.assertEqual(parsed, Period(1, 2))
        self.assertEqual(events, [
            "post_init", "validator", "post_init", "validator",
        ])
        for parse in (
            lambda: Period(2, 1),
            lambda: Period.parse({"start": 2, "end": 1}),
        ):
            with self.subTest(parse=parse), self.assertRaises(ValidationError) as caught:
                parse()
            self.assertEqual(caught.exception.issues[0].path, ("end",))

        calls = 0
        @z.dataclass
        class NotCalled:
            value: int

            @z.model_validator
            def check(self) -> None:
                nonlocal calls
                calls += 1

        self.assertIsInstance(NotCalled.safe_parse({"value": "bad"}), Failure)
        self.assertEqual(calls, 0)

        @z.dataclass
        class BadReturn:
            value: int

            @z.model_validator
            def check(self):
                return self

        with self.assertRaisesRegex(TypeError, "return None"):
            BadReturn(1)

        with self.assertRaisesRegex(TypeError, "one own model validator"):
            @z.dataclass
            class MultipleValidators:
                @z.model_validator
                def first(self) -> None:
                    pass

                @z.model_validator
                def second(self) -> None:
                    pass

        with self.assertRaisesRegex(TypeError, "only self"):
            @z.dataclass
            class InvalidSignature:
                @z.model_validator
                def check() -> None:
                    pass

        with self.assertRaises(TypeError):
            @z.model_validator
            async def async_validator(self) -> None:
                pass

    def test_model_validator_rejects_descriptors_in_either_order(self):
        for descriptor in (staticmethod, classmethod):
            for descriptor_first in (False, True):
                with (
                    self.subTest(descriptor=descriptor, descriptor_first=descriptor_first),
                    self.assertRaisesRegex(TypeError, "instance method"),
                ):
                    def check(self):
                        pass

                    method = (
                        z.model_validator(descriptor(check)) if descriptor_first
                        else descriptor(z.model_validator(check))
                    )
                    z.dataclass(type("Model", (), {"check": method}))

    def test_schema_generic_defaults_and_subclasses(self):
        class Custom[T](Schema[T, T]):
            pass

        self.assertEqual(Custom[int].__parameters__, ())
        self.assertEqual(Schema[int], Schema[int, int, int])
        self.assertEqual(Schema[int, str], Schema[int, str, str])
        self.assertEqual(z.MapSchema[str, int].__parameters__, ())

    def test_schema_generic_composite_defaults_substitute_params(self):
        class Sub[T, U = T | None, V = list[U]](Schema[T, U, V]):
            pass

        self.assertEqual(get_args(Sub[int]), (int, int | None, list[int | None]))
        self.assertEqual(Sub[int].__parameters__, ())
        self.assertEqual(Sub[int, str], Sub[int, str, list[str]])

    def test_standalone_encode_of_one_way_schema_raises_builtin_type_error(self):
        import asyncio

        for schema in (
            z.string().transform(lambda s: s),
            z.lazy(lambda: z.string()),
        ):
            with self.subTest(kind=schema._node.kind):
                with self.assertRaises(TypeError) as caught:
                    schema.encode("a")
                self.assertIs(type(caught.exception), TypeError)
                with self.assertRaises(TypeError) as async_caught:
                    asyncio.run(schema.encode_async("a"))
                self.assertIs(type(async_caught.exception), TypeError)

    def test_public_annotations_resolve(self):
        self.assertIn("params", get_type_hints(z.Issue))
        self.assertIn("path", get_type_hints(z.Issue))
        self.assertIn("return", get_type_hints(z.tuple))


if __name__ == "__main__":
    unittest.main()
