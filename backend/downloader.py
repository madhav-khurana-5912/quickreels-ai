import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from backend.utils import (
    ProcessingError,
    ensure_directories,
    get_ffmpeg_binary,
    get_logger,
)


logger = get_logger(__name__)
StatusCallback = Optional[Callable[[str, str, Optional[float]], None]]


@dataclass
class DownloadedVideo:
    path: Path
    title: str
    duration: float


def download_youtube_video(
    youtube_url: str,
    upload_dir: Path,
    status_callback: StatusCallback = None,
) -> DownloadedVideo:
    ensure_directories(upload_dir)
    output_template = str(upload_dir / "source.%(ext)s")

    def on_download_progress(event: dict) -> None:
        if status_callback is None:
            return

        status = event.get("status")
        if status == "downloading":
            total_bytes = event.get("total_bytes") or event.get("total_bytes_estimate") or 0
            downloaded_bytes = event.get("downloaded_bytes") or 0
            progress = None
            if total_bytes:
                progress = 10 + ((downloaded_bytes / total_bytes) * 15)

            percent_text = (
                f"{(downloaded_bytes / total_bytes) * 100:.0f}%"
                if total_bytes
                else "working"
            )
            status_callback(
                "downloading",
                f"Downloading source video ({percent_text}).",
                progress,
            )
        elif status == "finished":
            status_callback(
                "downloading",
                "Download finished. Preparing the MP4 file...",
                25,
            )

    ydl_options = {
        "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "outtmpl": output_template,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "socket_timeout": 30,
        "ffmpeg_location": get_ffmpeg_binary(),
        "progress_hooks": [on_download_progress],
    }

    logger.info("Downloading YouTube video: %s", youtube_url)
    try:
        with YoutubeDL(ydl_options) as ydl:
            info = ydl.extract_info(youtube_url, download=True)
            prepared_path = Path(ydl.prepare_filename(info))
    except DownloadError as exc:
        raise ProcessingError(
            "QuickReels could not download that YouTube video.",
            suggestion="Make sure the URL is public, available in your region, and not part of a private playlist.",
        ) from exc
    except Exception as exc:
        raise ProcessingError(
            "The YouTube download step failed unexpectedly.",
            suggestion="Try the same link again in a minute, or test with another public YouTube URL.",
        ) from exc

    downloaded_candidates = sorted(upload_dir.glob("source.*"))
    video_path = prepared_path.with_suffix(".mp4")
    if not video_path.exists() and downloaded_candidates:
        video_path = downloaded_candidates[0]

    if not video_path.exists():
        raise ProcessingError(
            "The video download finished, but no playable MP4 file was created.",
            suggestion="Try a different video format or another public YouTube URL.",
        )

    final_path = upload_dir / "video.mp4"
    if final_path.exists():
        final_path.unlink()
    if video_path != final_path:
        shutil.move(str(video_path), str(final_path))
    else:
        final_path = video_path

    if status_callback is not None:
        status_callback("downloading", "Video file is ready for transcription.", 30)

    return DownloadedVideo(
        path=final_path,
        title=info.get("title") or final_path.stem,
        duration=float(info.get("duration") or 0.0),
    )
