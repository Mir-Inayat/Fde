"""Minimal Sarvam AI SDK smoke check (reads SARVAM_API_KEY from .env)."""
from __future__ import annotations

import os
from pathlib import Path
from sarvamai import SarvamAI


def _load_env_key(name: str) -> str:
    val = os.getenv(name, "")
    if val:
        return val
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError(f"{name} not found in environment or .env")


def main() -> None:
    client = SarvamAI(api_subscription_key=_load_env_key("SARVAM_API_KEY"))
    resp = client.chat.completions(
        model="sarvam-105b-conversations",
        messages=[{"role": "user", "content": "Reply with exactly: SARVAM_OK"}],
    )
    print("Sarvam chat response:", resp.choices[0].message.content)


if __name__ == "__main__":
    main()
