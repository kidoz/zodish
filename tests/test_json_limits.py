"""The byte budget applies before native or Python JSON decoding."""

import unittest
from unittest.mock import patch

from zodish import Failure, Success, ValidatedModel, ValidationError, z


@z.dataclass
class _Order(ValidatedModel):
    units: int


class JsonLimits(unittest.IsolatedAsyncioTestCase):
    async def test_exact_utf8_boundaries(self):
        for text in ('"A"', '"é"', '"📦"', '"' + "a" * 4095 + 'é"'):
            encoded = text.encode("utf-8")
            limit = len(encoded)
            for raw in (text, encoded, bytearray(encoded)):
                with self.subTest(length=limit, kind=type(raw)):
                    schema = z.string()
                    self.assertEqual(schema.parse_json(raw, max_bytes=limit), text[1:-1])
                    self.assertTrue(schema.validate_json(raw, max_bytes=limit))
                    self.assertFalse(schema.validate_json(raw, max_bytes=limit - 1))
                    failed = schema.safe_parse_json(raw, max_bytes=limit - 1)
                    self.assertIsInstance(failed, Failure)
                    issue, = failed.error.issues
                    self.assertEqual((issue.code, issue.path), ("too_big", ()))
                    self.assertEqual(
                        dict(issue.params),
                        {"origin": "json", "maximum": limit - 1, "inclusive": True},
                    )
                    async_failed = await schema.safe_parse_json_async(raw, max_bytes=limit - 1)
                    self.assertEqual(async_failed.error.to_dict(), failed.error.to_dict())
                    self.assertEqual(
                        await schema.parse_json_async(raw, max_bytes=limit), text[1:-1],
                    )

    async def test_limit_precedes_decode_and_callbacks(self):
        calls = []

        async def record(value):
            calls.append(value)
            return True

        schema = z.integer().refine_async(record)
        with patch("zodish._core._json.loads", side_effect=AssertionError):
            for raw in (b"10", b"xx"):
                result = await schema.safe_parse_json_async(
                    raw, max_bytes=1, error=lambda issue: "body rejected",
                )
                issue, = result.error.issues
                self.assertEqual((issue.code, issue.message), ("too_big", "body rejected"))
        self.assertEqual(calls, [])
        self.assertEqual(await schema.parse_json_async("10", max_bytes=2), 10)
        self.assertEqual(calls, [10])

    def test_limit_configuration_and_unlimited_default(self):
        schema = z.integer()
        self.assertEqual(schema.parse_json(b"1234"), 1234)
        self.assertEqual(schema.parse_json(b"1234", max_bytes=None), 1234)
        with self.assertRaises(ValidationError) as error:
            schema.parse_json("0", max_bytes=0)
        self.assertEqual(error.exception.issues[0].code, "too_big")
        self.assertEqual(schema.safe_parse_json("", max_bytes=0).error.issues[0].code,
                         "invalid_format")
        for value in (False, 1.0, "10"):
            with self.subTest(limit=value), self.assertRaises(TypeError):
                schema.safe_parse_json("0", max_bytes=value)
        with self.assertRaises(ValueError):
            schema.safe_parse_json("0", max_bytes=-1)
        self.assertEqual(schema.parse_json("7".encode("utf-16"), max_bytes=4), 7)

    async def test_validated_model_entrypoints(self):
        data = b'{"units":1}'
        self.assertTrue(_Order.validate_json(data, max_bytes=len(data)))
        self.assertFalse(_Order.validate_json(data, max_bytes=2))
        self.assertEqual(_Order.parse_json(data, max_bytes=len(data)), _Order(1))
        self.assertIsInstance(_Order.safe_parse_json(data, max_bytes=2), Failure)
        with self.assertRaises(ValidationError):
            await _Order.parse_json_async(data, max_bytes=2)
        self.assertEqual(
            await _Order.safe_parse_json_async(data, max_bytes=len(data)), Success(_Order(1)),
        )
