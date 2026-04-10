import os
import subprocess
from pathlib import Path
from typing import Callable, List, Optional

from backend.utils import (
    DependencyError,
    ProcessingError,
    get_ffmpeg_binary,
    get_logger,
)


logger = get_logger(__name__)
StatusCallback = Optional[Callable[[str, str, Optional[float]], None]]


def extract_audio(video_path: Path, audio_path: Path) -> Path:
    command = [
        get_ffmpeg_binary(),
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(audio_path),
    ]
    logger.info("Extracting audio with ffmpeg: %s", video_path.name)
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise ProcessingError(
            "QuickReels could not extract audio from the downloaded video.",
            suggestion="Check that the source video is valid and that FFmpeg is available.",
        )
    return audio_path


def transcribe_video(
    video_path: Path,
    workspace_dir: Path,
    source_duration: Optional[float] = None,
    status_callback: StatusCallback = None,
) -> List[dict]:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover
        raise DependencyError(
            "The faster-whisper package is not installed correctly.",
            suggestion="Reinstall the project dependencies and start the app again.",
        ) from exc

    model_name = os.getenv("FAST_WHISPER_MODEL", "base")
    device = os.getenv("WHISPER_DEVICE", "cpu")
    compute_type = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
    audio_path = workspace_dir / "audio.wav"

    if status_callback is not None:
        status_callback("transcribing", "Extracting clean audio for transcription...", 35)
    extract_audio(video_path, audio_path)

    logger.info(
        "Transcribing audio with faster-whisper model=%s device=%s",
        model_name,
        device,
    )
    try:
        if status_callback is not None:
            duration_text = (
                f"about {int(round(source_duration or 0))} seconds"
                if source_duration
                else "the full audio"
            )
            status_callback(
                "transcribing",
                f"Loading Whisper model '{model_name}' and analyzing {duration_text}. This can take a few minutes on CPU.",
                45,
            )
        model = WhisperModel(model_name, device=device, compute_type=compute_type)
        segments, info = model.transcribe(
            str(audio_path),
            beam_size=5,
            vad_filter=True,
            word_timestamps=True,
        )
    except Exception as exc:
        raise ProcessingError(
            "QuickReels could not transcribe the video audio.",
            suggestion="Try a shorter video, or set FAST_WHISPER_MODEL=tiny if the current model is too heavy for this machine.",
        ) from exc

    transcript_segments: List[dict] = []
    effective_duration = float(
        source_duration
        or getattr(info, "duration", 0.0)
        or 0.0
    )
    last_reported_progress = 45.0

    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        words = []
        for word in getattr(segment, "words", []) or []:
            word_text = (getattr(word, "word", "") or "").strip()
            if not word_text:
                continue
            words.append(
                {
                    "word": word_text,
                    "start": round(float(getattr(word, "start", segment.start)), 2),
                    "end": round(float(getattr(word, "end", segment.end)), 2),
                }
            )
        transcript_segments.append(
            {
                "text": text,
                "start": round(float(segment.start), 2),
                "end": round(float(segment.end), 2),
                "words": words,
            }
        )
        if status_callback is not None and effective_duration > 0:
            segment_progress = 45 + min((float(segment.end) / effective_duration) * 10, 10)
            if segment_progress - last_reported_progress >= 1:
                status_callback(
                    "transcribing",
                    f"Transcribing audio... reached {int((float(segment.end) / effective_duration) * 100)}% of the timeline.",
                    segment_progress,
                )
                last_reported_progress = segment_progress

    if not transcript_segments:
        raise ProcessingError(
            "The video was downloaded, but the transcript came back empty.",
            suggestion="Try a video with clearer spoken audio or less background music.",
        )

    if status_callback is not None:
        status_callback(
            "transcribing",
            f"Transcription finished with {len(transcript_segments)} segments.",
            56,
        )

    return transcript_segments
