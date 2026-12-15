"""Terminal UI helpers with ANSI auto-detection and plain ASCII fallbacks."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    stream = getattr(sys, "stdout", None)
    if stream is None or not callable(getattr(stream, "isatty", None)) or not stream.isatty():
        return False
    if sys.platform == "win32":
        # Windows 10+ supports VT sequences in modern terminals; enable defensively if available.
        return bool(
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM")
            or sys.getwindowsversion().major >= 10
        )
    return True


class ConsoleUI:
    """Clean, dependency-free terminal UI supporting non-ANSI environments."""

    def __init__(
        self,
        *,
        use_color: bool | None = None,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.use_color = _supports_color() if use_color is None else use_color
        self._input = input_fn
        self._out = output_fn

    def _c(self, code: str, text: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def banner(self, version: str) -> None:
        self._out("")
        self._out(self._c("1;36", "MSJR — MineScript Java Runtime"))
        self._out(self._c("37", f"Version {version} | Made by Syntax Studios"))
        self._out(self._c("90", "Designing the future. | https://syntax-studios.org"))
        self._out(self._c("90", "=" * 56))

    def completion_banner(self, title: str, *, summary_lines: Sequence[str] = ()) -> None:
        self._out("")
        self._out(self._c("90", "=" * 56))
        self._out(self._c("1;32", title))
        for line in summary_lines:
            self._out(f"  {line}")
        self._out("")
        self._out(self._c("36", "Made by Syntax Studios — Designing the future."))
        self._out(self._c("90", "Website:    https://syntax-studios.org"))
        self._out(self._c("90", "Repository: https://github.com/Syntaxerrorontop/minescript"))
        self._out(self._c("90", "=" * 56))

    def info(self, message: str) -> None:
        self._out(f"{self._c('36', '[INFO]')} {message}")

    def step(self, message: str) -> None:
        self._out(f"{self._c('34', '[STEP]')} {message}")

    def success(self, message: str) -> None:
        self._out(f"{self._c('32', '[PASS]')} {message}")

    def warn(self, message: str) -> None:
        self._out(f"{self._c('33', '[WARN]')} {message}")

    def error(self, message: str) -> None:
        self._out(f"{self._c('31', '[FAIL]')} {message}")

    def prompt_text(self, prompt: str, default: str | None = None) -> str:
        suffix = f" [{default}]" if default else ""
        raw = self._input(f"{prompt}{suffix}: ").strip()
        if not raw and default is not None:
            return default
        return raw

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        while True:
            raw = self._input(f"{prompt} [{hint}]: ").strip().lower()
            if not raw:
                return default
            if raw in {"y", "yes"}:
                return True
            if raw in {"n", "no"}:
                return False
            self.warn("Please answer 'y' or 'n'.")

    def choose(
        self,
        title: str,
        options: Sequence[str],
        *,
        zero_label: str = "Exit",
    ) -> int:
        self._out("")
        self._out(self._c("1", title))
        self._out("")
        for idx, label in enumerate(options, start=1):
            self._out(f"  [{idx}] {label}")
        self._out(f"  [0] {zero_label}")
        self._out("")
        while True:
            raw = self._input("Select option: ").strip()
            try:
                choice = int(raw)
            except ValueError:
                self.warn("Enter a valid number.")
                continue
            if 0 <= choice <= len(options):
                return choice
            self.warn(f"Choose a number between 0 and {len(options)}.")
