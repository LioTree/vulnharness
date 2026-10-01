#!/usr/bin/env python3
"""Translate the shared provider/model value to Codex's model-only CLI form."""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path


class ModelConfigError(ValueError):
    """The shared model cannot be represented by this Codex profile."""


def resolve_codex_model(user_model: str, config_path: Path) -> str:
    value = str(user_model)
    if not value or value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ModelConfigError("VULNHARNESS_MODEL must be a non-empty provider/model value")

    provider, separator, model = value.partition("/")
    if not separator or not provider or not model:
        raise ModelConfigError(
            "VULNHARNESS_MODEL must include provider/model for the Codex adapter"
        )
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ModelConfigError(f"cannot read Codex model provider from {config_path}: {error}") from error

    configured_provider = config.get("model_provider")
    if not isinstance(configured_provider, str) or not configured_provider:
        raise ModelConfigError(f"Codex config {config_path} has no model_provider")
    if provider != configured_provider:
        raise ModelConfigError(
            f"requested provider {provider!r} does not match Codex model_provider "
            f"{configured_provider!r}"
        )
    return model


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("user_model")
    parser.add_argument("config", type=Path)
    args = parser.parse_args(argv)
    try:
        print(resolve_codex_model(args.user_model, args.config))
    except ModelConfigError as error:
        print(f"codex adapter: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
