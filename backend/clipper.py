import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter
from moviepy import ColorClip, CompositeVideoClip, TextClip
from moviepy.video.io.VideoFileClip import VideoFileClip

from backend.utils import ProcessingError, ensure_directories, get_logger


logger = get_logger(__name__)
StatusCallback = Optional[Callable[[str, str, Optional[float]], None]]

CAPTION_COLORS = {
    "white": "#FFFFFF",
    "yellow": "#FFF34D",
    "cyan": "#67E8F9",
    "lime": "#BEF264",
    "pink": "#FDA4AF",
    "orange": "#FDBA74",
}

CAPTION_STYLE_PRESETS = {
    "bold": {"font_size": 62, "stroke_width": 4, "stroke_color": "black"},
    "minimal": {"font_size": 46, "stroke_width": 2, "stroke_color": "black"},
    "meme": {"font_size": 70, "stroke_width": 5, "stroke_color": "black"},
    "podcast": {"font_size": 82, "stroke_width": 5, "stroke_color": "black"},
}

CAPTION_SIZE_SCALE = {
    "small": 0.78,
    "medium": 1.0,
    "large": 1.18,
    "extra_large": 1.34,
}

ZOOM_STYLE_PRESETS = {
    "none": (1.0, 1.0),
    "gentle": (1.0, 1.03),
    "ken_burns": (1.0, 1.05),
}

EDIT_STYLE_ZOOM_BONUS = {
    "clean": 0.0,
    "punchy": 0.01,
    "cinematic": 0.0,
    "meme": 0.015,
}

TARGET_VERTICAL_SIZE = (540, 960)
SYSTEM_FONT_DIRS = [
    Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts",
    Path.home() / "Library" / "Fonts",
    Path("/Library/Fonts"),
    Path("/usr/share/fonts"),
    Path("/usr/local/share/fonts"),
]

FONT_FILE_CANDIDATES = {
    "bold": ["Montserrat-Black.ttf", "Arialbd.ttf", "arialbd.ttf", "Impact.ttf", "impact.ttf"],
    "minimal": ["Montserrat-Bold.ttf", "Arialbd.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"],
    "meme": ["Impact.ttf", "impact.ttf", "Arialbd.ttf", "arialbd.ttf"],
    "podcast": [
        "Impact.ttf",
        "impact.ttf",
        "BebasNeue-Regular.ttf",
        "Montserrat-Black.ttf",
        "Arialbd.ttf",
        "arialbd.ttf",
    ],
}

FONT_NAME_FALLBACKS = {
    "bold": ["Montserrat Black", "Arial Bold", "Impact"],
    "minimal": ["Montserrat Bold", "Arial Bold", "DejaVu Sans Bold"],
    "meme": ["Impact", "Arial Bold"],
    "podcast": ["Impact", "Bebas Neue", "Montserrat Black", "Arial Bold"],
}


def overlap_ratio(window_a: dict, window_b: dict) -> float:
    overlap = max(
        0.0,
        min(window_a["end"], window_b["end"]) - max(window_a["start"], window_b["start"]),
    )
    smallest_duration = min(
        max(window_a["end"] - window_a["start"], 0.01),
        max(window_b["end"] - window_b["start"], 0.01),
    )
    return overlap / smallest_duration


def build_clip_windows(
    segments: List[dict],
    video_duration: float,
    min_score: float = 6.5,
    min_duration: float = 15.0,
    max_duration: float = 60.0,
    buffer_seconds: float = 2.0,
    max_clips: int = 5,
) -> List[dict]:
    if not segments:
        return []

    candidate_windows: List[dict] = []
    for index, segment in sorted(
        enumerate(segments),
        key=lambda item: item[1]["score"],
        reverse=True,
    )[: max_clips * 2]:
        start_index = max(0, index - 1)
        end_index = index
        while (
            segments[end_index]["end"] - segments[start_index]["start"] < min_duration
            and end_index < len(segments) - 1
        ):
            end_index += 1
            if segments[end_index]["end"] - segments[start_index]["start"] >= max_duration:
                break

        start = max(0.0, segments[start_index]["start"] - buffer_seconds)
        end = min(video_duration, segments[end_index]["end"] + buffer_seconds)
        candidate_windows.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "score": round(segment["score"], 2),
                "hook": segment["text"],
                "reason": "Heuristic clip selection fallback.",
            }
        )

    selected: List[dict] = []
    for candidate in candidate_windows:
        if candidate["score"] < min_score and selected:
            continue
        if all(overlap_ratio(candidate, existing) < 0.65 for existing in selected):
            selected.append(candidate)
        if len(selected) >= max_clips:
            break
    return selected


def resolve_caption_color(color: str) -> str:
    lowered = color.strip().lower()
    return CAPTION_COLORS.get(lowered, color)


def sanitize_text(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text or "").strip()
    return normalized.replace('"', "'")


def sanitize_word(word: str, caption_style: str) -> str:
    cleaned = sanitize_text(word)
    cleaned = cleaned.strip(".,!?;:- ")
    if not cleaned:
        return ""
    return cleaned.upper() if caption_style in {"meme", "podcast"} else cleaned


def format_caption_text(text: str, caption_style: str) -> str:
    cleaned = sanitize_text(text)
    if caption_style in {"meme", "podcast"}:
        return cleaned.upper()
    return cleaned


def blur_and_dim_frame(frame: np.ndarray) -> np.ndarray:
    image = Image.fromarray(frame.astype("uint8"))
    image = image.filter(ImageFilter.GaussianBlur(radius=8))
    image = ImageEnhance.Brightness(image).enhance(0.45)
    image = ImageEnhance.Contrast(image).enhance(0.92)
    return np.array(image)


def get_zoom_range(options: dict) -> tuple[float, float]:
    start_zoom, end_zoom = ZOOM_STYLE_PRESETS.get(options["zoom_style"], ZOOM_STYLE_PRESETS["gentle"])
    if options["zoom_style"] != "none":
        end_zoom += EDIT_STYLE_ZOOM_BONUS.get(options["edit_style"], 0.0)
    return start_zoom, end_zoom


def animated_scale(start_scale: float, end_scale: float, duration: float):
    safe_duration = max(float(duration or 0.0), 0.01)

    def scaler(t: float) -> float:
        progress = max(0.0, min(1.0, t / safe_duration))
        return start_scale + ((end_scale - start_scale) * progress)

    return scaler


def caption_pop_scale(duration: float, style: str):
    attack = min(0.12, max(duration * 0.45, 0.06))
    settle = min(0.22, max(duration * 0.7, 0.12))
    end_scale = 1.02 if style == "word_pop" else 1.0

    def scaler(t: float) -> float:
        if t <= attack:
            return 0.82 + ((t / max(attack, 0.01)) * 0.36)
        if t <= settle:
            return 1.18 - (((t - attack) / max(settle - attack, 0.01)) * (1.18 - end_scale))
        return end_scale

    return scaler


def compute_caption_y(height: int, clip_height: int, position: str) -> int:
    if position == "top":
        return 88
    if position == "center":
        return int((height - clip_height) / 2)
    return max(90, height - clip_height - 140)


def scaled_font_size(preset: dict, options: dict, *, minimum: int = 28, maximum: int = 120) -> int:
    scale = CAPTION_SIZE_SCALE.get(options.get("caption_size", "medium"), 1.0)
    return max(minimum, min(maximum, int(round(preset["font_size"] * scale))))


@lru_cache(maxsize=16)
def resolve_font_candidates(caption_style: str) -> tuple[str, ...]:
    resolved: List[str] = []
    for directory in SYSTEM_FONT_DIRS:
        if not directory.exists():
            continue
        for filename in FONT_FILE_CANDIDATES.get(caption_style, FONT_FILE_CANDIDATES["bold"]):
            path = directory / filename
            if path.exists():
                resolved.append(str(path))
    resolved.extend(FONT_NAME_FALLBACKS.get(caption_style, []))
    return tuple(dict.fromkeys(resolved))


def create_text_clip(
    text: str,
    *,
    caption_style: str,
    size: tuple[int, Optional[int]],
    color: str,
    font_size: int,
    stroke_color: str,
    stroke_width: int,
    method: str = "caption",
):
    base_kwargs = {
        "text": text,
        "font_size": font_size,
        "color": color,
        "stroke_color": stroke_color,
        "stroke_width": stroke_width,
        "size": size,
        "method": method,
        "text_align": "center",
        "horizontal_align": "center",
    }

    last_error: Optional[Exception] = None
    for font_candidate in resolve_font_candidates(caption_style):
        try:
            return TextClip(font=font_candidate, **base_kwargs)
        except Exception as exc:  # pragma: no cover
            last_error = exc

    try:
        return TextClip(**base_kwargs)
    except Exception as exc:  # pragma: no cover
        raise ProcessingError(
            "QuickReels could not create text overlays for the selected caption style.",
            suggestion="Try a different caption style, or install a bold system font such as Impact or Montserrat.",
        ) from (last_error or exc)


def build_caption_blocks(scored_segments: List[dict], clip_start: float, clip_end: float) -> List[dict]:
    relevant_segments = [
        segment
        for segment in scored_segments
        if segment["end"] > clip_start and segment["start"] < clip_end
    ]
    blocks: List[dict] = []
    current_block = None

    for segment in relevant_segments:
        text = sanitize_text(segment["text"])
        if not text:
            continue

        relative_start = max(0.0, segment["start"] - clip_start)
        relative_end = min(clip_end - clip_start, segment["end"] - clip_start)

        if current_block is None:
            current_block = {
                "start": relative_start,
                "end": relative_end,
                "text": text,
                "word_count": len(text.split()),
            }
            continue

        can_merge = (
            relative_start - current_block["end"] <= 0.22
            and current_block["word_count"] < 14
            and len((current_block["text"] + " " + text).split()) <= 18
        )
        if can_merge:
            current_block["end"] = relative_end
            current_block["text"] = f"{current_block['text']} {text}".strip()
            current_block["word_count"] = len(current_block["text"].split())
        else:
            blocks.append(current_block)
            current_block = {
                "start": relative_start,
                "end": relative_end,
                "text": text,
                "word_count": len(text.split()),
            }

    if current_block is not None:
        blocks.append(current_block)

    return blocks[:12]


def collect_word_captions(scored_segments: List[dict], clip_start: float, clip_end: float) -> List[dict]:
    collected: List[dict] = []
    clip_duration = max(clip_end - clip_start, 0.01)
    for segment in scored_segments:
        if segment["end"] <= clip_start or segment["start"] >= clip_end:
            continue
        for word in segment.get("words", []) or []:
            word_start = max(0.0, float(word["start"]) - clip_start)
            word_end = min(clip_duration, float(word["end"]) - clip_start)
            if word_end <= word_start:
                continue
            collected.append(
                {
                    "start": round(word_start, 2),
                    "end": round(word_end, 2),
                    "text": word["word"],
                }
            )
    return collected


def build_word_caption_clips(
    canvas_size: tuple[int, int],
    scored_segments: List[dict],
    clip_start: float,
    clip_end: float,
    options: dict,
) -> List[TextClip]:
    words = collect_word_captions(scored_segments, clip_start, clip_end)
    if not words or len(words) > 120:
        return []

    preset = CAPTION_STYLE_PRESETS[options["caption_style"]]
    color = resolve_caption_color(options["caption_color"])
    width, height = canvas_size
    clips: List[TextClip] = []

    for word in words:
        word_text = sanitize_word(word["text"], options["caption_style"])
        if not word_text:
            continue
        duration = max(0.16, min(0.85, word["end"] - word["start"] + 0.03))
        text_clip = create_text_clip(
            word_text,
            caption_style=options["caption_style"],
            size=(int(width * 0.9), None),
            color=color,
            font_size=scaled_font_size(preset, options),
            stroke_color=preset["stroke_color"],
            stroke_width=preset["stroke_width"],
            method="label",
        ).with_start(word["start"]).with_duration(duration)
        animated = text_clip.resized(caption_pop_scale(duration, "word_pop"))
        y_position = compute_caption_y(height, text_clip.h, options["caption_position"])
        clips.append(animated.with_position(("center", y_position)))

    return clips


def build_caption_clips(
    canvas_size: tuple[int, int],
    blocks: List[dict],
    options: dict,
) -> List[TextClip]:
    if not options["captions_enabled"]:
        return []

    preset = CAPTION_STYLE_PRESETS[options["caption_style"]]
    color = resolve_caption_color(options["caption_color"])
    caption_clips: List[TextClip] = []
    width, height = canvas_size

    for block in blocks:
        caption_text = format_caption_text(block["text"], options["caption_style"])
        text_clip = create_text_clip(
            caption_text,
            caption_style=options["caption_style"],
            size=(int(width * 0.86), None),
            color=color,
            font_size=scaled_font_size(preset, options),
            stroke_color=preset["stroke_color"],
            stroke_width=preset["stroke_width"],
        ).with_start(block["start"]).with_duration(max(0.5, block["end"] - block["start"]))

        if options["caption_animation"] in {"pop", "word_pop"}:
            text_clip = text_clip.resized(
                caption_pop_scale(max(0.5, block["end"] - block["start"]), options["caption_animation"])
            )

        y_position = compute_caption_y(height, text_clip.h, options["caption_position"])
        caption_clips.append(text_clip.with_position(("center", y_position)))

    return caption_clips


def build_headline_clip(
    canvas_size: tuple[int, int],
    hook_text: str,
    options: dict,
) -> Optional[TextClip]:
    if options["edit_style"] == "clean" or options["template"] == "podcast_motivation":
        return None

    cleaned_hook = sanitize_text(hook_text)
    if not cleaned_hook:
        return None

    shortened = " ".join(cleaned_hook.split()[:8]).strip()
    if len(shortened) < 6:
        return None

    width, _ = canvas_size
    headline = create_text_clip(
        shortened.upper() if options["edit_style"] == "meme" else shortened,
        caption_style=options["caption_style"],
        size=(int(width * 0.82), None),
        color=resolve_caption_color(options["caption_color"]),
        font_size=42 if options["edit_style"] == "cinematic" else 52,
        stroke_color="black",
        stroke_width=3,
    ).with_start(0).with_duration(2.4).with_position(("center", 28))
    return headline


def build_standard_vertical_clip(base_clip, options: dict, target_size: tuple[int, int]):
    target_width, target_height = target_size
    cover_scale = max(target_width / base_clip.w, target_height / base_clip.h)
    start_zoom, end_zoom = get_zoom_range(options)
    animated = base_clip.resized(
        animated_scale(cover_scale * start_zoom, cover_scale * end_zoom, base_clip.duration)
    ).with_position(("center", "center"))
    canvas = CompositeVideoClip(
        [ColorClip(size=target_size, color=(0, 0, 0), duration=base_clip.duration), animated],
        size=target_size,
    )
    return canvas.with_audio(base_clip.audio)


def build_cinematic_vertical_clip(base_clip, options: dict, target_size: tuple[int, int]):
    target_width, target_height = target_size
    background_scale = max(target_width / base_clip.w, target_height / base_clip.h) * 1.08
    foreground_scale = min((target_width * 0.94) / base_clip.w, (target_height * 0.78) / base_clip.h)
    start_zoom, end_zoom = get_zoom_range(options)

    background = base_clip.resized(
        animated_scale(background_scale, background_scale * 1.02, base_clip.duration)
    ).with_position(("center", "center"))
    background = background.image_transform(blur_and_dim_frame)

    foreground = base_clip.resized(
        animated_scale(foreground_scale * start_zoom, foreground_scale * end_zoom, base_clip.duration)
    ).with_position(("center", "center"))
    shade = ColorClip(size=target_size, color=(0, 0, 0), duration=base_clip.duration).with_opacity(0.18)

    canvas = CompositeVideoClip(
        [background, shade, foreground],
        size=target_size,
    )
    return canvas.with_audio(base_clip.audio)


def apply_edit_style(base_clip, options: dict):
    if not options["vertical_output"]:
        return base_clip, (int(base_clip.w), int(base_clip.h))

    if options["background_style"] == "cinematic_blur" or options["template"] == "podcast_motivation":
        return build_cinematic_vertical_clip(base_clip, options, TARGET_VERTICAL_SIZE), TARGET_VERTICAL_SIZE
    return build_standard_vertical_clip(base_clip, options, TARGET_VERTICAL_SIZE), TARGET_VERTICAL_SIZE


def create_subclip(video, start: float, end: float):
    if hasattr(video, "subclipped"):
        return video.subclipped(start, end)
    return video.subclip(start, end)


def generate_clips(
    video_path: Path,
    scored_segments: List[dict],
    output_dir: Path,
    options: dict,
    status_callback: StatusCallback = None,
    planned_windows: Optional[List[dict]] = None,
) -> tuple[List[dict], List[str]]:
    ensure_directories(output_dir)
    warnings: List[str] = []

    max_clips = int(options["max_clips"])
    output_files: List[dict] = []

    try:
        video = VideoFileClip(str(video_path))
    except Exception as exc:
        raise ProcessingError(
            "QuickReels could not open the downloaded video for clip generation.",
            suggestion="Try a different YouTube video or rerun the job.",
        ) from exc

    with video:
        video_duration = float(video.duration or 0.0)
        if video_duration <= 0:
            raise ProcessingError(
                "The downloaded video has an invalid duration, so clips could not be created.",
                suggestion="Try a different YouTube video or rerun the job.",
            )

        windows = planned_windows or build_clip_windows(
            scored_segments,
            video_duration=video_duration,
            min_score=5.5,
            min_duration=max(12.0, options["clip_length_seconds"] * 0.6),
            max_duration=min(60.0, options["clip_length_seconds"] * 1.35),
            buffer_seconds=1.2,
            max_clips=max_clips,
        )

        if not windows:
            raise ProcessingError(
                "QuickReels could not find any moments suitable for clipping.",
                suggestion="Try a video with more spoken content or switch the focus preset to hooks or story.",
            )

        logger.info("Generating %s clips from %s", len(windows), video_path.name)
        for index, window in enumerate(windows, start=1):
            if status_callback is not None:
                progress = 84 + ((index - 1) / max(len(windows), 1)) * 13
                status_callback(
                    "clipping",
                    f"Rendering clip {index} of {len(windows)} with {options['template'].replace('_', ' ')} styling...",
                    progress,
                )

            subclip = create_subclip(video, window["start"], window["end"])
            styled_clip, canvas_size = apply_edit_style(subclip, options)
            headline_clip = build_headline_clip(canvas_size, window.get("hook", ""), options)

            if options["captions_enabled"] and options["caption_animation"] == "word_pop":
                caption_clips = build_word_caption_clips(
                    canvas_size,
                    scored_segments,
                    window["start"],
                    window["end"],
                    options,
                )
                if not caption_clips:
                    warnings.append(
                        "Word-level caption timing was unavailable for one clip, so QuickReels fell back to phrase captions."
                    )
                    caption_blocks = build_caption_blocks(scored_segments, window["start"], window["end"])
                    caption_clips = build_caption_clips(canvas_size, caption_blocks, options)
            else:
                caption_blocks = build_caption_blocks(scored_segments, window["start"], window["end"])
                caption_clips = build_caption_clips(canvas_size, caption_blocks, options)

            overlays = [clip for clip in [headline_clip, *caption_clips] if clip is not None]
            final_clip = styled_clip
            if overlays:
                final_clip = CompositeVideoClip([styled_clip, *overlays], size=canvas_size).with_audio(styled_clip.audio)

            output_path = output_dir / f"clip_{index:02d}.mp4"
            temp_audio_path = output_dir / f"temp_audio_{index:02d}.m4a"

            try:
                final_clip.write_videofile(
                    str(output_path),
                    codec="libx264",
                    bitrate="2200k",
                    audio_codec="aac",
                    audio_bitrate="128k",
                    temp_audiofile=str(temp_audio_path),
                    remove_temp=True,
                    logger=None,
                    fps=min(video.fps or 24, 24),
                    preset="veryfast",
                    threads=4,
                    ffmpeg_params=["-movflags", "+faststart"],
                )
            except Exception as exc:
                raise ProcessingError(
                    f"QuickReels failed while rendering clip {index}.",
                    suggestion="Try the same video again, or simplify the edit style and caption animation for faster rendering.",
                ) from exc
            finally:
                for overlay in overlays:
                    overlay.close()
                if final_clip is not styled_clip:
                    final_clip.close()
                if styled_clip is not subclip:
                    styled_clip.close()
                subclip.close()

            output_files.append(
                {
                    "path": output_path,
                    "start": round(window["start"], 2),
                    "end": round(window["end"], 2),
                    "duration": round(window["end"] - window["start"], 2),
                    "score": round(float(window.get("score", 5.0)), 2),
                    "hook": window.get("hook"),
                    "reason": window.get("reason"),
                }
            )

    if status_callback is not None:
        status_callback("clipping", "All styled clips have been rendered successfully.", 98)

    return output_files, warnings
