"""Static vocabularies: expertise areas, priorities and the simulated engine's demo scenarios."""

from __future__ import annotations

from .config import Settings

AREAS: dict[str, str] = {
    "finance": "Finance",
    "healthcare": "Healthcare",
    "data_analysis": "Data analysis",
    "operations": "Operations",
    "legal": "Legal",
}

PRIORITIES: dict[str, str] = {"urgent": "Urgent", "high": "High", "normal": "Normal", "low": "Low"}

SCENARIO_KEYS = ("random", "fast", "slow", "no_match", "never", "first_hangs", "late")


def _s(x: float) -> str:
    return f"{x:.0f}" if x >= 10 or x == int(x) else f"{x:.1f}"


def scenario_catalog(settings: Settings) -> list[dict[str, str]]:
    """Human-readable descriptions of each simulated engine behaviour, using the live settings."""
    lo, hi = settings.engine_min_delay, settings.engine_max_delay
    hang = round(settings.engine_hang_rate * 100)
    return [
        {"key": "random", "label": "Realistic",
         "description": f"Each request: {hang}% never answer; the rest answer in {_s(lo)}–{_s(hi)} s."},
        {"key": "fast", "label": "Quick match", "description": f"Answers with a match after ~{_s(lo)} s."},
        {"key": "slow", "label": "Slow match", "description": f"Answers with a match after ~{_s(hi * 0.9)} s."},
        {"key": "no_match", "label": "No match", "description": f"Answers “no match” after ~{_s(lo * 1.2)} s."},
        {"key": "never", "label": "Never answers", "description": "No request for this task ever gets an answer."},
        {"key": "first_hangs", "label": "First request lost",
         "description": f"The first request never answers; later ones answer in {_s(lo)}–{_s(lo * 2)} s."},
        {"key": "late", "label": "Very late answer",
         "description": f"The first request answers after ~{_s(hi * 2.25)} s; later ones never answer."},
    ]
