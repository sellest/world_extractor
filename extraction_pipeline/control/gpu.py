"""
NVIDIA GPU detection for the Setup tab — nvidia-smi only (see
WORLD_INDEX design discussion: AMD/Intel VRAM reporting has no
reliable cross-platform story on Windows, so it's out of scope).
"""
from __future__ import annotations

import subprocess


def detect_nvidia_gpu() -> dict | None:
    """The first NVIDIA GPU's name and total VRAM (MiB), or None if
    nvidia-smi isn't on PATH, isn't an NVIDIA system, or times out."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None

    first_line = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    if not first_line:
        return None
    name, _, vram_mb = first_line.partition(",")
    try:
        vram_mb = int(vram_mb.strip())
    except ValueError:
        return None
    return {"name": name.strip(), "vram_mb": vram_mb, "vram_gb": round(vram_mb / 1024, 1)}
