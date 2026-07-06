"""Pure duck-image payload decode utilities (no torch / ComfyUI dependencies)."""

from __future__ import annotations

import hashlib
import logging
import struct
from typing import Tuple

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

WATERMARK_SKIP_W_RATIO = 0.40
WATERMARK_SKIP_H_RATIO = 0.08

__all__ = [
    "WATERMARK_SKIP_H_RATIO",
    "WATERMARK_SKIP_W_RATIO",
    "binpng_bytes_to_mp4_bytes",
    "decode_payload_from_image_array",
]


def _extract_payload_with_k(arr: np.ndarray, k: int) -> bytes:
    h, w, c = arr.shape
    skip_w = int(w * WATERMARK_SKIP_W_RATIO)
    skip_h = int(h * WATERMARK_SKIP_H_RATIO)
    mask2d = np.ones((h, w), dtype=bool)
    if skip_w > 0 and skip_h > 0:
        mask2d[:skip_h, :skip_w] = False
    mask3d = np.repeat(mask2d[:, :, None], c, axis=2)
    flat = arr.reshape(-1)
    idxs = np.flatnonzero(mask3d.reshape(-1))
    vals = (flat[idxs] & ((1 << k) - 1)).astype(np.uint8)
    ub = np.unpackbits(vals, bitorder="big").reshape(-1, 8)[:, -k:]
    bits = ub.reshape(-1)
    if len(bits) < 32:
        raise ValueError("Insufficient image data. 图像数据不足")
    len_bits = bits[:32]
    length_bytes = np.packbits(len_bits, bitorder="big").tobytes()
    header_len = struct.unpack(">I", length_bytes)[0]
    total_bits = 32 + header_len * 8
    if header_len <= 0 or total_bits > len(bits):
        raise ValueError("Payload length invalid. 载荷长度异常")
    payload_bits = bits[32 : 32 + header_len * 8]
    return np.packbits(payload_bits, bitorder="big").tobytes()


def _generate_key_stream(password: str, salt: bytes, length: int) -> bytes:
    key_material = (password + salt.hex()).encode("utf-8")
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(key_material + str(counter).encode("utf-8")).digest())
        counter += 1
    return bytes(out[:length])


def _parse_header(header: bytes, password: str) -> Tuple[bytes, str]:
    idx = 0
    if len(header) < 1:
        raise ValueError("Header corrupted. 文件头损坏")
    has_pwd = header[0] == 1
    idx += 1
    pwd_hash = b""
    salt = b""
    if has_pwd:
        if len(header) < idx + 32 + 16:
            raise ValueError("Header corrupted. 文件头损坏")
        pwd_hash = header[idx : idx + 32]
        idx += 32
        salt = header[idx : idx + 16]
        idx += 16
    if len(header) < idx + 1:
        raise ValueError("Header corrupted. 文件头损坏")
    ext_len = header[idx]
    idx += 1
    if len(header) < idx + ext_len + 4:
        raise ValueError("Header corrupted. 文件头损坏")
    ext = header[idx : idx + ext_len].decode("utf-8", errors="ignore")
    idx += ext_len
    data_len = struct.unpack(">I", header[idx : idx + 4])[0]
    idx += 4
    data = header[idx:]
    if len(data) != data_len:
        raise ValueError("Data length mismatch. 数据长度不匹配")
    if not has_pwd:
        return data, ext
    if not password:
        raise ValueError("Password required. 需要密码")
    check_hash = hashlib.sha256((password + salt.hex()).encode("utf-8")).digest()
    if check_hash != pwd_hash:
        raise ValueError("Wrong password. 密码错误")
    ks = _generate_key_stream(password, salt, len(data))
    plain = bytes(a ^ b for a, b in zip(data, ks))
    return plain, ext


def decode_payload_from_image_array(
    arr: np.ndarray,
    password: str = "",
) -> Tuple[bytes, str, bool]:
    """Extract embedded payload from a duck image array.

    Tries LSB bit depths k in (2, 6, 8). Returns raw payload bytes, file extension,
    and whether the payload is password-protected. Does not convert .binpng to mp4.
    """
    last_err: Exception | None = None
    for k in (2, 6, 8):
        try:
            header = _extract_payload_with_k(arr, k)
            password_protected = len(header) >= 1 and header[0] == 1
            raw, ext = _parse_header(header, password)
            return raw, ext, password_protected
        except ValueError as e:
            msg = str(e)
            if "Password required" in msg or "Wrong password" in msg:
                raise
            last_err = e
            logger.debug("Payload decode failed for k=%s: %s", k, e)
            continue
        except Exception as e:
            last_err = e
            logger.debug("Payload decode failed for k=%s: %s", k, e)
            continue
    raise last_err or RuntimeError("解析失败")


def binpng_bytes_to_mp4_bytes(p: str) -> bytes:
    img = Image.open(p).convert("RGB")
    arr = np.array(img).astype(np.uint8)
    flat = arr.reshape(-1, 3).reshape(-1)
    return flat.tobytes().rstrip(b"\x00")
