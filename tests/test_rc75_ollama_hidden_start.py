"""2.0.0-rc75: starting Ollama opens no black windows and does not compete with its own program."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from content_agent import local_ai_runtime_v1_2_2 as local
from content_agent.ollama_client import OllamaError

# What Ollama does while it looks for a graphics card: a console program starts another one
# and says nothing about windows. The inner one reports whether its console can be seen.
INNER = """
import ctypes, sys
kernel, user = ctypes.windll.kernel32, ctypes.windll.user32
kernel.GetConsoleWindow.restype = ctypes.c_void_p
user.IsWindowVisible.argtypes = [ctypes.c_void_p]
window = kernel.GetConsoleWindow()
seen = bool(window and user.IsWindowVisible(window))
open(sys.argv[1], "w").write("visible" if seen else "hidden")
"""
OUTER = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]], check=True)"


def _installed(folder: Path, *names: str) -> Path:
    for name in names:
        (folder / name).write_bytes(b"")
    return folder / "ollama.exe"


class Computer:
    """A computer with its own clock on which Ollama answers when `answers(started, now)` says so."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, executable: Path, answers) -> None:
        self.now = 1000.0
        self.started: list[list[str]] = []

        def models(timeout: int = 3) -> list[str]:
            if not answers(self.started, self.now):
                raise OllamaError("offline")
            return ["gemma3:12b"]

        def sleep(seconds: float) -> None:
            self.now += seconds

        monkeypatch.setattr(local, "time", SimpleNamespace(monotonic=lambda: self.now, sleep=sleep))
        monkeypatch.setattr(local, "_LAST_START_ATTEMPT", 0.0)
        monkeypatch.setattr(local, "_FAILED_STARTS", 0)
        monkeypatch.setattr(local, "find_ollama_executable", lambda: executable)
        monkeypatch.setattr(local, "_list_ollama_models", models)
        monkeypatch.setattr(local, "_hidden_popen", lambda command, cwd=None: self.started.append(command))


def test_own_program_of_ollama_comes_first_and_without_a_window(tmp_path: Path) -> None:
    executable = _installed(tmp_path, "ollama.exe", "ollama app.exe")
    assert local._ollama_start_commands(executable) == [
        [str(tmp_path / "ollama app.exe"), "--hide", "--fast-startup"],
        [str(executable), "serve"],
    ]


def test_server_is_started_directly_when_the_program_is_missing(tmp_path: Path) -> None:
    executable = _installed(tmp_path, "ollama.exe")
    assert local._ollama_start_commands(executable) == [[str(executable), "serve"]]


def test_slow_start_is_waited_for_and_made_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """16 seconds: the old limit of 15 was shorter than one start of the operator laptop."""
    executable = _installed(tmp_path, "ollama.exe", "ollama app.exe")
    computer = Computer(monkeypatch, executable, lambda started, now: now >= 1016.0)
    assert local.start_installed_ollama() == (executable, True)
    assert computer.started == local._ollama_start_commands(executable)[:1]


def test_next_try_starts_the_server_when_the_program_gave_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = _installed(tmp_path, "ollama.exe", "ollama app.exe")
    program, server = local._ollama_start_commands(executable)
    computer = Computer(monkeypatch, executable, lambda started, now: server in started)
    with pytest.raises(local.LocalAIRuntimeError):
        local.start_installed_ollama()
    assert computer.started == [program]
    assert local.start_installed_ollama() == (executable, True)
    assert computer.started == [program, server]
    assert local._FAILED_STARTS == 0


def test_started_program_finds_the_files_of_its_own_folder(tmp_path: Path) -> None:
    """The tray program of Ollama looks for its server on PATH only."""
    report = tmp_path / "path.txt"
    code = "import os, sys; open(sys.argv[1], 'w', encoding='utf-8').write(os.environ['PATH'])"
    process = local._hidden_popen([sys.executable, "-c", code, str(report)], cwd=tmp_path)
    assert process.wait(timeout=60) == 0
    assert report.read_text(encoding="utf-8").split(os.pathsep) == [str(tmp_path), *os.environ["PATH"].split(os.pathsep)]


@pytest.mark.skipif(os.name != "nt", reason="console windows exist only on Windows")
def test_helpers_of_the_started_program_open_no_window(tmp_path: Path) -> None:
    report = tmp_path / "window.txt"
    process = local._hidden_popen([sys.executable, "-c", OUTER, INNER, str(report)], cwd=tmp_path)
    assert process.wait(timeout=60) == 0
    assert report.read_text() == "hidden"
