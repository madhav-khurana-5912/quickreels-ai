import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.clipper import generate_clips
from backend.downloader import download_youtube_video
from backend.scorer import plan_clip_windows, score_segments
from backend.transcriber import transcribe_video
from backend.utils import (
    OUTPUTS_DIR,
    FRONTEND_DIR,
    ROOT_DIR,
    InputError,
    ProcessingError,
    QuickReelsError,
    cleanup_paths,
    create_job_paths,
    ensure_directories,
    format_timestamp,
    get_ffmpeg_binary,
    get_template_catalog,
    get_logger,
    normalize_generation_options,
    public_output_path,
    serialize_error,
    validate_youtube_url,
)


logger = get_logger(__name__)

app = FastAPI(title="QuickReels AI", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

ensure_directories()
app.mount("/outputs", StaticFiles(directory=OUTPUTS_DIR), name="outputs")
app.mount("/uploads", StaticFiles(directory=ROOT_DIR / "uploads"), name="uploads")

JOBS: dict[str, dict] = {}
JOBS_LOCK = Lock()


class GenerationOptions(BaseModel):
    template: Literal["custom", "podcast_motivation", "story_reaction"] = "custom"
    focus: Literal["hooks", "funny", "story", "educational", "motivational"] = "hooks"
    clip_length_seconds: int = Field(default=30, ge=15, le=60)
    max_clips: int = Field(default=3, ge=1, le=5)
    edit_style: Literal["clean", "punchy", "cinematic", "meme"] = "punchy"
    captions_enabled: bool = True
    caption_style: Literal["bold", "minimal", "meme", "podcast"] = "bold"
    caption_color: str = Field(default="yellow", min_length=1, max_length=32)
    caption_size: Literal["small", "medium", "large", "extra_large"] = "medium"
    caption_position: Literal["top", "center", "bottom"] = "bottom"
    caption_animation: Literal["static", "pop", "word_pop"] = "pop"
    background_style: Literal["standard", "cinematic_blur"] = "standard"
    zoom_style: Literal["none", "gentle", "ken_burns"] = "gentle"
    vertical_output: bool = True


class ProcessRequest(BaseModel):
    youtube_url: str = Field(..., min_length=1)
    options: GenerationOptions = Field(default_factory=GenerationOptions)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_job(job_id: str) -> dict:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return {
            **job,
            "warnings": list(job.get("warnings", [])),
        }


def create_job(youtube_url: str, options: dict) -> dict:
    job_id = uuid.uuid4().hex[:10]
    normalized_options = normalize_generation_options(options)
    job = {
        "job_id": job_id,
        "youtube_url": youtube_url,
        "options": normalized_options,
        "status": "queued",
        "step": "queued",
        "message": "Job queued and waiting to start.",
        "progress": 1,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
        "warnings": [],
        "error": None,
        "result": None,
        "poll_url": f"/jobs/{job_id}",
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
    return get_job(job_id)


def update_job(
    job_id: str,
    *,
    status: Optional[str] = None,
    step: Optional[str] = None,
    message: Optional[str] = None,
    progress: Optional[float] = None,
    error: Optional[dict] = None,
    result: Optional[dict] = None,
) -> dict:
    with JOBS_LOCK:
        job = JOBS[job_id]
        if status is not None:
            job["status"] = status
        if step is not None:
            job["step"] = step
        if message is not None:
            job["message"] = message
        if progress is not None:
            job["progress"] = round(max(0.0, min(100.0, progress)), 1)
        if error is not None:
            job["error"] = error
        if result is not None:
            job["result"] = result
        job["updated_at"] = utc_now_iso()
    return get_job(job_id)


def add_job_warning(job_id: str, warning: str) -> None:
    with JOBS_LOCK:
        job = JOBS[job_id]
        if warning and warning not in job["warnings"]:
            job["warnings"].append(warning)
            job["updated_at"] = utc_now_iso()


def clip_payload(clip: dict) -> dict:
    return {
        "name": clip["path"].name,
        "url": public_output_path(clip["path"]),
        "start": clip["start"],
        "end": clip["end"],
        "duration": clip["duration"],
        "score": clip["score"],
        "hook": clip.get("hook"),
        "reason": clip.get("reason"),
        "start_label": format_timestamp(clip["start"]),
        "end_label": format_timestamp(clip["end"]),
        "duration_label": format_timestamp(clip["duration"]),
    }


def run_pipeline(
    youtube_url: str,
    *,
    options: Optional[dict] = None,
    job_id: Optional[str] = None,
    status_callback=None,
) -> dict:
    normalized_url = validate_youtube_url(youtube_url)
    resolved_options = normalize_generation_options(options or GenerationOptions().model_dump())
    paths = create_job_paths(job_id)
    upload_dir: Path = paths["upload_dir"]
    output_dir: Path = paths["output_dir"]
    audio_path = upload_dir / "audio.wav"

    try:
        if status_callback is not None:
            status_callback("downloading", "Starting the YouTube download...", 5)
        downloaded_video = download_youtube_video(
            normalized_url,
            upload_dir,
            status_callback=status_callback,
        )

        if status_callback is not None:
            status_callback("transcribing", "Video downloaded. Beginning transcription...", 32)
        transcript_segments = transcribe_video(
            downloaded_video.path,
            upload_dir,
            source_duration=downloaded_video.duration,
            status_callback=status_callback,
        )

        if status_callback is not None:
            status_callback(
                "scoring",
                f"Transcript ready. Scoring {len(transcript_segments)} segments...",
                58,
            )
        scored_segments, scoring_mode, scoring_warnings = score_segments(
            transcript_segments,
            options=resolved_options,
            status_callback=status_callback,
        )
        planned_windows, planning_warnings = plan_clip_windows(
            scored_segments,
            options=resolved_options,
            scoring_mode=scoring_mode,
            status_callback=status_callback,
        )
        if not planned_windows:
            raise ProcessingError(
                "QuickReels could not find a strong enough standalone moment for the chosen brief.",
                suggestion="Try another focus preset, shorten the target clip length, or use a video with clearer hooks, punchlines, or payoffs.",
            )

        if status_callback is not None:
            status_callback(
                "clipping",
                "Selecting the strongest moments and rendering final clips...",
                82,
            )
        clip_results, clip_warnings = generate_clips(
            downloaded_video.path,
            scored_segments,
            output_dir,
            options=resolved_options,
            status_callback=status_callback,
            planned_windows=planned_windows,
        )

        warnings = [*scoring_warnings, *planning_warnings, *clip_warnings]
        return {
            "job_id": paths["job_id"],
            "video_title": downloaded_video.title,
            "source_duration": round(float(downloaded_video.duration or 0.0), 2),
            "source_duration_label": format_timestamp(float(downloaded_video.duration or 0.0)),
            "transcript_segments": len(transcript_segments),
            "scoring_mode": scoring_mode,
            "options": resolved_options,
            "warnings": warnings,
            "clips": [clip_payload(clip) for clip in clip_results],
        }
    finally:
        cleanup_paths([audio_path])


def run_job(job_id: str, youtube_url: str, options: dict) -> None:
    def status_callback(step: str, message: str, progress: Optional[float] = None) -> None:
        update_job(
            job_id,
            status="running",
            step=step,
            message=message,
            progress=progress,
        )

    try:
        result = run_pipeline(
            youtube_url,
            options=options,
            job_id=job_id,
            status_callback=status_callback,
        )
        for warning in result.get("warnings", []):
            add_job_warning(job_id, warning)
        update_job(
            job_id,
            status="completed",
            step="completed",
            message=f"Generated {len(result['clips'])} clip(s) successfully.",
            progress=100,
            result=result,
        )
    except QuickReelsError as exc:
        update_job(
            job_id,
            status="failed",
            step="failed",
            message=exc.message,
            progress=100,
            error=serialize_error(exc),
        )
    except Exception as exc:  # pragma: no cover
        logger.exception("Unexpected processing failure for job %s", job_id)
        friendly_error = ProcessingError(
            "QuickReels hit an unexpected error while generating clips.",
            suggestion="Try the job again. If it keeps failing, restart the app and test with a shorter public YouTube video.",
        )
        update_job(
            job_id,
            status="failed",
            step="failed",
            message=friendly_error.message,
            progress=100,
            error=serialize_error(friendly_error),
        )


def start_job(youtube_url: str, options: dict) -> dict:
    normalized_url = validate_youtube_url(youtube_url)
    normalized_options = normalize_generation_options(options)
    job = create_job(normalized_url, normalized_options)
    worker = Thread(
        target=run_job,
        args=(job["job_id"], normalized_url, normalized_options),
        daemon=True,
    )
    worker.start()
    return job


@app.get("/health")
def healthcheck() -> dict:
    return {
        "status": "ok",
        "openrouter_enabled": bool(os.getenv("OPENROUTER_API_KEY")),
        "openrouter_model": os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        "ffmpeg_binary": get_ffmpeg_binary(),
    }


@app.get("/templates")
def get_templates() -> dict:
    return {
        "templates": get_template_catalog(),
    }


@app.post("/process", status_code=202)
def process_video(payload: ProcessRequest) -> dict:
    try:
        return start_job(
            payload.youtube_url.strip(),
            payload.options.model_dump(),
        )
    except QuickReelsError as exc:
        raise HTTPException(status_code=exc.status_code, detail=serialize_error(exc)) from exc


@app.post("/process/sync")
def process_video_sync(payload: ProcessRequest) -> dict:
    try:
        return run_pipeline(
            payload.youtube_url.strip(),
            options=payload.options.model_dump(),
        )
    except QuickReelsError as exc:
        raise HTTPException(status_code=exc.status_code, detail=serialize_error(exc)) from exc
    except Exception as exc:  # pragma: no cover
        logger.exception("Unexpected synchronous processing failure")
        friendly_error = ProcessingError(
            "QuickReels hit an unexpected error while generating clips.",
            suggestion="Try the same video again, or test with a shorter public YouTube link.",
        )
        raise HTTPException(
            status_code=friendly_error.status_code,
            detail=serialize_error(friendly_error),
        ) from exc


@app.get("/jobs/{job_id}")
def get_job_status(job_id: str) -> dict:
    return get_job(job_id)


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
