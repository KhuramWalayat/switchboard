"""Runtime settings. Every duration is in seconds and can be overridden from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_path: str = "switchboard.db"

    # Simulated routing engine (stands in for an external service).
    engine_min_delay: float = 5.0
    engine_max_delay: float = 20.0
    engine_hang_rate: float = 0.2
    engine_seed: int | None = None

    # Unresolved-routing policy.
    expected_window: float = 20.0  # beyond this a request is "overdue"
    auto_retry_after: float = 25.0  # no answer this long after the latest request -> send one more (0 = off)
    auto_retry_max: int = 1  # automatic retries per routing round

    supervisor_interval: float = 0.5
    seed_demo_data: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        """Read overrides from SWITCHBOARD_* variables.

        SWITCHBOARD_TIME_SCALE multiplies every engine delay and policy threshold, which is handy
        for demos and end-to-end tests (0.25 turns the 5-20 s window into 1.25-5 s).
        """
        env = os.environ
        scale = float(env.get("SWITCHBOARD_TIME_SCALE", "1"))
        defaults = cls()

        def num(name: str, default: float) -> float:
            return float(env[name]) if name in env else default * scale

        seed = env.get("SWITCHBOARD_ENGINE_SEED")
        return cls(
            db_path=env.get("SWITCHBOARD_DB", defaults.db_path),
            engine_min_delay=num("SWITCHBOARD_ENGINE_MIN_DELAY", defaults.engine_min_delay),
            engine_max_delay=num("SWITCHBOARD_ENGINE_MAX_DELAY", defaults.engine_max_delay),
            engine_hang_rate=float(env.get("SWITCHBOARD_ENGINE_HANG_RATE", defaults.engine_hang_rate)),
            engine_seed=int(seed) if seed else None,
            expected_window=num("SWITCHBOARD_EXPECTED_WINDOW", defaults.expected_window),
            auto_retry_after=num("SWITCHBOARD_AUTO_RETRY_AFTER", defaults.auto_retry_after),
            auto_retry_max=int(env.get("SWITCHBOARD_AUTO_RETRY_MAX", defaults.auto_retry_max)),
            supervisor_interval=float(env.get("SWITCHBOARD_SUPERVISOR_INTERVAL", defaults.supervisor_interval)),
            seed_demo_data=env.get("SWITCHBOARD_SEED", "1") != "0",
        )
