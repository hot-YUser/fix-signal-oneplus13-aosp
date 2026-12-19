#!/usr/bin/env python3
"""Multi-source PJZ110 ColorOS firmware tracker & HTTP-Range oplusstanvbk extractor.

Sources (queried in parallel/fallback order, merged by semantic version per ColorOS generation):
  1. roms.danielspringer.at OTA catalog API (covers ColorOS 15, 16, 17, and future releases)
  2. Official OPLUS CN OTA v2 API (protocol adapted from OTA Pulse / oem-kernel-build-version,
     Apache-2.0) — independent direct fallback if the catalog is unavailable
  3. GitHub firmware archives (stmtc233/oneplus_archive *-image-firmware.7z) — fallback if CDN
     OTA URLs expire before a newer build is published

Extracts ONLY the ~1.1 MB `oplusstanvbk` partition from 9 GB official OTA packages over HTTP
Range requests, verifying every extracted image against the official `payload.bin` protobuf
SHA-256 hash (`new_partition_info.hash`). Temporary CDN URLs are never logged or persisted.
"""
from __future__ import annotations

import argparse
import base64
import bz2
import dataclasses
import datetime
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Iterable

CATALOG_API = "https://roms.danielspringer.at/api/ota.php"
ARCHIVE_REPO = "stmtc233/oneplus_archive"
DEVICE_MODEL = "PJZ110"
MIN_GENERATION = 15
MIN_IMAGE_SIZE = 512 * 1024
MAX_IMAGE_SIZE = 8 * 1024 * 1024

# Official OPLUS CN OTA v2 server parameters (Apache-2.0, derived from OTA Pulse).
OPLUS_CN_URL = "https://component-otapc-cn.allawntech.com/update/v3"
OPLUS_CN_PUBKEY_B64 = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEApXYGXQpNL7gmMzzvajHaoZIHQQvBc2cOEhJc7/tsaO4sT0u"
    "noQnwQKfNQCuv7qC1Nu32eCLuewe9LSYhDXr9KSBWjOcCFXVXteLO9WCaAh5hwnUoP/5/Wz0jJwBA+yqs3AaGLA9wJ0"
    "+B2lB1vLE4FZNE7exUfwUc03fJxHG9nCLKjIZlrnAAHjRCd8mpnADwfkCEIPIGhnwq7pdkbamZcoZfZud1+fPsELviB"
    "9u447C6bKnTU4AaMcR9Y2/uI6TJUTcgyCp+ilgU0JxemrSIPFk3jbCbzamQ6Shkw/jDRzYoXpBRg/2QDkbq+j3ljInu"
    "0RHDfOeXf3VBfHSnQ66HCwIDAQAB"
)
OPLUS_CN_NEGV = "1615879139745"

HTTP_PROFILES = [
    {
        "User-Agent": "okhttp/3.12.12",
        "userId": "oplus-ota|16002018",
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    },
    {"User-Agent": "curl/8.5.0", "Accept": "*/*", "Accept-Encoding": "identity"},
    {
        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 16; PJZ110)",
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    },
]

VER_RE = re.compile(r"^PJZ110_(\d+)\.(\d+)\.(\d+)\.(\d+)(?:\(([^)]*)\))?")
RAW_VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.(\d+)$")
URL_REDACT_RE = re.compile(r"https?://\S+")


def redact(text: str) -> str:
    return URL_REDACT_RE.sub("<redacted-url>", text)


def parse_fw_tuple(version: str) -> tuple[int, int, int, int] | None:
    s = version.strip()
    m = RAW_VER_RE.match(s)
    if m:
        return tuple(int(m.group(i)) for i in range(1, 5))  # type: ignore[return-value]
    m = VER_RE.match(s)
    if not m:
        return None
    region = (m.group(5) or "").strip()
    if region and region != "CN01":
        return None
    return tuple(int(m.group(i)) for i in range(1, 5))  # type: ignore[return-value]


def fw_version_str(fw_tuple: tuple[int, int, int, int]) -> str:
    return ".".join(str(x) for x in fw_tuple)


def build_gen_display_label(
    gen: int,
    fw_version: str,
    now_utc: datetime.datetime,
) -> str:
    return f"ColorOS {gen} ({fw_version} · {now_utc.strftime('%Y-%m-%d')})"


def build_release_tag(
    bundled: dict[int, dict[str, str]],
    target_gens: list[int],
    now_utc: datetime.datetime,
    existing_tags: set[str] | None = None,
) -> str:
    tags = existing_tags or set()
    gens = sorted(target_gens)
    stamp = now_utc.strftime("%Y%m%d-%H%M")
    if len(gens) == 1:
        g = gens[0]
        base = f"ColorOS{g}-{bundled[g]['version']}"
    else:
        joined = "-".join(bundled[g]["version"] for g in gens)
        base = f"ColorOS-{joined}"
    candidate = f"{base}-{stamp}"
    if candidate not in tags:
        return candidate
    return f"{base}-{now_utc.strftime('%Y%m%d-%H%M%S')}"


def build_release_title(
    bundled: dict[int, dict[str, str]],
    target_gens: list[int],
    now_utc: datetime.datetime,
) -> str:
    parts = [f"ColorOS {g} ({bundled[g]['version']})" for g in sorted(target_gens)]
    return (
        f"OnePlus 13 Signal Fix (AOSP & OOS) · {' / '.join(parts)} · "
        f"{now_utc.strftime('%Y-%m-%d')}"
    )


def build_zip_filename(module_id: str, gen: int, fw_version: str) -> str:
    return f"{module_id}-ColorOS{gen}-{fw_version}.zip"


def compute_timestamp_version_code(
    current_code: int,
    now_utc: datetime.datetime,
) -> int:
    # Monotonic 9-digit UTC timestamp code (YYMMDDHH * 10, safe within signed int32 until 2099).
    ts_code = int(now_utc.strftime("%y%m%d%H")) * 10
    return max(ts_code, current_code + 1)


def git_existing_tags(root: Path) -> set[str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "tag", "-l"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0:
            return {line.strip() for line in res.stdout.splitlines() if line.strip()}
    except Exception:
        pass
    return set()


@dataclasses.dataclass
class FirmwareCandidate:
    generation: int
    version: str
    version_tuple: tuple[int, int, int, int]
    ota_version: str
    source: str  # "catalog" | "oplus-ota-api" | "github-archive"
    url: str
    published: str = ""
    priority: int = 0


# --- HTTP Range & Redirect Handling ------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _check_http_scheme(url: str) -> None:
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError("unsupported URL scheme")


def resolve_redirect(url: str, timeout: float = 20.0) -> str:
    url = url.replace("\\u0026", "&").strip()
    _check_http_scheme(url)
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(10):
        for method in ("HEAD", "GET"):
            headers = dict(HTTP_PROFILES[0])
            if method == "GET":
                headers["Range"] = "bytes=0-0"
            try:
                resp = opener.open(
                    urllib.request.Request(url, headers=headers, method=method),
                    timeout=timeout,
                )
            except urllib.error.HTTPError as err:
                resp = err
            try:
                if resp.code in (403, 405, 501) and method == "HEAD":
                    continue
                if resp.code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("Location")
                    if not loc:
                        raise RuntimeError("HTTP redirect missing Location")
                    url = urllib.parse.urljoin(url, loc)
                    _check_http_scheme(url)
                    break
                return url
            finally:
                resp.close()
        else:
            return url
    raise RuntimeError("too many HTTP redirects")


class HttpRangeFile(io.RawIOBase):
    def __init__(self, url: str, timeout: float = 30.0):
        _check_http_scheme(url)
        self.url = url
        self.timeout = timeout
        self.pos = 0
        self.bytes_read = 0
        self.requests = 0
        self.profile = HTTP_PROFILES[0]
        last_err: Exception | None = None
        for prof in HTTP_PROFILES:
            try:
                req = urllib.request.Request(url, headers={**prof, "Range": "bytes=0-0"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    cr = resp.headers.get("Content-Range", "")
                    if "/" in cr:
                        self.size = int(cr.split("/")[-1])
                    else:
                        self.size = int(resp.headers["Content-Length"])
                    self.profile = prof
                    self.requests += 1
                    return
            except urllib.error.HTTPError as err:
                err.close()
                last_err = err
                if err.code != 403:
                    raise
        raise RuntimeError(f"HTTP Range probe failed: {type(last_err).__name__}")

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.size + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n == 0 or self.pos >= self.size:
            return b""
        end = self.size - 1 if n < 0 else min(self.size - 1, self.pos + n - 1)
        last_err: Exception | None = None
        for attempt in range(3):
            req = urllib.request.Request(
                self.url,
                headers={**self.profile, "Range": f"bytes={self.pos}-{end}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = resp.read()
                self.pos += len(data)
                self.bytes_read += len(data)
                self.requests += 1
                return data
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as err:
                last_err = err
                if isinstance(err, urllib.error.HTTPError):
                    err.close()
                    if err.code not in (429, 500, 502, 503, 504):
                        raise
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"HTTP Range read failed: {type(last_err).__name__}")


# --- Android update_engine payload.bin Protobuf Wire Parser ------------------
def _read_varint(buf: bytes, idx: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[idx]
        idx += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, idx
        shift += 7


def iter_proto_fields(buf: bytes) -> Iterable[tuple[int, int, int | bytes]]:
    idx = 0
    end = len(buf)
    while idx < end:
        tag, idx = _read_varint(buf, idx)
        field_no, wire_type = tag >> 3, tag & 7
        if wire_type == 0:
            val, idx = _read_varint(buf, idx)
        elif wire_type == 2:
            length, idx = _read_varint(buf, idx)
            val, idx = buf[idx : idx + length], idx + length
        elif wire_type == 1:
            val, idx = buf[idx : idx + 8], idx + 8
        elif wire_type == 5:
            val, idx = buf[idx : idx + 4], idx + 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
        yield field_no, wire_type, val


def _parse_extent(buf: bytes) -> tuple[int, int]:
    start_block = 0
    num_blocks = 0
    for fn, _, v in iter_proto_fields(buf):
        if fn == 1:
            start_block = int(v)
        elif fn == 2:
            num_blocks = int(v)
    return start_block, num_blocks


def _parse_operation(buf: bytes) -> tuple[int, int, int, list[tuple[int, int]]]:
    op_type = 0
    data_off = 0
    data_len = 0
    extents: list[tuple[int, int]] = []
    for fn, _, v in iter_proto_fields(buf):
        if fn == 1:
            op_type = int(v)
        elif fn == 2:
            data_off = int(v)
        elif fn == 3:
            data_len = int(v)
        elif fn == 6:
            assert isinstance(v, bytes)
            extents.append(_parse_extent(v))
    return op_type, data_off, data_len, extents


def parse_partition_manifest(
    manifest_bytes: bytes, target_partition: str
) -> tuple[int, int, bytes, list[tuple[int, int, int, list[tuple[int, int]]]]]:
    block_size = 4096
    for fn, _, v in iter_proto_fields(manifest_bytes):
        if fn == 3:
            block_size = int(v)
        elif fn == 13:
            assert isinstance(v, bytes)
            name = ""
            size = 0
            expected_hash = b""
            ops: list[tuple[int, int, int, list[tuple[int, int]]]] = []
            for pfn, _, pv in iter_proto_fields(v):
                if pfn == 1 and isinstance(pv, bytes):
                    name = pv.decode("utf-8", errors="replace")
                elif pfn == 7 and isinstance(pv, bytes):
                    for sfn, _, sv in iter_proto_fields(pv):
                        if sfn == 1:
                            size = int(sv)
                        elif sfn == 2 and isinstance(sv, bytes):
                            expected_hash = sv
                elif pfn == 8 and isinstance(pv, bytes):
                    ops.append(_parse_operation(pv))
            if name == target_partition:
                return block_size, size, expected_hash, ops
    raise KeyError(f"partition '{target_partition}' not found in payload.bin manifest")


def _decode_op_blob(op_type: int, blob: bytes) -> bytes:
    if blob[:6] == b"\xfd7zXZ\x00":
        return lzma.decompress(blob)
    if blob[:3] == b"BZh":
        return bz2.decompress(blob)
    if blob[:4] == b"\x28\xb5\x2f\xfd":
        import zstandard  # optional dependency if OnePlus switches to ZSTD

        return zstandard.ZstdDecompressor().decompressobj().decompress(blob)
    if op_type in (0, 1, 8, 14, 15):
        return blob
    raise RuntimeError(f"unsupported payload op type {op_type} (incremental OTA?)")


def extract_partition_from_ota_url(
    url: str, partition: str = "oplusstanvbk", timeout: float = 30.0
) -> tuple[bytes, str, int]:
    final_url = resolve_redirect(url, timeout=timeout)
    rf = HttpRangeFile(final_url, timeout=timeout)
    with zipfile.ZipFile(rf) as zf:
        zi = zf.getinfo("payload.bin")
        if zi.compress_type != zipfile.ZIP_STORED:
            raise RuntimeError("payload.bin is compressed inside ZIP")
        rf.seek(zi.header_offset)
        lh = rf.read(30)
        nlen, elen = struct.unpack("<HH", lh[26:30])
        payload_off = zi.header_offset + 30 + nlen + elen

    rf.seek(payload_off)
    hdr = rf.read(24)
    magic, version, manifest_len, sig_len = struct.unpack(">4sQQI", hdr)
    if magic != b"CrAU" or version != 2:
        raise RuntimeError(f"unexpected payload.bin header: {magic!r} v{version}")
    manifest_bytes = rf.read(manifest_len)
    data_base = payload_off + 24 + manifest_len + sig_len

    block_size, part_size, expected_hash, ops = parse_partition_manifest(
        manifest_bytes, partition
    )
    validate_image_size(part_size)

    out = bytearray(part_size)
    for op_type, data_off, data_len, extents in ops:
        if op_type in (6, 7):  # ZERO / DISCARD
            raw = b""
        else:
            rf.seek(data_base + data_off)
            blob = rf.read(data_len)
            raw = _decode_op_blob(op_type, blob)
        pos = 0
        for start_block, num_blocks in extents:
            dst_start = start_block * block_size
            dst_end = min(part_size, dst_start + num_blocks * block_size)
            chunk_len = dst_end - dst_start
            if op_type in (6, 7):
                out[dst_start:dst_end] = b"\x00" * chunk_len
            else:
                out[dst_start:dst_end] = raw[pos : pos + chunk_len]
                pos += chunk_len

    digest = hashlib.sha256(out).digest()
    if not expected_hash:
        raise RuntimeError("payload.bin manifest omitted new_partition_info.hash")
    if digest != expected_hash:
        raise RuntimeError(
            f"SHA-256 mismatch vs payload.bin manifest: {digest.hex()} != {expected_hash.hex()}"
        )
    return bytes(out), digest.hex(), rf.bytes_read


def extract_from_7z_url(url: str, timeout: float = 120.0) -> tuple[bytes, str, int]:
    _check_http_scheme(url)
    seven_zip = shutil.which("7z") or shutil.which("7zz")
    if not seven_zip:
        raise RuntimeError("7z binary not installed for archive fallback")
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "firmware.7z"
        out_dir = Path(tmp) / "out"
        out_dir.mkdir()
        req = urllib.request.Request(url, headers={"User-Agent": "fix-signal-oneplus13-aosp"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, archive_path.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
        archive_size = archive_path.stat().st_size
        res = subprocess.run(
            [seven_zip, "x", "-y", str(archive_path), f"-o{out_dir}", "oplusstanvbk.img"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0:
            raise RuntimeError(f"7z extraction failed: {res.stderr.strip()}")
        matches = list(out_dir.rglob("oplusstanvbk.img"))
        if not matches:
            raise RuntimeError("oplusstanvbk.img not found in archive")
        data = matches[0].read_bytes()
        validate_image_size(len(data))
        return data, hashlib.sha256(data).hexdigest(), archive_size


def validate_image_size(size: int) -> None:
    if size < MIN_IMAGE_SIZE or size > MAX_IMAGE_SIZE or (size % 4096) != 0:
        raise RuntimeError(
            f"unexpected oplusstanvbk.img size {size} bytes "
            f"(expected 4096-aligned within {MIN_IMAGE_SIZE}..{MAX_IMAGE_SIZE})"
        )


# --- Candidate Discovery Across All 3 Sources --------------------------------
def discover_from_catalog(timeout: float = 30.0) -> list[FirmwareCandidate]:
    out: list[FirmwareCandidate] = []
    req = urllib.request.Request(CATALOG_API, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.load(resp)
    releases = raw["releases"] if isinstance(raw, dict) else raw
    for row in releases:
        ver_raw = str(row.get("version") or "")
        if not ver_raw.startswith(f"{DEVICE_MODEL}_"):
            continue
        fw = parse_fw_tuple(ver_raw)
        url = str(row.get("source_url") or "").strip()
        if not fw or not url.startswith(("http://", "https://")):
            continue
        if fw[0] < MIN_GENERATION:
            continue
        out.append(
            FirmwareCandidate(
                generation=fw[0],
                version=fw_version_str(fw),
                version_tuple=fw,
                ota_version=str(row.get("ota_version") or ver_raw),
                source="catalog",
                url=url,
                published=str(row.get("build_timestamp") or ""),
                priority=3,
            )
        )
    return out


def discover_from_oplus_ota_api(timeout: float = 20.0) -> list[FirmwareCandidate]:
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.serialization import load_der_public_key
    except ImportError:
        print("INFO: cryptography package unavailable; skipping direct OPLUS OTA API.", file=sys.stderr)
        return []

    pub = load_der_public_key(base64.b64decode(OPLUS_CN_PUBKEY_B64))
    if not isinstance(pub, RSAPublicKey):
        return []

    def ctr_crypt(data: bytes, key: bytes, iv: bytes) -> bytes:
        c = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()
        return c.update(data) + c.finalize()

    out: list[FirmwareCandidate] = []
    # Query ColorOS 15 (A), 16 (C), 17 (F), and future 18/19 (H, J)
    probes = [(6, "A"), (6, "C"), (7, "F"), (8, "H"), (9, "J")]
    for rui, letter in probes:
        fw_seed = f"{DEVICE_MODEL}NV97_11.{letter}.01_0001_100001010000"
        now = str(int(time.time() * 1000))
        a = c = 10 + rui
        android_str = f"Android {a}" if a >= 17 else f"Android{a}.0"
        cos_str = f"ColorOS {c}.0" if c >= 17 else f"ColorOS{c}"
        prefix = "_".join(fw_seed.split("_")[:2])
        dev_id = hashlib.sha256(b"0").hexdigest()
        body = {
            "language": "zh-CN",
            "romVersion": prefix,
            "otaVersion": fw_seed,
            "androidVersion": android_str,
            "colorOSVersion": cos_str,
            "model": DEVICE_MODEL,
            "productName": DEVICE_MODEL,
            "operator": "unknown",
            "uRegion": "CN",
            "trackRegion": "CN",
            "imei": "000000000000000",
            "imei1": "000000000000000",
            "mode": "0",
            "registrationId": "unknown",
            "deviceId": dev_id,
            "version": "3",
            "type": "1",
            "otaPrefix": prefix,
            "isRealme": "0",
            "time": now,
            "canCheckSelf": "0",
            "gray": "0",
            "reqMode": "manual",
        }
        headers = {
            "language": "zh-CN",
            "romVersion": prefix,
            "otaVersion": fw_seed,
            "androidVersion": android_str,
            "colorOSVersion": cos_str,
            "model": DEVICE_MODEL,
            "infVersion": "1",
            "operator": "unknown",
            "nvCarrier": "10010111",
            "uRegion": "CN",
            "trackRegion": "CN",
            "imei": "000000000000000",
            "imei1": "000000000000000",
            "deviceId": dev_id,
            "mode": "manual",
            "channel": "pc",
            "version": "2",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "NULL",
        }
        key = os.urandom(32)
        iv = os.urandom(16)
        key_b64 = base64.b64encode(key).decode()
        ct_key = pub.encrypt(
            key_b64.encode(),
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA1()),
                algorithm=hashes.SHA1(),
                label=None,
            ),
        )
        cipher = base64.b64encode(
            ctr_crypt(json.dumps(body, separators=(",", ":")).encode(), key, iv)
        ).decode()
        payload = {
            "params": json.dumps(
                {"cipher": cipher, "iv": base64.b64encode(iv).decode()},
                separators=(",", ":"),
            )
        }
        headers["protectedKey"] = json.dumps(
            {
                "SCENE_1": {
                    "protectedKey": base64.b64encode(ct_key).decode(),
                    "version": str(int(now) + 86400 * 1000),
                    "negotiationVersion": OPLUS_CN_NEGV,
                }
            },
            separators=(",", ":"),
        )
        try:
            req = urllib.request.Request(
                OPLUS_CN_URL,
                data=json.dumps(payload).encode(),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                outer = json.loads(resp.read().decode())
            if outer.get("responseCode", 200) != 200:
                continue
            inner = (
                json.loads(outer["body"])
                if isinstance(outer.get("body"), str)
                else outer.get("body")
            )
            plain = ctr_crypt(
                base64.b64decode(inner["cipher"]),
                key,
                base64.b64decode(inner["iv"]),
            )
            root = json.loads(plain)
            root = root.get("body", root) if isinstance(root, dict) else {}
            ver_name = str(root.get("versionName") or "")
            fw = parse_fw_tuple(ver_name)
            if not fw or fw[0] < MIN_GENERATION:
                continue
            ota_ver = str(root.get("realOtaVersion") or root.get("otaVersion") or ver_name)
            for comp in root.get("components") or []:
                pk = comp.get("componentPackets") or {}
                url = "".join(str(pk.get("manualUrl") or pk.get("url") or "").split())
                if not url.startswith(("http://", "https://")):
                    continue
                out.append(
                    FirmwareCandidate(
                        generation=fw[0],
                        version=fw_version_str(fw),
                        version_tuple=fw,
                        ota_version=ota_ver,
                        source="oplus-ota-api",
                        url=url,
                        published=str(root.get("securityPatch") or ""),
                        priority=2,
                    )
                )
        except Exception as err:
            print(
                f"WARN: direct OPLUS OTA probe (rui={rui}, letter={letter}) failed: "
                f"{redact(str(err))}",
                file=sys.stderr,
            )
    return out


def discover_from_github_archive(
    repo: str = ARCHIVE_REPO, timeout: float = 20.0
) -> list[FirmwareCandidate]:
    out: list[FirmwareCandidate] = []
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "fix-signal-oneplus13-aosp",
    }
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases?per_page=100",
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        releases = json.load(resp)
    pat = re.compile(rf"^{DEVICE_MODEL}_(\d+\.\d+\.\d+\.\d+)-.*-image-firmware\.7z$")
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        for asset in rel.get("assets") or []:
            m = pat.match(str(asset.get("name") or ""))
            if not m:
                continue
            fw = parse_fw_tuple(m.group(1))
            if not fw or fw[0] < MIN_GENERATION:
                continue
            out.append(
                FirmwareCandidate(
                    generation=fw[0],
                    version=fw_version_str(fw),
                    version_tuple=fw,
                    ota_version=str(rel.get("tag_name") or m.group(1)),
                    source=f"github-archive:{repo}",
                    url=str(asset.get("browser_download_url") or ""),
                    published=str(rel.get("published_at") or ""),
                    priority=1,
                )
            )
    return out


def merge_candidates(
    candidates: Iterable[FirmwareCandidate],
    pin_version: str = "",
) -> dict[int, list[FirmwareCandidate]]:
    grouped: dict[int, list[FirmwareCandidate]] = {}
    pin_tuple = parse_fw_tuple(pin_version) if pin_version else None
    for cand in candidates:
        if pin_tuple and cand.generation == pin_tuple[0] and cand.version_tuple != pin_tuple:
            continue
        grouped.setdefault(cand.generation, []).append(cand)
    for gen, items in grouped.items():
        items.sort(key=lambda c: (c.version_tuple, c.priority), reverse=True)
    return grouped


# --- Local Repository Metadata Helpers ---------------------------------------
def read_prop_file(path: Path) -> dict[str, str]:
    props: dict[str, str] = {}
    if not path.is_file():
        return props
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    return props


def read_bundled_state(root: Path) -> dict[int, dict[str, str]]:
    state: dict[int, dict[str, str]] = {}
    nvbk_dir = root / "nvbk"
    if not nvbk_dir.is_dir():
        return state
    for child in sorted(nvbk_dir.iterdir()):
        if child.is_dir() and child.name.isdigit():
            gen = int(child.name)
            meta = read_prop_file(child / "firmware.prop")
            if meta:
                state[gen] = meta
    return state


def write_lf(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def update_module_prop(
    path: Path, version: str, version_code: int, repo_slug: str
) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    seen = set()
    replacements = {
        "version": version,
        "versionCode": str(version_code),
        "updateJson": f"https://raw.githubusercontent.com/{repo_slug}/main/updates/",
    }
    for line in lines:
        if "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in replacements:
                out.append(f"{key}={replacements[key]}")
                seen.add(key)
                continue
        out.append(line)
    for key, val in replacements.items():
        if key not in seen:
            out.append(f"{key}={val}")
    write_lf(path, "\n".join(out) + "\n")


def read_gen_update_code(root: Path, gen: int) -> int:
    path = root / "updates" / f"{gen}.json"
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return int(data.get("versionCode", 0) or 0)
    except Exception:
        return 0


def update_gen_update_json(
    root: Path,
    module_id: str,
    gen: int,
    fw_version: str,
    display_version: str,
    release_tag: str,
    version_code: int,
    repo_slug: str,
) -> None:
    zip_name = build_zip_filename(module_id, gen, fw_version)
    payload = {
        "version": display_version,
        "versionCode": version_code,
        "zipUrl": (
            f"https://github.com/{repo_slug}/releases/download/"
            f"{release_tag}/{zip_name}"
        ),
        "changelog": f"https://raw.githubusercontent.com/{repo_slug}/main/CHANGELOG.md",
    }
    write_lf(
        root / "updates" / f"{gen}.json",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )


def prepend_changelog(
    path: Path,
    release_title: str,
    release_tag: str,
    target_gens: list[int],
    changes: list[dict],
    bundled: dict[int, dict[str, str]],
    note: str = "",
) -> None:
    marker = "<!-- new entries are inserted directly below this line -->"
    if not path.is_file():
        write_lf(path, f"# Changelog\n\n{marker}\n")
    existing = path.read_text(encoding="utf-8")
    if marker not in existing:
        raise RuntimeError(f"CHANGELOG marker missing in {path}")
    if f"- Tag: `{release_tag}`" in existing:
        return

    heading = " / ".join(
        f"ColorOS {g} ({bundled[g]['version']})" for g in sorted(target_gens)
    )
    today = release_title.rsplit("·", 1)[-1].strip()
    entry_lines = [
        "",
        f"## {heading} ({today})",
        "",
        f"- Tag: `{release_tag}`",
    ]
    change_by_gen = {ch["generation"]: ch for ch in changes}
    for g in sorted(target_gens):
        if g in change_by_gen:
            ch = change_by_gen[g]
            old_v = ch["old_version"] or "none"
            entry_lines.append(
                f"- ColorOS {g}: `{old_v}` -> `{ch['new_version']}` "
                f"(`{ch['ota_version']}`, SHA-256 `{ch['sha256'][:16]}...`, source `{ch['source']}`)"
            )
        else:
            m = bundled[g]
            extra = f" ({note})" if note else ""
            entry_lines.append(
                f"- ColorOS {g}: `{m['version']}` (`{m.get('ota_version', m['version'])}`{extra})"
            )
    entry = "\n".join(entry_lines) + "\n"
    updated = existing.replace(marker, marker + "\n" + entry, 1)
    write_lf(path, updated)


def render_release_notes(
    repo_slug: str,
    module_id: str,
    release_tag: str,
    target_gens: list[int],
    changes: list[dict],
    bundled: dict[int, dict[str, str]],
    zip_infos: dict[int, dict[str, str | int]] | None = None,
) -> str:
    zips = zip_infos or {}
    gens_label = " / ".join(
        f"ColorOS {g} (`{bundled[g]['version']}`)" for g in sorted(target_gens)
    )
    lines = [
        "針對 **OnePlus 13 中國版 (`PJZ110`, `prjname=23821`)** 於 **AOSP（LineageOS / Evolution X / crDroid 等）** 與 **OxygenOS 15 / 16 / 17** 的獨立分代訊號修復模組。",
        "",
        f"- **本次發布代數**：{gens_label}",
        f"- **發行標籤**：`{release_tag}`",
        "- **選包方式**：依裝置底層 Vendor／系統代數下載對應單一 ZIP（例：Evolution X 12.5／LineageOS 24.0 若底層為 OOS 16 Vendor，請選 **ColorOS 16**；原生 OxygenOS 17 或已升級 OOS 17 Vendor 的 ROM 請選 **ColorOS 17**）。各代 ZIP 內含獨立 `updates/<代數>.json`，Root 管理器只會追蹤同代更新。",
        "- **核心機制**：開機時動態複製原生 `oplusstanvbk` SELinux context（AOSP 自動套用 `vendor_modem_efs_partition_device`、OxygenOS 自動套用 `vendor_custom_ab_block_device`）。",
        "",
    ]
    if changes:
        lines.append("### 本次上游韌體異動")
        lines.append("")
        for ch in changes:
            old_v = ch["old_version"] or "新增"
            lines.append(
                f"- **ColorOS {ch['generation']}**：`{old_v}` -> `{ch['new_version']}`"
                f"（`{ch['ota_version']}`，來源 `{ch['source']}`）"
            )
        lines.append("")

    lines.extend(
        [
            "### 發布檔案與校驗表",
            "",
            "| 項目 | ColorOS / OTA 編號 | 大小 (Bytes) | SHA-256 |",
            "| --- | --- | ---: | --- |",
        ]
    )
    for g in sorted(target_gens):
        m = bundled[g]
        ota = m.get("ota_version") or m["version"]
        if g in zips:
            zi = zips[g]
            lines.append(
                f"| `{zi['name']}` | ColorOS {g} (`{m['version']}`) | {zi['size']} | `{zi['sha256']}` |"
            )
        lines.append(
            f"| `nvbk/{g}/oplusstanvbk.img` | `{m['version']}` (`{ota}`) | {m['size']} | `{m['sha256']}` |"
        )
    lines.extend(
        [
            "",
            f"完整異動紀錄見 [CHANGELOG.md](https://github.com/{repo_slug}/blob/main/CHANGELOG.md)。",
            "",
        ]
    )
    return "\n".join(lines)


# --- CLI Entrypoints ---------------------------------------------------------
def cmd_sync(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    mod_props = read_prop_file(root / "module.prop")
    module_id = mod_props.get("id", "fix-signal-oneplus13-aosp")
    current_version = mod_props.get("version", "0.0.0.0")
    current_code = int(mod_props.get("versionCode", "0") or "0")

    bundled = read_bundled_state(root)
    all_candidates: list[FirmwareCandidate] = []

    if not args.skip_catalog:
        try:
            cat = discover_from_catalog()
            print(f"Catalog discovered {len(cat)} PJZ110 candidates.")
            all_candidates.extend(cat)
        except Exception as err:
            print(f"WARN: catalog query failed: {redact(str(err))}", file=sys.stderr)

    if not args.skip_oplus_api:
        try:
            direct = discover_from_oplus_ota_api()
            print(f"Direct OPLUS OTA API discovered {len(direct)} PJZ110 candidates.")
            all_candidates.extend(direct)
        except Exception as err:
            print(f"WARN: direct OPLUS OTA API failed: {redact(str(err))}", file=sys.stderr)

    if not args.skip_archive:
        try:
            arch = discover_from_github_archive(args.archive_repo)
            print(f"GitHub archive discovered {len(arch)} PJZ110 candidates.")
            all_candidates.extend(arch)
        except Exception as err:
            print(f"WARN: GitHub archive query failed: {redact(str(err))}", file=sys.stderr)

    if not all_candidates:
        print("ERROR: All upstream firmware sources returned zero PJZ110 candidates.", file=sys.stderr)
        return 1

    grouped = merge_candidates(all_candidates, pin_version=args.pin_version)
    changes: list[dict] = []

    for gen in sorted(grouped):
        items = grouped[gen]
        top_ver = items[0].version_tuple
        cur_meta = bundled.get(gen)
        cur_tuple = parse_fw_tuple(cur_meta["version"]) if cur_meta and "version" in cur_meta else None
        img_exists = (root / "nvbk" / str(gen) / "oplusstanvbk.img").is_file()

        if (
            cur_tuple is not None
            and img_exists
            and top_ver <= cur_tuple
            and not args.force_extract
            and not args.pin_version
        ):
            print(f"ColorOS {gen}: already current at {cur_meta['version']} (latest upstream: {items[0].version})")
            continue

        extracted = None
        for cand in items:
            if cur_tuple is not None and img_exists and cand.version_tuple < cur_tuple and not args.pin_version:
                break
            try:
                if cand.source.startswith("github-archive:"):
                    img_bytes, sha256, fetched = extract_from_7z_url(cand.url)
                else:
                    img_bytes, sha256, fetched = extract_partition_from_ota_url(cand.url, "oplusstanvbk")
                extracted = (cand, img_bytes, sha256, fetched)
                print(
                    f"ColorOS {gen}: extracted {cand.version} ({len(img_bytes)} bytes, "
                    f"sha256={sha256[:16]}..., fetched={fetched / 1024:.1f} KB, source={cand.source})"
                )
                break
            except Exception as err:
                print(
                    f"WARN: failed extracting ColorOS {gen} {cand.version} from {cand.source}: "
                    f"{redact(str(err))}",
                    file=sys.stderr,
                )

        if extracted is None:
            if cur_tuple is not None and img_exists:
                print(
                    f"WARN: keeping existing ColorOS {gen} ({cur_meta['version']}); "
                    f"newer upstream extraction failed.",
                    file=sys.stderr,
                )
                continue
            print(f"ERROR: failed to obtain any valid image for ColorOS {gen}", file=sys.stderr)
            return 1

        cand, img_bytes, sha256, _ = extracted
        gen_dir = root / "nvbk" / str(gen)
        gen_dir.mkdir(parents=True, exist_ok=True)
        (gen_dir / "oplusstanvbk.img").write_bytes(img_bytes)
        prop_text = (
            f"version={cand.version}\n"
            f"ota_version={cand.ota_version}\n"
            f"size={len(img_bytes)}\n"
            f"sha256={sha256}\n"
            f"source={cand.source}\n"
        )
        write_lf(gen_dir / "firmware.prop", prop_text)

        old_ver = cur_meta["version"] if cur_meta else ""
        old_sha = cur_meta.get("sha256", "") if cur_meta else ""
        bundled[gen] = read_prop_file(gen_dir / "firmware.prop")
        if old_ver != cand.version or old_sha != sha256:
            changes.append(
                {
                    "generation": gen,
                    "old_version": old_ver,
                    "new_version": cand.version,
                    "ota_version": cand.ota_version,
                    "size": len(img_bytes),
                    "sha256": sha256,
                    "source": cand.source,
                }
            )

    if not bundled:
        print("ERROR: no bundled firmware images available after sync.", file=sys.stderr)
        return 1

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    changed_gens = sorted({ch["generation"] for ch in changes})
    raw_targets = (args.target_gens or "").strip().lower()
    if raw_targets == "all":
        target_gens = sorted(bundled.keys())
    elif raw_targets:
        parsed: list[int] = []
        for tok in raw_targets.split(","):
            tok = tok.strip()
            if not tok.isdigit() or int(tok) not in bundled:
                print(
                    f"ERROR: requested target generation '{tok}' is not bundled ({sorted(bundled.keys())})",
                    file=sys.stderr,
                )
                return 1
            parsed.append(int(tok))
        target_gens = sorted(set(parsed))
    else:
        target_gens = changed_gens

    changed = bool(changes)
    should_release = bool(target_gens)
    tags = git_existing_tags(root)

    if should_release:
        release_tag = build_release_tag(bundled, target_gens, now_utc, existing_tags=tags)
        release_title = build_release_title(bundled, target_gens, now_utc)
        next_code = compute_timestamp_version_code(current_code, now_utc)
        summary_label = " / ".join(
            f"ColorOS {g} ({bundled[g]['version']})" for g in target_gens
        )
    else:
        release_tag = ""
        release_title = ""
        next_code = current_code
        summary_label = current_version

    if should_release and not args.no_meta_update:
        for g in target_gens:
            gen_cur_code = max(read_gen_update_code(root, g), current_code)
            gen_code = compute_timestamp_version_code(gen_cur_code, now_utc)
            gen_label = build_gen_display_label(g, bundled[g]["version"], now_utc)
            update_gen_update_json(
                root=root,
                module_id=module_id,
                gen=g,
                fw_version=bundled[g]["version"],
                display_version=gen_label,
                release_tag=release_tag,
                version_code=gen_code,
                repo_slug=args.repo,
            )
            next_code = max(next_code, gen_code)

        all_summary = " / ".join(
            f"ColorOS {g} ({bundled[g]['version']})" for g in sorted(bundled)
        )
        update_module_prop(
            root / "module.prop",
            f"{all_summary} ({now_utc.strftime('%Y-%m-%d')})",
            next_code,
            args.repo,
        )
        prepend_changelog(
            root / "CHANGELOG.md",
            release_title,
            release_tag,
            target_gens,
            changes,
            bundled,
            note=args.release_note,
        )

    report = {
        "changed": changed,
        "should_release": should_release,
        "module_id": module_id,
        "target_gens": target_gens,
        "target_gens_csv": ",".join(str(g) for g in target_gens),
        "display_version": summary_label,
        "release_tag": release_tag,
        "version_code": next_code,
        "release_title": release_title,
        "changes": changes,
        "bundled": {str(g): bundled[g] for g in sorted(bundled)},
    }
    if args.report_json:
        write_lf(Path(args.report_json), json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    if args.notes_out and should_release:
        notes = render_release_notes(
            repo_slug=args.repo,
            module_id=module_id,
            release_tag=release_tag,
            target_gens=target_gens,
            changes=changes,
            bundled=bundled,
        )
        write_lf(Path(args.notes_out), notes)

    print(
        f"Sync summary: changed={changed}, should_release={should_release}, "
        f"target_gens={target_gens}, tag='{release_tag}', versionCode={next_code}"
    )
    return 0


def cmd_finalize_notes(args: argparse.Namespace) -> int:
    report = json.loads(Path(args.report_json).read_text(encoding="utf-8"))
    bundled = {int(k): v for k, v in report["bundled"].items()}
    target_gens = [int(g) for g in report["target_gens"]]
    zip_dir = Path(args.zip_dir)
    zip_infos: dict[int, dict[str, str | int]] = {}
    for g in target_gens:
        zname = build_zip_filename(report["module_id"], g, bundled[g]["version"])
        zpath = zip_dir / zname
        if not zpath.is_file():
            raise FileNotFoundError(f"expected built ZIP not found: {zpath}")
        raw = zpath.read_bytes()
        zip_infos[g] = {
            "name": zname,
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    notes = render_release_notes(
        repo_slug=args.repo,
        module_id=report["module_id"],
        release_tag=report["release_tag"],
        target_gens=target_gens,
        changes=report["changes"],
        bundled=bundled,
        zip_infos=zip_infos,
    )
    write_lf(Path(args.notes_out), notes)
    for g, zi in sorted(zip_infos.items()):
        print(f"Finalized ColorOS {g} ZIP: {zi['name']} ({zi['size']} bytes, sha256={zi['sha256']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync PJZ110 ColorOS oplusstanvbk images.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="Check upstream sources and update bundled images.")
    p_sync.add_argument("--root", default=".", help="Repository root directory")
    p_sync.add_argument("--repo", default="hot-YUser/fix-signal-oneplus13-aosp", help="GitHub owner/repo")
    p_sync.add_argument("--archive-repo", default=ARCHIVE_REPO, help="Fallback archive GitHub repo")
    p_sync.add_argument("--pin-version", default="", help="Pin a specific PJZ110 version (e.g. 17.0.2.300)")
    p_sync.add_argument("--target-gens", default="", help="Empty=changed only, 'all'=all bundled, or comma list e.g. '16,17'")
    p_sync.add_argument("--force-extract", action="store_true", help="Re-extract even if version matches")
    p_sync.add_argument("--no-meta-update", action="store_true", help="Only extract images, skip metadata updates")
    p_sync.add_argument("--release-note", default="", help="Optional note recorded in CHANGELOG")
    p_sync.add_argument("--skip-catalog", action="store_true")
    p_sync.add_argument("--skip-oplus-api", action="store_true")
    p_sync.add_argument("--skip-archive", action="store_true")
    p_sync.add_argument("--report-json", default="", help="Write JSON sync report to this path")
    p_sync.add_argument("--notes-out", default="", help="Write Markdown release notes to this path")
    p_sync.set_defaults(func=cmd_sync)

    p_fin = sub.add_parser("finalize-notes", help="Inject built per-generation ZIP SHA-256s into release notes.")
    p_fin.add_argument("--report-json", required=True)
    p_fin.add_argument("--zip-dir", required=True)
    p_fin.add_argument("--repo", default="hot-YUser/fix-signal-oneplus13-aosp")
    p_fin.add_argument("--notes-out", required=True)
    p_fin.set_defaults(func=cmd_finalize_notes)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
