"""Parse --model/--thinking and write a per-run Pi settings overlay."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.home import Home
from cli.run_store import RunRef

THINKING_LEVELS = frozenset({"off", "minimal", "low", "medium", "high", "xhigh", "max"})


@dataclass(frozen=True)
class PiModel:
    provider: str | None
    model: str | None
    thinking: str | None

    @property
    def model_flag(self) -> str | None:
        if not self.model:
            return None
        if self.provider:
            return f"{self.provider}/{self.model}"
        return self.model


def parse_model(raw: str | None, *, thinking: str | None = None) -> PiModel:
    provider = None
    model = None
    think = (thinking or "").strip() or None
    text = (raw or "").strip()
    if text:
        if ":" in text:
            base, suffix = text.rsplit(":", 1)
            if suffix in THINKING_LEVELS:
                text = base
                think = think or suffix
        if "/" in text:
            provider, model = text.split("/", 1)
            provider = provider.strip() or None
            model = model.strip() or None
        else:
            model = text
    return PiModel(provider=provider, model=model, thinking=think)


def load_machine_settings(home: Home) -> dict[str, Any]:
    path = home.pi_path("settings.json")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def apply_model(settings: dict[str, Any], spec: PiModel) -> dict[str, Any]:
    out = dict(settings)
    if spec.provider:
        out["defaultProvider"] = spec.provider
        out["teammateDefaultProvider"] = spec.provider
    if spec.model:
        out["defaultModel"] = spec.model
        out["teammateDefaultModel"] = spec.model
    if spec.thinking:
        out["defaultThinkingLevel"] = spec.thinking
        out["teammateDefaultThinkingLevel"] = spec.thinking
    return out


def write_run_settings(home: Home, ref: RunRef, spec: PiModel) -> Path:
    dest = ref.engine_dir / "settings.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps(apply_model(load_machine_settings(home), spec), indent=2) + "\n",
        encoding="utf-8",
    )
    return dest
