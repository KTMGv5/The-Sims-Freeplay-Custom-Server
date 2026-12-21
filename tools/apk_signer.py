#!/usr/bin/env python3
"""Pure-Python 4-byte/16384-byte APK zipalign + APK Signature Scheme v1 (JAR) & v2 signer.

Produces Android 5..15+ installable APKs with:
  - 4-byte alignment for stored entries (e.g. `resources.arsc`)
  - 16384-byte (16 KiB) page alignment for stored uncompressed native `.so` libraries
  - Standard JAR v1 (`META-INF/MANIFEST.MF`, `CERT.SF`, `CERT.RSA` PKCS#7 SHA-256/RSA)
  - Spec-compliant APK Signature Scheme v2 block (`0x7109871a`, RSA-PKCS1-v1.5 SHA-256)
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import shutil
import struct
import zipfile
import zlib
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

_APK_SIG_BLOCK_MAGIC = b"APK Sig Block 42"
_APK_SIG_V2_BLOCK_ID = 0x7109871A
_APK_SIG_PADDING_BLOCK_ID = 0x42726577
_SIG_ALG_RSA_PKCS1_V15_SHA256 = 0x0103
_CHUNK_SIZE = 1024 * 1024  # 1 MiB per v2 spec

_SIG_STRIP_NAMES = {"META-INF/MANIFEST.MF"}
_SIG_STRIP_EXTS = (".SF", ".RSA", ".DSA", ".EC")


def ensure_signing_keypair(certs_dir: Path) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    """Load or generate a persistent RSA-2048 self-signed X.509 Android signing certificate."""
    certs_dir.mkdir(parents=True, exist_ok=True)
    key_path = certs_dir / "android_signing.key"
    cert_path = certs_dir / "android_signing.crt"

    if key_path.is_file() and cert_path.is_file():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        assert isinstance(key, rsa.RSAPrivateKey)
        return key, cert

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "SFP Private Server Android"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SFP Community"),
        ]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650 * 2))
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert


def _wrap_manifest_line(line: str) -> bytes:
    """Wrap a JAR manifest header line to <= 72 UTF-8 bytes per line with CRLF."""
    raw = line.encode("utf-8")
    if len(raw) <= 70:
        return raw + b"\r\n"
    out = bytearray()
    first = True
    while raw:
        limit = 70 if first else 69
        # Don't split multi-byte UTF-8 continuation bytes
        cut = min(len(raw), limit)
        while cut < len(raw) and (raw[cut] & 0xC0) == 0x80:
            cut -= 1
        if cut == 0:
            cut = min(len(raw), limit)
        chunk, raw = raw[:cut], raw[cut:]
        if not first:
            out.extend(b" ")
        out.extend(chunk)
        out.extend(b"\r\n")
        first = False
    return bytes(out)


def _lp32(payload: bytes) -> bytes:
    return struct.pack("<I", len(payload)) + payload


def _is_stripped_sig_entry(name: str) -> bool:
    up = name.upper()
    if up in _SIG_STRIP_NAMES:
        return True
    if up.startswith("META-INF/") and up.endswith(_SIG_STRIP_EXTS):
        return True
    return False


def _desired_alignment(filename: str, compress_type: int) -> int:
    if compress_type != zipfile.ZIP_STORED:
        return 1
    if filename.endswith(".so"):
        return 16384
    return 4


def _build_manifest_and_sf(
    entries_digests: list[tuple[str, str]],
    key: rsa.RSAPrivateKey,
    cert: x509.Certificate,
) -> tuple[bytes, bytes, bytes]:
    manifest_buf = bytearray()
    manifest_buf.extend(_wrap_manifest_line("Manifest-Version: 1.0"))
    manifest_buf.extend(_wrap_manifest_line("Created-By: SFP Private Server Signer"))
    manifest_buf.extend(b"\r\n")

    sections: list[tuple[str, bytes]] = []
    for name, b64_sha256 in entries_digests:
        sec = bytearray()
        sec.extend(_wrap_manifest_line(f"Name: {name}"))
        sec.extend(_wrap_manifest_line(f"SHA-256-Digest: {b64_sha256}"))
        sec.extend(b"\r\n")
        sec_bytes = bytes(sec)
        manifest_buf.extend(sec_bytes)
        sections.append((name, sec_bytes))

    manifest_bytes = bytes(manifest_buf)
    manifest_b64 = base64.b64encode(hashlib.sha256(manifest_bytes).digest()).decode("ascii")

    sf_buf = bytearray()
    sf_buf.extend(_wrap_manifest_line("Signature-Version: 1.0"))
    sf_buf.extend(_wrap_manifest_line("Created-By: SFP Private Server Signer"))
    sf_buf.extend(_wrap_manifest_line(f"SHA-256-Digest-Manifest: {manifest_b64}"))
    sf_buf.extend(_wrap_manifest_line("X-Android-APK-Signed: 2"))
    sf_buf.extend(b"\r\n")
    for name, sec_bytes in sections:
        sec_b64 = base64.b64encode(hashlib.sha256(sec_bytes).digest()).decode("ascii")
        sf_buf.extend(_wrap_manifest_line(f"Name: {name}"))
        sf_buf.extend(_wrap_manifest_line(f"SHA-256-Digest: {sec_b64}"))
        sf_buf.extend(b"\r\n")

    sf_bytes = bytes(sf_buf)
    cert_rsa_bytes = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(sf_bytes)
        .add_signer(cert, key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )
    return manifest_bytes, sf_bytes, cert_rsa_bytes


def _write_zip_entry(
    out_fh,
    cd_records: list[bytes],
    *,
    filename: str,
    raw_bytes: bytes | None = None,
    src_info: zipfile.ZipInfo | None = None,
    compress_type: int = zipfile.ZIP_DEFLATED,
    compressed_payload: bytes | None = None,
    crc32_val: int | None = None,
    uncomp_size: int | None = None,
) -> None:
    """Write one aligned ZIP local header + payload, and append its Central Directory record."""
    if compressed_payload is not None:
        assert crc32_val is not None and uncomp_size is not None
        payload = compressed_payload
        crc = crc32_val & 0xFFFFFFFF
    else:
        assert raw_bytes is not None

        # Keep resources.arsc and existing stored entries uncompressed & aligned cleanly
        if filename == "resources.arsc":
            compress_type = zipfile.ZIP_STORED

        crc = zlib.crc32(raw_bytes) & 0xFFFFFFFF
        uncomp_size = len(raw_bytes)
        if compress_type == zipfile.ZIP_DEFLATED:
            comp_obj = zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS)
            payload = comp_obj.compress(raw_bytes) + comp_obj.flush()
        else:
            compress_type = zipfile.ZIP_STORED
            payload = raw_bytes
    comp_size = len(payload)

    name_bytes = filename.encode("utf-8")
    lf_offset = out_fh.tell()
    align = _desired_alignment(filename, compress_type)
    pad_len = 0
    if align > 1:
        data_start = lf_offset + 30 + len(name_bytes)
        rem = data_start % align
        if rem:
            pad_len = align - rem
    extra = b"\x00" * pad_len

    # Preserve DOS timestamps or use deterministic 2024-01-01 00:00:00
    if src_info is not None:
        dt = src_info.date_time
        dos_time = (dt[3] << 11) | (dt[4] << 5) | (dt[5] // 2)
        dos_date = ((max(1980, dt[0]) - 1980) << 9) | (dt[1] << 5) | dt[2]
        version_made = src_info.create_version
        ext_attr = src_info.external_attr
    else:
        dos_time = 0
        dos_date = ((2024 - 1980) << 9) | (1 << 5) | 1
        version_made = 20
        ext_attr = 0o100644 << 16

    lf_hdr = struct.pack(
        "<IHHHHHIIIHH",
        0x04034B50,
        20,  # version needed
        0x0800,  # UTF-8 flag, NO data descriptor (flag 0x08 cleared)
        compress_type,
        dos_time,
        dos_date,
        crc,
        comp_size,
        uncomp_size,
        len(name_bytes),
        len(extra),
    )
    out_fh.write(lf_hdr)
    out_fh.write(name_bytes)
    out_fh.write(extra)
    out_fh.write(payload)

    cd_hdr = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        version_made,
        20,  # version needed
        0x0800,
        compress_type,
        dos_time,
        dos_date,
        crc,
        comp_size,
        uncomp_size,
        len(name_bytes),
        0,  # extra length in CD
        0,  # comment length
        0,  # disk number start
        0,  # internal attrs
        ext_attr,
        lf_offset,
    )
    cd_records.append(cd_hdr + name_bytes)


def _chunked_sha256_digests_from_streams(
    section1_path: Path,
    section1_len: int,
    cd_bytes: bytes,
    eocd_for_digest: bytes,
) -> bytes:
    chunk_digests = bytearray()
    total_chunks = 0

    def digest_buffer(buf: bytes) -> None:
        nonlocal total_chunks
        pos = 0
        while pos < len(buf):
            chunk = buf[pos : pos + _CHUNK_SIZE]
            h = hashlib.sha256()
            h.update(b"\xa5")
            h.update(struct.pack("<I", len(chunk)))
            h.update(chunk)
            chunk_digests.extend(h.digest())
            total_chunks += 1
            pos += len(chunk)

    with section1_path.open("rb") as fh:
        remaining = section1_len
        while remaining > 0:
            chunk = fh.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            digest_buffer(chunk)
            remaining -= len(chunk)

    digest_buffer(cd_bytes)
    digest_buffer(eocd_for_digest)

    top = hashlib.sha256()
    top.update(b"\x5a")
    top.update(struct.pack("<I", total_chunks))
    top.update(chunk_digests)
    return top.digest()


def _build_v2_signing_block(
    *,
    apk_digest: bytes,
    key: rsa.RSAPrivateKey,
    cert: x509.Certificate,
) -> bytes:
    cert_der = cert.public_bytes(serialization.Encoding.DER)
    spki_der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    digests_seq = _lp32(struct.pack("<I", _SIG_ALG_RSA_PKCS1_V15_SHA256) + _lp32(apk_digest))
    certs_seq = _lp32(cert_der)
    attrs_seq = b""
    signed_data = _lp32(digests_seq) + _lp32(certs_seq) + _lp32(attrs_seq)

    signature = key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    sigs_seq = _lp32(struct.pack("<I", _SIG_ALG_RSA_PKCS1_V15_SHA256) + _lp32(signature))

    signer = _lp32(signed_data) + _lp32(sigs_seq) + _lp32(spki_der)
    v2_scheme_val = _lp32(_lp32(signer))
    v2_pair = struct.pack("<QI", 4 + len(v2_scheme_val), _APK_SIG_V2_BLOCK_ID) + v2_scheme_val

    # Pad total APK Signing Block to a multiple of 4096 bytes using Verity/padding pair
    base_size = 8 + len(v2_pair) + 8 + 16
    rem = base_size % 4096
    pad_pair = b""
    if rem:
        pad_needed = 4096 - rem
        if pad_needed < 12:
            pad_needed += 4096
        pad_val = b"\x00" * (pad_needed - 12)
        pad_pair = struct.pack("<QI", 4 + len(pad_val), _APK_SIG_PADDING_BLOCK_ID) + pad_val

    pairs = v2_pair + pad_pair
    block_size_field = len(pairs) + 8 + 16
    return (
        struct.pack("<Q", block_size_field)
        + pairs
        + struct.pack("<Q", block_size_field)
        + _APK_SIG_BLOCK_MAGIC
    )


def sign_apk_v1_v2(
    input_apk: Path,
    output_apk: Path,
    key: rsa.RSAPrivateKey,
    cert: x509.Certificate,
) -> None:
    """Zipalign (4B / 16KB `.so`) and sign `input_apk` with APK v1 + v2 into `output_apk`."""
    output_apk.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_apk.with_suffix(".apk.tmp")

    entry_digests: list[tuple[str, str]] = []
    cd_records: list[bytes] = []

    with zipfile.ZipFile(input_apk, "r") as src_zf:
        for info in src_zf.infolist():
            if info.is_dir() or _is_stripped_sig_entry(info.filename):
                continue
            with src_zf.open(info, "r") as zf_in:
                raw = zf_in.read()
            b64 = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
            entry_digests.append((info.filename, b64))

    manifest_bytes, sf_bytes, cert_rsa_bytes = _build_manifest_and_sf(entry_digests, key, cert)

    with zipfile.ZipFile(input_apk, "r") as src_zf, input_apk.open("rb") as raw_in, tmp_out.open("wb") as out_fh:
        for meta_name, meta_bytes in (
            ("META-INF/MANIFEST.MF", manifest_bytes),
            ("META-INF/CERT.SF", sf_bytes),
            ("META-INF/CERT.RSA", cert_rsa_bytes),
        ):
            _write_zip_entry(
                out_fh,
                cd_records,
                filename=meta_name,
                raw_bytes=meta_bytes,
                compress_type=zipfile.ZIP_DEFLATED,
            )

        for info in src_zf.infolist():
            if info.is_dir() or _is_stripped_sig_entry(info.filename):
                continue
            copied = False
            if (
                info.compress_type == zipfile.ZIP_DEFLATED
                and info.filename != "resources.arsc"
                and (info.flag_bits & 0x01) == 0
                and info.compress_size > 0
            ):
                try:
                    raw_in.seek(info.header_offset)
                    lfh = raw_in.read(30)
                    if len(lfh) == 30 and lfh[:4] == b"PK\x03\x04":
                        fn_len, ex_len = struct.unpack_from("<HH", lfh, 26)
                        raw_in.seek(info.header_offset + 30 + fn_len + ex_len)
                        raw_comp = raw_in.read(info.compress_size)
                        if len(raw_comp) == info.compress_size:
                            raw = zlib.decompress(raw_comp, -zlib.MAX_WBITS)
                            if len(raw) == info.file_size and (zlib.crc32(raw) & 0xFFFFFFFF) == info.CRC:
                                _write_zip_entry(
                                    out_fh,
                                    cd_records,
                                    filename=info.filename,
                                    src_info=info,
                                    compress_type=zipfile.ZIP_DEFLATED,
                                    compressed_payload=raw_comp,
                                    crc32_val=info.CRC,
                                    uncomp_size=info.file_size,
                                )
                                copied = True
                except (zlib.error, OSError, struct.error):
                    copied = False

            if not copied:
                with src_zf.open(info, "r") as zf_in:
                    raw = zf_in.read()
                _write_zip_entry(
                    out_fh,
                    cd_records,
                    filename=info.filename,
                    raw_bytes=raw,
                    src_info=info,
                    compress_type=info.compress_type,
                )

    section1_len = tmp_out.stat().st_size
    cd_bytes = b"".join(cd_records)
    num_entries = len(cd_records)

    eocd_for_digest = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        num_entries,
        num_entries,
        len(cd_bytes),
        section1_len,
        0,
    )

    apk_digest = _chunked_sha256_digests_from_streams(
        tmp_out,
        section1_len,
        cd_bytes,
        eocd_for_digest,
    )
    sig_block = _build_v2_signing_block(apk_digest=apk_digest, key=key, cert=cert)

    final_cd_offset = section1_len + len(sig_block)
    final_eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        num_entries,
        num_entries,
        len(cd_bytes),
        final_cd_offset,
        0,
    )

    with tmp_out.open("ab") as out_fh:
        out_fh.write(sig_block)
        out_fh.write(cd_bytes)
        out_fh.write(final_eocd)

    shutil.move(str(tmp_out), str(output_apk))


def verify_apk_v2_signature(apk_path: Path) -> bool:
    """Verify APK Signature Scheme v2 integrity digest and RSA-SHA256 signature on `apk_path`."""
    data_size = apk_path.stat().st_size
    if data_size < 64:
        return False

    with apk_path.open("rb") as fh:
        tail_read = min(data_size, 65536 + 22)
        fh.seek(data_size - tail_read)
        tail = fh.read(tail_read)
        eocd_rel = tail.rfind(b"\x50\x4b\x05\x06")
        if eocd_rel < 0:
            return False
        eocd_off = (data_size - tail_read) + eocd_rel
        eocd = tail[eocd_rel : eocd_rel + 22]
        if len(eocd) != 22:
            return False
        _sig, _d0, _d1, _c1, _c2, cd_size, cd_offset, comment_len = struct.unpack("<IHHHHIIH", eocd)
        if comment_len != len(tail) - eocd_rel - 22:
            return False
        eocd = tail[eocd_rel : eocd_rel + 22 + comment_len]
        if cd_offset + cd_size != eocd_off:
            return False

        # Footer directly before Central Directory: u64 size_of_block + "APK Sig Block 42"
        if cd_offset < 32:
            return False
        fh.seek(cd_offset - 24)
        footer_size, magic = struct.unpack("<Q16s", fh.read(24))
        if magic != _APK_SIG_BLOCK_MAGIC or footer_size < 24:
            return False
        sig_block_start = cd_offset - footer_size - 8
        if sig_block_start < 0:
            return False
        fh.seek(sig_block_start)
        header_size = struct.unpack("<Q", fh.read(8))[0]
        if header_size != footer_size:
            return False
        pairs_raw = fh.read(footer_size - 24)
        if len(pairs_raw) != footer_size - 24:
            return False

        fh.seek(cd_offset)
        cd_bytes = fh.read(cd_size)
        if len(cd_bytes) != cd_size:
            return False

    eocd_for_digest = bytearray(eocd)
    struct.pack_into("<I", eocd_for_digest, 16, sig_block_start)

    expected_digest = _chunked_sha256_digests_from_streams(
        apk_path,
        sig_block_start,
        cd_bytes,
        bytes(eocd_for_digest),
    )

    pos = 0
    v2_val = None
    while pos + 12 <= len(pairs_raw):
        plen, pid = struct.unpack_from("<QI", pairs_raw, pos)
        if plen < 4 or pos + 8 + plen > len(pairs_raw):
            return False
        val = pairs_raw[pos + 12 : pos + 8 + plen]
        if pid == _APK_SIG_V2_BLOCK_ID:
            v2_val = val
        pos += 8 + plen
    if pos != len(pairs_raw) or not v2_val or len(v2_val) < 8:
        return False

    def read_lp32(buf: bytes, off: int) -> tuple[bytes, int]:
        if off < 0 or off + 4 > len(buf):
            raise ValueError("Truncated length-prefixed APK v2 field")
        ln = struct.unpack_from("<I", buf, off)[0]
        end = off + 4 + ln
        if end > len(buf):
            raise ValueError("APK v2 field exceeds buffer bounds")
        return buf[off + 4 : end], end

    try:
        signers_seq, _ = read_lp32(v2_val, 0)
        if not signers_seq:
            return False
        signer, _ = read_lp32(signers_seq, 0)
        signed_data, p = read_lp32(signer, 0)
        sigs_seq, p = read_lp32(signer, p)
        spki_der, p = read_lp32(signer, p)
        if p != len(signer):
            return False

        digests_seq, sp = read_lp32(signed_data, 0)
        certs_seq, sp = read_lp32(signed_data, sp)
        attrs_seq, sp = read_lp32(signed_data, sp)
        if sp != len(signed_data):
            return False

        cert_der, _ = read_lp32(certs_seq, 0)
        cert = x509.load_der_x509_certificate(cert_der)
        cert_spki = cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        if cert_spki != spki_der:
            return False

        digest_elem, _ = read_lp32(digests_seq, 0)
        if len(digest_elem) < 8:
            return False
        alg_id = struct.unpack_from("<I", digest_elem, 0)[0]
        digest_bytes, _ = read_lp32(digest_elem, 4)
        if alg_id != _SIG_ALG_RSA_PKCS1_V15_SHA256 or digest_bytes != expected_digest:
            return False

        sig_entry, _ = read_lp32(sigs_seq, 0)
        if len(sig_entry) < 8:
            return False
        sig_alg = struct.unpack_from("<I", sig_entry, 0)[0]
        sig_bytes, _ = read_lp32(sig_entry, 4)
        if sig_alg != _SIG_ALG_RSA_PKCS1_V15_SHA256:
            return False

        pub = serialization.load_der_public_key(spki_der)
        if not isinstance(pub, rsa.RSAPublicKey):
            return False
        pub.verify(sig_bytes, signed_data, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, struct.error, ValueError):
        return False
    return True
