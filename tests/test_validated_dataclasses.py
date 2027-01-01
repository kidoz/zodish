import asyncio
import dataclasses
import datetime as dt
import inspect
import unittest
import weakref
from typing import (
    Annotated,
    Any,
    Generic,
    NotRequired,
    Required,
    TypedDict,
    TypeVar,
)

from zodish import (
    MISSING,
    Failure,
    Issue,
    Success,
    ValidatedModel,
    ValidationError,
    to_json_schema,
    z,
)


class ValidatedDataclassTests(unittest.TestCase):
    def test_validated_dataclass_constructor_accepts_and_normalizes(self):
        @z.dataclass
        class User:
            name: Annotated[str, z.string().trim().min(1)]
            age: Annotated[int, z.integer().min(0)]
            nickname: str | None = None

        user = User(name=" Alex ", age=30)
        self.assertEqual(user.name, "Alex")
        self.assertEqual(user, User(name="Alex", age=30, nickname=None))
        self.assertTrue(dataclasses.is_dataclass(User))
        signature = inspect.signature(User)
        self.assertEqual(
            tuple(signature.parameters), ("name", "age", "nickname"),
        )
        self.assertIsNone(signature.parameters["nickname"].default)
        self.assertIsNotNone(User.__init__.__wrapped__)

    def test_validated_dataclass_constructor_aggregates_issues(self):
        @z.dataclass
        class User:
            name: Annotated[str, z.string().min(1)]
            age: Annotated[int, z.integer().min(0)]
            nickname: str | None = None

        with self.assertRaises(ValidationError) as caught:
            User(name="", age=-1, nickname=1)
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [
                ("too_small", ("name",)),
                ("too_small", ("age",)),
                ("invalid_type", ("nickname",)),
            ],
        )

    def test_validated_dataclass_defaults_are_validated(self):
        @z.dataclass
        class Defaults:
            name: Annotated[str, z.string().min(3)] = "valid"
            age: Annotated[int, z.integer().min(0)] = 1

        self.assertEqual(Defaults().name, "valid")
        with self.assertRaises(ValidationError) as caught:
            Defaults(name="x", age=-1)
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [("too_small", ("name",)), ("too_small", ("age",))],
        )

        @z.dataclass
        class BadDefault:
            value: Annotated[int, z.integer().min(0)] = -1

        with self.assertRaises(ValidationError) as caught:
            BadDefault()
        self.assertEqual(caught.exception.issues[0].path, ("value",))

        @z.dataclass
        class BadDefaults:
            name: Annotated[str, z.string().min(3)] = "x"
            age: Annotated[int, z.integer().min(0)] = -1

        with self.assertRaises(ValidationError) as caught:
            BadDefaults()
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [("too_small", ("name",)), ("too_small", ("age",))],
        )

    def test_validated_dataclass_default_factory_called_once(self):
        calls: list[int] = []

        @z.dataclass
        class Item:
            tags: list[str] = dataclasses.field(
                default_factory=lambda: calls.append(1) or [],
            )
            count: Annotated[int, z.integer().min(0)] = 1

        first = Item()
        second = Item()
        Item(tags=["x"])
        self.assertEqual(calls, [1, 1])
        self.assertIsNot(first.tags, second.tags)

    def test_validated_dataclass_strict_types(self):
        @z.dataclass
        class User:
            age: Annotated[int, z.integer()]
            nickname: str | None = None

        for value in ("30", True, 1.0):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                User(age=value)
        self.assertIsNone(User(age=30, nickname=None).nickname)
        with self.assertRaises(ValidationError):
            User(age=30, nickname=1)

    def test_validated_dataclass_none_and_missing(self):
        @z.dataclass
        class User:
            name: str
            nickname: str | None = None

        self.assertIsNone(User(name="x").nickname)
        self.assertIsNone(User(name="x", nickname=None).nickname)
        self.assertEqual(User(name="x", nickname="nick").nickname, "nick")
        for value in (1, 1.5, b"x"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                User(name="x", nickname=value)
        with self.assertRaises(TypeError):
            User()

        @z.dataclass
        class SchemaDefault:
            value: Annotated[int, z.integer().default(5)]

        with self.assertRaises(TypeError):
            SchemaDefault()
        self.assertEqual(SchemaDefault(value=1).value, 1)

    def test_validated_dataclass_operation_order(self):
        calls: list[str] = []

        def upper(value: str) -> str:
            calls.append(value)
            return value.upper()

        @z.dataclass
        class Normalized:
            name: Annotated[
                str, z.string().trim().min(2).overwrite(upper)
            ]

        self.assertEqual(Normalized(name=" ab ").name, "AB")
        self.assertEqual(calls, ["ab"])
        with self.assertRaises(ValidationError):
            Normalized(name=" a ")
        self.assertEqual(calls, ["ab"])

    def test_validated_dataclass_uses_one_native_evaluation(self):
        calls: list[int] = []

        @z.dataclass
        class One:
            value: Annotated[int, z.integer().overwrite(
                lambda value: calls.append(value) or value + 1,
            )]

        self.assertEqual(One(value=1).value, 2)
        self.assertEqual(calls, [1])

    def test_validated_dataclass_explicit_output_guard(self):
        with self.assertRaises(TypeError):
            @z.dataclass
            class StaticMismatch:
                value: Annotated[int, z.string()]

        @z.dataclass
        class DynamicMismatch:
            value: Annotated[str, z.unknown()]

        with self.assertRaises(TypeError) as caught:
            DynamicMismatch(value=1)
        self.assertIn("produced int", str(caught.exception))

        @z.dataclass
        class Items:
            values: Annotated[list[int], z.array(z.string())]

        with self.assertRaises(TypeError):
            Items(values=["x"])

        @z.dataclass
        class TupleValue:
            value: Annotated[tuple[int, str], z.unknown()]

        self.assertEqual(TupleValue(value=(1, "x")).value, (1, "x"))
        with self.assertRaises(TypeError):
            TupleValue(value=[1, "x"])

        @z.dataclass
        class BadOverwrite:
            value: Annotated[int, z.integer().overwrite(lambda value: "x")]

        with self.assertRaises(TypeError) as caught:
            BadOverwrite(value=1)
        self.assertIn("produced str", str(caught.exception))

    def test_validated_dataclass_binding_errors(self):
        @z.dataclass
        class Simple:
            value: int

        for call in (
            lambda: Simple(),
            lambda: Simple(1, 2),
            lambda: Simple(value=1, extra=2),
            lambda: Simple(value=MISSING),
        ):
            with self.subTest(call=call), self.assertRaises(TypeError):
                call()

    def test_validated_dataclass_rejects_unsupported_features(self):
        with self.assertRaises(ValueError):
            @z.dataclass
            class OptionalNoDefault:
                value: Annotated[int, z.integer().optional()]

        with self.assertRaises(TypeError):
            @z.dataclass
            class InitVarMissingPostInitParam:
                value: int
                extra: dataclasses.InitVar[int]

                def __post_init__(self) -> None: ...

        with self.assertRaises(TypeError):
            @z.dataclass
            class BadPostInit:
                value: int

                def __post_init__(self, extra: int) -> None: ...

        with self.assertRaises(TypeError):
            @z.dataclass
            class CustomInit:
                value: int

                def __init__(self, value: int) -> None:
                    self.value = value

        @dataclasses.dataclass
        class CustomInitBase:
            value: int

            def __init__(self, value: int) -> None:
                self.value = value

        with self.assertRaises(TypeError):
            @z.dataclass
            class CustomInitChild(CustomInitBase):
                extra: int

        @dataclasses.dataclass(init=False)
        class NoInitBase:
            value: int

        with self.assertRaises(TypeError):
            @z.dataclass
            class NoInitChild(NoInitBase):
                extra: int

        with self.assertRaises(TypeError):
            @z.dataclass(weakref_slot=True)
            class Weak:
                value: int

        with self.assertRaises(TypeError):
            @z.dataclass(init=False)
            class NoInit:
                value: int

        with self.assertRaises(TypeError):
            @z.dataclass
            class MissingDefault:
                value: int = MISSING

        with self.assertRaises(TypeError):
            @z.dataclass
            class Preprocessed:
                value: Annotated[int, z.preprocess(int, z.integer())]

        with self.assertRaises(TypeError):
            @z.dataclass
            class LazyField:
                value: Annotated[int, z.lazy(lambda: z.integer())]

        @z.dataclass
        class MissingFactoryResult:
            value: int = dataclasses.field(
                default_factory=lambda: MISSING,
            )

        with self.assertRaises(TypeError):
            MissingFactoryResult()
        with self.assertRaises(TypeError):
            z.codecs.dataclass(MissingFactoryResult).parse({})

        @z.dataclass
        class ValidatedBase:
            value: int

        class ValidatedChild(ValidatedBase):
            pass

        with self.assertRaises(TypeError):
            z.codecs.dataclass(ValidatedChild)

    def test_validated_dataclass_undecorated_subclass_not_validated(self):
        @z.dataclass
        class Base:
            value: int

        class Plain(Base):
            pass

        # An undecorated subclass constructs like a plain stdlib dataclass.
        plain = Plain("bad")
        self.assertEqual(plain.value, "bad")
        self.assertTrue(repr(plain).endswith("Plain(value='bad')"))
        self.assertEqual(plain, Plain("bad"))
        self.assertNotEqual(plain, Plain(1))
        self.assertEqual(dataclasses.replace(Plain(1), value="bad"), plain)

        with self.assertRaises(ValidationError):
            Base("bad")
        with self.assertRaises(TypeError):
            z.codecs.dataclass(Plain)

        # A stdlib-decorated subclass with new fields stays unvalidated.
        @dataclasses.dataclass
        class Sub(Base):
            extra: int = 0

        self.assertEqual(Sub("bad", 1), Sub("bad", 1))

        # Assignment validation does not leak to undecorated subclasses.
        @z.dataclass(validate_assignment=True)
        class StrictBase:
            value: int

        class PlainStrict(StrictBase):
            pass

        plain_strict = PlainStrict("bad")
        plain_strict.value = "still bad"
        self.assertEqual(plain_strict.value, "still bad")
        with self.assertRaises(ValidationError):
            StrictBase("bad")
        strict = StrictBase(1)
        with self.assertRaises(ValidationError):
            strict.value = "bad"

        # A decorated subclass keeps its own validating initializer.
        @z.dataclass
        class Decorated(Base):
            extra: int = 0

        with self.assertRaises(ValidationError):
            Decorated("bad")
        self.assertEqual(Decorated(1, 2).extra, 2)

    def test_validated_dataclass_frozen_slots_and_kw_only(self):
        @z.dataclass(frozen=True, slots=True, weakref_slot=True)
        class Frozen:
            name: str

        instance = Frozen("Alex")
        self.assertEqual(instance.name, "Alex")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            instance.name = "Other"
        self.assertIs(weakref.ref(instance)(), instance)

        @z.dataclass(kw_only=True)
        class Keyword:
            name: str

        with self.assertRaises(TypeError):
            Keyword("Alex")
        self.assertEqual(Keyword(name="Alex").name, "Alex")

    def test_validated_dataclass_replace_and_wrapping(self):
        @z.dataclass
        class Replaceable:
            value: Annotated[int, z.integer().min(0)]

        instance = Replaceable(1)
        self.assertEqual(dataclasses.replace(instance, value=2).value, 2)
        with self.assertRaises(ValidationError):
            dataclasses.replace(instance, value=-1)

        @dataclasses.dataclass
        class Existing:
            name: str

        Wrapped = z.dataclass(Existing)
        self.assertEqual(Wrapped("Alex").name, "Alex")
        with self.assertRaises(ValidationError):
            Wrapped(name=1)
        with self.assertRaises(TypeError):
            z.dataclass(frozen=True)(Existing)

        @dataclasses.dataclass
        class Outer:
            name: str

        z.dataclass(Outer)
        dataclasses.dataclass(Outer)
        with self.assertRaises(ValidationError):
            Outer(name=1)

    def test_validated_dataclass_codec_transform_runs_once(self):
        calls: list[int] = []
        post: list[int] = []

        def bump(value: int) -> int:
            calls.append(value)
            return value + 1

        @z.dataclass
        class Counter:
            value: Annotated[int, z.integer().overwrite(bump)]

            def __post_init__(self) -> None:
                post.append(self.value)

        direct = Counter(value=1)
        self.assertEqual(direct.value, 2)
        self.assertEqual(calls, [1])
        self.assertEqual(post, [2])

        calls.clear()
        post.clear()
        decoded = z.codecs.dataclass(Counter).parse({"value": 1})
        self.assertEqual(decoded.value, 2)
        self.assertEqual(calls, [1])
        self.assertEqual(post, [2])

    def test_validated_dataclass_codec_validates_defaults(self):
        @z.dataclass
        class Defaulted:
            count: Annotated[int, z.integer().min(0)] = 1

        self.assertEqual(z.codecs.dataclass(Defaulted).parse({}).count, 1)

        @z.dataclass
        class BadDefault:
            count: Annotated[int, z.integer().min(0)] = -1

        with self.assertRaises(ValidationError) as caught:
            z.codecs.dataclass(BadDefault).parse({})
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [("too_small", ("count",))],
        )

    def test_validated_dataclass_codec_guards_override_outputs(self):
        @z.dataclass
        class Override:
            value: Annotated[int, z.integer()]

        codec = z.codecs.dataclass(Override, fields={"value": z.string()})
        with self.assertRaises(TypeError) as caught:
            codec.parse({"value": "12"})
        self.assertIn("expected int", str(caught.exception))

        @z.dataclass
        class Inferred:
            value: int

        inferred = z.codecs.dataclass(Inferred, fields={"value": z.string()})
        with self.assertRaises(TypeError):
            inferred.parse({"value": "12"})

    def test_validated_dataclass_codec_boundary_and_aggregation(self):
        @z.dataclass
        class User:
            name: Annotated[str, z.string().min(1)]

        codec = z.codecs.dataclass(User)
        self.assertEqual(codec.parse({"name": "Alex"}).name, "Alex")
        self.assertEqual(codec.encode(User("Alex")), {"name": "Alex"})
        self.assertEqual(
            to_json_schema(codec, io="input")["type"], "object",
        )

        @z.dataclass
        class Multi:
            created: Annotated[dt.date, z.codecs.iso_date()]
            count: Annotated[int, z.integer().min(0)] = -1

        with self.assertRaises(ValidationError) as caught:
            z.codecs.dataclass(Multi).parse({"created": "bad"})
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [("invalid_format", ("created",)), ("too_small", ("count",))],
        )

        @z.dataclass
        class DefaultedCodec:
            created: Annotated[
                dt.date, z.codecs.iso_date()
            ] = dt.date(2026, 1, 1)

        self.assertEqual(
            z.codecs.dataclass(DefaultedCodec).parse({}).created,
            dt.date(2026, 1, 1),
        )

    def test_validated_dataclass_nested(self):
        @z.dataclass
        class Inner:
            value: Annotated[int, z.integer().min(0)]

        @z.dataclass
        class Outer:
            inner: Inner
            label: str

        outer = Outer(inner=Inner(1), label="x")
        self.assertEqual(outer.inner.value, 1)
        with self.assertRaises(ValidationError):
            Outer(inner={"value": 1}, label="x")
        parsed = z.codecs.dataclass(Outer).parse({
            "inner": {"value": 2}, "label": "y",
        })
        self.assertEqual(parsed.inner.value, 2)

    def test_validated_dataclass_generic_alias_guards(self):
        type Items[T] = list[T]
        type Maybe[T] = T | None
        type Box[T = int] = list[T]

        @z.dataclass
        class Batch:
            values: Items[int]
            maybe: Maybe[int]
            box: Box

        batch = Batch(values=[1, 2], maybe=None, box=[3])
        self.assertEqual(batch.values, [1, 2])
        self.assertIsNone(batch.maybe)
        self.assertEqual(batch.box, [3])
        with self.assertRaises(ValidationError):
            Batch(values=["x"], maybe=1, box=[3])

    def test_validated_dataclass_nested_explicit_metadata(self):
        @z.dataclass
        class NestedExplicit:
            values: list[Annotated[int, z.string()]]

        with self.assertRaises(TypeError):
            NestedExplicit(values=["x"])
        with self.assertRaises(TypeError):
            z.codecs.dataclass(NestedExplicit).parse({"values": ["x"]})

    def test_validated_dataclass_rejects_nested_preprocess(self):
        with self.assertRaises(TypeError):
            @z.dataclass
            class NestedPreprocess:
                extra: Annotated[
                    dict[str, int],
                    z.object({}).catchall(
                        z.preprocess(int, z.integer()),
                    ),
                ]

    def test_validated_dataclass_wire_codec_uses_decoded_values(self):
        @z.dataclass
        class Wired:
            created: Annotated[
                dt.datetime, z.codecs.iso_datetime().wire("createdAt")
            ]

        value = Wired(created=dt.datetime(2026, 1, 1, 12, 30))
        self.assertEqual(value.created, dt.datetime(2026, 1, 1, 12, 30))
        with self.assertRaises(ValidationError):
            Wired(created="2026-01-01T12:30:00")
        decoded = z.codecs.dataclass(Wired).parse({
            "createdAt": "2026-01-01T12:30:00",
        })
        self.assertEqual(decoded.created, dt.datetime(2026, 1, 1, 12, 30))
        self.assertEqual(Wired.encode(decoded), {
            "createdAt": "2026-01-01T12:30:00",
        })
        self.assertEqual(Wired.parse(Wired.encode(decoded)), decoded)

        for decorator in (z.dataclass, dataclasses.dataclass):
            with self.subTest(decorator=decorator):
                @decorator
                class WithNames:
                    created: Annotated[
                        dt.datetime, z.codecs.iso_datetime().wire("createdAt")
                    ]
                    count: Annotated[int, z.integer().wire("")] = 1

                codec = z.codecs.dataclass(WithNames)
                instance = WithNames(created=dt.datetime(2026, 1, 1))
                encoded = {"createdAt": "2026-01-01T00:00:00", "": 1}
                self.assertEqual(codec.encode(instance), encoded)
                self.assertEqual(codec.decode(encoded), instance)
                self.assertEqual(
                    set(codec.to_json_schema(io="input")["properties"]), {"createdAt", ""},
                )
                for bad, path in (({"createdAt": "invalid"}, "createdAt"), ({"": "bad"}, "")):
                    invalid = codec.safe_parse({**encoded, **bad})
                    self.assertIsInstance(invalid, Failure)
                    self.assertEqual([issue.path for issue in invalid.error.issues], [(path,)])

    def test_validated_dataclass_rejects_custom_hooks(self):
        @dataclasses.dataclass
        class ExistingCustomInit:
            value: int

            def __init__(self, value: int) -> None:
                self.value = value * 10

        with self.assertRaises(TypeError):
            z.dataclass(ExistingCustomInit)

        with self.assertRaises(TypeError):
            @z.dataclass
            class CustomNew:
                value: int

                def __new__(cls, *args: Any, **kwargs: Any) -> CustomNew:
                    return super().__new__(cls)

        with self.assertRaises(TypeError):
            @z.dataclass
            class CustomSetAttr:
                value: int

                def __setattr__(self, name: str, value: Any) -> None:
                    object.__setattr__(self, name, value)

        class Meta(type):
            def __call__(cls, *args: Any, **kwargs: Any) -> Any:
                return super().__call__(*args, **kwargs)

        @z.dataclass
        class WithMeta(metaclass=Meta):
            value: int

        self.assertEqual(WithMeta(value=1).value, 1)

    def test_validated_dataclass_inherited_fieldless_base(self):
        @dataclasses.dataclass
        class EmptyBase:
            pass

        @z.dataclass
        class Child(EmptyBase):
            value: int

        self.assertEqual(Child(value=1).value, 1)

    def test_validated_dataclass_primitive_subclass_guard(self):
        class MyInt(int):
            pass

        @z.dataclass
        class Guarded:
            value: Annotated[MyInt, z.unknown()]

        self.assertEqual(Guarded(value=MyInt(3)).value, MyInt(3))
        with self.assertRaises(TypeError):
            Guarded(value=3)

        @z.dataclass
        class Explicit:
            value: Annotated[MyInt, z.instance_of(MyInt)]

        self.assertIsInstance(Explicit(value=MyInt(3)).value, MyInt)
        with self.assertRaises(ValidationError):
            Explicit(value=3)

        @z.dataclass
        class Inferred:
            value: MyInt

        self.assertIsInstance(Inferred(value=MyInt(3)).value, MyInt)
        with self.assertRaises(ValidationError):
            Inferred(value=3)

    def test_validated_dataclass_extended_guard_annotations(self):
        class Blob:
            pass

        class Data(TypedDict):
            x: int

        @z.dataclass
        class Guards:
            blob: Annotated[Blob, z.unknown()]
            tags: Annotated[set[int], z.unknown()]
            keys: Annotated[dict[int, str], z.unknown()]
            values: Annotated[tuple[int, ...], z.unknown()]
            data: Annotated[Data, z.unknown()]

        item = Guards(
            blob=Blob(), tags={1, 2}, keys={1: "a"},
            values=(1, 2), data={"x": 1},
        )
        self.assertIsInstance(item.blob, Blob)
        self.assertEqual(item.tags, {1, 2})
        self.assertEqual(item.keys, {1: "a"})
        self.assertEqual(item.values, (1, 2))
        self.assertEqual(item.data, {"x": 1})

        invalid_values = (
            {"blob": object()},
            {"tags": {1, "x"}},
            {"keys": {"x": "a"}},
            {"values": [1, 2]},
            {"values": (1, "x")},
            {"data": "x"},
        )
        for changes in invalid_values:
            arguments = {
                "blob": Blob(), "tags": {1, 2}, "keys": {1: "a"},
                "values": (1, 2), "data": {"x": 1},
            }
            arguments.update(changes)
            with self.subTest(changes=changes), self.assertRaises(TypeError):
                Guards(**arguments)

    def test_structural_output_guards_check_members(self):
        class Details(TypedDict, total=False):
            ids: Required[list[int]]
            title: NotRequired[str]

        @z.dataclass(validate_assignment=True)
        class Model:
            details: Annotated[Details, z.unknown()]
            flags: Annotated[frozenset[int], z.unknown()]

        details = {"ids": [1], "extra": True}
        flags = frozenset({1})
        model = Model(details, flags)
        self.assertIs(model.details, details)
        self.assertIs(model.flags, flags)
        for name, bad in (
            ("details", {}),
            ("details", {"ids": ["bad"]}),
            ("details", {"ids": [], "title": 1}),
            ("flags", frozenset({"bad"})),
            ("flags", {1}),
        ):
            values = {"details": details, "flags": flags, name: bad}
            with self.subTest(name=name, bad=bad):
                with self.assertRaises(TypeError):
                    Model(**values)
                with self.assertRaises(TypeError):
                    Model.parse(values)
                with self.assertRaises(TypeError):
                    setattr(model, name, bad)
        self.assertIs(model.details, details)
        self.assertIs(model.flags, flags)

    def test_validated_dataclass_rejects_type_changing_schemas(self):
        for schema in (
            z.string().transform(int),
            z.coerce.integer(),
            z.string().stringbool(),
            z.string().pipe(z.integer()),
        ):
            with self.subTest(schema=schema), self.assertRaises(TypeError):
                @z.dataclass
                class Field:
                    value: Annotated[Any, schema]

    def test_validated_dataclass_inheritance(self):
        factory_calls: list[int] = []

        @dataclasses.dataclass
        class Base:
            x: Annotated[int, z.integer().min(0)]
            tags: list[str] = dataclasses.field(
                default_factory=lambda: factory_calls.append(1) or [],
            )

        @z.dataclass
        class Sub(Base):
            y: str = "a"

        sub = Sub(x=1)
        self.assertEqual((sub.x, sub.tags, sub.y), (1, [], "a"))
        self.assertEqual(factory_calls, [1])
        with self.assertRaises(ValidationError):
            Sub(x=-1)
        self.assertEqual(
            z.codecs.dataclass(Sub).parse({"x": 2}).x, 2,
        )
        self.assertEqual(
            z.codecs.dataclass(Sub).encode(sub),
            {"x": 1, "tags": [], "y": "a"},
        )

        @z.dataclass
        class ValidatedBase:
            x: Annotated[int, z.integer().min(0)]

        @z.dataclass
        class ValidatedSub(ValidatedBase):
            y: str = "b"

        self.assertEqual(ValidatedSub(x=1).y, "b")
        with self.assertRaises(ValidationError):
            ValidatedSub(x=-1)
        self.assertEqual(
            z.codecs.dataclass(ValidatedSub).parse(
                {"x": 3, "y": "c"},
            ).y,
            "c",
        )

        @z.dataclass
        class LevelOne:
            x: int

        @z.dataclass
        class LevelTwo(LevelOne):
            y: int = 0

        @z.dataclass
        class LevelThree(LevelTwo):
            z: int = 0

        self.assertEqual(LevelThree(x=1).z, 0)

        @dataclasses.dataclass
        class OverrideBase:
            x: int = 0

        @z.dataclass
        class OverrideSub(OverrideBase):
            x: Annotated[int, z.integer().min(5)] = 5

        self.assertEqual(OverrideSub().x, 5)
        with self.assertRaises(ValidationError):
            OverrideSub(x=1)

        post_calls: list[int] = []

        @dataclasses.dataclass
        class PostBase:
            x: int

            def __post_init__(self) -> None:
                post_calls.append(self.x)

        @z.dataclass
        class PostSub(PostBase):
            y: int = 0

        PostSub(x=2)
        self.assertEqual(post_calls, [2])
        post_calls.clear()
        z.codecs.dataclass(PostSub).parse({"x": 3})
        self.assertEqual(post_calls, [3])

        @dataclasses.dataclass
        class InitVarBase:
            x: int
            token: dataclasses.InitVar[str]
            seen: str = dataclasses.field(init=False, default="")

            def __post_init__(self, token: str) -> None:
                self.seen = token

        @z.dataclass
        class InitVarSub(InitVarBase):
            y: int = 0

        inherited = InitVarSub(x=1, token="t")
        self.assertEqual(inherited.seen, "t")
        self.assertEqual(
            z.codecs.dataclass(InitVarSub).parse(
                {"x": 2, "token": "u"},
            ).seen,
            "u",
        )

        @z.dataclass(frozen=True)
        class FrozenBase:
            x: int

        @z.dataclass(frozen=True, slots=True)
        class FrozenSub(FrozenBase):
            y: int = 0

        self.assertEqual(FrozenSub(x=1, y=2).y, 2)

        class Mixin:
            pass

        @z.dataclass
        class Mixed(Mixin):
            x: int

        self.assertEqual(Mixed(x=1).x, 1)

        type_var = TypeVar("T")

        @dataclasses.dataclass
        class GenericBase(Generic[type_var]):
            value: type_var

        @z.dataclass
        class GenericSub(GenericBase[int]):
            extra: int = 0

        self.assertEqual(GenericSub(value=1).value, 1)
        self.assertEqual(GenericSub.parse({"value": 2}).extra, 0)
        with self.assertRaises(ValidationError):
            GenericSub(value="wrong")
        with self.assertRaises(ValidationError):
            GenericSub.parse({"value": "wrong"})

    def test_validated_dataclass_generics(self):
        type_var = TypeVar("T")
        other_var = TypeVar("U")

        @z.dataclass
        class Box(Generic[type_var]):
            value: type_var
            label: Annotated[str, z.string().min(1)] = "x"

        box = Box(value=object())
        self.assertEqual(box.label, "x")
        self.assertEqual(Box.parse({"value": 1}).value, 1)
        with self.assertRaises(ValidationError):
            Box(value=1, label="")

        @z.dataclass
        class IntBox(Box[int]):
            pass

        self.assertEqual(IntBox(value=1).value, 1)
        self.assertEqual(IntBox.parse({"value": 2}).value, 2)
        with self.assertRaises(ValidationError):
            IntBox(value="wrong")
        with self.assertRaises(ValidationError):
            IntBox.parse({"value": "wrong"})

        @z.dataclass
        class ListBox(Box[list[int]]):
            pass

        self.assertEqual(ListBox(value=[1]).value, [1])
        with self.assertRaises(ValidationError):
            ListBox(value=["wrong"])
        with self.assertRaises(ValidationError):
            ListBox.parse({"value": ["wrong"]})

        @z.dataclass(validate_assignment=True)
        class ValidatedIntBox(Box[int]):
            pass

        validated_box = ValidatedIntBox(value=1)
        with self.assertRaises(ValidationError):
            validated_box.value = "wrong"
        self.assertEqual(validated_box.value, 1)

        @dataclasses.dataclass
        class Left(Generic[type_var]):
            left: type_var

        @dataclasses.dataclass
        class Right(Generic[other_var]):
            right: other_var

        @z.dataclass
        class Both(Left[int], Right[str]):
            pass

        both = Both(left=1, right="x")
        self.assertEqual(both.left, 1)
        self.assertEqual(both.right, "x")
        with self.assertRaises(ValidationError):
            Both(left="wrong", right="x")
        with self.assertRaises(ValidationError):
            Both(left=1, right=2)

    def test_validated_dataclass_recursive(self):
        @z.dataclass
        class Node:
            value: Annotated[int, z.integer().min(0)]
            child: "Node | None" = None  # noqa: UP037

        node = Node(1, Node(2, Node(3)))
        self.assertEqual(node.child.value, 2)
        self.assertEqual(node.child.child.value, 3)
        self.assertIsNone(node.child.child.child)
        with self.assertRaises(ValidationError):
            Node(1, 2)
        with self.assertRaises(ValidationError):
            Node(-1)

        replaced = dataclasses.replace(node, value=4)
        self.assertEqual(replaced.value, 4)
        self.assertIs(replaced.child, node.child)

        codec = z.codecs.dataclass(Node)
        decoded = codec.parse({
            "value": 1,
            "child": {"value": 2, "child": None},
        })
        self.assertEqual(decoded.child.value, 2)
        self.assertEqual(
            codec.encode(decoded),
            {"value": 1, "child": {"value": 2, "child": None}},
        )
        self.assertIsNone(Node.parse({"value": 1}).child)
        self.assertEqual(
            Node.parse({"value": 3, "child": {"value": 4}}).child.value,
            4,
        )
        self.assertEqual(
            Node.encode(node),
            {
                "value": 1,
                "child": {
                    "value": 2,
                    "child": {"value": 3, "child": None},
                },
            },
        )
        with self.assertRaises(ValidationError) as caught:
            Node.parse({"value": 1, "child": {"value": "wrong"}})
        self.assertEqual(caught.exception.issues[0].path, ("child", "value"))
        node_schema = Node.to_json_schema()
        child_schema = node_schema["properties"]["child"]["anyOf"]
        self.assertTrue(child_schema[0]["$ref"].startswith("#/$defs/"))
        self.assertEqual(child_schema[1], {"type": "null"})
        self.assertEqual(len(node_schema["$defs"]), 1)
        node_definition = next(iter(node_schema["$defs"].values()))
        self.assertEqual(
            node_definition["properties"]["child"]["anyOf"][0]["$ref"],
            child_schema[0]["$ref"],
        )
        self.assertIn(
            "child",
            Node.to_json_schema(io="input")["properties"],
        )
        self.assertNotIn(
            "child",
            Node.to_json_schema(io="input").get("required", []),
        )

        @z.dataclass
        class Tree:
            value: int
            children: list[Tree] = dataclasses.field(default_factory=list)

        tree = Tree(1, [Tree(2), Tree(3, [Tree(4)])])
        self.assertEqual(tree.children[1].children[0].value, 4)
        with self.assertRaises(ValidationError):
            Tree(1, [1])
        parsed_tree = Tree.parse({
            "value": 1,
            "children": [
                {"value": 2},
                {"value": 3, "children": [{"value": 4}]},
            ],
        })
        self.assertEqual(parsed_tree.children[1].children[0].value, 4)
        self.assertEqual(
            Tree.encode(parsed_tree),
            {
                "value": 1,
                "children": [
                    {"value": 2, "children": []},
                    {
                        "value": 3,
                        "children": [{"value": 4, "children": []}],
                    },
                ],
            },
        )
        tree_schema = Tree.to_json_schema()
        self.assertEqual(
            tree_schema["properties"]["children"]["type"], "array",
        )
        self.assertTrue(
            tree_schema["properties"]["children"]["items"]["$ref"].startswith(
                "#/$defs/",
            ),
        )

        @z.dataclass
        class Parent:
            root: Node

        parent = Parent(root=node)
        self.assertIs(parent.root, node)
        with self.assertRaises(ValidationError):
            Parent(root={"value": 1})
        parsed_parent = Parent.parse({
            "root": {"value": 7, "child": {"value": 8}},
        })
        self.assertEqual(parsed_parent.root.child.value, 8)
        self.assertEqual(
            Parent.encode(parsed_parent),
            {"root": {"value": 7, "child": {"value": 8, "child": None}}},
        )
        parent_schema = Parent.to_json_schema()
        self.assertEqual(
            parent_schema["properties"]["root"]["type"], "object",
        )
        self.assertIn("$defs", parent_schema)

        @z.dataclass
        class SubNode(Node):
            extra: int = 0

        sub_node = SubNode(1, Node(2), 3)
        self.assertEqual(sub_node.child.value, 2)
        self.assertEqual(sub_node.extra, 3)
        with self.assertRaises(ValidationError):
            SubNode(1, {"value": 2}, 3)
        parsed_sub = SubNode.parse({
            "value": 1,
            "child": {"value": 2},
            "extra": 3,
        })
        self.assertEqual(parsed_sub.child.value, 2)
        self.assertEqual(parsed_sub.extra, 3)
        self.assertEqual(
            SubNode.encode(parsed_sub),
            {"value": 1, "child": {"value": 2, "child": None}, "extra": 3},
        )
        sub_schema = SubNode.to_json_schema()
        self.assertEqual(
            set(sub_schema["properties"]), {"value", "child", "extra"},
        )

        @z.dataclass(validate_assignment=True)
        class AssignNode:
            value: int
            child: AssignNode | None = None

        assigned = AssignNode(1)
        assigned.child = AssignNode(2)
        self.assertEqual(assigned.child.value, 2)
        with self.assertRaises(ValidationError):
            assigned.child = {"value": 2}

        @z.dataclass(frozen=True, slots=True)
        class FrozenNode:
            value: int
            child: FrozenNode | None = None

        frozen = FrozenNode(1, FrozenNode(2))
        self.assertEqual(frozen.child.value, 2)
        self.assertFalse(hasattr(frozen, "__dict__"))

        @z.dataclass
        class GenericNode[T]:
            value: T
            child: GenericNode[T] | None = None

        generic_node = GenericNode(value=1, child=GenericNode(value=2))
        self.assertEqual(generic_node.child.value, 2)
        parsed_generic = GenericNode.parse({
            "value": 1,
            "child": {"value": 2, "child": None},
        })
        self.assertEqual(parsed_generic.child.value, 2)
        self.assertEqual(
            GenericNode.encode(parsed_generic),
            {"value": 1, "child": {"value": 2, "child": None}},
        )
        generic_schema = GenericNode.to_json_schema()
        self.assertIn("child", generic_schema["properties"])

    def test_validated_dataclass_multiple_bases(self):
        @dataclasses.dataclass
        class LeftBase:
            left: Annotated[int, z.integer().min(0)]

        @dataclasses.dataclass
        class RightBase:
            right: Annotated[str, z.string().min(1)]

        @z.dataclass
        class Combined(LeftBase, RightBase):
            extra: Annotated[int, z.integer().min(0)] = 0

        combined = Combined(right="x", left=1, extra=2)
        self.assertEqual(combined.left, 1)
        self.assertEqual(combined.right, "x")
        self.assertEqual(combined.extra, 2)
        for kwargs in (
            {"left": -1, "right": "x"},
            {"left": 1, "right": ""},
            {"left": 1, "right": "x", "extra": -1},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(
                ValidationError,
            ):
                Combined(**kwargs)

        codec = z.codecs.dataclass(Combined)
        decoded = codec.parse({"right": "x", "left": 1})
        self.assertEqual(decoded, Combined(right="x", left=1))
        self.assertEqual(
            codec.encode(decoded),
            {"right": "x", "left": 1, "extra": 0},
        )
        self.assertEqual(
            Combined.parse({"right": "x", "left": 1}), decoded,
        )
        schema = Combined.to_json_schema()
        self.assertEqual(schema["type"], "object")
        self.assertEqual(
            set(schema["properties"]), {"left", "right", "extra"},
        )

        @z.dataclass(validate_assignment=True)
        class ValidatedLeft:
            left: Annotated[int, z.integer().min(0)]

        @z.dataclass
        class ValidatedRight:
            right: Annotated[str, z.string().min(1)]

        @z.dataclass
        class ValidatedCombined(ValidatedLeft, ValidatedRight):
            extra: int = 0

        validated = ValidatedCombined(left=1, right="x")
        self.assertEqual(
            ValidatedCombined.parse({"left": 1, "right": "x"}),
            validated,
        )
        self.assertEqual(
            ValidatedCombined.encode(validated),
            {"right": "x", "left": 1, "extra": 0},
        )
        validated.left = 2
        with self.assertRaises(ValidationError):
            validated.left = -1
        with self.assertRaises(ValidationError):
            validated.right = ""
        self.assertEqual(validated.left, 2)
        self.assertEqual(validated.right, "x")

        @dataclasses.dataclass
        class Root:
            root: int

        @dataclasses.dataclass
        class LeftBranch(Root):
            left: int

        @dataclasses.dataclass
        class RightBranch(Root):
            right: int

        @z.dataclass
        class Diamond(LeftBranch, RightBranch):
            extra: int = 0

        diamond = Diamond(root=1, left=2, right=3)
        self.assertEqual(
            Diamond.parse({"root": 1, "left": 2, "right": 3}),
            diamond,
        )
        self.assertEqual(diamond.root, 1)

        @dataclasses.dataclass
        class ValueBase:
            value: int

        @dataclasses.dataclass
        class TokenBase:
            token: dataclasses.InitVar[str]
            seen: str = dataclasses.field(init=False, default="")

            def __post_init__(self, token: str) -> None:
                self.seen = token

        @z.dataclass
        class WithToken(ValueBase, TokenBase):
            extra: int = 0

        with_token = WithToken(value=1, token="t")
        self.assertEqual(with_token.seen, "t")
        parsed = WithToken.parse({"value": 2, "token": "u"})
        self.assertEqual(parsed.seen, "u")
        self.assertEqual(
            WithToken.encode(parsed),
            {"value": 2, "extra": 0},
        )

    def test_create_model(self):
        User = z.create_model("User", {
            "name": z.string().trim().min(1),
            "age": z.integer().min(0),
            "nickname": z.string().nullable(),
        }, defaults={"nickname": None})

        user = User(name=" Alex ", age=30)
        self.assertEqual(user.name, "Alex")
        self.assertEqual(user.age, 30)
        self.assertIsNone(user.nickname)
        self.assertEqual(User.__name__, "User")
        self.assertEqual(User.__module__, __name__)
        with self.assertRaises(TypeError):
            User("Alex", 30)
        with self.assertRaises(ValidationError):
            User(name="", age=1)

        self.assertEqual(
            User.parse({"name": "Bob", "age": 1}),
            User(name="Bob", age=1),
        )
        self.assertEqual(
            User.encode(user),
            {"name": "Alex", "age": 30, "nickname": None},
        )
        Event = z.create_model("Event", z.object({
            "name": z.string().min(1),
            "count": z.integer().default(0),
        }))
        event = Event(name="x")
        self.assertEqual(event.count, 0)
        self.assertEqual(Event.parse({"name": "y"}), Event(name="y"))
        self.assertEqual(Event.encode(event), {"name": "x", "count": 0})
        self.assertEqual(
            Event.to_json_schema(io="input")["required"], ["name"],
        )

        Tags = z.create_model("Tags", {
            "tags": z.string().array().default_factory(lambda: []),
        })
        first = Tags()
        second = Tags()
        first.tags.append("x")
        self.assertEqual(first.tags, ["x"])
        self.assertEqual(second.tags, [])

        DefaultTags = z.create_model("DefaultTags", {
            "values": z.string().array().default([]),
        })
        first_default = DefaultTags()
        second_default = DefaultTags()
        first_default.values.append("x")
        self.assertEqual(first_default.values, ["x"])
        self.assertEqual(second_default.values, [])

        Maybe = z.create_model("Maybe", {
            "value": z.integer().nullable(),
        }, defaults={"value": None})
        self.assertIsNone(Maybe().value)

        Mutable = z.create_model("Mutable", {
            "values": z.string().array(),
        }, defaults={"values": []})
        first_mutable = Mutable()
        second_mutable = Mutable()
        first_mutable.values.append("x")
        self.assertEqual(first_mutable.values, ["x"])
        self.assertEqual(second_mutable.values, [])

        BadDefault = z.create_model("BadDefault", {
            "value": z.integer().min(0),
        }, defaults={"value": -1})
        with self.assertRaises(ValidationError):
            BadDefault()

        Dynamic = z.create_model("Dynamic", {
            "value": z.integer().min(0),
        }, validate_assignment=True)
        dynamic = Dynamic(value=1)
        with self.assertRaises(ValidationError):
            dynamic.value = -1

        Frozen = z.create_model("Frozen", {
            "value": z.integer(),
        }, frozen=True)
        frozen = Frozen(value=1)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            frozen.value = 2

        Slotted = z.create_model("Slotted", {
            "value": z.integer(),
        }, slots=True)
        self.assertFalse(hasattr(Slotted(value=1), "__dict__"))

        DateModel = z.create_model("DateModel", {
            "when": z.codecs.iso_date(),
        })
        date_model = DateModel(when=dt.date(2026, 1, 1))
        self.assertEqual(
            DateModel.parse({"when": "2026-01-02"}).when,
            dt.date(2026, 1, 2),
        )
        self.assertEqual(
            DateModel.encode(date_model),
            {"when": "2026-01-01"},
        )

        for call in (
            lambda: z.create_model("bad name", {"x": z.integer()}),
            lambda: z.create_model("Model", {"bad-name": z.integer()}),
            lambda: z.create_model("Model", {"x": object()}),
            lambda: z.create_model(
                "Model", {"x": z.integer()}, defaults={"y": 1},
            ),
            lambda: z.create_model("Model", {"x": z.integer().optional()}),
            lambda: z.create_model(
                "Model", {"x": z.integer()}, defaults={"x": MISSING},
            ),
            lambda: z.create_model("Model", z.integer()),
            lambda: z.create_model(
                "Model", z.object({"x": z.integer()}).strict(),
            ),
            lambda: z.create_model(
                "Model", z.object({"x": z.integer()}).catchall(z.integer()),
            ),
            lambda: z.create_model("Model", {"x": z.integer()}, init=False),
            lambda: z.create_model(
                "Model", {"x": z.integer()}, kw_only=False,
            ),
        ):
            with self.subTest(call=call), self.assertRaises(
                (TypeError, ValueError),
            ):
                call()

    def test_validated_dataclass_initvar(self):
        calls: list[str] = []

        @z.dataclass
        class User:
            name: Annotated[str, z.string().min(1)]
            token: dataclasses.InitVar[
                Annotated[str, z.string().min(1)]
            ]
            seen: str = dataclasses.field(init=False, default="")

            def __post_init__(self, token: str) -> None:
                calls.append(token)
                self.seen = token

        user = User(name="Alex", token="abc")
        self.assertEqual(user.seen, "abc")
        self.assertEqual(calls, ["abc"])
        self.assertFalse(hasattr(user, "token"))
        self.assertIn("token", inspect.signature(User).parameters)
        with self.assertRaises(ValidationError) as caught:
            User(name="", token="")
        self.assertEqual(
            [(issue.code, issue.path) for issue in caught.exception.issues],
            [("too_small", ("name",)), ("too_small", ("token",))],
        )
        codec = z.codecs.dataclass(User)
        decoded = codec.parse({"name": "Alex", "token": "xyz"})
        self.assertEqual(decoded.seen, "xyz")
        self.assertEqual(codec.encode(decoded), {"name": "Alex"})

        @z.dataclass
        class Defaulted:
            value: int
            token: dataclasses.InitVar[str] = "default"
            seen: str = dataclasses.field(init=False, default="")

            def __post_init__(self, token: str) -> None:
                self.seen = token

        self.assertEqual(Defaulted(value=1).seen, "default")
        self.assertEqual(
            z.codecs.dataclass(Defaulted).parse({"value": 1}).seen,
            "default",
        )

        @z.dataclass
        class NoPost:
            value: int
            token: dataclasses.InitVar[str]

        self.assertEqual(NoPost(value=1, token="ignored").value, 1)

        @z.dataclass
        class Coded:
            value: int
            token: dataclasses.InitVar[
                Annotated[dt.date, z.codecs.iso_date()]
            ]
            seen: dt.date = dataclasses.field(
                init=False, default=dt.date(2000, 1, 1),
            )

            def __post_init__(self, token: dt.date) -> None:
                self.seen = token

        self.assertEqual(
            Coded(value=1, token=dt.date(2026, 1, 1)).seen,
            dt.date(2026, 1, 1),
        )
        with self.assertRaises(ValidationError):
            Coded(value=1, token="2026-01-01")
        coded = z.codecs.dataclass(Coded).parse({
            "value": 1, "token": "2026-01-01",
        })
        self.assertEqual(coded.seen, dt.date(2026, 1, 1))

    def test_validated_dataclass_init_false_fields(self):
        factory_calls: list[int] = []

        @z.dataclass
        class Item:
            value: int
            doubled: Annotated[int, z.integer().min(0)] = dataclasses.field(
                init=False, default=0,
            )
            tags: list[str] = dataclasses.field(
                init=False,
                default_factory=lambda: factory_calls.append(1) or [],
            )

            def __post_init__(self) -> None:
                self.doubled = self.value * 2

        item = Item(value=2)
        self.assertEqual(item.doubled, 4)
        self.assertEqual(item.tags, [])
        self.assertEqual(factory_calls, [1])
        self.assertEqual(
            z.codecs.dataclass(Item).parse({"value": 3}).doubled, 6,
        )
        self.assertEqual(factory_calls, [1, 1])
        self.assertEqual(
            z.codecs.dataclass(Item).encode(item), {"value": 2},
        )

        @z.dataclass
        class BadDefault:
            value: int
            count: Annotated[int, z.integer().min(0)] = dataclasses.field(
                init=False, default=-1,
            )

        with self.assertRaises(ValidationError) as caught:
            BadDefault(value=1)
        self.assertEqual(caught.exception.issues[0].path, ("count",))
        with self.assertRaises(ValidationError):
            z.codecs.dataclass(BadDefault).parse({"value": 1})

        @z.dataclass
        class PostOnly:
            value: int
            result: int = dataclasses.field(init=False)

            def __post_init__(self) -> None:
                self.result = self.value + 1

        self.assertEqual(PostOnly(value=1).result, 2)
        self.assertEqual(
            z.codecs.dataclass(PostOnly).parse({"value": 1}).result, 2,
        )

    def test_validated_dataclass_assignment_validation(self):
        @z.dataclass(validate_assignment=True)
        class User:
            name: Annotated[str, z.string().trim().min(1)]
            age: Annotated[int, z.integer().min(0)]
            nickname: str | None = None

        user = User(" Alex ", 30)
        self.assertEqual(user.name, "Alex")
        user.name = " Bob "
        self.assertEqual(user.name, "Bob")
        user.age = 0
        with self.assertRaises(ValidationError) as caught:
            user.age = -1
        self.assertEqual(caught.exception.issues[0].path, ("age",))
        self.assertEqual(user.age, 0)
        with self.assertRaises(TypeError):
            user.age = MISSING
        self.assertEqual(user.age, 0)
        user.nickname = "Al"
        self.assertEqual(user.nickname, "Al")
        user.extra = "allowed"
        self.assertEqual(user.extra, "allowed")

        with self.assertRaises(ValidationError):
            user.name = "   "
        self.assertEqual(user.name, "Bob")
        self.assertEqual(
            dataclasses.replace(user, age=1).age, 1,
        )
        with self.assertRaises(ValidationError):
            dataclasses.replace(user, age=-1)

        validation_calls: list[int] = []

        @z.dataclass(validate_assignment=True)
        class Counted:
            value: Annotated[
                int,
                z.integer().overwrite(
                    lambda value: validation_calls.append(value) or value,
                ),
            ]

        Counted(1)
        self.assertEqual(validation_calls, [1])
        counted = Counted(1)
        validation_calls.clear()
        counted.value = 2
        self.assertEqual(validation_calls, [2])

        @z.dataclass(validate_assignment=True)
        class Items:
            values: Annotated[list[int], z.array(z.integer().min(0))]

        items = Items([1])
        with self.assertRaises(ValidationError) as caught:
            items.values = [1, -1]
        self.assertEqual(caught.exception.issues[0].path, ("values", 1))
        self.assertEqual(items.values, [1])

        @z.dataclass(validate_assignment=True)
        class Event:
            when: Annotated[dt.datetime, z.codecs.iso_datetime()]

        event = Event(dt.datetime(2026, 1, 1))
        event.when = dt.datetime(2026, 1, 2)
        self.assertEqual(event.when, dt.datetime(2026, 1, 2))
        with self.assertRaises(ValidationError):
            event.when = "2026-01-03T00:00:00"

        @z.dataclass(validate_assignment=True)
        class Guarded:
            value: Annotated[int, z.unknown()]

        guarded = Guarded(1)
        with self.assertRaises(TypeError):
            guarded.value = "wrong"
        self.assertEqual(guarded.value, 1)

        @z.dataclass
        class Plain:
            value: int

        plain = Plain(1)
        plain.value = "unvalidated"
        self.assertEqual(plain.value, "unvalidated")

        with self.assertRaises(TypeError):
            @z.dataclass(frozen=True, validate_assignment=True)
            class Frozen:
                value: int

        @z.dataclass(slots=True, validate_assignment=True)
        class Slotted:
            value: Annotated[int, z.integer().min(0)]

        slotted = Slotted(1)
        slotted.value = 2
        with self.assertRaises(ValidationError):
            slotted.value = -1
        self.assertEqual(slotted.value, 2)
        with self.assertRaises(AttributeError):
            slotted.extra = "not a slot"

        @z.dataclass(validate_assignment=True)
        class PostInit:
            value: int
            doubled: Annotated[int, z.integer().min(0)] = dataclasses.field(
                init=False, default=0,
            )
            result: Annotated[int, z.integer().min(0)] = dataclasses.field(
                init=False,
            )

            def __post_init__(self) -> None:
                self.doubled = self.value * 2
                self.result = self.value + 1

        post = PostInit(2)
        self.assertEqual(post.doubled, 4)
        self.assertEqual(post.result, 3)
        with self.assertRaises(ValidationError):
            post.doubled = -1
        with self.assertRaises(ValidationError):
            post.result = -1
        self.assertEqual(post.doubled, 4)
        self.assertEqual(post.result, 3)

        @z.dataclass(validate_assignment=True)
        class BadPostInit:
            value: int

            def __post_init__(self) -> None:
                self.value = "bad"

        with self.assertRaises(ValidationError):
            BadPostInit(1)

        @z.dataclass(validate_assignment=True)
        class Base:
            value: Annotated[int, z.integer().min(0)]

        @z.dataclass
        class Child(Base):
            other: Annotated[int, z.integer().min(0)] = 0

        child = Child(1)
        child.other = 2
        with self.assertRaises(ValidationError):
            child.value = -1
        with self.assertRaises(ValidationError):
            child.other = -1

        @z.dataclass(validate_assignment=False)
        class UnvalidatedChild(Base):
            other: int = 0

        unvalidated = UnvalidatedChild(1)
        unvalidated.value = -1
        unvalidated.other = "unvalidated"
        self.assertEqual(unvalidated.value, -1)
        self.assertEqual(unvalidated.other, "unvalidated")

        @dataclasses.dataclass
        class Existing:
            value: int

        Wrapped = z.dataclass(Existing, validate_assignment=True)
        wrapped = Wrapped(1)
        with self.assertRaises(ValidationError):
            wrapped.value = "wrong"
        self.assertEqual(wrapped.value, 1)

    def test_validated_dataclass_classmethods(self):
        @z.dataclass
        class User:
            name: Annotated[str, z.string().min(1)]
            age: int = 0

        self.assertEqual(User.parse({"name": "Alex"}), User("Alex"))
        self.assertIsInstance(User.safe_parse({"name": "Alex"}), Success)
        self.assertIsInstance(User.safe_parse({"name": ""}), Failure)
        self.assertTrue(User.validate({"name": "Alex"}))
        self.assertFalse(User.validate({"name": ""}))
        self.assertEqual(
            User.parse_json('{"name": "Alex"}'), User("Alex"),
        )
        self.assertTrue(
            User.safe_parse_json('{"name": "Alex"}').success,
        )
        self.assertTrue(User.validate_json(b'{"name": "Alex"}'))
        self.assertEqual(
            User.encode(User("Alex")), {"name": "Alex", "age": 0},
        )
        self.assertIsInstance(User.safe_encode(User("Alex")), Success)
        self.assertEqual(User.to_json_schema()["type"], "object")
        self.assertEqual(
            User.to_json_schema(
                target="openapi-3.0", io="input",
            )["type"],
            "object",
        )
        with self.assertRaises(ValidationError):
            User.parse({"name": ""})

        @z.dataclass
        class Model(ValidatedModel):
            name: str

        self.assertEqual(Model.parse({"name": "Alex"}), Model("Alex"))
        self.assertEqual(Model.encode(Model("Alex")), {"name": "Alex"})
        self.assertEqual(Model.to_json_schema()["type"], "object")

        @z.dataclass(frozen=True, slots=True)
        class SlottedModel(ValidatedModel):
            name: str

        self.assertFalse(hasattr(SlottedModel("Alex"), "__dict__"))
        self.assertEqual(
            SlottedModel.parse({"name": "Alex"}), SlottedModel("Alex"),
        )

        class Undecorated(ValidatedModel):
            pass

        with self.assertRaises(TypeError):
            Undecorated.parse({})

        @z.dataclass
        class Custom:
            name: str

            @classmethod
            def parse(cls, value):
                return "custom"

        self.assertEqual(Custom.parse({"name": "x"}), "custom")

        @z.dataclass
        class FieldCollision:
            parse: str

        self.assertEqual(FieldCollision(parse="x").parse, "x")

        @z.dataclass
        class WithInitVar:
            name: str
            token: dataclasses.InitVar[str]
            seen: str = dataclasses.field(init=False, default="")

            def __post_init__(self, token: str) -> None:
                self.seen = token

        parsed = WithInitVar.parse({"name": "Alex", "token": "t"})
        self.assertEqual(parsed.seen, "t")
        self.assertEqual(WithInitVar.encode(parsed), {"name": "Alex"})


    def test_model_validator_inheritance_chains_and_preserves_invariants(self):
        events: list[str] = []

        @z.dataclass
        class Base:
            x: int

            @z.model_validator
            def base_check(self) -> None:
                events.append("base")
                if self.x < 0:
                    raise ValidationError([Issue("custom", "x negative", ("x",))])

        @z.dataclass
        class Sub(Base):
            y: int = 0

            @z.model_validator
            def sub_check(self) -> None:
                events.append("sub")
                if self.y < 0:
                    raise ValidationError([Issue("custom", "y negative", ("y",))])

        made = Sub(1, 2)
        self.assertEqual((made.x, made.y), (1, 2))
        self.assertEqual(events, ["base", "sub"])
        events.clear()
        for construct in (
            lambda: Sub(-5),
            lambda: Sub.parse({"x": -5}),
            lambda: asyncio.run(Sub.acreate(x=-5)),
        ):
            with self.subTest(construct=construct):
                with self.assertRaises(ValidationError) as caught:
                    construct()
                self.assertEqual(caught.exception.issues[0].path, ("x",))
                self.assertEqual(caught.exception.issues[0].message, "x negative")
        self.assertEqual(events, ["base"] * 3)

        # Enclosing paths in nested codec decode include the item location.
        nested = z.codecs.array(z.codecs.dataclass(Sub))
        failure = nested.safe_decode([{"x": -1}])
        self.assertIsInstance(failure, Failure)
        self.assertEqual(failure.error.issues[0].path, (0, "x"))

        # Diamond inheritance runs shared base validator once, base-first.
        order: list[str] = []

        @z.dataclass
        class Root:
            value: int

            @z.model_validator
            def root_check(self) -> None:
                order.append("root")

        @z.dataclass
        class Left(Root):
            @z.model_validator
            def left_check(self) -> None:
                order.append("left")

        @z.dataclass
        class Right(Root):
            @z.model_validator
            def right_check(self) -> None:
                order.append("right")

        @z.dataclass
        class Diamond(Left, Right):
            @z.model_validator
            def diamond_check(self) -> None:
                order.append("diamond")

        Diamond(1)
        self.assertEqual(order, ["root", "left", "right", "diamond"])

        # Inherited validator alone still works without an own validator.
        @z.dataclass
        class InheritOnly(Base):
            pass

        with self.assertRaises(ValidationError):
            InheritOnly(-1)

    def test_model_validator_empty_rejection_normalizes_everywhere(self):
        @z.dataclass
        class Model:
            x: int

            @z.model_validator
            def reject(self) -> None:
                raise ValidationError([])

        entry_points = (
            lambda: Model(1),
            lambda: Model.parse({"x": 1}),
            lambda: asyncio.run(Model.acreate(x=1)),
        )
        for entry in entry_points:
            with self.subTest(entry=entry):
                with self.assertRaises(ValidationError) as caught:
                    entry()
                issues = caught.exception.issues
                self.assertEqual(len(issues), 1)
                self.assertEqual(
                    (issues[0].code, issues[0].message, issues[0].path),
                    ("custom", "Invalid value", ()),
                )
        self.assertIsInstance(Model.safe_parse({"x": 1}), Failure)

        # Non-None return still raises TypeError, not a validation issue.
        @z.dataclass
        class BadReturn:
            x: int

            @z.model_validator
            def check(self):
                return 1

        with self.assertRaisesRegex(TypeError, "return None"):
            BadReturn(1)

    def test_reserved_internal_field_names_rejected(self):
        for name in (
            "__zodish_model_validator__",
            "__zodish_codec_cache__",
            "__zodish_validated_dataclass__",
            "__signature__",
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "reserved"):
                    z.create_model("Dynamic", {name: z.integer().default(1)})
                with self.assertRaisesRegex(ValueError, "reserved"):
                    z.dataclass(type(
                        "ReservedModel",
                        (),
                        {"__annotations__": {name: int}, name: 1},
                    ))

        # slots=True models also reject before replacing member descriptors.
        with self.assertRaisesRegex(ValueError, "reserved"):
            @z.dataclass(slots=True)
            class Slotted:
                __zodish_codec_cache__: int = 1


if __name__ == "__main__":
    unittest.main()
