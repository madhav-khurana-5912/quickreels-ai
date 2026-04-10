const API_BASE = window.location.origin || "http://127.0.0.1:8000";
const POLL_INTERVAL_MS = 2000;

const FALLBACK_TEMPLATES = [
  {
    id: "custom",
    label: "Custom",
    description:
      "Manually choose the focus, caption style, and edit treatment for each generation.",
    defaults: {
      template: "custom",
      focus: "hooks",
      clip_length_seconds: 30,
      max_clips: 3,
      edit_style: "punchy",
      captions_enabled: true,
      caption_style: "bold",
      caption_color: "yellow",
      caption_size: "medium",
      caption_position: "bottom",
      caption_animation: "pop",
      background_style: "standard",
      zoom_style: "gentle",
      vertical_output: true,
    },
  },
];

const form = document.getElementById("process-form");
const urlInput = document.getElementById("youtube-url");
const submitButton = document.getElementById("submit-button");
const statusPanel = document.getElementById("status-panel");
const statusStep = document.getElementById("status-step");
const statusMessage = document.getElementById("status-message");
const statusProgressLabel = document.getElementById("status-progress-label");
const statusProgressBar = document.getElementById("status-progress-bar");
const errorState = document.getElementById("error-state");
const errorMessage = document.getElementById("error-message");
const errorSuggestion = document.getElementById("error-suggestion");
const warningsPanel = document.getElementById("warnings-panel");
const warningsList = document.getElementById("warnings-list");
const resultMeta = document.getElementById("result-meta");
const clipsGrid = document.getElementById("clips-grid");
const clipCount = document.getElementById("clip-count");
const templateSelect = document.getElementById("template");
const templateDescription = document.getElementById("template-description");
const focusSelect = document.getElementById("focus");
const clipLengthSelect = document.getElementById("clip-length-seconds");
const maxClipsSelect = document.getElementById("max-clips");
const editStyleSelect = document.getElementById("edit-style");
const captionsEnabledInput = document.getElementById("captions-enabled");
const captionStyleSelect = document.getElementById("caption-style");
const captionColorSelect = document.getElementById("caption-color");
const captionSizeSelect = document.getElementById("caption-size");
const captionPositionSelect = document.getElementById("caption-position");
const captionAnimationSelect = document.getElementById("caption-animation");
const backgroundStyleSelect = document.getElementById("background-style");
const zoomStyleSelect = document.getElementById("zoom-style");

let activePollTimeout = null;
let templateCatalog = FALLBACK_TEMPLATES;

function formatSeconds(seconds) {
  const totalSeconds = Math.max(0, Math.round(Number(seconds || 0)));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;
  if (hours > 0) {
    return [hours, minutes, secs].map((value) => String(value).padStart(2, "0")).join(":");
  }
  return `${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function clearPolling() {
  if (activePollTimeout) {
    window.clearTimeout(activePollTimeout);
    activePollTimeout = null;
  }
}

function toggleLoading(isLoading) {
  submitButton.disabled = isLoading;
  submitButton.textContent = isLoading ? "Generating..." : "Generate Clips";
}

function showStatus(step, message, progress = 0) {
  statusPanel.classList.remove("hidden");
  statusStep.textContent = step;
  statusMessage.textContent = message;
  const safeProgress = Math.max(0, Math.min(100, Math.round(progress)));
  statusProgressLabel.textContent = `${safeProgress}%`;
  statusProgressBar.style.width = `${safeProgress}%`;
}

function hideStatus() {
  statusPanel.classList.add("hidden");
  statusStep.textContent = "";
  statusMessage.textContent = "";
  statusProgressLabel.textContent = "0%";
  statusProgressBar.style.width = "0%";
}

function showError(error) {
  errorMessage.textContent = error?.message || "QuickReels could not finish the job.";
  errorSuggestion.textContent =
    error?.suggestion || "Try again with a public YouTube video that has clear spoken audio.";
  errorState.classList.remove("hidden");
}

function clearError() {
  errorMessage.textContent = "";
  errorSuggestion.textContent = "";
  errorState.classList.add("hidden");
}

function renderWarnings(warnings = []) {
  warningsList.innerHTML = "";
  if (!warnings.length) {
    warningsPanel.classList.add("hidden");
    return;
  }

  warnings.forEach((warning) => {
    const item = document.createElement("li");
    item.textContent = warning;
    warningsList.appendChild(item);
  });
  warningsPanel.classList.remove("hidden");
}

function clearResults() {
  resultMeta.innerHTML = "";
  resultMeta.classList.add("hidden");
  clipsGrid.innerHTML = "";
  clipCount.textContent = "";
  renderWarnings([]);
}

function findTemplate(templateId) {
  return templateCatalog.find((template) => template.id === templateId) || templateCatalog[0];
}

function setSelectValue(element, value) {
  const optionExists = Array.from(element.options).some((option) => option.value === String(value));
  if (optionExists) {
    element.value = String(value);
  }
}

function syncCaptionControls() {
  const disabled = !captionsEnabledInput.checked;
  [captionStyleSelect, captionColorSelect, captionSizeSelect, captionPositionSelect, captionAnimationSelect].forEach((element) => {
    element.disabled = disabled;
    element.classList.toggle("opacity-50", disabled);
    element.classList.toggle("cursor-not-allowed", disabled);
  });
}

function updateTemplateDescription(templateId) {
  const template = findTemplate(templateId);
  templateDescription.textContent =
    template?.description ||
    "Template presets can prefill the controls below, and you can still tweak them before generating.";
}

function applyTemplateDefaults(templateId) {
  const template = findTemplate(templateId);
  const defaults = template?.defaults || {};

  setSelectValue(focusSelect, defaults.focus);
  setSelectValue(clipLengthSelect, defaults.clip_length_seconds);
  setSelectValue(maxClipsSelect, defaults.max_clips);
  setSelectValue(editStyleSelect, defaults.edit_style);
  captionsEnabledInput.checked = Boolean(defaults.captions_enabled);
  setSelectValue(captionStyleSelect, defaults.caption_style);
  setSelectValue(captionColorSelect, defaults.caption_color);
  setSelectValue(captionSizeSelect, defaults.caption_size);
  setSelectValue(captionPositionSelect, defaults.caption_position);
  setSelectValue(captionAnimationSelect, defaults.caption_animation);
  setSelectValue(backgroundStyleSelect, defaults.background_style);
  setSelectValue(zoomStyleSelect, defaults.zoom_style);

  syncCaptionControls();
  updateTemplateDescription(templateId);
}

function populateTemplateOptions(templates) {
  templateCatalog = templates?.length ? templates : FALLBACK_TEMPLATES;
  templateSelect.innerHTML = "";

  templateCatalog.forEach((template) => {
    const option = document.createElement("option");
    option.value = template.id;
    option.textContent = template.label;
    templateSelect.appendChild(option);
  });

  setSelectValue(templateSelect, "custom");
  updateTemplateDescription(templateSelect.value);
}

async function loadTemplates() {
  try {
    const response = await fetch(`${API_BASE}/templates`);
    const data = await response.json();
    if (!response.ok) {
      throw new Error("Template presets could not be loaded.");
    }
    populateTemplateOptions(data.templates || FALLBACK_TEMPLATES);
  } catch (error) {
    populateTemplateOptions(FALLBACK_TEMPLATES);
  }
}

function getGenerationOptions() {
  return {
    template: templateSelect.value,
    focus: focusSelect.value,
    clip_length_seconds: Number(clipLengthSelect.value),
    max_clips: Number(maxClipsSelect.value),
    edit_style: editStyleSelect.value,
    captions_enabled: captionsEnabledInput.checked,
    caption_style: captionStyleSelect.value,
    caption_color: captionColorSelect.value,
    caption_size: captionSizeSelect.value,
    caption_position: captionPositionSelect.value,
    caption_animation: captionAnimationSelect.value,
    background_style: backgroundStyleSelect.value,
    zoom_style: zoomStyleSelect.value,
    vertical_output: true,
  };
}

function renderResults(result, warnings = []) {
  const clips = result.clips || [];
  const options = result.options || {};
  const template = findTemplate(options.template || "custom");
  clipCount.textContent = `${clips.length} clip${clips.length === 1 ? "" : "s"} ready`;

  resultMeta.innerHTML = `
    <div class="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
      <div>
        <p class="text-lg font-semibold text-white">${result.video_title || "Processed video"}</p>
        <p class="mt-1 text-slate-400">
          Job ${result.job_id}
          &middot; Source length: ${result.source_duration_label}
          &middot; Transcript segments: ${result.transcript_segments}
          &middot; Scoring mode: ${result.scoring_mode}
        </p>
        <p class="mt-2 text-slate-400">
          Template: ${template?.label || options.template || "Custom"}
          &middot; ${options.focus || "hooks"} focus
          &middot; ${options.clip_length_seconds || 30}s target
          &middot; ${options.edit_style || "punchy"} edit
          &middot; ${options.background_style || "standard"} background
          &middot; ${options.zoom_style || "gentle"} zoom
        </p>
        <p class="mt-2 text-slate-400">
          Captions: ${
            options.captions_enabled
              ? `${options.caption_size || "medium"} ${options.caption_style} ${options.caption_color} at ${options.caption_position} with ${options.caption_animation}`
              : "off"
          }
        </p>
      </div>
      <p class="text-slate-400">Each clip below includes timing, score, and the hook reason used for selection.</p>
    </div>
  `;
  resultMeta.classList.remove("hidden");
  renderWarnings(warnings.length ? warnings : result.warnings || []);

  clips.forEach((clip, index) => {
    const clipUrl = `${API_BASE}${clip.url}`;
    const card = document.createElement("article");
    card.className =
      "overflow-hidden rounded-3xl border border-slate-800 bg-slate-900 shadow-lg shadow-black/20";
    card.innerHTML = `
      <div class="border-b border-slate-800 px-4 py-4">
        <div class="flex items-start justify-between gap-4">
          <div>
            <p class="font-semibold text-white">Clip ${index + 1}</p>
            <p class="mt-1 text-xs text-slate-400">${clip.name}</p>
          </div>
          <span class="rounded-full border border-cyan-400/30 bg-cyan-400/10 px-3 py-1 text-xs font-semibold text-cyan-200">
            Score ${clip.score}
          </span>
        </div>
        <div class="mt-3 grid grid-cols-3 gap-2 text-xs text-slate-400">
          <div>
            <p class="uppercase tracking-wide text-slate-500">Start</p>
            <p class="mt-1 text-sm text-slate-200">${clip.start_label || formatSeconds(clip.start)}</p>
          </div>
          <div>
            <p class="uppercase tracking-wide text-slate-500">End</p>
            <p class="mt-1 text-sm text-slate-200">${clip.end_label || formatSeconds(clip.end)}</p>
          </div>
          <div>
            <p class="uppercase tracking-wide text-slate-500">Duration</p>
            <p class="mt-1 text-sm text-slate-200">${clip.duration_label || formatSeconds(clip.duration)}</p>
          </div>
        </div>
        <div class="mt-3 rounded-2xl border border-slate-800 bg-slate-950/70 px-3 py-3 text-sm text-slate-300">
          <p class="font-semibold text-white">${clip.hook || "Selected hook"}</p>
          <p class="mt-1 text-slate-400">${clip.reason || "Chosen as a strong standalone short-form moment."}</p>
        </div>
      </div>
      <video controls preload="metadata" class="aspect-[9/16] w-full bg-black" src="${clipUrl}"></video>
      <div class="flex items-center justify-between px-4 py-4">
        <span class="text-sm text-slate-400">${template?.label || "Reel-ready export"}</span>
        <a
          href="${clipUrl}"
          download="${clip.name}"
          class="rounded-full bg-cyan-400 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-cyan-300"
        >
          Download
        </a>
      </div>
    `;
    clipsGrid.appendChild(card);
  });
}

async function fetchJob(jobId) {
  const response = await fetch(`${API_BASE}/jobs/${jobId}`);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "Could not fetch the job status.");
  }
  return data;
}

async function pollJob(jobId) {
  try {
    const job = await fetchJob(jobId);
    showStatus(
      job.step ? job.step.charAt(0).toUpperCase() + job.step.slice(1) : "Processing",
      job.message || "Working on your video...",
      job.progress || 0
    );

    if (job.warnings?.length) {
      renderWarnings(job.warnings);
    }

    if (job.status === "completed") {
      clearPolling();
      toggleLoading(false);
      renderResults(job.result, job.warnings || []);
      showStatus("Completed", job.message || "Your clips are ready.", 100);
      return;
    }

    if (job.status === "failed") {
      clearPolling();
      toggleLoading(false);
      showError(job.error || { message: job.message });
      showStatus("Failed", job.message || "The job failed.", 100);
      return;
    }

    activePollTimeout = window.setTimeout(() => pollJob(jobId), POLL_INTERVAL_MS);
  } catch (error) {
    clearPolling();
    toggleLoading(false);
    showError({
      message: error.message || "Could not retrieve job progress.",
      suggestion: "Check that the backend is still running on http://127.0.0.1:8000 and try again.",
    });
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearPolling();
  clearError();
  clearResults();
  hideStatus();

  const youtubeUrl = urlInput.value.trim();
  if (!youtubeUrl) {
    showError({ message: "Please enter a valid YouTube URL." });
    return;
  }

  const generationOptions = getGenerationOptions();

  toggleLoading(true);
  showStatus(
    "Queued",
    `Submitting the video with the ${findTemplate(generationOptions.template)?.label || generationOptions.template} preset...`,
    2
  );

  try {
    const response = await fetch(`${API_BASE}/process`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        youtube_url: youtubeUrl,
        options: generationOptions,
      }),
    });

    const data = await response.json();
    if (!response.ok) {
      const detail = data.detail || {};
      showError(detail);
      toggleLoading(false);
      return;
    }

    showStatus(
      data.step ? data.step.charAt(0).toUpperCase() + data.step.slice(1) : "Queued",
      data.message || "Job accepted. Starting soon...",
      data.progress || 1
    );
    pollJob(data.job_id);
  } catch (error) {
    toggleLoading(false);
    showError({
      message: error.message || "Could not reach the QuickReels backend.",
      suggestion: "Make sure the local server is running, then try again.",
    });
  }
});

templateSelect.addEventListener("change", () => {
  applyTemplateDefaults(templateSelect.value);
});

captionsEnabledInput.addEventListener("change", syncCaptionControls);

loadTemplates().then(() => {
  updateTemplateDescription(templateSelect.value);
  syncCaptionControls();
});
