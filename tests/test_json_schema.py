import datetime as dt
import enum
import re
import unittest

from zodish import (
    UnrepresentableError,
    to_json_schema,
    z,
)


class JSONSchemaTests(unittest.TestCase):
    def test_union_requiredness_uses_first_successful_branch(self):
        defaulted, optional = z.integer().default(2), z.string().optional()
        for options, output in (
            ((defaulted, optional), {"age": 2}),
            ((optional, defaulted), {}),
            ((z.boolean(), defaulted, optional), {"age": 2}),
        ):
            schema = z.object({"age": z.union(*options).wire("years")})
            self.assertEqual(schema.parse({}), output)
            for target in ("draft-2020-12", "openapi-3.0"):
                with self.subTest(output=output, target=target):
                    encoded = schema.to_json_schema(io="input", target=target)
                    self.assertNotIn("years", encoded.get("required", []))
                    decoded = schema.to_json_schema(io="output", target=target)
                    self.assertEqual("age" in decoded.get("required", []), bool(output))

    def test_empty_tuple_prefix_is_omitted(self):
        for io in ("input", "output"):
            with self.subTest(io=io):
                self.assertEqual(z.tuple().to_json_schema(io=io), {
                    "type": "array", "items": False, "minItems": 0, "maxItems": 0,
                })
                self.assertEqual(z.tuple().rest(z.integer()).to_json_schema(io=io), {
                    "type": "array", "items": {"type": "integer"}, "minItems": 0,
                })
                self.assertEqual(z.tuple(z.integer()).to_json_schema(io=io)["prefixItems"],
                                 [{"type": "integer"}])

    def test_primitives_and_constraints(self):
        self.assertEqual(
            to_json_schema(z.string().min(2).max(5)),
            {"type": "string", "minLength": 2, "maxLength": 5},
        )
        self.assertEqual(
            to_json_schema(z.string().regex(r"^a+$")),
            {"type": "string", "pattern": "^a+$"},
        )
        self.assertEqual(
            to_json_schema(z.string().email()),
            {"type": "string", "format": "email"},
        )
        self.assertEqual(
            to_json_schema(z.integer().min(1).max(10)),
            {"type": "integer", "minimum": 1, "maximum": 10},
        )
        self.assertEqual(
            to_json_schema(z.number().positive()),
            {"type": "number", "exclusiveMinimum": 0},
        )
        self.assertEqual(
            to_json_schema(z.number().gt(1).lt(10).multiple_of(3)),
            {
                "type": "number",
                "exclusiveMinimum": 1,
                "exclusiveMaximum": 10,
                "multipleOf": 3,
            },
        )
        self.assertEqual(
            to_json_schema(z.number().gte(1).lte(10)),
            {"type": "number", "minimum": 1, "maximum": 10},
        )
        self.assertEqual(
            to_json_schema(z.number().gt(1).lt(10), target="openapi-3.0"),
            {
                "type": "number",
                "minimum": 1,
                "exclusiveMinimum": True,
                "maximum": 10,
                "exclusiveMaximum": True,
            },
        )
        self.assertEqual(
            to_json_schema(z.number().positive().gt(-1)),
            {"type": "number", "exclusiveMinimum": 0},
        )
        self.assertEqual(
            to_json_schema(z.number().gt(5).min(10)),
            {"type": "number", "minimum": 10},
        )
        self.assertEqual(
            to_json_schema(z.number().min(10).gt(5)),
            {"type": "number", "minimum": 10},
        )
        self.assertEqual(
            to_json_schema(z.number().gt(5).gte(5)),
            {"type": "number", "exclusiveMinimum": 5},
        )
        self.assertEqual(
            to_json_schema(z.string().starts_with("a.b")),
            {"type": "string", "pattern": "^a\\.b"},
        )
        self.assertEqual(
            to_json_schema(z.string().ends_with("]")),
            {"type": "string", "pattern": "\\]$"},
        )
        self.assertEqual(
            to_json_schema(z.string().includes("a+b")),
            {"type": "string", "pattern": "a\\+b"},
        )
        combined = to_json_schema(z.string().starts_with("a").ends_with("z"))
        self.assertEqual(combined["type"], "string")
        self.assertEqual(
            {check["pattern"] for check in combined["allOf"]},
            {"^a", "z$"},
        )
        mixed = to_json_schema(z.string().regex("a").starts_with("b"))
        self.assertEqual(
            {check["pattern"] for check in mixed["allOf"]},
            {"a", "^b"},
        )
        self.assertEqual(
            to_json_schema(z.string().email().starts_with("a")),
            {"type": "string", "format": "email", "pattern": "^a"},
        )
        self.assertEqual(
            to_json_schema(z.string().ipv6()),
            {"type": "string", "format": "ipv6"},
        )
        multiple = to_json_schema(z.number().multiple_of(2).multiple_of(3))
        self.assertEqual(multiple["type"], "number")
        self.assertEqual(
            {check["multipleOf"] for check in multiple["allOf"]},
            {2, 3},
        )
        self.assertEqual(to_json_schema(z.number().int()), {"type": "integer"})
        self.assertEqual(
            to_json_schema(z.string().length(2)),
            {"type": "string", "minLength": 2, "maxLength": 2},
        )
        self.assertEqual(to_json_schema(z.boolean()), {"type": "boolean"})
        self.assertEqual(to_json_schema(z.none()), {"type": "null"})
        self.assertEqual(to_json_schema(z.unknown()), {})
        self.assertEqual(z.string().to_json_schema(), {"type": "string"})
        self.assertEqual(z.to_json_schema(z.string()), {"type": "string"})

    def test_literals_enums_and_openapi(self):
        self.assertEqual(to_json_schema(z.literal("a")), {"const": "a"})
        self.assertEqual(
            to_json_schema(z.literal("a"), target="openapi-3.0"),
            {"enum": ["a"]},
        )
        self.assertEqual(
            to_json_schema(z.enum(["a", "b"])),
            {"enum": ["a", "b"]},
        )
        self.assertEqual(
            to_json_schema(z.object({"a": z.integer(), "b": z.string()}).keyof()),
            {"enum": ["a", "b"]},
        )
        self.assertEqual(
            to_json_schema(z.number().positive(), target="openapi-3.0"),
            {"type": "number", "minimum": 0, "exclusiveMinimum": True},
        )
        self.assertEqual(
            to_json_schema(z.string().nullable(), target="openapi-3.0"),
            {"type": "string", "nullable": True},
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.none(), target="openapi-3.0")
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.literal(None), target="openapi-3.0")
        self.assertEqual(
            to_json_schema(
                z.enum(["a", None]), target="openapi-3.0",
                unrepresentable="any",
            ),
            {},
        )

    def test_arrays_tuples_and_records(self):
        self.assertEqual(
            to_json_schema(z.array(z.string().min(1)).min(2).max(4)),
            {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 2,
                "maxItems": 4,
            },
        )
        self.assertEqual(
            to_json_schema(z.tuple(z.string(), z.integer())),
            {
                "type": "array",
                "prefixItems": [{"type": "string"}, {"type": "integer"}],
                "items": False,
                "minItems": 2,
                "maxItems": 2,
            },
        )
        with self.assertRaises(UnrepresentableError) as caught:
            to_json_schema(z.tuple(z.string()), target="openapi-3.0")
        self.assertEqual(caught.exception.path, ())
        self.assertEqual(
            to_json_schema(
                z.tuple(z.string()), target="openapi-3.0", unrepresentable="any",
            ),
            {},
        )
        self.assertEqual(
            to_json_schema(z.array(z.integer()).length(1)),
            {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "maxItems": 1,
            },
        )
        self.assertEqual(
            to_json_schema(z.record(z.integer())),
            {
                "type": "object",
                "additionalProperties": {"type": "integer"},
            },
        )
        self.assertEqual(
            to_json_schema(z.map(z.string(), z.integer().describe("Count"))),
            {
                "type": "object",
                "propertyNames": {"type": "string"},
                "additionalProperties": {
                    "type": "integer", "description": "Count",
                },
            },
        )
        self.assertEqual(
            to_json_schema(z.record(z.integer().describe("Count"))),
            {
                "type": "object",
                "additionalProperties": {
                    "type": "integer", "description": "Count",
                },
            },
        )
        self.assertEqual(
            to_json_schema(z.tuple(z.string()).rest(z.integer())),
            {
                "type": "array",
                "prefixItems": [{"type": "string"}],
                "items": {"type": "integer"},
                "minItems": 1,
            },
        )
        self.assertEqual(
            to_json_schema(z.record(z.string().min(1), z.integer())),
            {
                "type": "object",
                "propertyNames": {"type": "string", "minLength": 1},
                "additionalProperties": {"type": "integer"},
            },
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.record(z.integer(), z.string()))
        self.assertEqual(
            to_json_schema(
                z.record(z.integer(), z.string()), unrepresentable="any",
            ),
            {},
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(
                z.record(z.string(), z.integer()), target="openapi-3.0",
            )

    def test_objects_requiredness_and_additional_properties(self):
        schema = z.object({
            "name": z.string(),
            "age": z.integer().optional(),
            "role": z.string().default("user"),
        })
        properties = {
            "name": {"type": "string"},
            "age": {"type": "integer"},
            "role": {"type": "string", "default": "user"},
        }
        self.assertEqual(
            to_json_schema(schema),
            {
                "type": "object",
                "properties": properties,
                "required": ["name", "role"],
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            to_json_schema(schema, io="input"),
            {
                "type": "object",
                "properties": properties,
                "required": ["name"],
            },
        )
        self.assertEqual(
            to_json_schema(z.object({"a": z.string()}).strict()),
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a"],
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            to_json_schema(z.object({"a": z.string()}).passthrough()),
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a"],
                "additionalProperties": True,
            },
        )
        self.assertEqual(
            to_json_schema(z.object({
                "x": z.string().optional(),
                "y": z.string().default("z"),
            }).required()),
            {
                "type": "object",
                "properties": {"x": {"type": "string"}, "y": {"type": "string"}},
                "required": ["x", "y"],
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            to_json_schema(z.object({"a": z.string()}).catchall(z.integer())),
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a"],
                "additionalProperties": {"type": "integer"},
            },
        )
        self.assertEqual(
            to_json_schema(z.object({
                "a": z.string(), "b": z.string(),
            }).partial("a")),
            {
                "type": "object",
                "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                "required": ["b"],
                "additionalProperties": False,
            },
        )

    def test_unions_and_discriminated_unions(self):
        self.assertEqual(
            to_json_schema(z.union(z.string(), z.integer())),
            {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        )
        schema = z.discriminated_union("kind", {
            "a": z.object({"kind": z.literal("a"), "id": z.integer()}),
            "b": z.object({"kind": z.literal("b")}),
        })
        exported = to_json_schema(schema)
        self.assertEqual(len(exported["oneOf"]), 2)
        self.assertEqual(
            exported["oneOf"][0]["properties"]["kind"], {"const": "a"},
        )
        self.assertEqual(
            exported["oneOf"][1]["properties"]["kind"], {"const": "b"},
        )
        openapi = to_json_schema(schema, target="openapi-3.0")
        self.assertEqual(openapi["discriminator"], {"propertyName": "kind"})
        self.assertEqual(
            openapi["oneOf"][0]["properties"]["kind"], {"enum": ["a"]},
        )

    def test_intersections(self):
        schema = z.intersection(
            z.object({"a": z.string()}),
            z.object({"b": z.integer()}),
        )
        exported = to_json_schema(schema)
        self.assertEqual(len(exported["allOf"]), 2)
        self.assertNotIn("additionalProperties", exported["allOf"][0])
        self.assertNotIn("additionalProperties", exported["allOf"][1])
        openapi = to_json_schema(schema, target="openapi-3.0")
        self.assertEqual(
            openapi["allOf"][0]["properties"]["a"], {"type": "string"},
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.intersection(z.string(), z.string()))
        self.assertEqual(
            to_json_schema(
                z.intersection(z.string(), z.string()),
                unrepresentable="any",
            ),
            {},
        )
        strict = to_json_schema(z.intersection(
            z.object({"a": z.string()}).strict(),
            z.object({"b": z.integer()}).strict(),
        ))
        self.assertIs(strict["allOf"][0]["additionalProperties"], False)
        self.assertEqual(
            to_json_schema(schema.meta({"title": "Both"}))["title"], "Both",
        )

    def test_coercion_and_stringbool(self):
        self.assertEqual(
            to_json_schema(z.coerce.number().min(1)),
            {"type": "number", "minimum": 1},
        )
        self.assertEqual(
            to_json_schema(z.coerce.string().min(1)),
            {"type": "string", "minLength": 1},
        )
        self.assertEqual(
            to_json_schema(z.coerce.integer()),
            {"type": "integer"},
        )
        self.assertEqual(
            to_json_schema(z.coerce.boolean()),
            {"type": "boolean"},
        )
        schema = z.string().stringbool()
        self.assertEqual(to_json_schema(schema), {"type": "boolean"})
        self.assertEqual(
            to_json_schema(schema, io="input"),
            {
                "type": "string",
                "enum": [
                    "true", "1", "yes", "on",
                    "false", "0", "no", "off",
                ],
            },
        )

    def test_codecs(self):
        numeric = z.codec(
            z.string().regex(r"^\d+$"), z.integer(), decode=int, encode=str,
        )
        self.assertEqual(
            to_json_schema(numeric, io="input"),
            {"type": "string", "pattern": "^\\d+$"},
        )
        self.assertEqual(to_json_schema(numeric, io="output"), {"type": "integer"})
        schema = z.object({"n": numeric, "name": z.string()})
        self.assertEqual(
            schema.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "n": {"type": "string", "pattern": "^\\d+$"},
                    "name": {"type": "string"},
                },
                "required": ["n", "name"],
            },
        )
        self.assertEqual(
            schema.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "name": {"type": "string"},
                },
                "required": ["n", "name"],
                "additionalProperties": False,
            },
        )
        optional = z.object({"n": numeric.optional()})
        self.assertEqual(
            optional.to_json_schema(io="input"),
            {
                "type": "object",
                "properties": {
                    "n": {"type": "string", "pattern": "^\\d+$"},
                },
            },
        )
        self.assertEqual(
            optional.to_json_schema(io="output"),
            {
                "type": "object",
                "properties": {"n": {"type": "integer"}},
                "additionalProperties": False,
            },
        )
        titled = numeric.meta({"title": "N"})
        self.assertEqual(
            to_json_schema(titled, io="input"),
            {"type": "string", "pattern": "^\\d+$", "title": "N"},
        )
        self.assertEqual(
            to_json_schema(titled, io="output"),
            {"type": "integer", "title": "N"},
        )
        self.assertEqual(
            to_json_schema(z.array(numeric), io="input")["items"],
            {"type": "string", "pattern": "^\\d+$"},
        )
        self.assertEqual(
            to_json_schema(z.array(numeric), io="output")["items"],
            {"type": "integer"},
        )

        optional_output = z.codec(
            z.string(),
            z.string().optional(),
            decode=lambda value: value,
            encode=lambda value: value or "",
        )
        optional_output_schema = z.object({"x": optional_output})
        self.assertEqual(
            optional_output_schema.to_json_schema(io="input")["required"],
            ["x"],
        )
        self.assertNotIn(
            "required", optional_output_schema.to_json_schema(io="output"),
        )
        optional_input = z.codec(
            z.string().optional(),
            z.integer(),
            decode=lambda value: len(value),
            encode=str,
        )
        optional_input_schema = z.object({"x": optional_input})
        self.assertNotIn(
            "required", optional_input_schema.to_json_schema(io="input"),
        )
        self.assertEqual(
            optional_input_schema.to_json_schema(io="output")["required"],
            ["x"],
        )

        datetime_codec = z.codec(
            z.string().datetime(),
            z.datetime(),
            decode=dt.datetime.fromisoformat,
            encode=dt.datetime.isoformat,
        )
        self.assertEqual(
            to_json_schema(datetime_codec, io="input"),
            {"type": "string", "format": "date-time"},
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(datetime_codec, io="output")
        with self.assertRaises(UnrepresentableError):
            to_json_schema(
                z.object({"created": datetime_codec}), io="output",
            )

    def test_builtin_codecs(self):
        for codec, format_name in (
            (z.codecs.iso_date(), "date"),
            (z.codecs.iso_time(), "time"),
            (z.codecs.iso_datetime(), "date-time"),
        ):
            with self.subTest(format=format_name):
                self.assertEqual(
                    to_json_schema(codec, io="input"),
                    {"type": "string", "format": format_name},
                )
                with self.assertRaises(UnrepresentableError):
                    to_json_schema(codec, io="output")

        decimal_json = to_json_schema(z.codecs.decimal(), io="input")
        self.assertEqual(decimal_json["type"], "string")
        self.assertIn("pattern", decimal_json)
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.codecs.decimal(), io="output")

        self.assertEqual(
            to_json_schema(z.codecs.json_text(), io="input"),
            {"type": "string"},
        )
        self.assertEqual(to_json_schema(z.codecs.json_text(), io="output"), {})

        self.assertEqual(
            to_json_schema(z.codecs.path(), io="input"),
            {"type": "string"},
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.codecs.path(), io="output")

        base64_json = to_json_schema(z.codecs.bytes_base64(), io="input")
        self.assertEqual(base64_json["type"], "string")
        self.assertIn("pattern", base64_json)
        urlsafe_json = to_json_schema(
            z.codecs.bytes_base64(urlsafe=True), io="input",
        )
        self.assertIn("pattern", urlsafe_json)
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.codecs.bytes_base64(), io="output")

    def test_python_scalars_and_native_enums(self):
        self.assertEqual(to_json_schema(z.json()), {})
        class Color(enum.Enum):
            RED = "red"
            BLUE = "blue"

        self.assertEqual(
            to_json_schema(z.native_enum(Color)),
            {"enum": ["red", "blue"]},
        )
        for schema in (
            z.date(),
            z.datetime(),
            z.time(),
            z.timedelta(),
            z.decimal(),
            z.bytes(),
            z.path(),
        ):
            with self.subTest(schema=schema):
                with self.assertRaises(UnrepresentableError):
                    to_json_schema(schema)
                self.assertEqual(
                    to_json_schema(schema, unrepresentable="any"), {},
                )

        class Odd(enum.Enum):
            VALUE = object()

        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.native_enum(Odd))

    def test_nullable_optional_and_defaults(self):
        self.assertEqual(
            to_json_schema(z.string().nullable()),
            {"anyOf": [{"type": "string"}, {"type": "null"}]},
        )
        self.assertEqual(
            to_json_schema(z.string().nullish()),
            {"anyOf": [{"type": "string"}, {"type": "null"}]},
        )
        self.assertEqual(
            to_json_schema(z.string().default("x")),
            {"type": "string", "default": "x"},
        )
        self.assertEqual(to_json_schema(z.string().optional()), {"type": "string"})
        self.assertEqual(
            to_json_schema(z.object({"x": z.string().nullish()})),
            {
                "type": "object",
                "properties": {
                    "x": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            to_json_schema(z.tuple(z.integer()).default((1,))),
            {
                "type": "array",
                "prefixItems": [{"type": "integer"}],
                "items": False,
                "minItems": 1,
                "maxItems": 1,
                "default": [1],
            },
        )

    def test_metadata_is_merged(self):
        schema = z.object({
            "name": z.string().meta({"title": "Name", "examples": ["Alex"]}),
        }).meta({"title": "User", "description": "A user"})
        self.assertEqual(
            to_json_schema(schema),
            {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "title": "Name",
                        "examples": ["Alex"],
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
                "title": "User",
                "description": "A user",
            },
        )
        self.assertEqual(
            to_json_schema(z.array(z.string().meta({"title": "Tag"}))),
            {"type": "array", "items": {"type": "string", "title": "Tag"}},
        )
        self.assertEqual(
            to_json_schema(z.object({
                "x": z.integer().meta({"title": "X"}).optional(),
            })),
            {
                "type": "object",
                "properties": {"x": {"type": "integer", "title": "X"}},
                "additionalProperties": False,
            },
        )
        self.assertEqual(
            to_json_schema(z.tuple(z.string().meta({"title": "A"})))[
                "prefixItems"
            ][0]["title"],
            "A",
        )
        self.assertEqual(
            to_json_schema(z.union(
                z.string().meta({"title": "A"}), z.integer(),
            ))["anyOf"][0]["title"],
            "A",
        )
        self.assertEqual(
            to_json_schema(z.record(z.integer().meta({"title": "V"})))[
                "additionalProperties"
            ]["title"],
            "V",
        )
        self.assertEqual(
            to_json_schema(z.discriminated_union("kind", {
                "a": z.object({"kind": z.literal("a")}).meta({"title": "A"}),
            }))["oneOf"][0]["title"],
            "A",
        )
        self.assertEqual(
            to_json_schema(z.string().meta({"type": "integer"})),
            {"type": "integer"},
        )
        self.assertEqual(
            to_json_schema(
                z.string().meta({"examples": ["a", "b"]}),
                target="openapi-3.0",
            ),
            {"type": "string", "example": "a"},
        )
        self.assertEqual(
            to_json_schema(z.object({"a": z.string()}).catchall(
                z.integer().meta({"title": "Extra"}),
            ))["additionalProperties"]["title"],
            "Extra",
        )
        keyed = to_json_schema(z.record(
            z.string().meta({"title": "Key"}),
            z.integer().meta({"title": "Value"}),
        ))
        self.assertEqual(keyed["propertyNames"]["title"], "Key")
        self.assertEqual(keyed["additionalProperties"]["title"], "Value")
        self.assertEqual(
            to_json_schema(z.tuple(z.string()).rest(
                z.integer().meta({"title": "Rest"}),
            ))["items"]["title"],
            "Rest",
        )

    def test_async_nodes_follow_unsupported_and_missing_rules(self):
        async def callback(value):
            return True

        schema = z.object({
            "value": z.string().optional().refine_async(callback),
            "extra": z.string().optional().super_refine_async(callback),
        })
        with self.assertRaises(UnrepresentableError):
            to_json_schema(schema)
        exported = to_json_schema(schema, unrepresentable="any")
        self.assertEqual(exported["properties"]["value"], {})
        self.assertEqual(exported["properties"]["extra"], {})
        self.assertNotIn("required", exported)
        with self.assertRaises(TypeError):
            schema.encode({})

    def test_more_async_nodes_follow_unsupported_and_missing_rules(self):
        async def callback(value):
            return value

        async def factory():
            return "x"

        cases = (
            z.preprocess_async(callback, z.string()),
            z.string().overwrite_async(callback),
            z.string().default_factory_async(factory),
            z.string().catch_async(factory),
        )
        for schema in cases:
            with self.subTest(schema=schema):
                with self.assertRaises(UnrepresentableError):
                    to_json_schema(schema)
                self.assertEqual(
                    to_json_schema(schema, unrepresentable="any"), {},
                )
                with self.assertRaises(TypeError):
                    schema.encode("x")

        missing = z.object({
            "factory": z.string().default_factory_async(factory),
            "caught": z.string().catch_async(factory),
        })
        input_export = to_json_schema(
            missing, io="input", unrepresentable="any",
        )
        self.assertNotIn("required", input_export)
        output_export = to_json_schema(
            missing, io="output", unrepresentable="any",
        )
        self.assertEqual(
            set(output_export["required"]), {"factory", "caught"},
        )

    def test_recursive_lazy_refs(self):
        node = z.lazy(lambda: z.object({
            "name": z.string(),
            "children": node.array().default([]),
        }).meta({"id": "Node"}))
        expected_definition = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "children": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/Node"},
                    "default": [],
                },
            },
            "required": ["name", "children"],
            "additionalProperties": False,
        }
        self.assertEqual(to_json_schema(node), {
            "$ref": "#/$defs/Node",
            "$defs": {"Node": expected_definition},
        })
        self.assertEqual(to_json_schema(node, target="openapi-3.0"), {
            "$ref": "#/components/schemas/Node",
            "components": {"schemas": {"Node": {
                **expected_definition,
                "properties": {
                    **expected_definition["properties"],
                    "children": {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/Node"},
                        "default": [],
                    },
                },
            }}},
        })
        self.assertEqual(
            node.parse({"name": "root", "children": []}),
            {"name": "root", "children": []},
        )

        calls: list[int] = []

        def factory():
            calls.append(1)
            return z.object({
                "value": z.integer(),
                "next": chain.optional(),
            }).meta({"id": "Chain"})

        chain = z.lazy(factory)
        exported = to_json_schema(chain)
        self.assertEqual(calls, [1])
        self.assertEqual(exported["$ref"], "#/$defs/Chain")
        self.assertEqual(
            exported["$defs"]["Chain"]["properties"]["next"],
            {"$ref": "#/$defs/Chain"},
        )
        self.assertNotIn("id", exported["$defs"]["Chain"])

        leaf = z.lazy(lambda: z.string().meta({"id": "Leaf"}))
        self.assertEqual(to_json_schema(leaf), {
            "$ref": "#/$defs/Leaf",
            "$defs": {"Leaf": {"type": "string"}},
        })
        escaped = z.lazy(lambda: z.string()).meta({"id": "a/b"})
        escaped_export = to_json_schema(escaped)
        self.assertEqual(escaped_export["$ref"], "#/$defs/a~1b")
        self.assertIn("a/b", escaped_export["$defs"])

        self_ref = None
        self_ref = z.lazy(
            lambda: z.object({"next": self_ref.optional()}),
        ).meta({"id": "Self"})
        self_export = to_json_schema(self_ref)
        self.assertEqual(self_export["$ref"], "#/$defs/Self")
        self.assertEqual(
            self_export["$defs"]["Self"]["properties"]["next"],
            {"$ref": "#/$defs/Self"},
        )

        optional_lazy = z.lazy(
            lambda: z.string().optional(),
        ).meta({"id": "Maybe"})
        optional_export = to_json_schema(
            z.object({"value": optional_lazy}), io="output",
        )
        self.assertNotIn("required", optional_export)
        self.assertEqual(
            optional_export["properties"]["value"],
            {"$ref": "#/$defs/Maybe"},
        )

        described = z.object({"node": node.describe("Child node")})
        draft = to_json_schema(described, io="input")
        self.assertEqual(draft["properties"]["node"], {
            "$ref": "#/$defs/Node", "description": "Child node",
        })
        openapi = to_json_schema(described, io="input", target="openapi-3.0")
        self.assertEqual(openapi["properties"]["node"], {
            "allOf": [{"$ref": "#/components/schemas/Node"}],
            "description": "Child node",
        })

        without_id = z.lazy(lambda: z.string())
        with self.assertRaises(UnrepresentableError):
            to_json_schema(without_id)
        self.assertEqual(to_json_schema(without_id, unrepresentable="any"), {})

        duplicate_a = z.lazy(lambda: z.string()).meta({"id": "Same"})
        duplicate_b = z.lazy(lambda: z.integer()).meta({"id": "Same"})
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.object({
                "a": duplicate_a, "b": duplicate_b,
            }))

        def broken():
            raise RuntimeError("boom")

        with self.assertRaises(UnrepresentableError) as caught:
            to_json_schema(z.lazy(broken).meta({"id": "Broken"}))
        self.assertIn("lazy factory failed", str(caught.exception))

    def test_unrepresentable_nodes(self):
        cases = (
            z.string().transform(len),
            z.string().refine(lambda value: True),
            z.string().super_refine(lambda value: None),
            z.string().trim(),
            z.string().default_factory(lambda: "x"),
            z.instance_of(int),
            z.preprocess(str, z.string()),
            z.string().pipe(z.string()),
            z.lazy(lambda: z.string()),
            z.string().regex("a").regex("b"),
            z.string().regex(re.compile("a", re.IGNORECASE)),
            z.integer().catch(0),
            z.string().overwrite(str.upper),
            z.record(z.integer(), z.string()),
            z.record(z.string().transform(str.upper), z.integer()),
        )
        for schema in cases:
            with self.subTest(schema=schema):
                with self.assertRaises(UnrepresentableError):
                    to_json_schema(schema)
                self.assertEqual(
                    to_json_schema(schema, unrepresentable="any"), {},
                )

        nested = z.object({"value": z.string().transform(len)})
        with self.assertRaises(UnrepresentableError) as caught:
            to_json_schema(nested)
        self.assertEqual(caught.exception.path, ("properties", "value"))
        self.assertEqual(
            to_json_schema(nested, unrepresentable="any"),
            {
                "type": "object",
                "properties": {"value": {}},
                "required": ["value"],
                "additionalProperties": False,
            },
        )
        with self.assertRaises(UnrepresentableError):
            to_json_schema(z.unknown().default(object()))
        self.assertEqual(
            to_json_schema(z.unknown().default(object()), unrepresentable="any"),
            {},
        )

    def test_invalid_arguments(self):
        with self.assertRaises(TypeError):
            to_json_schema("not a schema")
        for kwargs in (
            {"target": "draft-07"},
            {"io": "both"},
            {"unrepresentable": "ignore"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                to_json_schema(z.string(), **kwargs)


if __name__ == "__main__":
    unittest.main()
