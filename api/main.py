"""FastAPI decode service for duck-image steganography payloads."""

from __future__ import annotations

import logging

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, HttpUrl

from .decode_service import DecodeResult, decode_duck_image

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Duck Decode API",
    version="1.0.0",
    description=(
        "Decode payloads embedded in duck PNG images. "
        "Downloads the image from a client-supplied URL and returns the recovered "
        "content as binary streams or JSON for text payloads."
    ),
    openapi_tags=[
        {"name": "decode", "description": "Extract hidden payloads from duck images"},
        {"name": "health", "description": "Service liveness checks"},
    ],
)


class ErrorResponse(BaseModel):
    detail: str
    code: str

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"detail": "Wrong password. 密码错误", "code": "DECODE_FAILED"},
            ]
        }
    )


class DecodeRequest(BaseModel):
    url: HttpUrl
    password: str = ""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "url": "https://example.com/duck_payload.png",
                    "password": "",
                }
            ]
        }
    )


class TextMetadata(BaseModel):
    content_type: str
    original_ext: str
    password_protected: bool
    fps: int | None = None


class TextDecodeResponse(BaseModel):
    text: str
    metadata: TextMetadata

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "text": "Hello from the duck payload.",
                    "metadata": {
                        "content_type": "text/plain",
                        "original_ext": "txt",
                        "password_protected": False,
                    },
                }
            ]
        }
    )


class HealthResponse(BaseModel):
    status: str = "ok"


def _duck_headers(result: DecodeResult) -> dict[str, str]:
    headers = {
        "X-Duck-Content-Type": result.content_type,
        "X-Duck-Original-Ext": result.original_ext,
        "X-Duck-Password-Protected": "true" if result.password_protected else "false",
    }
    if result.fps is not None:
        headers["X-Duck-Fps"] = str(result.fps)
    return headers


def _error_response(status_code: int, detail: str, code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(detail=detail, code=code).model_dump(),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    detail = "; ".join(
        f"{'.'.join(str(part) for part in error.get('loc', ()))}: {error.get('msg', 'invalid')}"
        for error in exc.errors()
    )
    return _error_response(422, detail or "Validation failed", "VALIDATION_ERROR")


async def _download_image(url: str) -> bytes:
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=60.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.content
    except httpx.HTTPError as exc:
        logger.warning("Failed to download duck image from %s: %s", url, exc)
        raise HTTPException(
            status_code=502,
            detail=f"Failed to download image: {exc}",
        ) from exc


def _binary_response(result: DecodeResult) -> Response:
    filename = f"recovered.{result.original_ext}"
    headers = _duck_headers(result)
    headers["Content-Disposition"] = f'inline; filename="{filename}"'
    return Response(
        content=result.data,
        media_type=result.content_type,
        headers=headers,
    )


def _text_response(result: DecodeResult) -> JSONResponse:
    metadata = TextMetadata(
        content_type=result.content_type,
        original_ext=result.original_ext,
        password_protected=result.password_protected,
        fps=result.fps,
    )
    payload = TextDecodeResponse(text=result.text or "", metadata=metadata)
    return JSONResponse(
        content=payload.model_dump(exclude_none=True),
        headers=_duck_headers(result),
    )


@app.get(
    "/health",
    tags=["health"],
    response_model=HealthResponse,
    responses={
        200: {"description": "Service is healthy", "model": HealthResponse},
    },
)
async def health() -> HealthResponse:
    return HealthResponse()


@app.post(
    "/v1/decode",
    tags=["decode"],
    response_model=None,
    responses={
        200: {
            "description": (
                "Payload recovered successfully. Response body is binary for "
                "image/png, video/mp4, and application/octet-stream payloads, "
                "or JSON for text/plain."
            ),
            "content": {
                "image/png": {
                    "schema": {"type": "string", "format": "binary"},
                },
                "video/mp4": {
                    "schema": {"type": "string", "format": "binary"},
                },
                "application/json": {
                    "schema": TextDecodeResponse.model_json_schema(),
                },
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"},
                },
            },
            "headers": {
                "X-Duck-Content-Type": {
                    "description": "Logical recovered content type",
                    "schema": {"type": "string"},
                },
                "X-Duck-Original-Ext": {
                    "description": "Original extension from embedded header",
                    "schema": {"type": "string"},
                },
                "X-Duck-Password-Protected": {
                    "description": "Whether the payload was password-protected",
                    "schema": {"type": "string", "enum": ["true", "false"]},
                },
                "X-Duck-Fps": {
                    "description": "Video frame rate when known (mp4 only)",
                    "schema": {"type": "integer"},
                },
            },
        },
        400: {"description": "Decode failed", "model": ErrorResponse},
        422: {"description": "Request validation failed", "model": ErrorResponse},
        502: {"description": "Image download failed", "model": ErrorResponse},
    },
)
async def decode(request_body: DecodeRequest):
    image_bytes = await _download_image(str(request_body.url))

    try:
        result = decode_duck_image(image_bytes, request_body.password)
    except (ValueError, RuntimeError) as exc:
        logger.info("Decode failed: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result.content_type == "text/plain":
        return _text_response(result)

    return _binary_response(result)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    code = "DECODE_FAILED"
    if exc.status_code == 502:
        code = "DOWNLOAD_FAILED"
    elif exc.status_code == 422:
        code = "VALIDATION_ERROR"

    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return _error_response(exc.status_code, detail, code)
