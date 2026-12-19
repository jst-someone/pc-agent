import json
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.protocol import (  # noqa: E402
    BINARY_HEADER_SIZE,
    KIND_AUDIO_IN,
    KIND_SCREEN_FRAME,
    KIND_VOICE_OUT,
    MAX_AUDIO_IN_BYTES,
    ProtocolError,
    ReplayGuard,
    decode_binary_frame,
    encode_binary_frame,
    load_protocol_schema,
    make_envelope,
    validate_envelope,
)


class AssistantProtocolTests(unittest.TestCase):
    def test_every_schema_type_has_valid_example(self):
        schema = load_protocol_schema()
        declared_types = set(schema["properties"]["type"]["enum"])
        examples = schema.get("examples", [])
        self.assertTrue(len(examples) >= len(declared_types))

        covered = set()
        for ex in examples:
            validate_envelope(ex)
            covered.add(ex["type"])
        self.assertEqual(covered, declared_types)

    def test_shared_protocol_fixtures_valid_and_invalid(self):
        schema = load_protocol_schema()
        declared_types = set(schema["properties"]["type"]["enum"])
        fixtures_root = ROOT_DIR / "protocol" / "fixtures"
        valid_files = sorted((fixtures_root / "valid").glob("*.json"))
        invalid_files = sorted((fixtures_root / "invalid").glob("*.json"))
        self.assertEqual(len(valid_files), len(declared_types))
        self.assertGreaterEqual(len(invalid_files), 4)

        covered = set()
        for fp in valid_files:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            validate_envelope(payload)
            self.assertEqual(fp.stem, payload["type"])
            covered.add(payload["type"])
        self.assertEqual(covered, declared_types)

        for fp in invalid_files:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            with self.assertRaises(ProtocolError, msg=f"Expected {fp.name} to fail schema validation"):
                validate_envelope(payload)

    def test_unknown_fields_and_invalid_values_are_rejected(self):
        valid = make_envelope(
            "ai.task.start",
            "id-1",
            {
                "text": "check battery",
                "origin": "text",
                "target": "laptop",
                "mode": "dry-run",
                "lang": "en",
            },
            session="s1",
            ts=1766000000.0,
        )
        validate_envelope(valid)

        bad_env = dict(valid, unexpected="nope")
        with self.assertRaises(ProtocolError) as ctx1:
            validate_envelope(bad_env)
        self.assertEqual(ctx1.exception.code, "bad_schema")

        bad_data = dict(valid)
        bad_data["data"] = dict(valid["data"], extra_field=123)
        with self.assertRaises(ProtocolError) as ctx2:
            validate_envelope(bad_data)
        self.assertEqual(ctx2.exception.code, "bad_schema")

        too_long = dict(valid)
        too_long["data"] = dict(valid["data"], text="x" * 4001)
        with self.assertRaises(ProtocolError):
            validate_envelope(too_long)

        bad_type = dict(valid, type="ai.unknown")
        with self.assertRaises(ProtocolError):
            validate_envelope(bad_type)

    def test_replay_guard_and_remote_timestamp_skew(self):
        now = [1766000100.0]
        guard = ReplayGuard(clock=lambda: now[0])

        msg = make_envelope(
            "ai.task.start",
            "remote-uuid-1",
            {
                "text": "lock laptop",
                "origin": "voice",
                "target": "laptop",
                "mode": "dry-run",
                "lang": "en",
            },
            session="s1",
            ts=1766000090.0,
        )
        validate_envelope(msg, replay_guard=guard, is_remote=True)

        # Replay with same id fails
        with self.assertRaises(ProtocolError) as ctx_dup:
            validate_envelope(msg, replay_guard=guard, is_remote=True)
        self.assertEqual(ctx_dup.exception.code, "replay_rejected")

        # Stale timestamp (>30s skew) on remote task start fails
        stale = make_envelope(
            "ai.task.start",
            "remote-uuid-2",
            msg["data"],
            session="s1",
            ts=1766000050.0,
        )
        with self.assertRaises(ProtocolError) as ctx_skew:
            validate_envelope(stale, replay_guard=guard, is_remote=True)
        self.assertEqual(ctx_skew.exception.code, "stale_timestamp")

    def test_binary_frame_header_roundtrip_and_non_collision(self):
        self.assertEqual(BINARY_HEADER_SIZE, 13)
        for kind, payload in (
            (KIND_SCREEN_FRAME, b"\xff\xd8\xff\xe0JPEGDATA\xff\xd9"),
            (KIND_AUDIO_IN, b"\x00\x10" * 160),
            (KIND_VOICE_OUT, b"\x01\x02" * 240),
        ):
            raw = encode_binary_frame(kind, 1766000001.5, 42, payload)
            self.assertEqual(raw[0], kind)
            self.assertFalse(raw.startswith(b"RPCF"))
            self.assertFalse(raw.startswith(b"RPCA"))
            self.assertFalse(raw.startswith(b"\xff\xd8"))
            decoded = decode_binary_frame(raw)
            self.assertEqual(decoded.kind, kind)
            self.assertAlmostEqual(decoded.ts, 1766000001.5)
            self.assertEqual(decoded.seq, 42)
            self.assertEqual(decoded.payload, payload)

        with self.assertRaises(ProtocolError):
            decode_binary_frame(b"\x01\x02\x03")
        with self.assertRaises(ProtocolError):
            encode_binary_frame(99, 1.0, 1, b"x")
        with self.assertRaises(ProtocolError):
            encode_binary_frame(KIND_AUDIO_IN, 1.0, 1, b"\x00" * (MAX_AUDIO_IN_BYTES + 1))


if __name__ == "__main__":
    unittest.main()
