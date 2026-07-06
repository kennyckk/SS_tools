import os
import subprocess
import tempfile
import wave
import numpy as np
from PIL import Image
import torch
try:
    import moviepy
    from moviepy.editor import VideoFileClip
except ImportError:
    try:
        import moviepy
        from moviepy import VideoFileClip
    except ImportError:
        print("❌ MoviePy import failed in duck_decode_node.")
        VideoFileClip = None
try:
    import folder_paths  # type: ignore
except Exception:
    folder_paths = None

try:
    from .duck_codec import binpng_bytes_to_mp4_bytes, decode_payload_from_image_array
except ImportError:
    from duck_codec import binpng_bytes_to_mp4_bytes, decode_payload_from_image_array

CATEGORY = "SSTool"

def _tensor_to_pil(image: torch.Tensor) -> Image.Image:
    if image.dim() == 4:
        image = image[0]
    arrf = image.detach().cpu().numpy() * 255.0
    arru = np.rint(np.clip(arrf, 0, 255)).astype(np.uint8)
    if arru.ndim == 2:
        arru = np.stack([arru, arru, arru], axis=-1)
        return Image.fromarray(arru, mode="RGB")
    if arru.shape[-1] == 3:
        return Image.fromarray(arru, mode="RGB")
    if arru.shape[-1] == 4:
        return Image.fromarray(arru, mode="RGBA")
    if arru.shape[-1] > 4:
        return Image.fromarray(arru[..., :3], mode="RGB")
    return Image.fromarray(np.repeat(arru[..., :1], 3, axis=-1), mode="RGB")


def _pil_to_tensor(image: Image.Image) -> torch.Tensor:
    arr = np.array(image).astype(np.float32) / 255.0
    return torch.from_numpy(arr)[None, ...]

def _extract_audio_via_ffmpeg_to_array(video_path: str, sample_rate: int) -> np.ndarray | None:
    """用途：当 MoviePy 音频读取失败时，使用 ffmpeg 导出临时 WAV，再稳妥读回 numpy。"""
    temp_wav_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            temp_wav_path = tf.name

        cmd = [
            "ffmpeg",
            "-v", "error",
            "-i", video_path,
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", str(sample_rate),
            "-ac", "2",
            "-y",
            temp_wav_path,
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)

        with wave.open(temp_wav_path, "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_count = wav_file.getnframes()
            raw_audio = wav_file.readframes(frame_count)

        if sample_width != 2 or not raw_audio:
            return None

        audio_np = np.frombuffer(raw_audio, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            audio_np = audio_np.reshape(-1, channels)
        else:
            audio_np = audio_np.reshape(-1, 1)
        return audio_np
    except Exception as e:
        print(f"FFmpeg fallback audio extraction failed: {e}")
        return None
    finally:
        if temp_wav_path and os.path.exists(temp_wav_path):
            try:
                os.unlink(temp_wav_path)
            except Exception:
                pass

class DuckDecodeNode:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),

            },
            "optional": {
                "password": ("STRING", {"default": "", "multiline": False}),

            },
        }

    RETURN_TYPES = ("IMAGE", "AUDIO", "STRING", "INT", "STRING")
    RETURN_NAMES = ("images", "audio", "file_path", "fps", "text_output")
    FUNCTION = "decode"
    CATEGORY = CATEGORY

    def decode(self, image: torch.Tensor, password: str = "",Notes: str = ""):
        pil = _tensor_to_pil(image)
        arr = np.array(pil.convert("RGB")).astype(np.uint8)
        text_output = ""
        raw, ext, _ = decode_payload_from_image_array(arr, password)

        base_dir = folder_paths.get_output_directory() if folder_paths else os.getcwd()
        os.makedirs(base_dir, exist_ok=True)
        name = "duck_recovered"
        out_path = os.path.join(base_dir, name)

        final_path = ""
        final_ext = ext
        if ext.endswith(".binpng"):
            tmp_png = out_path + ".binpng"
            with open(tmp_png, "wb") as f:
                f.write(raw)
            mp4_bytes = binpng_bytes_to_mp4_bytes(tmp_png)
            os.unlink(tmp_png)
            final_path = out_path + ".mp4"
            with open(final_path, "wb") as f:
                f.write(mp4_bytes)
            final_ext = "mp4"
        else:
            final_path = out_path + ("." + ext if not ext.startswith(".") else ext)
            with open(final_path, "wb") as f:
                f.write(raw)
            
            if ext.lower() == "txt":
                try:
                    text_output = raw.decode("utf-8")
                except Exception:
                    # try other encoding or ignore
                    try:
                        text_output = raw.decode("gbk")
                    except Exception:
                        text_output = f"Error decoding text content from {final_path}"

        img_tensor = None
        audio_out = None
        fps_out = 0
        if final_ext.lower() == "png":
            img_tensor = _pil_to_tensor(Image.open(final_path).convert("RGB"))
        elif final_ext.lower() == "mp4":
            clip = VideoFileClip(final_path)
            fps_out = int(round(clip.fps)) if clip.fps else 0
            # 优化：直接使用 reader.nframes 或 duration * fps 计算总帧数，不再依赖 ffprobe
            frame_count = 0
            if hasattr(clip, 'reader') and hasattr(clip.reader, 'nframes') and clip.reader.nframes:
                 frame_count = clip.reader.nframes
            else:
                 # Fallback: 使用 round 避免浮点精度导致的少帧问题
                 frame_count = int(round(clip.duration * max(1, fps_out)))
            
            img_tensor = None
            
            if frame_count > 0:
                try:
                    # 获取第一帧以确定尺寸
                    # 优先使用 iter_frames 获取第一帧，避免 seek
                    first_frame_iter = clip.iter_frames(fps=None)
                    first_frame = next(first_frame_iter)
                    h, w, c = first_frame.shape
                    # 预分配内存：直接申请最终所需空间，避免 List + Stack 的双倍内存峰值
                    img_tensor = torch.zeros((frame_count, h, w, c), dtype=torch.float32)
                except Exception as e:
                    print(f"Error initializing video tensor: {e}")
                    img_tensor = None

            if img_tensor is None:
                img_tensor = torch.zeros((1, 1, 1, 3), dtype=torch.float32)
            else:
                # 使用 iter_frames 顺序读取，比 get_frame(t) 更快更准
                # fps=None 表示输出原始帧
                for i, frame in enumerate(clip.iter_frames(fps=None)):
                    if i >= frame_count:
                        break
                    try:
                        # 直接写入预分配位置，不产生额外的 Tensor 副本
                        # 修复 numpy 不可写警告：先复制一份数据
                        frame_copy = frame.copy()
                        img_tensor[i] = torch.from_numpy(frame_copy).float().div(255.0)
                    except Exception as e:
                        print(f"Frame decode error at index {i}: {e}")
                        continue
            
            if clip.audio is not None:
                try:
                    sr_attr = getattr(clip.audio, "fps", None)
                    sr = int(round(sr_attr)) if sr_attr else 44100

                    audio_np = None
                    audio_errors = []

                    # 主分支策略：
                    # 1. 优先使用 MoviePy 读取音频，兼容 1.x / 2.x 的参数差异。
                    # 2. 如果 MoviePy 失败，仅使用 ffmpeg 导出临时 WAV 作为单一兜底。
                    # 3. 不再恢复旧的 stdout 全量抓取和 iter_chunks 分支，避免 RH 平台假死风险。
                    moviepy_audio_readers = [
                        lambda: clip.audio.to_soundarray(fps=sr, nbytes=4),
                        lambda: clip.audio.to_soundarray(fps=sr),
                        lambda: clip.audio.to_soundarray(),
                    ]

                    for reader in moviepy_audio_readers:
                        try:
                            audio_np = reader()
                            if audio_np is not None:
                                break
                        except TypeError as e:
                            audio_errors.append(f"TypeError: {e}")
                        except Exception as e:
                            audio_errors.append(str(e))

                    if audio_np is None:
                        print("MoviePy 音频读取失败，尝试 ffmpeg 临时 WAV 兜底")
                        if audio_errors:
                            print("MoviePy audio errors:", " | ".join(audio_errors))
                        audio_np = _extract_audio_via_ffmpeg_to_array(final_path, sr)

                    if audio_np is None:
                        print("Audio decoding completely failed, returning silent audio.")
                        if audio_errors:
                            print("MoviePy audio errors:", " | ".join(audio_errors))
                        audio_np = np.zeros((sr, 2), dtype=np.float32)

                    # 归一化处理
                    audio_np = np.asarray(audio_np, dtype=np.float32)
                    max_val = np.max(np.abs(audio_np))
                    if max_val > 0:
                        audio_np = audio_np / max_val

                    if len(audio_np.shape) == 1:
                        audio_np = np.expand_dims(audio_np, axis=1)
                    wf = torch.from_numpy(audio_np.T.astype(np.float32)).unsqueeze(0)
                    audio_out = {"waveform": wf, "sample_rate": sr}
                except Exception as e:
                    audio_out = None
                    print(f"Audio decode error: {e}")
            clip.close()
        else:
            img_tensor = torch.zeros((1, 1, 1, 3), dtype=torch.float32)

        return (img_tensor, audio_out, final_path, fps_out, text_output)


NODE_CLASS_MAPPINGS = {"DuckDecodeNode": DuckDecodeNode}
NODE_DISPLAY_NAME_MAPPINGS = {"DuckDecodeNode": "鸭鸭图 SuperSecureMediaProtectionDec媒体内容保护 解码V1.2.2"}
