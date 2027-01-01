"""Reproducible, bounded schema composition properties, using only the stdlib."""

import asyncio
import dataclasses
import os
import random
import unittest

from zodish import Failure, Success, z


_SEED = int(os.environ.get("ZODISH_TEST_SEED", "11003"), 0)


@dataclasses.dataclass
class _Envelope:
    payload: dict


def _cases():
    # Keep every combination in every run, varying values and depth by seed.
    rng = random.Random(_SEED)
    for presence in ("required", "optional", "default"):
        for spelling in ("name", "fullName", "both", "absent"):
            for value in ("Ada", "", None, 42):
                yield presence, spelling, value, rng.randrange(3), rng.randrange(1, 4)


def _issues(result):
    return result.error.to_dict() if isinstance(result, Failure) else result.data


class CompositionProperties(unittest.IsolatedAsyncioTestCase):
    async def test_nested_presence_aliases_and_union_parity(self):
        for presence, spelling, value, depth, width in _cases():
            with self.subTest(seed=_SEED, case=(presence, spelling, value, depth, width)):
                name = z.string().min(1)
                if presence == "optional":
                    name = name.optional()
                elif presence == "default":
                    name = name.default("guest")
                obj = z.object({"name": name.wire_names(("fullName", "name"))})
                raw = {} if spelling == "absent" else {spelling: value}
                if spelling == "both":
                    raw = {"name": value, "fullName": value}
                parsed = {"name": value}
                if spelling == "absent":
                    parsed = {"name": "guest"} if presence == "default" else {}
                valid = (
                    presence != "required" if spelling == "absent"
                    else spelling != "both" and isinstance(value, str) and bool(value)
                )
                schema = obj
                for _ in range(depth):
                    schema = z.union(z.integer(), schema.array())
                    raw = [raw] * width
                    parsed = [parsed] * width
                sync = schema.safe_parse(raw)
                awaited = await schema.safe_parse_async(raw)
                self.assertEqual(sync.success, valid)
                self.assertEqual(sync.success, awaited.success)
                self.assertEqual(_issues(sync), _issues(awaited))
                if valid:
                    self.assertEqual(sync, Success(parsed))
                else:
                    issue = sync.error.issues[0]
                    for _ in range(depth):
                        self.assertEqual(len(issue.branches[1]), width)
                        issue = issue.branches[1][-1]
                    self.assertEqual(issue.path[:-1], (width - 1,) * depth)
                    self.assertIn(issue.path[-1], ("name", "fullName"))

    async def test_canonical_round_trip_and_callback_counts(self):
        rng = random.Random(_SEED)
        for index in range(32):
            calls = []

            def valid(value, calls=calls):
                calls.append(value)
                return value > 0

            async def async_valid(value):
                await asyncio.sleep(0)
                return valid(value)

            number = rng.randint(1, 999)
            optional = bool(rng.getrandbits(1))
            present = not optional or bool(rng.getrandbits(1))
            key = rng.choice(("number", "n"))
            data = {key: str(number)} if present else {}
            canonical = {"number": str(number)} if present else {}
            model = _Envelope({"value": number} if present else {})
            for use_async in (False, True):
                with self.subTest(seed=_SEED, case=index, use_async=use_async):
                    calls.clear()
                    decoded = (
                        z.integer().refine_async(async_valid) if use_async
                        else z.integer().refine(valid)
                    )
                    field = z.codec(z.string().regex(r"^[0-9]+$"), decoded, decode=int, encode=str)
                    if optional:
                        field = field.optional()
                    payload = z.object({"value": field.wire_names(("number", "n"))})
                    schema = z.codecs.dataclass(_Envelope, fields={"payload": payload})
                    raw = {"payload": data}
                    item = await schema.parse_async(raw) if use_async else schema.parse(raw)
                    self.assertEqual(item, model)
                    encoded = await schema.encode_async(item) if use_async else schema.encode(item)
                    self.assertEqual(encoded, {"payload": canonical})
                    self.assertEqual(calls, [number, number] if present else [])
                    again = (
                        await schema.parse_async(encoded) if use_async else schema.parse(encoded)
                    )
                    self.assertEqual(again, model)
                    self.assertEqual(calls, [number] * 3 if present else [])

    async def test_suspended_failures_retain_nested_paths(self):
        rng = random.Random(_SEED)

        async def positive(value):
            await asyncio.sleep(0)
            return value > 0

        def schema_for(field):
            return z.array(z.object({"count": field.wire("n")}))

        sync = schema_for(z.integer().refine(lambda value: value > 0))
        suspended = schema_for(z.integer().refine_async(positive))
        for index in range(24):
            values = [rng.randint(-2, 3) for _ in range(rng.randint(1, 8))]
            with self.subTest(seed=_SEED, case=index, values=values):
                raw = [{"n": value} for value in values]
                expected = sync.safe_parse(raw)
                result = await suspended.safe_parse_async(raw)
                self.assertEqual(result.success, expected.success)
                self.assertEqual(_issues(result), _issues(expected))
                if isinstance(result, Failure):
                    self.assertEqual(
                        [issue.path for issue in result.error.issues],
                        [(i, "n") for i, value in enumerate(values) if value <= 0],
                    )
