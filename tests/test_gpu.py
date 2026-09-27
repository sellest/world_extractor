import subprocess

import pytest

from extraction_pipeline.control import gpu


class _FakeCompleted:
    def __init__(self, stdout: str):
        self.stdout = stdout


def _patch_run(monkeypatch, fn):
    monkeypatch.setattr(gpu.subprocess, "run", fn)


def test_detects_a_single_gpu(monkeypatch):
    _patch_run(monkeypatch, lambda *a, **k: _FakeCompleted("NVIDIA GeForce RTX 5090, 32607\n"))
    info = gpu.detect_nvidia_gpu()
    assert info == {"name": "NVIDIA GeForce RTX 5090", "vram_mb": 32607, "vram_gb": 31.8}


def test_takes_the_first_gpu_when_several_are_listed(monkeypatch):
    _patch_run(monkeypatch, lambda *a, **k: _FakeCompleted("RTX 5090, 32607\nRTX 3060, 12288\n"))
    info = gpu.detect_nvidia_gpu()
    assert info["name"] == "RTX 5090"


def test_returns_none_when_nvidia_smi_is_not_on_path(monkeypatch):
    def raise_missing(*a, **k):
        raise FileNotFoundError()
    _patch_run(monkeypatch, raise_missing)
    assert gpu.detect_nvidia_gpu() is None


def test_returns_none_when_nvidia_smi_errors(monkeypatch):
    def raise_error(*a, **k):
        raise subprocess.CalledProcessError(1, "nvidia-smi")
    _patch_run(monkeypatch, raise_error)
    assert gpu.detect_nvidia_gpu() is None


def test_returns_none_when_nvidia_smi_times_out(monkeypatch):
    def raise_timeout(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 5)
    _patch_run(monkeypatch, raise_timeout)
    assert gpu.detect_nvidia_gpu() is None


def test_returns_none_on_empty_output(monkeypatch):
    _patch_run(monkeypatch, lambda *a, **k: _FakeCompleted("\n"))
    assert gpu.detect_nvidia_gpu() is None
