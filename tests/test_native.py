"""Integration checks for behavior across the Python/Rust boundary."""

import dataclasses
import gc
import importlib.machinery
import json
import math
import subprocess
import sys
import unittest
import weakref
from typing import Annotated

from zodish import MISSING, Failure, Issue, ValidationError, _native, z
from zodish._boundary import (
    _issue_conforms,
    _schema_conforms,
    _validation_error_conforms,
)
from zodish._errors import _issue_from_raw


class NativeTests(unittest.TestCase):
    def test_surrogates_in_coercion_and_stringbool(self):
        for schema, code in (
            (z.coerce.integer(), "invalid_type"),
            (z.coerce.number(), "invalid_type"),
            (z.coerce.boolean(), "invalid_type"),
            (z.string().stringbool(), "invalid_value"),
            (z.string().stringbool(case_sensitive=True), "invalid_value"),
        ):
            with self.subTest(schema=schema):
                result = schema.array().safe_parse(["\ud800"])
                self.assertIsInstance(result, Failure)
                issue, = result.error.issues
                self.assertEqual((issue.code, issue.path), (code, (0,)))
        schema = z.string().stringbool(truthy=("İ",), falsy=("\ud800",))
        self.assertIs(schema.parse("i\u0307"), True)
        self.assertIs(schema.parse("\ud800"), False)

    def test_encoding_reports_colliding_record_keys(self):
        key = z.codec(z.string(), z.string(), decode=str.upper, encode=str.lower)
        for factory in (z.record, z.map):
            with self.subTest(factory=factory):
                schema = factory(key, z.integer())
                self.assertEqual(schema.encode({"A": 1, "B": 2}), {"a": 1, "b": 2})
                result = schema.safe_encode({"A": 1, "a": 2})
                issue, = result.error.issues
                self.assertEqual((issue.code, issue.path), ("duplicate_key", ("a",)))
                self.assertEqual(issue.params["keys"], ("A", "a"))

    def test_unknown_fast_paths_reject_missing(self):
        required = z.unknown()
        for schema, raw, paths in (
            (required, MISSING, [()]),
            (required.array(), [None, MISSING, MISSING], [(1,), (2,)]),
            (z.tuple(required), (MISSING,), [(0,)]),
            (z.object({"a": required, "b": required}), {"a": MISSING}, [("a",), ("b",)]),
        ):
            with self.subTest(schema=schema):
                result = schema.safe_parse(raw)
                self.assertIsInstance(result, Failure)
                self.assertEqual([(i.code, i.path) for i in result.error.issues],
                                 [("required", path) for path in paths])
        self.assertEqual(required.array().parse([None]), [None])
        self.assertEqual(z.object({"a": required.optional()}).parse({"a": MISSING}), {})

    def test_multiple_of_preserves_large_float_remainders(self):
        valid = (
            (1000000000000000.0, 2),
            (1000000000000000.0, 2.0),
            (1e300, 2),
            (2.5, 0.5),
            (0.3, 0.1),
            (-0.3, 0.1),
            (100000.1, 0.1),
            (0.0, 0.1),
        )
        for value, divisor in valid:
            with self.subTest(value=value, divisor=divisor):
                self.assertEqual(z.number().multiple_of(divisor).parse(value), value)
        invalid = (
            (1000000000000001.0, 2),
            (1000000000000001.0, 2.0),
            (-1000000000000001.0, 2),
            (1000000000000001.0, 1.5),
            (0.35, 0.1),
            (1e-20, 1),
        )
        for value, divisor in invalid:
            with self.subTest(value=value, divisor=divisor):
                result = z.number().multiple_of(divisor).safe_parse(value)
                self.assertIsInstance(result, Failure)
                self.assertEqual(result.error.issues[0].code, "not_multiple_of")

    def test_integer_multiples_of_fractional_steps_are_exact(self):
        for builder in (z.integer, z.number):
            for step, numerator in ((1.5, 3), (0.1, 1), (0.07, 7), (0.25, 1)):
                schema = builder().multiple_of(step)
                for value in (2**53 + 1, 2**53 + 3, -(2**53 + 5), 10**500 * 21, 0):
                    with self.subTest(builder=builder, step=step, value=value):
                        expected = value % numerator == 0
                        self.assertEqual(schema.validate(value), expected)
                        self.assertEqual(schema.validate_json(str(value)), expected)
                self.assertEqual(schema.to_json_schema()["multipleOf"], step)
        failure = z.integer().multiple_of(1.5).safe_parse(2**53 + 3)
        self.assertEqual(failure.error.issues[0].params["divisor"], 1.5)

    def test_builtin_decoders_respect_integer_digit_limit(self):
        previous = sys.get_int_max_str_digits()
        self.addCleanup(sys.set_int_max_str_digits, previous)
        sys.set_int_max_str_digits(640)
        number = "1" * 641
        schema = z.integer()
        for raw in (number, number.encode(), bytearray(number, "ascii")):
            with self.subTest(raw_type=type(raw)):
                self.assertFalse(schema.validate_json(raw))
                result = schema.safe_parse_json(raw)
                self.assertEqual(result.error.issues[0].code, "invalid_format")
                self.assertEqual(result.error.issues[0].params["format"], "json")
        for codec, raw, expected in (
            (z.codecs.json_text(), number, "json"),
            (z.codecs.iso_duration(), f"P{number}D", "duration"),
        ):
            issue, = codec.safe_decode(raw).error.issues
            self.assertEqual((issue.code, issue.params["format"]), ("invalid_format", expected))
        with self.assertRaises(ValueError):
            z.string().transform(int).safe_parse_json(json.dumps(number))
        self.assertEqual(sys.get_int_max_str_digits(), 640)

    def test_json_surrogates_use_python_decoding(self):
        surrogate = "\ud800"
        for schema, value in (
            (z.string(), surrogate),
            (z.literal(surrogate), surrogate),
            (z.string().array(), [surrogate]),
            (z.object({"value": z.string()}), {"value": surrogate}),
            (z.object({surrogate: z.string()}), {surrogate: "value"}),
        ):
            for ensure_ascii in (False, True):
                with self.subTest(value=repr(value), ensure_ascii=ensure_ascii):
                    data = json.dumps(value, ensure_ascii=ensure_ascii)
                    self.assertEqual(schema.parse_json(data), schema.parse(json.loads(data)))
        self.assertIsInstance(z.literal(surrogate).safe_parse_json('"other"'), Failure)
        self.assertIsInstance(z.string().safe_parse_json('"' + surrogate), Failure)

    def test_legacy_generic_inheritance_does_not_loop(self):
        script = """
from typing import Generic, TypeVar
from zodish import Failure, z
T = TypeVar("T")
@z.dataclass
class Base(Generic[T]):
    value: T
@z.dataclass
class Child(Base[T], Generic[T]):
    pass
assert Child(value="text").value == "text"
assert Child.parse({"value": 1}).value == 1
@z.dataclass
class Concrete(Child[int]):
    pass
assert Concrete(value=1).value == 1
assert isinstance(Concrete.safe_parse({"value": "text"}), Failure)
"""
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_required_output_native_guard(self):
        def omit(_):
            calls.append("omit")
            return MISSING

        calls = []
        field = z.integer().transform(omit)
        node = _native.NativeSchema("required_output", (field._node,), ())
        with self.assertRaises(ValidationError) as raised:
            node.parse(1, MISSING, Issue, ValidationError)
        self.assertEqual(calls, ["omit"])
        self.assertEqual(
            [(issue.code, issue.path) for issue in raised.exception.issues],
            [("required", ())],
        )
        node = _native.NativeSchema("required_output", (z.integer().default(3)._node,), ())
        self.assertEqual(node.parse(MISSING, MISSING, Issue, ValidationError), 3)
        for children, args in (((), ()), ((field._node,), (1,)), ((field._node,) * 2, ())):
            with self.subTest(children=children, args=args), self.assertRaises(ValueError):
                _native.NativeSchema("required_output", children, args)

    def test_native_issue_bundle_survives_gc_and_formats(self):
        failure = z.object({
            "name": z.string().min(2),
            "tags": z.string().array(),
        }).safe_parse({"name": "x", "tags": ["ok", 1]})
        self.assertIsInstance(failure, Failure)
        error = failure.error
        gc.collect()
        self.assertIn("name: Must contain at least 2 characters", str(error))
        self.assertEqual(
            [(issue.code, issue.path) for issue in error.issues],
            [("too_small", ("name",)), ("invalid_type", ("tags", 1))],
        )

    def test_extension_is_required_and_loaded(self):
        self.assertEqual(_native.BACKEND, "rust")
        self.assertTrue(any(
            _native.__file__.endswith(suffix)
            for suffix in importlib.machinery.EXTENSION_SUFFIXES
        ))
        self.assertIsInstance(z.string()._node, _native.NativeSchema)
        self.assertFalse(hasattr(z.string(), "_parser"))

    def test_native_nodes_expose_read_only_introspection(self):
        node = z.string().min(3)._node
        self.assertEqual(node.kind, "length_min")
        self.assertEqual(len(node.children), 1)
        self.assertEqual(node.children[0].kind, "string")
        self.assertEqual(node.args[0], 3)
        self.assertEqual(node.args[1], "Must contain at least 3 characters")
        self.assertIsInstance(node.children, tuple)
        self.assertIsInstance(node.args, tuple)
        with self.assertRaises(AttributeError):
            node.kind = "string"

        object_node = z.object({"name": z.string()})._node
        self.assertEqual(object_node.kind, "object")
        self.assertEqual(object_node.children[0].kind, "string")
        self.assertEqual(object_node.args[0], ("name",))
        self.assertEqual(object_node.args[1], "strip")

        union_node = z.discriminated_union("kind", {
            "a": z.object({"kind": z.literal("a")}),
        })._node
        self.assertEqual(union_node.kind, "discriminated_union")
        self.assertEqual(union_node.args[0], "kind")
        self.assertEqual(union_node.args[1], ("a",))

        self.assertEqual(z.number().gt(1)._node.kind, "exclusive_min")
        self.assertEqual(z.number().lt(1)._node.kind, "exclusive_max")
        self.assertEqual(z.number().multiple_of(2)._node.kind, "multiple_of")
        self.assertEqual(z.string().starts_with("a")._node.kind, "starts_with")
        self.assertEqual(z.string().ends_with("a")._node.kind, "ends_with")
        self.assertEqual(z.string().includes("a")._node.kind, "includes")
        self.assertEqual(z.string().ipv6()._node.kind, "ipv6")

    def test_optional_union_branches_handle_missing(self):
        self.assertIs(z.union(z.integer(), z.string().optional()).parse(), MISSING)
        self.assertEqual(z.union(z.integer(), z.string().default("x")).parse(), "x")
        self.assertEqual(z.object({"x": z.union(z.string().optional(), z.integer())}).parse({}), {})
        result = z.union(z.string(), z.integer()).safe_parse()
        self.assertEqual(result.error.issues[0].code, "invalid_union")
        self.assertEqual(result.error.issues[0].branches[0][0].code, "required")

    def test_python_unicode_and_regex_semantics(self):
        self.assertEqual(z.string().min(1).max(1).parse("😀"), "😀")
        self.assertEqual(z.string().min(2).max(2).parse("e\u0301"), "e\u0301")
        self.assertEqual(z.string().trim().upper().parse("\u2003straße\u2003"), "STRASSE")
        self.assertEqual(z.string().lower().parse("ΟΣ"), "ος")
        self.assertEqual(z.string().regex(r"^(\w+)\1$").parse("abab"), "abab")
        surrogate = "\ud800"
        self.assertEqual(z.string().max(1).parse(surrogate), surrogate)
        self.assertEqual(
            z.object({surrogate: z.string()}).parse({surrogate: "x"}),
            {surrogate: "x"},
        )
        self.assertEqual(
            z.string().starts_with(surrogate).parse(surrogate + "x"),
            surrogate + "x",
        )
        self.assertEqual(
            z.string().ends_with(surrogate).parse("x" + surrogate),
            "x" + surrogate,
        )
        self.assertEqual(
            z.string().includes(surrogate).parse("x" + surrogate + "y"),
            "x" + surrogate + "y",
        )

    def test_arbitrary_precision_bounds(self):
        huge = 10**1000
        self.assertEqual(z.integer().min(huge).parse(huge + 1), huge + 1)
        self.assertEqual(z.number().int().max(huge).parse(huge), huge)
        self.assertIsInstance(z.integer().min(huge).safe_parse(huge - 1), Failure)
        self.assertIsInstance(z.string().min(huge).safe_parse("x"), Failure)

    def test_string_operations_use_builtin_methods_for_subclasses(self):
        class Text(str):
            def strip(self):
                return 123

            def lower(self):
                return None

            def upper(self):
                raise AssertionError("Subclass method must not run")

            def startswith(self, prefix, *args):
                raise AssertionError("Subclass method must not run")

            def endswith(self, suffix, *args):
                raise AssertionError("Subclass method must not run")

            def find(self, substring, *args):
                raise AssertionError("Subclass method must not run")

        for schema, raw, expected in (
            (z.string().trim(), Text(" x "), "x"),
            (z.string().lower(), Text("ΟΣ"), "ος"),
            (z.string().upper(), Text("straße"), "STRASSE"),
            (z.string().trim().lower().min(1), Text(" X "), "x"),
            (z.string().starts_with("a"), Text("abc"), "abc"),
            (z.string().ends_with("c"), Text("abc"), "abc"),
            (z.string().includes("b"), Text("abc"), "abc"),
        ):
            with self.subTest(raw=raw, expected=expected):
                self.assertEqual(schema.parse(raw), expected)
                self.assertIsInstance(schema.safe_parse(123), Failure)
        self.assertIsInstance(z.string().trim().min(1).safe_parse(Text(" ")), Failure)
        self.assertIsInstance(z.string().starts_with("b").safe_parse(Text("abc")), Failure)

    def test_large_integer_diagnostics_respect_python_digit_limit(self):
        previous_limit = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(640)
            huge = 10**5000
            for bound in (huge, -huge):
                with self.subTest(negative=bound < 0):
                    self.assertEqual(z.integer().min(bound).parse(bound), bound)
                    self.assertEqual(z.number().max(bound).parse(bound), bound)
                    self.assertEqual(z.literal(bound).parse(bound), bound)
                    self.assertEqual(z.integer().gt(bound).parse(bound + 1), bound + 1)
                    self.assertEqual(z.integer().lt(bound).parse(bound - 1), bound - 1)
                    cases = [
                        (z.integer().min(bound), bound - 1),
                        (z.number().max(bound), bound + 1),
                        (z.literal(bound), bound + 1),
                        (z.integer().gt(bound), bound),
                        (z.integer().lt(bound), bound),
                    ]
                    if bound > 0:
                        self.assertEqual(
                            z.integer().multiple_of(bound).parse(bound),
                            bound,
                        )
                        cases.append((z.integer().multiple_of(bound), 1))
                    for schema, invalid in cases:
                        result = schema.safe_parse(invalid)
                        self.assertIsInstance(result, Failure)
                        self.assertIn("integer with", result.error.issues[0].message)
                        json.dumps(result.error.to_dict())
            for schema, raw in (
                (z.string().min(huge), "x"),
                (z.integer().array().min(huge), [1]),
            ):
                self.assertIsInstance(schema.safe_parse(raw), Failure)
            self.assertEqual(z.string().max(huge).parse("x"), "x")
            self.assertEqual(z.integer().array().max(huge).parse([1]), [1])
            self.assertEqual(sys.get_int_max_str_digits(), 640)
        finally:
            sys.set_int_max_str_digits(previous_limit)

    def test_callback_errors_aggregate_and_other_exceptions_propagate(self):
        def reject(_):
            raise ValidationError([Issue("custom", "Rejected by callback", ("provided",))])

        schema = z.object({
            "a": z.string().transform(reject), "b": z.integer(),
        })
        result = schema.safe_parse({"a": "a", "b": "bad"})
        self.assertEqual([i.path for i in result.error.issues], [("provided",), ("b",)])

        def rethrow_deferred(_):
            try:
                z.string().min(1).parse("")
            except ValidationError as error:
                raise error

        nested = z.object({
            "a": z.string().transform(rethrow_deferred), "b": z.integer(),
        }).safe_parse({"a": "a", "b": "bad"})
        self.assertEqual([i.path for i in nested.error.issues], [(), ("b",)])

        with self.assertRaises(TypeError):
            z.string().transform(lambda _: 1 + "a").safe_parse("a")

        decoded = z.codec(
            z.string(), z.integer(), decode=reject, encode=str,
        ).safe_parse("1")
        self.assertIsInstance(decoded, Failure)
        self.assertEqual(decoded.error.issues[0].path, ("provided",))
        encoded = z.codec(
            z.string(), z.integer(), decode=int, encode=reject,
        ).safe_encode(1)
        self.assertIsInstance(encoded, Failure)
        self.assertEqual(encoded.error.issues[0].path, ("provided",))

    def test_async_callbacks_are_rejected(self):
        async def async_callback(value):
            return False

        async def async_generator(value):
            yield value

        for build in (
            lambda: z.string().refine(async_callback),
            lambda: z.string().transform(async_callback),
            lambda: z.preprocess(async_callback, z.string()),
            lambda: z.string().default_factory(async_callback),
            lambda: z.lazy(async_callback),
            lambda: z.string().super_refine(async_callback),
            lambda: z.string().overwrite(async_callback),
            lambda: z.string().catch(async_callback),
            lambda: z.string().refine(async_generator),
            lambda: z.codec(
                z.string(), z.integer(), decode=async_callback, encode=str,
            ),
            lambda: z.codec(
                z.string(), z.integer(), decode=int, encode=async_callback,
            ),
        ):
            with self.subTest(build=build), self.assertRaises(TypeError):
                build()

        def returning_coroutine(value):
            return async_callback(value)

        def returning_async_generator(value):
            return async_generator(value)

        for build in (
            lambda: z.string().refine(returning_coroutine),
            lambda: z.string().transform(returning_coroutine),
            lambda: z.preprocess(returning_coroutine, z.unknown()),
            lambda: z.string().super_refine(returning_coroutine),
            lambda: z.string().overwrite(returning_coroutine),
            lambda: z.integer().catch(returning_coroutine),
            lambda: z.string().refine(returning_async_generator),
            lambda: z.codec(
                z.string(), z.integer(),
                decode=returning_coroutine, encode=str,
            ).safe_parse("1"),
            lambda: z.codec(
                z.string(), z.integer(),
                decode=int, encode=returning_coroutine,
            ).safe_encode(1),
        ):
            with self.subTest(build=build), self.assertRaises(TypeError):
                build().safe_parse("x")

        with self.assertRaises(TypeError):
            z.string().default_factory(lambda: async_callback("x")).safe_parse()
        with self.assertRaises(TypeError):
            z.lazy(lambda: async_callback("x")).safe_parse("x")

        class AwaitableList(list):
            def __await__(self):
                yield None

        with self.assertRaises(TypeError):
            z.string().transform(lambda _: AwaitableList()).safe_parse("x")

        with self.assertRaisesRegex(TypeError, "must be synchronous"):
            z.string().refine(async_callback)
        with self.assertRaisesRegex(TypeError, "async validation is not supported"):
            z.string().refine(returning_coroutine).safe_parse("x")
        with self.assertRaisesRegex(TypeError, "must be synchronous"):
            z.codec(z.string(), z.integer(), decode=async_callback, encode=str)
        with self.assertRaisesRegex(TypeError, "async validation is not supported"):
            z.codec(
                z.string(), z.integer(), decode=returning_coroutine, encode=str,
            ).safe_parse("1")

    def test_refine_paths_are_relative_to_the_current_location(self):
        inner = z.object({"name": z.string()}).refine(
            lambda value: bool(value["name"]), "name required", path=("name",),
        )
        result = z.object({"profile": inner}).safe_parse({"profile": {"name": ""}})
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].path, ("profile", "name"))
        self.assertEqual(result.error.issues[0].code, "custom")

    def test_super_refine_emits_multiple_relative_issues(self):
        schema = z.object({"a": z.integer(), "b": z.integer()}).super_refine(
            lambda value: [
                Issue("too_small", "a is small", ("a",), params={"minimum": 10}),
                Issue("too_big", "b is big", ("b",), params={"maximum": 1}),
                Issue("custom", "form"),
            ],
        )
        result = schema.safe_parse({"a": 1, "b": 2})
        self.assertIsInstance(result, Failure)
        self.assertEqual(
            [
                (issue.code, issue.message, issue.path, dict(issue.params))
                for issue in result.error.issues
            ],
            [
                ("too_small", "a is small", ("a",), {"minimum": 10}),
                ("too_big", "b is big", ("b",), {"maximum": 1}),
                ("custom", "form", (), {}),
            ],
        )

        nested = z.object({
            "profile": z.object({"name": z.string()}).super_refine(
                lambda value: Issue("custom", "bad name", ("name",)),
            ),
        })
        nested_result = nested.safe_parse({"profile": {"name": "x"}})
        self.assertIsInstance(nested_result, Failure)
        self.assertEqual(nested_result.error.issues[0].path, ("profile", "name"))

        self.assertEqual(z.integer().super_refine(lambda value: None).parse(1), 1)
        self.assertEqual(z.integer().super_refine(lambda value: []).parse(1), 1)
        tuple_result = z.integer().super_refine(
            lambda value: (Issue("custom", "tuple issue"),),
        ).safe_parse(1)
        self.assertIsInstance(tuple_result, Failure)
        self.assertEqual(tuple_result.error.issues[0].message, "tuple issue")
        with self.assertRaises(TypeError):
            z.integer().super_refine(lambda value: "bad").safe_parse(1)
        with self.assertRaises(TypeError):
            z.integer().super_refine(lambda value: ["bad"]).safe_parse(1)

        def reject(value):
            raise ValidationError([Issue("custom", "rejected", ("provided",))])

        rejected = z.integer().super_refine(reject).safe_parse(1)
        self.assertIsInstance(rejected, Failure)
        self.assertEqual(rejected.error.issues[0].path, ("provided",))

    def test_empty_callback_validation_errors_remain_failures(self):
        def reject(_):
            raise ValidationError([])

        rejected = z.integer().transform(reject)
        for schema, raw, paths in (
            (rejected, 1, [()]),
            (rejected.array(), [1, 2], [(0,), (1,)]),
            (z.tuple(rejected), [1], [(0,)]),
            (z.object({"x": rejected}), {"x": 1}, [("x",)]),
            (z.record(rejected), {"x": 1}, [("x",)]),
            (z.object({"x": rejected, "y": z.string()}),
             {"x": 1, "y": 2}, [("x",), ("y",)]),
        ):
            with self.subTest(paths=paths):
                result = schema.safe_parse(raw)
                self.assertIsInstance(result, Failure)
                self.assertEqual([i.path for i in result.error.issues], paths)
                self.assertEqual(result.error.issues[0].code, "custom")
                self.assertEqual(result.error.issues[0].message, "Invalid value")
                json.dumps(result.error.to_dict())
        self.assertEqual(z.union(rejected, z.integer()).parse(1), 1)
        result = z.union(rejected, z.string()).safe_parse(1)
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].branches[0][0].code, "custom")

    def test_lazy_factory_is_resolved_once_per_parse(self):
        calls = 0

        def factory():
            nonlocal calls
            calls += 1
            return z.object({
                "value": z.integer(),
                "children": node.array(),
            })

        node = z.lazy(factory)
        payload = {
            "value": 1,
            "children": [{"value": 2, "children": []}],
        }
        self.assertEqual(node.parse(payload)["value"], 1)
        self.assertEqual(calls, 1)
        self.assertEqual(node.parse(payload)["value"], 1)
        self.assertEqual(calls, 2)

        schemas = iter([
            z.object({"value": z.integer()}),
            z.object({"value": z.string()}),
        ])
        dynamic = z.lazy(lambda: next(schemas))
        self.assertEqual(dynamic.parse({"value": 1}), {"value": 1})
        self.assertEqual(dynamic.parse({"value": "x"}), {"value": "x"})

    def test_native_recursion_limit_for_cycles(self):
        node = z.lazy(lambda: z.object({"child": node}))
        data = {}
        data["child"] = data
        with self.assertRaises(RecursionError):
            node.safe_parse(data)
        circular = z.lazy(lambda: circular)
        with self.assertRaises(RecursionError):
            circular.parse(1)

    def test_native_python_boundary_contract(self):
        issue = Issue("custom", "x", path=("field",), params={"values": [1]})
        self.assertIs(_issue_conforms(issue), issue)
        self.assertIsInstance(_native.NativeIssueBundle, type)

        raw = ("custom", "x", ("field",), (), {"values": [1]})
        rebuilt = _issue_from_raw(raw)
        self.assertEqual(
            (
                rebuilt.code,
                rebuilt.message,
                rebuilt.path,
                rebuilt.branches,
                dict(rebuilt.params),
            ),
            ("custom", "x", ("field",), (), {"values": [1]}),
        )

        error = z.string().safe_parse(1).error
        self.assertIs(_validation_error_conforms(error), error)
        self.assertTrue(callable(error._from_bundle))
        self.assertIsInstance(error.issues, tuple)

        schema = z.string()
        self.assertIs(_schema_conforms(schema), schema)
        self.assertIsInstance(schema._node, _native.NativeSchema)

        obj = z.object({"field": schema}).strict()._node
        self.assertEqual(obj.args, (("field",), "strict", None, ("field",), (("field",),)))
        with self.assertRaises(ValueError):
            _native.NativeSchema("object", obj.children, (*obj.args[:4], ((),)))

    def test_cyclic_issue_branches_raise_recursion_error(self):
        issue = Issue("custom", "boom")
        object.__setattr__(issue, "branches", ((issue,),))

        schema = z.string().super_refine(lambda _: issue)
        with self.assertRaises(RecursionError):
            schema.parse("x")
        with self.assertRaises(RecursionError):
            schema.safe_parse("x")

        def raise_validation_error(_):
            raise ValidationError([issue])

        with self.assertRaises(RecursionError):
            z.string().refine(raise_validation_error, "unused").parse("x")

    def test_small_thread_stack_raises_instead_of_crashing(self):
        # The native depth guard is per-parse, so a callback can re-enter with
        # a fresh budget while outer Rust frames remain. Run each case in a
        # child process: a regression must fail this test, not the test runner.
        script = """
import threading
from zodish import z

try:
    threading.stack_size(512 * 1024)
except (ValueError, RuntimeError):
    print("skip: stack size unsupported")
    raise SystemExit(0)

def run_case(name, schema, value):
    print(f"case: {name}", flush=True)
    try:
        schema.parse(value)
    except RecursionError:
        return
    raise SystemExit(f"{name} did not raise RecursionError")

def plain_lazy():
    holder = {}
    holder["schema"] = z.lazy(lambda: holder["schema"])
    run_case("plain lazy", holder["schema"], 1)

def lazy_with_refine():
    holder = {}
    holder["schema"] = z.lazy(lambda: holder["schema"]).refine(
        lambda _: True, "no",
    )
    run_case("lazy with refine", holder["schema"], 1)

def reentrant_parse():
    holder = {}
    holder["schema"] = z.string().refine(
        lambda value: holder["schema"].parse(value), "no",
    )
    run_case("re-entrant parse", holder["schema"], "x")

errors = []
def target():
    try:
        plain_lazy()
        lazy_with_refine()
        reentrant_parse()
    except BaseException as error:
        errors.append(error)

thread = threading.Thread(target=target)
thread.start()
thread.join()
if errors:
    raise errors[0]
print("all cases ok")
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if "skip:" in result.stdout:
            self.skipTest(result.stdout.strip())
        self.assertEqual(
            result.returncode, 0,
            msg=f"child process failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertIn("all cases ok", result.stdout)

    def test_issue_branches_preserve_occurrences_and_detect_cycles(self):
        leaf = Issue("custom", "leaf")
        root = Issue("union", "root", branches=((leaf,), (leaf,)))
        branches = root.to_dict()["branches"]
        branches[0][0]["message"] = "changed"
        self.assertEqual(branches[1][0]["message"], "leaf")
        error = ValidationError([root])
        messages = iter(["root", "first", "second"])
        error._set_error_mapper(lambda _: next(messages))
        self.assertEqual([b[0].message for b in error.issues[0].branches], ["first", "second"])
        object.__setattr__(leaf, "branches", ((leaf,),))
        with self.assertRaises(RecursionError):
            leaf.to_dict()

    def test_issue_conversion_and_materialization_small_thread_stack(self):
        script = """
import threading
from zodish import Failure, Issue, z

try:
    threading.stack_size(256 * 1024)
except (ValueError, RuntimeError):
    print("skip: stack size unsupported")
    raise SystemExit(0)

def from_python_chain():
    chain = Issue("custom", "leaf")
    for _ in range(200):
        chain = Issue("custom", "x", (), ((chain,),))
    result = z.string().super_refine(lambda _: chain).safe_parse("value")
    assert isinstance(result, Failure)
    assert len(result.error.issues) == 1
    assert result.error.to_dict()["issues"][0]["branches"]
    assert str(result.error)

# Build a nested native union failure bundle on the main thread, then convert
# and serialize it on a small-stack worker thread.
from zodish._native import NativeSchema
from zodish._core import Schema
inner = Issue("custom", "leaf")
for _ in range(200):
    inner = Issue("custom", "x", (), ((inner,),))
node = NativeSchema("super_refine", (NativeSchema("string", (), ()),), (lambda _: inner,))
for _ in range(50):
    node = NativeSchema("union", (node,), ())
failure = Schema(node).safe_parse("value")

def to_raw_on_small_stack():
    assert isinstance(failure, Failure)
    issues = failure.error.issues
    assert len(issues) == 1
    assert failure.error.to_dict()["issues"]
    assert str(failure.error)

errors = []
def run(fn):
    try:
        fn()
    except BaseException as exc:
        errors.append(exc)

t1 = threading.Thread(target=run, args=(from_python_chain,))
t1.start()
t1.join()
t2 = threading.Thread(target=run, args=(to_raw_on_small_stack,))
t2.start()
t2.join()
assert not errors, errors
print("all issue stack cases ok")
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if "skip:" in result.stdout:
            self.skipTest(result.stdout.strip())
        self.assertEqual(
            result.returncode, 0,
            msg=f"child process failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertIn("all issue stack cases ok", result.stdout)

    def test_deep_native_issue_branches_serialize_and_collect(self):
        from zodish._core import Schema

        class Marker:
            pass

        def make_schema(leaf_params):
            holder = [Issue("custom", "leaf", (), (), leaf_params)]
            for _ in range(240):
                cur = holder[0]
                holder[0] = Issue("custom", "x", (), ((cur,),))
            node = _native.NativeSchema(
                "super_refine",
                (_native.NativeSchema("integer", (), ()),),
                (lambda _, h=holder: h[0],),
            )
            for _ in range(200):
                node = _native.NativeSchema("union", (node,), ())
            return Schema(node), holder

        # Deep tree (> 400 branch levels, schema depth < 256): serialization,
        # dict conversion, and error mapping all succeed without RecursionError.
        schema, holder = make_schema({})
        error = schema.safe_parse(5, error=lambda issue: "mapped " + issue.message).error
        self.assertEqual(error.issues[0].message, "mapped No union branch matched")
        self.assertIn("branches", error.to_dict()["issues"][0])
        holder.clear()
        del schema, holder

        # Unmaterialized native bundle cycle with params at branch depth > 256:
        # GC must still trace params through visit_issue and break the cycle.
        target = Marker()
        ref = weakref.ref(target)
        param_box_obj = type("Box", (), {"value": target})()
        schema, holder = make_schema({"box": param_box_obj})
        bundle_error = schema.safe_parse(5).error
        param_box_obj.back = bundle_error
        del target, param_box_obj, bundle_error, schema
        holder.clear()
        del holder
        gc.collect()
        self.assertIsNone(ref())

    def test_native_object_alias_invariants_enforced(self):
        integer = _native.NativeSchema("integer", (), ())
        good = _native.NativeSchema(
            "object",
            (integer,),
            (("name",), "strict", None, ("userName",), (("userName", "name"),)),
        )
        self.assertEqual(
            good.parse({"userName": 1}, MISSING, Issue, ValidationError),
            {"name": 1},
        )
        invalid_args = [
            (("name",), "strict", None, ("other",), (("userName",),)),
            (
                ("a", "b"), "strict", None, ("x", "y"),
                (("x", "shared"), ("y", "shared")),
            ),
            (("x", "x"), "strict", None, ("x", "x"), (("x",), ("x",))),
        ]
        for args in invalid_args:
            children = (integer, integer) if len(args[0]) == 2 else (integer,)
            with self.subTest(args=args), self.assertRaises(ValueError):
                _native.NativeSchema("object", children, args)

    def test_intersection_merge_depth_is_bounded(self):
        schema = z.intersection(z.unknown(), z.unknown())
        nested = {}
        for _ in range(1000):
            nested = {"child": nested}
        with self.assertRaises(RecursionError):
            schema.safe_parse(nested)
        cyclic = {}
        cyclic["child"] = cyclic
        with self.assertRaises(RecursionError):
            schema.safe_parse(cyclic)
        self.assertEqual(schema.parse({"a": {"b": 1}}), {"a": {"b": 1}})

    def test_native_gc_traces_recursive_closures(self):
        def create_cycle():
            schema = z.lazy(lambda: schema)
            return weakref.ref(schema)

        ref = create_cycle()
        gc.collect()
        self.assertIsNone(ref())

    def test_callbacks_can_mutate_input_safely(self):
        data = {"a": 1, "b": 2}

        def mutate(value):
            data.clear()
            return value

        self.assertEqual(z.record(z.integer().transform(mutate)).parse(data), {"a": 1, "b": 2})

        data = {"a": "x", "b": 1}

        def mutate_object(value):
            data.clear()
            return value

        self.assertEqual(
            z.object({
                "a": z.string().transform(mutate_object),
                "b": z.integer(),
            }).parse(data),
            {"a": "x", "b": 1},
        )
        data = [1, 2]

        def mutate_list(value):
            data.append(3)
            return value

        self.assertEqual(z.integer().transform(mutate_list).array().parse(data), [1, 2])

    def test_invalid_native_nodes_raise_instead_of_panicking(self):
        for kind, children, args in (
            ("invalid", (), ()), ("array", (), ()), ("union", (), ()),
            ("integer", (), (1,)), ("object", (), (("x",), "strip")),
            ("discriminated_union", (), ()),
            ("discriminated_union", (z.string()._node,), ("kind", ("a", "b"))),
            ("catch", (), ()),
            ("nonoptional", (), ()),
            ("overwrite", (), ()),
            ("record", (), ()),
            ("tuple", (), ()),
            ("object", (), (("x",), "strip", None)),
            ("intersection", (), ()),
            ("intersection", (z.string()._node,), ()),
            ("exact_instance", (), ()),
            ("json", (), (1,)),
            ("native_enum", (), ()),
            ("coerce", (), ()),
            ("coerce", (z.string()._node,), ("bad",)),
            ("string_bool", (), ()),
            ("exclusive_min", (), ()),
            ("exclusive_max", (), ()),
            ("multiple_of", (), ()),
            ("starts_with", (), ()),
            ("ends_with", (), ()),
            ("includes", (), ()),
            ("ipv6", (), ()),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                _native.NativeSchema(kind, children, args)

    def test_simple_array_fast_paths(self):
        data = ["a", "b"]
        parsed = z.string().array().parse(data)
        self.assertEqual(parsed, data)
        self.assertIsNot(parsed, data)
        string_failure = z.string().array().safe_parse(["a", 1])
        self.assertIsInstance(string_failure, Failure)
        self.assertEqual(string_failure.error.issues[0].path, (1,))

        self.assertEqual(z.number().array().parse([1, 1.5]), [1, 1.5])
        for bad in (math.nan, math.inf, -math.inf, True):
            result = z.number().array().safe_parse([1, bad])
            self.assertIsInstance(result, Failure)
            self.assertEqual(result.error.issues[0].path, (1,))

        self.assertEqual(z.boolean().array().parse([True, False]), [True, False])
        result = z.boolean().array().safe_parse([1])
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].path, (0,))

        self.assertEqual(z.none().array().parse([None, None]), [None, None])
        result = z.none().array().safe_parse(["x"])
        self.assertIsInstance(result, Failure)
        self.assertEqual(result.error.issues[0].path, (0,))

        refs = [object(), object()]
        values = z.unknown().array().parse(refs)
        self.assertEqual(values, refs)
        self.assertIsNot(values, refs)
        self.assertIs(values[0], refs[0])
        self.assertIs(values[1], refs[1])

        for schema in (
            z.string().array(), z.number().array(), z.boolean().array(),
            z.none().array(), z.unknown().array(), z.integer().array(),
        ):
            self.assertEqual(schema.parse([]), [])

        class CustomList(list):
            def __iter__(self):
                return iter((10, 20))

        self.assertEqual(z.integer().array().parse(CustomList([1])), [10, 20])
        self.assertEqual(
            z.integer().transform(lambda value: value + 1).array().parse(
                [1, 2, 3, 4, 5],
            ),
            [2, 3, 4, 5, 6],
        )

    def test_tuple_subclass_iteration_cannot_overrun_children(self):
        class WeirdList(list):
            def __iter__(self):
                return iter([1, 2])

        self.assertIsInstance(z.tuple(z.integer()).safe_parse(WeirdList([1])), Failure)


    def test_native_output_guard(self):
        node = _native.NativeSchema(
            "output_guard",
            (z.unknown()._node, z.integer()._node),
            ("value", "int"),
        )
        self.assertEqual(
            node.parse(1, MISSING, Issue, ValidationError), 1,
        )
        with self.assertRaises(TypeError) as caught:
            node.parse("x", MISSING, Issue, ValidationError)
        self.assertEqual(
            str(caught.exception),
            'field "value" produced str, expected int',
        )

    def test_validated_dataclass_native_boundary(self):
        @z.dataclass
        class Record:
            value: Annotated[int, z.integer()]
            text: Annotated[str, z.string()]

        huge = 10**5000
        record = Record(value=huge, text="héllo")
        self.assertEqual(record.value, huge)
        self.assertEqual(record.text, "héllo")
        with self.assertRaises(ValidationError) as caught:
            Record(value="x", text=1)
        self.assertEqual(
            [issue.path for issue in caught.exception.issues],
            [("value",), ("text",)],
        )

    def test_validated_dataclass_codec_node_kinds(self):
        @z.dataclass
        class Point:
            x: int
            y: int

        codec = z.codecs.dataclass(Point)
        self.assertEqual(codec._node.kind, "dataclass_decode")
        self.assertEqual(codec._encode_node.kind, "dataclass_encode")
        self.assertEqual(codec._encode_node.args[2], ("x", "y"))
        self.assertFalse(codec._node.has_async)
        for children, args in (
            ((), ()),
            ((z.integer()._node, z.unknown()._node), ()),
            (
                (z.integer()._node, z.unknown()._node),
                (Point, ("x",), (0,), (MISSING,), (None,), (), False, (), ()),
            ),
            (
                (z.integer()._node, z.unknown()._node),
                (Point, ("x",), (0,), (MISSING,), (None,), (), False, (), (), (1,)),
            ),
        ):
            with self.subTest(children=children, args=args), self.assertRaises(ValueError):
                _native.NativeSchema("dataclass_decode", children, args)
        with self.assertRaises(ValueError):
            _native.NativeSchema(
                "dataclass_encode", (z.integer()._node,), (Point, ("x", "y"), ("x", "y")),
            )
        for output_names in ((), (1,), "x"):
            with self.subTest(output_names=output_names), self.assertRaises(ValueError):
                _native.NativeSchema(
                    "dataclass_encode", (z.integer()._node,), (Point, ("x",), output_names),
                )

    def test_validated_dataclass_codec_gc_cycle(self):
        @z.dataclass
        class Cyclic:
            value: int

        codec = z.codecs.dataclass(Cyclic)
        self.assertEqual(codec.decode({"value": 1}), Cyclic(1))
        class_ref = weakref.ref(Cyclic)
        codec_ref = weakref.ref(codec)
        del codec
        del Cyclic
        gc.collect()
        self.assertIsNone(class_ref())
        self.assertIsNone(codec_ref())

    def test_validated_dataclass_codec_large_and_unicode_values(self):
        @z.dataclass
        class Big:
            value: int
            text: str

        codec = z.codecs.dataclass(Big)
        huge = 10**5000
        decoded = codec.decode({"value": huge, "text": "héllo wörld ✓"})
        self.assertEqual(decoded, Big(huge, "héllo wörld ✓"))
        self.assertEqual(
            codec.encode(decoded),
            {"value": huge, "text": "héllo wörld ✓"},
        )

    def test_validated_dataclass_decode_input_mutation_snapshot(self):
        @z.dataclass
        class Pair:
            a: int
            b: int

        data: dict[str, object] = {"a": 1, "b": 2}

        def mutate(value: int) -> int:
            data.pop("b")
            data["extra"] = 9
            return value

        codec = z.codecs.dataclass(Pair, fields={
            "a": z.codec(z.integer(), z.integer(), decode=mutate, encode=lambda v: v),
            "b": z.integer(),
        })
        self.assertEqual(codec.decode(data), Pair(1, 2))
        self.assertNotIn("b", data)

    def test_validated_dataclass_decode_missing_default_channels(self):
        @z.dataclass
        class FactoryMissing:
            value: int = dataclasses.field(default_factory=lambda: MISSING)

        codec = z.codecs.dataclass(FactoryMissing)
        self.assertEqual(codec._node.kind, "dataclass_decode")
        with self.assertRaises(TypeError) as factory_caught:
            codec.decode({})
        self.assertEqual(
            str(factory_caught.exception),
            "Field 'value' factory produced MISSING",
        )

        node = _native.NativeSchema(
            "dataclass_decode",
            (
                z.integer()._node,
                z.integer().transform(lambda _: MISSING)._node,
            ),
            (
                FactoryMissing,
                ("value",),
                (1 | 4,),
                (3,),
                (None,),
                (),
                False,
                (),
                (),
                ("value",),
                (("value",),),
            ),
        )
        with self.assertRaises(TypeError) as default_caught:
            node.parse({}, MISSING, Issue, ValidationError)
        self.assertEqual(
            str(default_caught.exception),
            "Field 'value' default produced MISSING",
        )


class AsyncSessionProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_releases_resolved_lazy_nodes(self):
        refs = []

        def factory():
            async def identity(value):
                return value

            refs.append(weakref.ref(identity))
            return z.integer().transform_async(identity)

        left, right = z.lazy(factory), z.lazy(factory)
        schema = z.tuple(left, right, left)
        session = _native.AsyncSession(schema._node, [1, 2, 3], MISSING, Issue, ValidationError)
        done, pending = session.start()
        for _ in range(2):
            self.assertFalse(done)
            token, awaiting = pending
            done, pending = session.resume_value(token, await awaiting)
        self.assertFalse(done)
        self.assertEqual(len(refs), 2)
        self.assertTrue(all(ref() is not None for ref in refs))
        session.close()
        del pending, awaiting
        gc.collect()
        self.assertEqual([ref() for ref in refs], [None, None])

    async def test_successful_session_releases_references(self):
        class Payload:
            pass

        class Callback:
            async def __call__(self, value):
                return True

        callback = Callback()
        value = Payload()
        schema = z.instance_of(Payload).refine_async(callback)
        session = _native.AsyncSession(
            schema._node, value, MISSING, Issue, ValidationError,
        )
        refs = (
            weakref.ref(callback),
            weakref.ref(value),
            weakref.ref(session),
        )

        done, payload = session.start()
        self.assertFalse(done)
        token, awaitable = payload
        awaitable.close()
        done, output = session.resume_value(token, True)
        self.assertTrue(done)
        self.assertIs(output, value)

        del callback, value, schema, session
        del payload, token, awaitable, output, done
        gc.collect()
        self.assertEqual([reference() for reference in refs], [None, None, None])

    async def test_terminal_session_releases_context(self):
        class Payload:
            pass

        async def callback(value, context):
            return True

        context = Payload()
        schema = z.string().refine_with_context_async(callback)
        session = _native.AsyncSession(
            schema._node, "value", MISSING, Issue, ValidationError, context,
        )
        refs = (weakref.ref(context), weakref.ref(session))
        done, payload = session.start()
        self.assertFalse(done)
        token, awaitable = payload
        awaitable.close()
        done, output = session.resume_value(token, True)
        self.assertTrue(done)
        self.assertEqual(output, "value")

        del context, schema, session
        del payload, token, awaitable, output, done
        gc.collect()
        self.assertEqual([reference() for reference in refs], [None, None])

    async def test_failed_session_releases_references(self):
        class Payload:
            pass

        class Callback:
            async def __call__(self, value):
                return False

        callback = Callback()
        value = Payload()
        schema = z.instance_of(Payload).refine_async(callback)
        session = _native.AsyncSession(
            schema._node, value, MISSING, Issue, ValidationError,
        )
        refs = (
            weakref.ref(callback),
            weakref.ref(value),
            weakref.ref(session),
        )

        done, payload = session.start()
        self.assertFalse(done)
        token, awaitable = payload
        awaitable.close()
        try:
            session.resume_value(token, False)
        except ValidationError:
            pass
        else:
            self.fail("expected callback validation to fail")

        del callback, value, schema, session
        del payload, token, awaitable, done
        gc.collect()
        self.assertEqual([reference() for reference in refs], [None, None, None])


if __name__ == "__main__":
    unittest.main()
