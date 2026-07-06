# AGENTS.md — Super-SecureMediaProtection (SS_tools)

Reference for AI agents working in this repository.

## Project purpose

**Super-SecureMediaProtection** (duck-image steganography) hides arbitrary payloads inside cartoon “duck” PNG images.

Capabilities:

- **Encode**: embed images, videos, or text into a duck PNG (optional password, title, LSB compression level).
- **Decode**: extract the original payload from a duck PNG.

Delivery surfaces:

| Surface | Role |
|---------|------|
| **ComfyUI custom nodes** | Workflow integration (`duck_encode_node`, `duck_decode_node`). |
| **HTTP decode API** (`api/`) | Download a duck image by URL and return recovered png / mp4 / txt / raw bytes. |
| **Standalone binaries** | `duck_encoder.exe`, `duck_decoder.exe`, macOS CLI tools (out of scope for API work). |

This is a non-profit educational / privacy tool. Do not use it for unlawful purposes.

---

## Architecture map

```
duck_payload_exporter.py   ← encode core (LSB embed, header, duck canvas)
duck_encode_node.py        ← ComfyUI encode node (torch, moviepy, folder_paths)
duck_decode_node.py        ← ComfyUI decode node (torch, moviepy, folder_paths)
duck_codec.py              ← shared pure decode helpers (no torch / ComfyUI)
api/
  decode_service.py        ← bytes-in → DecodeResult (bytes + metadata, no torch)
  main.py                  ← FastAPI: POST /v1/decode, GET /health
__init__.py                ← ComfyUI node registration
```

### Module responsibilities

**`duck_payload_exporter.py`**

- Builds the duck canvas (`_build_duck_image`), optional title overlay.
- Builds file header (`_build_file_header`): optional password XOR, extension, payload length.
- Embeds header + payload via LSB (`_embed_payload_lsb`).
- Public entry: `export_duck_payload(raw_bytes, password, ext, compress, title, ...)`.
- Video path helper: `_bytes_to_binary_image` — packs raw bytes into a lossless RGB PNG (512 px width) without recompression.

**`duck_encode_node.py` (`DuckHideNode`)**

- Accepts ComfyUI `IMAGE`, optional `AUDIO`, optional `text_input`.
- Single image → `ext=png`; multi-frame + `combine_video` → moviepy MP4 → `ext=mp4.binpng`; text → `ext=txt`.
- Delegates duck PNG creation to `export_duck_payload`.

**`duck_decode_node.py` (`DuckDecodeNode`)**

- ComfyUI-oriented: reads `torch.Tensor` IMAGE, writes recovered file to `folder_paths` output dir.
- Uses shared functions from `duck_codec.py` for LSB extract + header parse.
- For `mp4`: additionally loads frames into IMAGE tensor and audio into ComfyUI AUDIO dict (API does **not** do this).

**`duck_codec.py`**

- Pure Python + numpy + PIL only.
- Shared constants and functions: `WATERMARK_SKIP_*`, `_extract_payload_with_k`, `_generate_key_stream`, `_parse_header`, `binpng_bytes_to_mp4_bytes`.
- Imported by `duck_decode_node.py` and `api/decode_service.py`.

**`api/decode_service.py`**

- `decode_duck_image(image_bytes, password="")` → `DecodeResult`.
- Stops at recovered file bytes / text; no torch, no ComfyUI paths.

**`api/main.py`**

- FastAPI app: downloads duck PNG from client-supplied URL, calls `decode_service`, returns hybrid HTTP response.

---

## Payload format

### LSB steganography

- **Encode**: LSB bit width chosen by `compress` — `2`, `6`, or `8` bits per RGB channel (mapped in `export_duck_payload`: `>=8 → 8`, `>=6 → 6`, else `2`).
- **Decode**: auto-detect by trying `k ∈ (2, 6, 8)` until extract + header parse succeeds.

### Bit stream layout (inside image pixels)

1. **32-bit big-endian length** of the file header (in bits, packed as bytes).
2. **File header** (see below), embedded in the usable pixel region.

### Watermark skip region

Top-left rectangle excluded from LSB payload capacity:

- **Width**: 40% of image width (`WATERMARK_SKIP_W_RATIO = 0.40`)
- **Height**: 8% of image height (`WATERMARK_SKIP_H_RATIO = 0.08`)

On encode, original pixels in that region are preserved (mirrored from adjacent area) so the duck title/watermark area stays visually stable.

### File header (after LSB extraction)

| Field | Size | Notes |
|-------|------|-------|
| `has_pwd` | 1 byte | `0` = plain, `1` = password protected |
| `pwd_hash` | 32 bytes | SHA256(`password + salt.hex()`) — only if `has_pwd` |
| `salt` | 16 bytes | random — only if `has_pwd` |
| `ext_len` | 1 byte | length of extension string |
| `ext` | variable | UTF-8 extension, e.g. `png`, `mp4.binpng`, `txt` |
| `data_len` | 4 bytes BE | payload length |
| `data` | `data_len` | ciphertext (XOR) or plaintext |

### Optional password protection

- **Algorithm**: stream XOR.
- **Key stream**: repeated SHA256 digests of `(password + salt.hex()) + str(counter)` until `data_len` bytes.
- **Verification**: SHA256(`password + salt.hex()`) must match stored `pwd_hash` before XOR decrypt.
- Empty password on encode → no encryption; decode with protected payload and empty password raises `Password required`.

---

## Decode outputs by extension

After header parse, behavior branches on `ext`:

| `ext` | Output | Notes |
|-------|--------|-------|
| `png` | PNG file bytes | ComfyUI node also loads as IMAGE tensor |
| `mp4.binpng` (or `*.binpng`) | MP4 file bytes | Intermediate step: raw bytes are a PNG whose RGB pixels encode the MP4 |
| `txt` | UTF-8 text (fallback GBK in ComfyUI node) | API returns JSON body for txt |
| other | Raw bytes | `application/octet-stream`; extension taken from header |

### `binpng_bytes_to_mp4_bytes`

Used when `ext` ends with `.binpng` (video encode path):

1. Treat recovered bytes as a PNG file.
2. Open with PIL, convert to RGB.
3. Flatten pixel array to a byte stream (`flat.tobytes()`).
4. Strip trailing `\x00` null padding.
5. Result is the original MP4 (or other binary) bytes.

Encode side: `_bytes_to_binary_image` in `duck_payload_exporter.py` reverses this — packs arbitrary bytes into RGB pixels (512 px wide, zero-padded rows).

---

## Dependencies

### ComfyUI nodes

Install from repo root inside `ComfyUI/custom_nodes/SS_tools`:

```bash
pip install -r requirements.txt
```

Key packages (`requirements.txt`):

- `moviepy==2.2.1`
- `numpy==1.26.4` (**must stay `<=1.26.4`** — README warns newer numpy breaks compatibility)
- `pillow`, `opencv-python`, `soundfile`, `imageio-ffmpeg`, `qrcode`, `pycryptodome`

### HTTP decode API (Docker)

**`pyproject.toml` is canonical** for the API container (managed with **uv** only).

ComfyUI `requirements.txt` remains for node installs; API adds FastAPI stack (`fastapi`, `uvicorn`, `httpx`, etc.) via `pyproject.toml`.

### System tools

- **ffmpeg** must be on `PATH` for ComfyUI video encode/decode and for the API Docker image.
- ComfyUI nodes also require **torch** (provided by ComfyUI, not listed in `requirements.txt`).

---

## ComfyUI vs API boundaries

| Concern | ComfyUI nodes | HTTP API |
|---------|---------------|----------|
| Image I/O | `torch.Tensor` ↔ PIL | `bytes` / PIL only |
| Output dir | `folder_paths.get_output_directory()` | none (in-memory response) |
| MP4 decode | Frame tensors + AUDIO dict + fps | MP4 bytes + optional fps metadata |
| Dependencies | torch, moviepy, folder_paths | `duck_codec` + decode_service only |
| Encode | supported via nodes | **not implemented** (decode-only API) |

When changing decode logic, update **`duck_codec.py`** first, then verify both `duck_decode_node.py` and `api/decode_service.py`.

---

## API contract (implemented design)

### `POST /v1/decode`

**Request body** (JSON):

```json
{
  "url": "https://example.com/duck_payload.png",
  "password": ""
}
```

- `url` — HTTP(S) URL of a duck PNG to download and decode.
- `password` — required when payload was password-protected at encode time.

**Flow**: `httpx` GET `url` → `decode_service.decode_duck_image(bytes, password)` → HTTP response.

### Hybrid responses

| Payload type | Response body | `Content-Type` |
|--------------|---------------|----------------|
| png | raw binary stream | `image/png` |
| mp4 | raw binary stream | `video/mp4` |
| txt | JSON `{ "text": "...", "metadata": { ... } }` | `application/json` |
| other | raw binary stream | `application/octet-stream` |

Binary responses should include `Content-Disposition: inline; filename="recovered.{ext}"`.

### Metadata headers (all successful responses)

| Header | Description |
|--------|-------------|
| `X-Duck-Content-Type` | Logical type, e.g. `image/png`, `video/mp4`, `text/plain` |
| `X-Duck-Original-Ext` | Extension from embedded header (`png`, `mp4`, `txt`, …) |
| `X-Duck-Password-Protected` | `true` or `false` |
| `X-Duck-Fps` | Present for mp4 when fps is known; omitted otherwise |

### Other endpoints

- **`GET /health`** — liveness probe (`200 OK`).
- **`GET /docs`**, **`GET /redoc`** — OpenAPI UI.

### Error codes

| Status | When |
|--------|------|
| `400` | Wrong password, corrupt duck image, invalid payload |
| `422` | Request validation failure |
| `502` | URL download failure |

### Security model

**No authentication. No SSRF restrictions.**

The service will fetch any URL the client supplies. Deploy only on **trusted networks** (private VPC, localhost, or behind your own gateway). Document this for operators; do not expose publicly without adding your own auth and URL policy.

---

## Docker

API container conventions:

- **Base image**: `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`
- **Package manager**: **uv only** — `uv sync`, `uv run`; no `pip install` in Dockerfile
- **System packages**: `ffmpeg` installed via `apt-get`
- **Lockfile**: `uv.lock` + `pyproject.toml` copied before `uv sync` for layer caching
- **Expose**: port `8000`
- **CMD**: `uv run uvicorn api.main:app --host 0.0.0.0 --port 8000`

Use `.dockerignore` to exclude `.git`, `__pycache__`, large binaries, and ComfyUI-only assets where appropriate.

---

## ComfyUI deployment (quick reference)

```bash
cd ComfyUI/custom_nodes/
git clone <this-repo> SS_tools
cd SS_tools
pip install -r requirements.txt
# confirm moviepy>=2.0 and numpy<=1.26.4
```

Registered nodes (`__init__.py`):

- `DuckHideNode` — encode
- `DuckDecodeNode` — decode
- `DuckQREncoderNode` — optional QR node (if `duck_qr_encoder_node.py` present)

**Important**: re-saving duck PNGs in image editors can truncate trailing steganographic data. Always keep original duck files intact.

---

## Changelog

### Repository hygiene

- Added `.gitignore` — Python/uv caches (`.venv`, `__pycache__`), IDE/OS junk, secrets (`.env`), local test outputs, and standalone release binaries.

### API + Docker (implemented)

- Added `AGENTS.md` — agent-oriented project reference.
- Created `duck_codec.py` — shared pure decode helpers (numpy + PIL).
- Created `pyproject.toml` and `uv.lock` — uv-managed API dependencies (FastAPI, httpx, ffmpeg stack; no torch).
- Created `Dockerfile` and `.dockerignore` — Astral uv base image, ffmpeg, `uv sync --frozen --no-dev`, port 8000.
- Added `api/decode_service.py` — `decode_duck_image(bytes, password)` → `DecodeResult` (PIL + `duck_codec`, optional MoviePy fps probe).
- Added `api/main.py` — FastAPI app with `POST /v1/decode` and `GET /health`.
- Decode-only HTTP API: `POST /v1/decode` with hybrid binary/JSON responses and metadata headers.
- ComfyUI nodes unchanged in behavior; shared decode logic extracted to `duck_codec.py`.
- Fixed decode error handling: password errors no longer masked by LSB k retry; invalid image bytes and `RuntimeError` decode failures return 400 instead of 500.
