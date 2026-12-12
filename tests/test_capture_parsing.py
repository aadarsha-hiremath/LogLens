import hashlib
import io
import json
import random
import unittest

from loglens.parsing import DEFAULT_FIELDS, Profile, Rejected, parse_record, utc_microseconds
from loglens.source import BLOCK, RECORD_LIMIT, Framer

JSON = Profile("jsonl", DEFAULT_FIELDS)
TEXT = Profile("delimited-text", None, request_namespace="jobs")
TRACE = "0123456789abcdef0123456789abcdef"


class FramingTests(unittest.TestCase):
    def test_seeded_physical_locator_and_digest_oracle(self):
        rng = random.Random(2817)
        contents = b"\xef\xbb\xbf" + b"\n".join(
            rng.choice(("café 💡".encode(), b"", b"\xff", b"partial\r", b"\x00bad"))
            for _ in range(307)
        ) + b"\nfinal"
        physical = contents.split(b"\n")
        expected, start = [], 0
        for number, part in enumerate(physical, 1):
            raw = part + (b"\n" if number != len(physical) else b"")
            expected.append((start, len(raw), number, raw))
            start += len(raw)
        for chunk in (1, 3, 127, BLOCK):
            with self.subTest(chunk=chunk):
                copy = io.BytesIO()
                framer = Framer(io.BytesIO(contents), chunk_size=chunk, copy=copy)
                self.assertEqual([(s.start, s.length, s.line, s.raw) for s in framer], expected)
                self.assertEqual(copy.getvalue(), contents)
                self.assertEqual(framer.digest.digest(), hashlib.sha256(contents).digest())

    def test_oversized_discard_includes_terminators_and_hash_blocks(self):
        exact = b"\xef\xbb\xbf" + b"a" * (RECORD_LIMIT - 5) + b"\r\n"
        oversize = b"b" * RECORD_LIMIT + b"\n"
        contents = exact + oversize + b"ok\n"
        framer = Framer(io.BytesIO(contents), chunk_size=BLOCK - 1)
        a, b, c = tuple(framer)
        self.assertEqual((a.length, a.raw), (RECORD_LIMIT, exact))
        self.assertEqual((b.start, b.length, b.raw), (RECORD_LIMIT, RECORD_LIMIT + 1, None))
        self.assertEqual((c.start, c.line, c.raw), (RECORD_LIMIT * 2 + 1, 3, b"ok\n"))
        aligned = b"".join(hashlib.sha256(contents[j:j+BLOCK]).digest() for j in range(0, len(contents), BLOCK))
        self.assertEqual(framer.block_digests, aligned)
        self.assertEqual(framer.digest.digest(), hashlib.sha256(contents).digest())


class ParserTests(unittest.TestCase):
    def test_mapped_json_optional_warning_and_original_spelling(self):
        mapped = Profile("jsonl", ("when", "severity", "service", "text", "trace", "request"))
        row = parse_record(b'\xef\xbb\xbf{"time":0,"severity":"wArNiNg","text":"hi","trace":12,"request":"ABC-1"}\r\n', mapped, True)
        self.assertEqual((row.message, row.severity_text, row.severity.value, row.trace, row.request),
                         ("hi", "wArNiNg", "WARNING", None, "ABC-1"))
        self.assertIn("invalid_type:trace_id", row.warnings)

    def test_json_strict_nested_and_numeric_tokens(self):
        for raw, code in (
            (b'{"msg":"x","unused":{"a":1,"a":2}}', "duplicate_json_key"),
            (b'{"msg":"x","unused":"\\udc00"}', "invalid_unicode_scalar"),
            (b'{"msg":"x","unused":NaN}', "nonfinite_json"),
            (b'{"msg":123}', "missing_message"),
            (b'{"msg":"x","x":"\xff"}', "invalid_utf8"),
            (b'\xef\xbb\xbf{"msg":"late"}', "invalid_json"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(Rejected, code):
                parse_record(raw, JSON, False)
        self.assertEqual(parse_record(b'{"msg":"x","unused":' + b"9" * 5500 + b"}", JSON, True).message, "x")
        self.assertEqual(parse_record(b'{"msg":"x","unused":"\\ud83d\\udca1"}', JSON, False).message, "x")
        for depth in (63, 64):
            data = b'{"msg":"x","x":' + b"[" * depth + b"0" + b"]" * depth + b"}"
            if depth == 63:
                self.assertEqual(parse_record(data, JSON, False).message, "x")
            else:
                with self.assertRaisesRegex(Rejected, "json_depth"):
                    parse_record(data, JSON, False)

    def test_delimited_only_inspects_leading_tokens(self):
        def parse(message):
            return parse_record(f" | MYSTERY |  | {message}".encode(), TEXT, False)
        row = parse(f"trace_id={TRACE} request_id=Op-1 body | preserved")
        self.assertEqual((row.trace, row.request, row.message, row.component, row.severity.value),
                         (TRACE, "Op-1", "body | preserved", None, "UNKNOWN"))
        for text in (f"request_id=Op-1 trace_id={TRACE} reversed", f"trace_id={TRACE} trace_id={TRACE} repeated",
                     "trace_id=bad request_id=Op-1 invalid", "request_id=Op-1"):
            with self.subTest(text=text):
                row = parse(text)
                self.assertEqual((row.trace, row.request, row.message), (None, None, text))
                self.assertIn("invalid_identifier_prefix", row.warnings)
        self.assertIsNone(parse("prose with request_id=Op-1").request)

    def test_exact_utc_and_uncertain_boundaries(self):
        self.assertEqual(utc_microseconds("1970-01-01T05:30:00.000017+05:30"), (17, "recorded_offset"))
        self.assertEqual(utc_microseconds("1969-12-31T23:59:59.999999Z"), (-1, "recorded_offset"))
        self.assertEqual(utc_microseconds("1970-01-01T05:30:00.000017", "+05:30"), (17, "assumed_offset"))
        self.assertEqual(utc_microseconds("1970-01-01T00:00:00"), (None, "offset_required"))
        self.assertEqual(utc_microseconds(None), (None, "missing"))
        for invalid in ("0001-01-01T00:00:00+00:01", "9999-12-31T23:59:59-00:01", "2025-02-29T00:00:00Z",
                        "2025-01-01T00:00:00-00:00", "2025-01-01T00:00:00+05:60", "2025-01-01T00:00:60Z",
                        "2025-01-01t00:00:00z", "2025-01-01T00:00:00.0000001Z"):
            with self.subTest(invalid=invalid):
                self.assertEqual(utc_microseconds(invalid, "+05:30"), (None, "invalid_or_unsupported"))

    def test_identifier_case_and_zero_are_strict(self):
        raw = json.dumps({"msg": "fixture", "trace_id": "0" * 32, "request_id": "Case:12"}).encode()
        self.assertEqual(parse_record(raw, JSON, False).request, "Case:12")
        self.assertIsNone(parse_record(raw, JSON, False).trace)
        self.assertIsNone(parse_record(raw.replace(b"0" * 32, b"AB" * 16), JSON, False).trace)


if __name__ == "__main__":
    unittest.main()
