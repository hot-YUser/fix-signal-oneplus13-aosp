"""Offline unit tests for .github/scripts/sync_firmware.py."""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sync_firmware", ROOT / ".github" / "scripts" / "sync_firmware.py"
)
assert SPEC and SPEC.loader
sf = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sf
SPEC.loader.exec_module(sf)


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_varint(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(data)) + data


class SyncFirmwareTests(unittest.TestCase):
    def test_parse_fw_tuple(self):
        self.assertEqual(sf.parse_fw_tuple("PJZ110_17.0.2.300(CN01)"), (17, 0, 2, 300))
        self.assertEqual(sf.parse_fw_tuple("16.0.10.501"), (16, 0, 10, 501))
        self.assertIsNone(sf.parse_fw_tuple("CPH2653_16.0.10.600(EX01)"))

    def test_direct_release_labels_and_monotonic_timestamp_code(self):
        bundled = {
            15: {"version": "15.0.0.861"},
            16: {"version": "16.0.10.501"},
            17: {"version": "17.0.2.300"},
        }
        now = datetime.datetime(2026, 12, 19, 20, 25, 33, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            sf.build_display_label(bundled, now),
            "ColorOS 15.0.0.861 / 16.0.10.501 / 17.0.2.300 (2026-12-19)",
        )
        self.assertEqual(
            sf.build_release_title(bundled, now),
            "OnePlus 13 Signal Fix (AOSP & OOS) · ColorOS 15.0.0.861 / 16.0.10.501 / 17.0.2.300 · 2026-12-19",
        )
        tag = sf.build_release_tag(bundled, now, existing_tags=set())
        self.assertEqual(tag, "15.0.0.861-16.0.10.501-17.0.2.300-20261219-2025")
        # Same-minute rebuild appends seconds so tags never collide
        tag2 = sf.build_release_tag(bundled, now, existing_tags={tag})
        self.assertEqual(tag2, "15.0.0.861-16.0.10.501-17.0.2.300-20261219-202533")

        code1 = sf.compute_timestamp_version_code(0, now)
        self.assertEqual(code1, 261219200)
        code2 = sf.compute_timestamp_version_code(code1, now)
        self.assertEqual(code2, 261219201)
        self.assertLess(code2, 2_147_483_647)

    def test_merge_candidates_prefers_highest_semver_and_priority(self):
        cands = [
            sf.FirmwareCandidate(17, "17.0.0.103", (17, 0, 0, 103), "F.07", "oplus-ota-api", "https://a", priority=2),
            sf.FirmwareCandidate(17, "17.0.2.300", (17, 0, 2, 300), "F.11", "catalog", "https://b", priority=3),
            sf.FirmwareCandidate(17, "17.0.2.300", (17, 0, 2, 300), "F.11", "github-archive:x", "https://c", priority=1),
            sf.FirmwareCandidate(16, "16.0.10.501", (16, 0, 10, 501), "C.93", "catalog", "https://d", priority=3),
        ]
        grouped = sf.merge_candidates(cands)
        self.assertEqual(list(grouped.keys()), [17, 16])
        self.assertEqual([c.version for c in grouped[17]], ["17.0.2.300", "17.0.2.300", "17.0.0.103"])
        self.assertEqual(grouped[17][0].source, "catalog")

    def test_protobuf_manifest_parser(self):
        digest = hashlib.sha256(b"dummy").digest()
        extent = _pb_varint(1, 0) + _pb_varint(2, 2)
        op = _pb_varint(1, 0) + _pb_varint(2, 128) + _pb_varint(3, 8192) + _pb_bytes(6, extent)
        part_info = _pb_varint(1, 8192) + _pb_bytes(2, digest)
        part = _pb_bytes(1, b"oplusstanvbk") + _pb_bytes(7, part_info) + _pb_bytes(8, op)
        manifest = _pb_varint(3, 4096) + _pb_bytes(13, part)

        bs, size, expected_hash, ops = sf.parse_partition_manifest(manifest, "oplusstanvbk")
        self.assertEqual(bs, 4096)
        self.assertEqual(size, 8192)
        self.assertEqual(expected_hash, digest)
        self.assertEqual(ops, [(0, 128, 8192, [(0, 2)])])

    def test_validate_image_size_and_redact(self):
        sf.validate_image_size(1110016)
        sf.validate_image_size(1114112)
        with self.assertRaises(RuntimeError):
            sf.validate_image_size(1110015)
        with self.assertRaises(RuntimeError):
            sf.validate_image_size(4096)
        self.assertEqual(
            sf.redact("failed https://secret.example/foo?token=123 here"),
            "failed <redacted-url> here",
        )


if __name__ == "__main__":
    unittest.main()
