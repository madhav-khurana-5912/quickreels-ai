import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parent.parent
UPLOADS_DIR = ROOT_DIR / "uploads"
OUTPUTS_DIR = ROOT_DIR / "outputs"
FRONTEND_DIR = ROOT_DIR / "frontend"
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

load_dotenv(ROOT_DIR / ".env")


DEFAULT_GENERATION_OPTIONS = {
    "template": "custom",
    "focus": "hooks",
    "clip_length_seconds": 30,
    "max_clips": 3,
    "edit_style": "punchy",
    "captions_enabled": True,
    "caption_style": "bold",
    "caption_color": "yellow",
    "caption_size": "medium",
    "caption_position": "bottom",
    "caption_animation": "pop",
    "background_style": "standard",
    "zoom_style": "gentle",
    "vertical_output": True,
}

TEMPLATE_PRESETS: dict[str, dict[str, Any]] = {
    "custom": {
        "label": "Custom",
        "description": "Manually choose the focus, caption style, and edit treatment for each generation.",
        "defaults": {},
    },
    "podcast_motivation": {
        "label": "Podcast Motivation Short",
        "description": (
            "A high-energy motivational podcast preset with a dark blurred backdrop, "
            "slow zoom, centered yellow captions, and word-by-word pop timing."
        ),
        "defaults": {
            "focus": "motivational",
            "clip_length_seconds": 30,
            "max_clips": 2,
            "edit_style": "cinematic",
            "captions_enabled": True,
            "caption_style": "podcast",
            "caption_color": "yellow",
            "caption_size": "extra_large",
            "caption_position": "center",
            "caption_animation": "word_pop",
            "background_style": "cinematic_blur",
            "zoom_style": "ken_burns",
            "vertical_output": True,
        },
    },
    "story_reaction": {
        "label": "POV Story / Reaction Short",
        "description": (
            "A punchy UGC-style preset for POV stories, reactions, and fast social storytelling with "
            "cleaner top captions and quicker pacing."
        ),
        "defaults": {
            "focus": "story",
            "clip_length_seconds": 20,
            "max_clips": 2,
            "edit_style": "punchy",
            "captions_enabled": True,
            "caption_style": "bold",
            "caption_color": "white",
            "caption_size": "medium",
            "caption_position": "top",
            "caption_animation": "pop",
            "background_style": "standard",
            "zoom_style": "gentle",
            "vertical_output": True,
        },
    },
}


class QuickReelsError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "processing_error",
        suggestion: Optional[str] = None,
        status_code: int = 500,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.suggestion = suggestion
        self.status_code = status_code


class InputError(QuickReelsError):
    def __init__(self, message: str, *, suggestion: Optional[str] = None) -> None:
        super().__init__(
            message,
            code="input_error",
            suggestion=suggestion,
            status_code=400,
        )


class DependencyError(QuickReelsError):
    def __init__(self, message: str, *, suggestion: Optional[str] = None) -> None:
        super().__init__(
            message,
            code="dependency_error",
            suggestion=suggestion,
            status_code=500,
        )


class ProcessingError(QuickReelsError):
    def __init__(self, message: str, *, suggestion: Optional[str] = None) -> None:
        super().__init__(
            message,
            code="processing_error",
            suggestion=suggestion,
            status_code=500,
        )


def get_logger(name: str = "quickreels") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        )
    return logger


def ensure_directories(*extra_directories: Path) -> None:
    directories = [UPLOADS_DIR, OUTPUTS_DIR, *extra_directories]
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True)


def create_job_paths(job_id: Optional[str] = None) -> dict:
    resolved_job_id = job_id or uuid.uuid4().hex[:10]
    upload_dir = UPLOADS_DIR / resolved_job_id
    output_dir = OUTPUTS_DIR / resolved_job_id
    ensure_directories(upload_dir, output_dir)
    return {
        "job_id": resolved_job_id,
        "upload_dir": upload_dir,
        "output_dir": output_dir,
    }


def public_output_path(file_path: Path) -> str:
    relative_path = file_path.relative_to(ROOT_DIR).as_posix()
    return f"/{relative_path}"


def cleanup_paths(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()
        except OSError:
            get_logger().warning("Could not remove temporary path: %s", path)


def get_ffmpeg_binary() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def validate_youtube_url(url: str) -> str:
    normalized = url.strip()
    parsed = urlparse(normalized)
    host = (parsed.netloc or "").lower()

    if parsed.scheme not in {"http", "https"}:
        raise InputError(
            "The video URL must start with http:// or https://.",
            suggestion="Paste the full YouTube link from your browser address bar or share menu.",
        )

    if host.startswith("www."):
        host = host[4:]

    if host not in {item.removeprefix("www.") for item in YOUTUBE_HOSTS}:
        raise InputError(
            "Only YouTube URLs are supported right now.",
            suggestion="Use a link from youtube.com or youtu.be.",
        )

    return normalized


def format_timestamp(seconds: float) -> str:
    total_seconds = max(0, int(round(seconds)))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def serialize_error(exc: QuickReelsError) -> dict:
    return {
        "code": exc.code,
        "message": exc.message,
        "suggestion": exc.suggestion,
    }


def get_template_catalog() -> list[dict]:
    catalog: list[dict] = []
    for template_id, template in TEMPLATE_PRESETS.items():
        catalog.append(
            {
                "id": template_id,
                "label": template["label"],
                "description": template["description"],
                "defaults": {
                    **DEFAULT_GENERATION_OPTIONS,
                    **template.get("defaults", {}),
                    "template": template_id,
                },
            }
        )
    return catalog


def normalize_generation_options(options: Optional[dict]) -> dict:
    incoming = dict(options or {})
    template_id = str(incoming.get("template") or DEFAULT_GENERATION_OPTIONS["template"]).strip() or "custom"
    if template_id not in TEMPLATE_PRESETS:
        template_id = "custom"
    template_defaults = TEMPLATE_PRESETS[template_id].get("defaults", {})
    normalized = {
        **DEFAULT_GENERATION_OPTIONS,
        **template_defaults,
        **incoming,
    }
    normalized["template"] = template_id
    return normalized
