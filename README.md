# QuickReels AI

QuickReels AI is a local MVP web app that turns a YouTube video URL into multiple short clips for reels and shorts.

## What it does

1. Downloads a YouTube video with `yt-dlp`
2. Extracts audio with `ffmpeg`
3. Transcribes the video with `faster-whisper`
4. Scores transcript segments with:
   - OpenRouter if `OPENROUTER_API_KEY` is set
   - OpenAI if `OPENAI_API_KEY` is set
   - A rule-based fallback if no API key is available
5. Lets the user choose a template, focus, clip length, edit style, and caption styling before rendering
6. Tracks processing progress live in the UI
7. Uses AI plus rule-based planning to reject weak random moments and prefer stronger standalone hooks
8. Supports template presets such as a motivational podcast Short and a POV story/reaction Short
9. Renders styled clips into `outputs/` and shows them in the frontend

## Project structure

```text
quickreels-ai/
├── backend/
│   ├── main.py
│   ├── downloader.py
│   ├── transcriber.py
│   ├── scorer.py
│   ├── clipper.py
│   └── utils.py
├── frontend/
│   ├── index.html
│   └── script.js
├── uploads/
├── outputs/
├── requirements.txt
└── README.md
```

## Setup

### 1. Create and activate a virtual environment

Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install Python dependencies

```bash
pip install -r requirements.txt
```

### 3. Install FFmpeg

Make sure `ffmpeg` is installed and available on your PATH.

- Windows: install FFmpeg and ensure `ffmpeg.exe` is on PATH
- macOS: `brew install ffmpeg`
- Ubuntu / Debian: `sudo apt install ffmpeg`

Verify:

```bash
ffmpeg -version
```

### 4. Optional API keys

QuickReels AI works without any API key by using rule-based scoring.

If you want AI scoring:

OpenRouter:

```powershell
$env:OPENROUTER_API_KEY="your_openrouter_key"
$env:OPENROUTER_MODEL="openrouter/auto"
```

OpenAI:

```powershell
$env:OPENAI_API_KEY="your_openai_key"
$env:OPENAI_MODEL="gpt-4.1-mini"
```

Optional tuning:

```powershell
$env:FAST_WHISPER_MODEL="base"
$env:CLIP_MIN_SCORE="6.5"
$env:MAX_CLIPS="5"
$env:VERTICAL_OUTPUT="1"
```

## Run the backend

From the `quickreels-ai` folder:

```bash
uvicorn backend.main:app --reload
```

The API will be available at:

```text
http://127.0.0.1:8000
```

The frontend is also served from the same FastAPI app, so you can simply open:

```text
http://127.0.0.1:8000
```

## Open the frontend

If you prefer to open the static file directly, `frontend/index.html` also works after the backend is running.

## API

### `POST /process`

Starts an asynchronous processing job.

Request body:

```json
{
  "youtube_url": "https://www.youtube.com/watch?v=VIDEO_ID",
  "options": {
    "template": "podcast_motivation",
    "focus": "hooks",
    "clip_length_seconds": 30,
    "max_clips": 2,
    "edit_style": "punchy",
    "captions_enabled": true,
    "caption_style": "bold",
    "caption_color": "yellow",
    "caption_size": "medium",
    "caption_position": "bottom",
    "caption_animation": "pop",
    "background_style": "standard",
    "zoom_style": "gentle",
    "vertical_output": true
  }
}
```

Response:

```json
{
  "job_id": "a1b2c3d4e5",
  "status": "queued",
  "step": "queued",
  "message": "Job queued and waiting to start.",
  "progress": 1,
  "poll_url": "/jobs/a1b2c3d4e5"
}
```

### `GET /jobs/{job_id}`

Polls the current job state and returns the final result when complete.

### `GET /templates`

Returns the available template presets and their default generation settings.

### `POST /process/sync`

Runs the full pipeline in one request and returns the final payload directly. The frontend uses the asynchronous job flow because it provides better progress and error reporting.

## Notes

- The first `faster-whisper` run may download the selected Whisper model.
- Word-by-word caption presets depend on Whisper word timestamps. If alignment is missing, the renderer falls back to phrase captions automatically.
- Free OpenRouter models can rate-limit; the app automatically falls back to rule-based scoring when a request fails.
- Rendered clips remain in `outputs/` so you can review them later.
- Source downloads are stored per job in `uploads/`.
