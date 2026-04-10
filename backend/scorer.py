import json
import os
import re
from statistics import mean
from typing import Callable, List, Optional, Tuple

import requests

from backend.utils import get_logger


logger = get_logger(__name__)
StatusCallback = Optional[Callable[[str, str, Optional[float]], None]]


try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None


FOCUS_GUIDANCE = {
    "hooks": "Prioritize moments with immediate curiosity, surprise, conflict, twists, strong claims, or quotable openings.",
    "funny": "Prioritize punchlines, awkward surprises, reactions, absurd lines, teasing, roasting, or laughter-worthy beats.",
    "story": "Prioritize story turns, escalating tension, reveals, reversals, confessions, and emotionally satisfying payoffs.",
    "educational": "Prioritize crisp insights, contrarian tips, surprising facts, strong explanations, and instantly useful value.",
    "motivational": "Prioritize inspiring lines, conviction, transformation, challenge, resilience, or emotionally uplifting payoff.",
}

EDIT_STYLE_GUIDANCE = {
    "clean": "Clean edit. Choose clips that already stand on their own without needing many effects.",
    "punchy": "Punchy social edit. Favor fast hooks, strong statements, and compact moments with instant retention.",
    "cinematic": "Cinematic edit. Favor emotionally resonant, visually coherent, payoff-driven moments.",
    "meme": "Meme-style edit. Favor bold reactions, funny lines, shocking turns, and instantly shareable moments.",
}

TEMPLATE_GUIDANCE = {
    "custom": "Use the creative brief exactly as provided.",
    "podcast_motivation": (
        "Select moments that feel like a punchy motivational podcast short: quotable direct-address lines, "
        "challenge, contrast, conviction, life lessons, emotional pressure, or a satisfying motivational payoff."
    ),
    "story_reaction": (
        "Select moments that feel like a fast POV or reaction short: an immediate setup, a funny or dramatic twist, "
        "clear context within seconds, and a payoff that lands even for viewers who never saw the full video."
    ),
}

MINIMUM_WINDOW_SCORE = {
    "hooks": 4.8,
    "funny": 4.8,
    "story": 4.7,
    "educational": 4.2,
    "motivational": 4.5,
}

ENGAGEMENT_KEYWORDS = {
    "crazy": 1.8,
    "insane": 1.8,
    "you won't believe": 2.6,
    "you'll never guess": 2.3,
    "youll never guess": 2.3,
    "secret": 1.3,
    "shocking": 1.9,
    "viral": 1.2,
    "unbelievable": 1.8,
    "watch this": 1.5,
    "wait for it": 1.8,
    "plot twist": 2.0,
    "epic": 1.1,
    "hack": 1.4,
    "mistake": 1.0,
    "truth": 0.9,
    "impossible": 1.4,
    "suddenly": 1.5,
    "then": 0.6,
    "but": 0.7,
    "however": 0.8,
    "turned out": 1.5,
    "and then": 1.0,
    "no way": 1.6,
    "actually": 0.8,
    "listen": 1.0,
    "here's why": 1.3,
}

FOCUS_KEYWORDS = {
    "hooks": ["why", "how", "what happened", "turns out", "secret", "wait", "suddenly"],
    "funny": ["funny", "laugh", "hilarious", "joke", "roast", "meme", "awkward"],
    "story": ["then", "suddenly", "after that", "turned out", "finally", "realized", "because"],
    "educational": ["how", "why", "tip", "mistake", "learn", "lesson", "because", "step"],
    "motivational": ["can", "never", "believe", "challenge", "hard", "keep going", "dream", "prove"],
}

TEMPLATE_KEYWORDS = {
    "podcast_motivation": [
        "you",
        "your",
        "discipline",
        "comfort",
        "fear",
        "success",
        "mindset",
        "hard",
        "growth",
        "nobody",
        "most people",
        "excuse",
        "consistency",
        "prove",
        "become",
    ],
    "story_reaction": [
        "pov",
        "then",
        "suddenly",
        "found out",
        "turns out",
        "when i",
        "when you",
        "online",
        "reaction",
        "awkward",
        "crazy",
        "funny",
    ],
}

FILLER_PATTERNS = [
    r"\bsubscribe\b",
    r"\blike and subscribe\b",
    r"\bwelcome back\b",
    r"\bin this video\b",
    r"\btoday we(?:'|’)re going to\b",
    r"\bfirst of all\b",
    r"\bokay guys\b",
    r"\bso yeah\b",
    r"\bbefore we start\b",
]

SEGMENT_PROMPT_TEMPLATE = """
You are an elite short-form video editor selecting moments for a social clip.

Creative brief:
- Template: {template_label}
- Focus: {focus}
- Target length: about {clip_length_seconds} seconds
- Edit style: {edit_style}
- Captions enabled: {captions_enabled}
- Template guidance: {template_guidance}
- Edit guidance: {edit_guidance}

Instructions:
- Reward immediate hook in the opening seconds
- Reward curiosity, surprise, payoff, conflict, humor, emotion, or a strong useful insight
- Reward lines that make sense without needing a lot of earlier context
- Reward quotable phrasing, direct address, bold claims, or clean sentence completion
- Penalize greetings, scene-setting, repetitive filler, sponsor-style language, and incomplete setup without payoff

Rate each segment from 1 to 10 and return ONLY a JSON array of numbers in the same order.

Segments:
{segments}
""".strip()

CANDIDATE_PROMPT_TEMPLATE = """
You are an elite social video editor choosing the best short clips from a long video.

Creative brief:
- Template: {template_label}
- Focus: {focus}
- Target length: about {clip_length_seconds} seconds
- Edit style: {edit_style}
- Caption style: {caption_style}
- Caption color: {caption_color}
- Caption position: {caption_position}
- Template guidance: {template_guidance}
- Edit guidance: {edit_guidance}

Selection rules:
- The first 1 to 3 seconds must feel like a hook
- The clip should feel understandable even without much prior context
- Reward surprise, tension, humor, emotion, payoff, quotable phrasing, or high-value insight
- Reward clips where the opening line feels instantly postable as a Short caption
- Penalize slow setup, filler, low-energy exposition, housekeeping, weak openings, or clips that end without payoff

Return ONLY a JSON array like:
[
  {{"candidate": 1, "score": 8.7, "hook": "short hook phrase", "reason": "why this works"}}
]

Candidates:
{candidates}
""".strip()


def clamp(value: float, minimum: float = 1.0, maximum: float = 10.0) -> float:
    return max(minimum, min(maximum, value))


def safe_content_from_response(response_json: dict) -> str:
    choices = response_json.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    if content is None:
        return ""
    return str(content)


def build_context_window(segments: List[dict], index: int) -> str:
    start_index = max(0, index - 1)
    end_index = min(len(segments), index + 2)
    return " ".join(segment["text"] for segment in segments[start_index:end_index]).strip()


def extract_numeric_scores(raw_value: Optional[str], expected_count: int) -> Optional[List[float]]:
    if not raw_value:
        return None

    candidate = raw_value.strip()
    if "[" in candidate and "]" in candidate:
        candidate = candidate[candidate.find("[") : candidate.rfind("]") + 1]

    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, list) and len(parsed) == expected_count:
            return [clamp(float(item)) for item in parsed]
    except Exception:
        pass

    matches = re.findall(r"([1-9](?:\.\d+)?|10(?:\.0+)?)", raw_value)
    if len(matches) < expected_count:
        return None
    return [clamp(float(value)) for value in matches[:expected_count]]


def extract_json_array(raw_value: Optional[str]) -> Optional[list]:
    if not raw_value:
        return None
    candidate = raw_value.strip()
    if "[" not in candidate or "]" not in candidate:
        return None
    candidate = candidate[candidate.find("[") : candidate.rfind("]") + 1]
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


def build_segment_prompt(texts: List[str], options: dict) -> str:
    rendered_segments = "\n".join(
        f'{index + 1}. "{text}"' for index, text in enumerate(texts)
    )
    return SEGMENT_PROMPT_TEMPLATE.format(
        template_label=options["template"].replace("_", " "),
        focus=options["focus"],
        clip_length_seconds=options["clip_length_seconds"],
        edit_style=options["edit_style"],
        captions_enabled="yes" if options["captions_enabled"] else "no",
        template_guidance=TEMPLATE_GUIDANCE.get(options["template"], TEMPLATE_GUIDANCE["custom"]),
        edit_guidance=EDIT_STYLE_GUIDANCE.get(options["edit_style"], EDIT_STYLE_GUIDANCE["punchy"]),
        segments=rendered_segments,
    )


def build_candidate_prompt(candidates: List[dict], options: dict) -> str:
    rendered_candidates = []
    for index, candidate in enumerate(candidates, start=1):
        rendered_candidates.append(
            "\n".join(
                [
                    f"Candidate {index}",
                    f"- Start: {candidate['start']:.2f}s",
                    f"- End: {candidate['end']:.2f}s",
                    f"- Opening: {candidate['opening_text']}",
                    f"- Transcript: {candidate['transcript_text']}",
                ]
            )
        )
    return CANDIDATE_PROMPT_TEMPLATE.format(
        template_label=options["template"].replace("_", " "),
        focus=options["focus"],
        clip_length_seconds=options["clip_length_seconds"],
        edit_style=options["edit_style"],
        caption_style=options["caption_style"],
        caption_color=options["caption_color"],
        caption_position=options["caption_position"],
        template_guidance=TEMPLATE_GUIDANCE.get(options["template"], TEMPLATE_GUIDANCE["custom"]),
        edit_guidance=EDIT_STYLE_GUIDANCE.get(options["edit_style"], EDIT_STYLE_GUIDANCE["punchy"]),
        candidates="\n\n".join(rendered_candidates),
    )


def focus_relevance(text: str, focus: str) -> float:
    lowered = text.lower()
    score = 0.0
    for phrase in FOCUS_KEYWORDS.get(focus, []):
        if phrase in lowered:
            score += 0.6
    return score


def template_relevance(text: str, template: str) -> float:
    lowered = text.lower()
    score = 0.0
    for phrase in TEMPLATE_KEYWORDS.get(template, []):
        if phrase in lowered:
            score += 0.35 if " " in phrase else 0.2
    return score


def setup_penalty(text: str) -> float:
    lowered = text.lower()
    penalty = 0.0
    for pattern in FILLER_PATTERNS:
        if re.search(pattern, lowered):
            penalty += 1.2
    return penalty


def hook_signal(text: str) -> float:
    lowered = text.lower()
    opening = " ".join(re.findall(r"\b[\w']+\b", lowered)[:12])
    score = 0.0
    if "?" in text:
        score += 1.0
    if "!" in text:
        score += 0.6
    for phrase, weight in ENGAGEMENT_KEYWORDS.items():
        if phrase in opening or phrase in lowered:
            score += min(weight, 1.8)
    if any(word in opening for word in ["why", "how", "what", "when", "wait", "imagine", "listen"]):
        score += 0.8
    return score


def payoff_signal(text: str) -> float:
    lowered = text.lower()
    score = 0.0
    for phrase in ["and then", "turned out", "so", "because", "finally", "that's why", "which means", "the result"]:
        if phrase in lowered:
            score += 0.6
    if "!" in text:
        score += 0.4
    return score


def direct_address_signal(text: str) -> float:
    lowered = text.lower()
    score = 0.0
    if re.search(r"\byou\b|\byour\b|\byou're\b|\byoull\b|\byou'll\b", lowered):
        score += 0.8
    if re.search(r"\bif you\b|\bwhen you\b|\bthe reason\b|\bnobody\b|\bmost people\b", lowered):
        score += 0.8
    if re.search(r"\b(stop|start|remember|listen|realize|think about|understand)\b", lowered):
        score += 0.5
    return score


def standalone_signal(text: str) -> float:
    lowered = text.lower().strip()
    score = 0.0
    if len(re.findall(r"\b[\w']+\b", lowered)) >= 8:
        score += 0.5
    if lowered.endswith((".", "!", "?")):
        score += 0.4
    if not re.search(r"^\s*(and|but|so|then|because)\b", lowered):
        score += 0.5
    return score


def rule_based_components(text: str, options: dict) -> Tuple[float, float, float]:
    lowered = re.sub(r"\s+", " ", text.lower())
    words = re.findall(r"\b[\w']+\b", lowered)
    word_count = len(words)

    keyword_boost = 0.0
    for phrase, weight in ENGAGEMENT_KEYWORDS.items():
        if phrase in lowered:
            keyword_boost += weight

    punctuation_boost = 0.6 if "!" in text or "?" in text else 0.0
    hook_component = clamp(3.0 + keyword_boost + punctuation_boost + hook_signal(text))
    length_component = clamp(2.2 + min(word_count / 2.8, 6.5))
    focus_component = clamp(2.5 + (focus_relevance(text, options["focus"]) * 1.8))
    template_component = clamp(
        2.4
        + (template_relevance(text, options["template"]) * 1.6)
        + direct_address_signal(text)
        + standalone_signal(text)
    )
    filler = setup_penalty(text)
    combined_rule_score = clamp(
        (hook_component * 0.45)
        + (length_component * 0.2)
        + (focus_component * 0.2)
        + (template_component * 0.15)
        - filler
    )
    return combined_rule_score, hook_component, focus_component


def call_openrouter(prompt: str, *, max_tokens: int, timeout: int = 45) -> str:
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        return ""

    payload = {
        "model": os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": os.getenv("OPENROUTER_REFERER", "http://localhost"),
        "X-Title": "QuickReels AI",
    }
    response = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers=headers,
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    return safe_content_from_response(response.json())


def call_openai(prompt: str, *, max_output_tokens: int) -> str:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key or OpenAI is None:
        return ""
    client = OpenAI(api_key=api_key)
    response = client.responses.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
        input=prompt,
        temperature=0,
        max_output_tokens=max_output_tokens,
    )
    return response.output_text or ""


def score_segments(
    segments: List[dict],
    options: dict,
    status_callback: StatusCallback = None,
) -> Tuple[List[dict], str, List[str]]:
    scored_segments: List[dict] = []
    warnings: List[str] = []

    requested_mode = "rule-based"
    if os.getenv("OPENROUTER_API_KEY"):
        requested_mode = "openrouter-hybrid"
    elif os.getenv("OPENAI_API_KEY"):
        requested_mode = "openai-hybrid"

    llm_successes = 0
    llm_failures = 0
    batch_size = max(1, int(os.getenv("SCORING_BATCH_SIZE", "6")))
    contextual_texts = [build_context_window(segments, index) for index in range(len(segments))]
    llm_scores: List[Optional[float]] = [None] * len(segments)

    if requested_mode != "rule-based":
        for batch_start in range(0, len(contextual_texts), batch_size):
            batch_texts = contextual_texts[batch_start : batch_start + batch_size]
            prompt = build_segment_prompt(batch_texts, options)
            raw_output = ""
            try:
                if requested_mode == "openrouter-hybrid":
                    raw_output = call_openrouter(prompt, max_tokens=max(30, len(batch_texts) * 8))
                elif requested_mode == "openai-hybrid":
                    raw_output = call_openai(prompt, max_output_tokens=max(40, len(batch_texts) * 10))
            except Exception as exc:  # pragma: no cover
                logger.warning("LLM segment scoring failed: %s", exc)

            batch_scores = extract_numeric_scores(raw_output, len(batch_texts))
            if batch_scores is None:
                llm_failures += len(batch_texts)
            else:
                llm_successes += len(batch_scores)
                for offset, score in enumerate(batch_scores):
                    llm_scores[batch_start + offset] = score

    for index, segment in enumerate(segments):
        contextual_text = contextual_texts[index]
        rule_score, hook_component, focus_component = rule_based_components(
            contextual_text,
            options,
        )

        llm_score = llm_scores[index]
        if llm_score is None:
            final_score = rule_score
            score_source = "rule-based"
        else:
            final_score = clamp(
                (llm_score * 0.65)
                + (hook_component * 0.2)
                + (focus_component * 0.15)
            )
            score_source = requested_mode

        scored_segments.append(
            {
                **segment,
                "score": round(final_score, 2),
                "score_source": score_source,
            }
        )

        if status_callback is not None:
            progress = 60 + (((index + 1) / max(len(segments), 1)) * 14)
            status_callback(
                "scoring",
                f"Scoring segment {index + 1} of {len(segments)} for {options['focus']} moments...",
                progress,
            )

    scoring_mode = requested_mode if llm_successes else "rule-based"
    if requested_mode != "rule-based" and llm_successes == 0:
        warnings.append(
            "AI segment scoring was unavailable for this run, so QuickReels used its local hook detector instead."
        )
    elif requested_mode != "rule-based" and llm_failures > 0:
        warnings.append(
            "Some segment scores fell back to the local hook detector because the AI model was intermittent."
        )

    return scored_segments, scoring_mode, warnings


def build_anchor_window(
    segments: List[dict],
    anchor_index: int,
    target_duration: float,
    min_duration: float,
    max_duration: float,
    buffer_seconds: float,
) -> dict:
    start_index = anchor_index
    end_index = anchor_index

    if anchor_index > 0 and segments[anchor_index - 1]["score"] >= segments[anchor_index]["score"] - 1.0:
        start_index = anchor_index - 1

    while (
        segments[end_index]["end"] - segments[start_index]["start"] < target_duration
        and end_index < len(segments) - 1
    ):
        next_score = segments[end_index + 1]["score"]
        prev_score = segments[start_index - 1]["score"] if start_index > 0 else -1
        if end_index < len(segments) - 1 and (next_score >= prev_score or start_index == anchor_index):
            end_index += 1
        elif start_index > 0:
            start_index -= 1
        else:
            break
        if segments[end_index]["end"] - segments[start_index]["start"] >= max_duration:
            break

    start = max(0.0, segments[start_index]["start"] - buffer_seconds)
    end = min(segments[-1]["end"], segments[end_index]["end"] + buffer_seconds)

    current_duration = end - start
    if current_duration < min_duration:
        extra_needed = min_duration - current_duration
        end = min(segments[-1]["end"], end + extra_needed)
    if end - start > max_duration:
        end = start + max_duration

    return {
        "start_idx": start_index,
        "end_idx": end_index,
        "start": round(start, 2),
        "end": round(end, 2),
    }


def overlap_ratio(window_a: dict, window_b: dict) -> float:
    overlap = max(
        0.0,
        min(window_a["end"], window_b["end"]) - max(window_a["start"], window_b["start"]),
    )
    shortest = min(
        max(window_a["end"] - window_a["start"], 0.01),
        max(window_b["end"] - window_b["start"], 0.01),
    )
    return overlap / shortest


def build_candidate_windows(
    segments: List[dict],
    options: dict,
) -> List[dict]:
    if not segments:
        return []

    target_duration = float(options["clip_length_seconds"])
    min_duration = max(12.0, target_duration * 0.6)
    max_duration = min(60.0, max(target_duration * 1.35, target_duration))
    buffer_seconds = 1.2

    candidate_windows: List[dict] = []
    anchor_indices = [
        index
        for index, _ in sorted(
            enumerate(segments),
            key=lambda item: item[1]["score"],
            reverse=True,
        )[: min(len(segments), 12)]
    ]

    for anchor_index in anchor_indices:
        window = build_anchor_window(
            segments,
            anchor_index,
            target_duration=target_duration,
            min_duration=min_duration,
            max_duration=max_duration,
            buffer_seconds=buffer_seconds,
        )
        candidate_windows.append(window)

    deduped: List[dict] = []
    for window in sorted(candidate_windows, key=lambda item: item["start"]):
        if all(overlap_ratio(window, existing) < 0.65 for existing in deduped):
            deduped.append(window)
    return deduped[:8]


def text_for_window(segments: List[dict], start_idx: int, end_idx: int) -> str:
    return " ".join(segment["text"] for segment in segments[start_idx : end_idx + 1]).strip()


def heuristic_window_score(window: dict, segments: List[dict], options: dict) -> Tuple[float, str, str]:
    window_segments = segments[window["start_idx"] : window["end_idx"] + 1]
    transcript = text_for_window(segments, window["start_idx"], window["end_idx"])
    opening = " ".join(segment["text"] for segment in window_segments[:2]).strip()
    ending = " ".join(segment["text"] for segment in window_segments[-2:]).strip()
    segment_scores = [segment["score"] for segment in window_segments]
    duration = max(window["end"] - window["start"], 1.0)
    target = float(options["clip_length_seconds"])
    closeness = max(0.0, 1 - abs(duration - target) / max(target, 1))

    score = clamp(
        (mean(segment_scores) * 0.55)
        + (max(segment_scores) * 0.2)
        + (hook_signal(opening) * 0.75)
        + (focus_relevance(transcript, options["focus"]) * 0.8)
        + (template_relevance(transcript, options["template"]) * 0.8)
        + (direct_address_signal(opening) * 0.65)
        + (standalone_signal(opening) * 0.5)
        + (payoff_signal(ending) * 0.45)
        + (closeness * 1.1)
        - setup_penalty(opening)
    )
    hook = opening[:80] if opening else transcript[:80]
    reason = (
        f"Strong {options['focus']} moment with a cleaner hook, better standalone wording, "
        f"and a stronger fit for the {options['template'].replace('_', ' ')} template."
    )
    return round(score, 2), hook, reason


def score_candidate_windows_with_llm(
    candidates: List[dict],
    options: dict,
    mode: str,
) -> Optional[List[dict]]:
    if not candidates or mode == "rule-based":
        return None

    prompt = build_candidate_prompt(candidates, options)
    raw_output = ""
    try:
        if mode == "openrouter-hybrid":
            raw_output = call_openrouter(prompt, max_tokens=max(100, len(candidates) * 40), timeout=60)
        elif mode == "openai-hybrid":
            raw_output = call_openai(prompt, max_output_tokens=max(120, len(candidates) * 50))
    except Exception as exc:  # pragma: no cover
        logger.warning("LLM candidate ranking failed: %s", exc)
        return None

    parsed = extract_json_array(raw_output)
    if not parsed:
        return None

    rankings: List[dict] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        candidate_index = item.get("candidate")
        if not isinstance(candidate_index, int):
            continue
        if candidate_index < 1 or candidate_index > len(candidates):
            continue
        rankings.append(
            {
                "candidate_index": candidate_index - 1,
                "score": clamp(float(item.get("score", 5.0))),
                "hook": str(item.get("hook", "")).strip(),
                "reason": str(item.get("reason", "")).strip(),
            }
        )
    return rankings or None


def plan_clip_windows(
    segments: List[dict],
    options: dict,
    scoring_mode: str,
    status_callback: StatusCallback = None,
) -> Tuple[List[dict], List[str]]:
    warnings: List[str] = []
    candidates = build_candidate_windows(segments, options)
    if not candidates:
        return [], warnings

    enriched_candidates: List[dict] = []
    for candidate in candidates:
        transcript = text_for_window(segments, candidate["start_idx"], candidate["end_idx"])
        opening = " ".join(
            segment["text"] for segment in segments[candidate["start_idx"] : min(candidate["end_idx"] + 1, candidate["start_idx"] + 2)]
        ).strip()
        heuristic_score, heuristic_hook, heuristic_reason = heuristic_window_score(candidate, segments, options)
        enriched_candidates.append(
            {
                **candidate,
                "transcript_text": transcript[:900],
                "opening_text": opening[:180],
                "score": heuristic_score,
                "hook": heuristic_hook,
                "reason": heuristic_reason,
            }
        )

    if status_callback is not None:
        status_callback(
            "scoring",
            f"Planning the best {options['focus']} clip windows...",
            76,
        )

    llm_rankings = score_candidate_windows_with_llm(enriched_candidates, options, scoring_mode)
    if llm_rankings is None and scoring_mode != "rule-based":
        warnings.append(
            "Clip window planning fell back to the local selector because the AI ranker was unavailable."
        )
    else:
        ranking_lookup = {item["candidate_index"]: item for item in llm_rankings or []}
        for index, candidate in enumerate(enriched_candidates):
            ranking = ranking_lookup.get(index)
            if ranking:
                candidate["score"] = round(
                    clamp((candidate["score"] * 0.35) + (ranking["score"] * 0.65)),
                    2,
                )
                if ranking["hook"]:
                    candidate["hook"] = ranking["hook"]
                if ranking["reason"]:
                    candidate["reason"] = ranking["reason"]

    ranked = sorted(enriched_candidates, key=lambda item: item["score"], reverse=True)
    selected: List[dict] = []
    minimum_score = MINIMUM_WINDOW_SCORE.get(options["focus"], 4.5)
    for candidate in ranked:
        if candidate["score"] < minimum_score:
            continue
        if all(overlap_ratio(candidate, existing) < 0.65 for existing in selected):
            selected.append(candidate)
        if len(selected) >= int(options["max_clips"]):
            break

    if not selected and ranked:
        warnings.append(
            "QuickReels did not find a strong enough standalone moment for the chosen brief, so it avoided exporting a weak random clip."
        )

    return selected, warnings
