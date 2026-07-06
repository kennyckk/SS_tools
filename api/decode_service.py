"""Decode duck PNG bytes into recovered payload metadata and content."""

from __future__ import annotations

import io
import logging
import os
import tempfile
from dataclasses import dataclass
from typing import Literal

import numpy as np
from PIL import Image, UnidentifiedImageError

from duck_codec import binpng_bytes_to_mp4_bytes, decode_payload_from_image_array

logger = logging.getLogger(__name__)

try:
    import moviepy  # noqa: F401
    from moviepy.editor import VideoFileClip
except ImportError:
    try:
        import moviepy  # noqa: F401
        from moviepy import VideoFileClip
    except ImportError:
        logger.warning("MoviePy unavailable; mp4 fps probing disabled")
        VideoFileClip = None  # type: ignore[misc, assignment]

ContentType = Literal[
    "image/png",
    "video/mp4",
    "text/plain",
    "application/octet-stream",
]


@dataclass
class DecodeResult:
    content_type: ContentType
    original_ext: str
    password_protected: bool
    data: bytes
    text: str | None
    fps: int | None


def _probe_mp4_fps(mp4_bytes: bytes) -> int | None:
    if VideoFileClip is None:
        return None

    mp4_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as temp_file:
            mp4_path = temp_file.name
            temp_file.write(mp4_bytes)

        clip = VideoFileClip(mp4_path)
        try:
            if clip.fps:
                return int(round(clip.fps))
        finally:
            clip.close()
    except Exception as exc:
        logger.debug("FPS probe failed: %s", exc)
    finally:
        if mp4_path and os.path.exists(mp4_path):
            try:
                os.unlink(mp4_path)
            except OSError as exc:
                logger.debug("Failed to remove temp mp4 during fps probe: %s", exc)

    return None


def _decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


def decode_duck_image(image_bytes: bytes, password: str = "") -> DecodeResult:
    """Decode embedded payload from duck PNG bytes."""
    try:
        with io.BytesIO(image_bytes) as buffer:
            image = Image.open(buffer)
            array = np.array(image.convert("RGB")).astype(np.uint8)
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Invalid or unsupported image file.") from exc

    raw, ext, password_protected = decode_payload_from_image_array(array, password)
    ext_lower = ext.lower()

    if ext.endswith(".binpng"):
        binpng_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".binpng", delete=False) as temp_file:
                binpng_path = temp_file.name
                temp_file.write(raw)

            mp4_bytes = binpng_bytes_to_mp4_bytes(binpng_path)
            fps = _probe_mp4_fps(mp4_bytes)
            return DecodeResult(
                content_type="video/mp4",
                original_ext="mp4",
                password_protected=password_protected,
                data=mp4_bytes,
                text=None,
                fps=fps,
            )
        finally:
            if binpng_path and os.path.exists(binpng_path):
                try:
                    os.unlink(binpng_path)
                except OSError as exc:
                    logger.debug("Failed to remove temp binpng: %s", exc)

    if ext_lower == "txt":
        return DecodeResult(
            content_type="text/plain",
            original_ext="txt",
            password_protected=password_protected,
            data=raw,
            text=_decode_text(raw),
            fps=None,
        )

    if ext_lower == "png":
        return DecodeResult(
            content_type="image/png",
            original_ext="png",
            password_protected=password_protected,
            data=raw,
            text=None,
            fps=None,
        )

    if ext_lower == "mp4":
        fps = _probe_mp4_fps(raw)
        return DecodeResult(
            content_type="video/mp4",
            original_ext="mp4",
            password_protected=password_protected,
            data=raw,
            text=None,
            fps=fps,
        )

    original_ext = ext[1:] if ext.startswith(".") else ext
    return DecodeResult(
        content_type="application/octet-stream",
        original_ext=original_ext,
        password_protected=password_protected,
        data=raw,
        text=None,
        fps=None,
    )
