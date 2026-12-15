"""First-class precompilation, DAG resolution, atomic preloading, and chat progress for MSJR."""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import tomllib
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from .version import BRANDING, PRODUCT_VERSION

if TYPE_CHECKING:
    from . import Module, Runtime

__all__ = [
    "ModuleLoadRecord",
    "ModuleManifest",
    "ModuleSpec",
    "PrecompileReport",
    "PreloadCancelToken",
    "PreloadHandle",
    "PreloadProgressEvent",
    "PreloadedModules",
    "ProgressConfig",
    "ProgressReporter",
    "ResolvedModuleGraph",
    "resolve_module_graph",
    "resolve_progress_config",
]

ProgressMode = Literal["chat", "console", "callback", "silent"]
ProgressVerbosity = Literal["minimal", "normal", "verbose"]

_DEFAULT_CHAT_COLORS: dict[str, str] = {
    "prefix": "§3",
    "info": "§b",
    "step": "§7",
    "cache_hit": "§a",
    "warn": "§e",
    "error": "§c",
    "ready": "§a",
    "failed": "§c",
    "reset": "§r",
}

_DEFAULT_ANSI_COLORS: dict[str, str] = {
    "prefix": "\033[36m",
    "info": "\033[96m",
    "step": "\033[37m",
    "cache_hit": "\033[32m",
    "warn": "\033[33m",
    "error": "\033[31m",
    "ready": "\033[92m",
    "failed": "\033[91m",
    "reset": "\033[0m",
}

_PACKAGE_RE = re.compile(r"^\s*package\s+([a-zA-Z_][\w.]*)\s*;", re.MULTILINE)
_ENTRYPOINT_CLASS_RE = re.compile(
    r"(?:public\s+)?(?:final\s+)?class\s+([A-Za-z_]\w*)[^{]*\bimplements\b[^{]*\bModuleEntrypoint\b",
    re.MULTILINE | re.DOTALL,
)


def _msjr_error(message: str, *, code: str, module_id: str | None = None) -> Exception:
    from . import MSJRError

    return MSJRError(message, code=code, module_id=module_id)


_CONCURRENCY_MODES = frozenset({"THREAD_SAFE", "SERIAL", "CLIENT_THREAD_ONLY"})
_SINGLE_MODULE_FILENAMES = ("module.toml", "module.json", "msjr-module.toml", "msjr-module.json")
_MULTI_MODULE_FILENAMES = ("msjr-modules.toml", "msjr-modules.json")


def resolve_progress_config(
    feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
    progress: ProgressConfig | ProgressReporter | None = None,
) -> ProgressConfig | ProgressReporter | None:
    """Resolve user-friendly ``feedback=`` or structured ``progress=`` arguments."""
    if feedback is not None and progress is not None:
        raise ValueError("Specify either 'feedback' or 'progress', not both")
    if progress is not None:
        return progress
    if feedback is None:
        return None
    if isinstance(feedback, (ProgressConfig, ProgressReporter)):
        return feedback
    if callable(feedback):
        return ProgressConfig(mode="callback", callback=feedback)
    if feedback in ("chat", "console", "callback", "silent"):
        return ProgressConfig(mode=feedback)
    raise ValueError(f"Unsupported feedback mode: {feedback!r}")


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    """Declarative build and runtime specification for one MSJR Java module."""

    id: str
    source: Path
    entry_class: str
    dependencies: tuple[str, ...] = ()
    classpath: tuple[Path, ...] = ()
    compiler_options: tuple[str, ...] = ()
    required: bool = True
    concurrency_mode: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("ModuleSpec.id must be a non-empty string")
        if not isinstance(self.entry_class, str) or not self.entry_class.strip():
            raise ValueError(f"ModuleSpec({self.id!r}).entry_class must be non-empty")
        if self.concurrency_mode is not None and self.concurrency_mode not in _CONCURRENCY_MODES:
            raise ValueError(
                f"ModuleSpec({self.id!r}).concurrency_mode must be one of {sorted(_CONCURRENCY_MODES)}"
            )
        object.__setattr__(self, "id", self.id.strip())
        object.__setattr__(self, "source", Path(self.source).expanduser().resolve())
        object.__setattr__(self, "entry_class", self.entry_class.strip())
        object.__setattr__(
            self,
            "dependencies",
            tuple(str(dep).strip() for dep in self.dependencies if str(dep).strip()),
        )
        object.__setattr__(
            self,
            "classpath",
            tuple(Path(item).expanduser().resolve() for item in self.classpath),
        )
        object.__setattr__(
            self,
            "compiler_options",
            tuple(str(opt) for opt in self.compiler_options if str(opt).strip()),
        )


@dataclass(frozen=True, slots=True)
class ModuleManifest:
    """Collection of module specifications loaded from file or discovered automatically."""

    modules: tuple[ModuleSpec, ...]

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
        *,
        base_dir: Path | None = None,
    ) -> ModuleManifest:
        anchor = Path.cwd() if base_dir is None else Path(base_dir).expanduser().resolve()
        entries: list[dict[str, Any]] = []
        if "modules" in data:
            raw_modules: Any = data["modules"]
            if isinstance(raw_modules, Mapping):
                for mod_id, raw_spec in raw_modules.items():
                    if not isinstance(raw_spec, Mapping):
                        raise TypeError(f"Manifest entry for {mod_id!r} must be a mapping")
                    item = dict(raw_spec)
                    item.setdefault("id", str(mod_id))
                    entries.append(item)
            elif isinstance(raw_modules, list):
                for item in raw_modules:
                    if not isinstance(item, Mapping):
                        raise TypeError("Manifest modules entries must be mappings")
                    entries.append(dict(item))
            else:
                raise TypeError("Manifest must contain a 'modules' list or mapping")
        elif "entry_class" in data or "entry" in data:
            single = dict(data)
            if base_dir is not None:
                single.setdefault("id", anchor.name)
            single.setdefault("source", ".")
            entries.append(single)
        else:
            for mod_id, raw_spec in data.items():
                if not isinstance(raw_spec, Mapping):
                    raise TypeError(f"Manifest entry for {mod_id!r} must be a mapping")
                item = dict(raw_spec)
                item.setdefault("id", str(mod_id))
                entries.append(item)

        specs: list[ModuleSpec] = []
        seen: set[str] = set()
        for entry in entries:
            mod_id = str(entry.get("id", "")).strip()
            if not mod_id:
                raise ValueError("Each manifest module entry requires a non-empty 'id'")
            if mod_id in seen:
                raise _msjr_error(
                    f"Duplicate module identifier in manifest: {mod_id!r}",
                    code="MSJR_DUPLICATE_MODULE",
                    module_id=mod_id,
                )
            seen.add(mod_id)
            raw_source = entry.get("source") or "."
            src_path = Path(str(raw_source)).expanduser()
            if not src_path.is_absolute():
                src_path = (anchor / src_path).resolve()
            else:
                src_path = src_path.resolve()
            raw_entry = entry.get("entry_class") or entry.get("entry")
            if not raw_entry:
                raise ValueError(f"Manifest module {mod_id!r} requires 'entry_class'")
            raw_deps = entry.get("dependencies", ())
            if isinstance(raw_deps, str):
                deps = tuple(part.strip() for part in raw_deps.split(",") if part.strip())
            else:
                deps = tuple(str(dep).strip() for dep in raw_deps if str(dep).strip())
            raw_cp = (
                entry.get("classpath")
                if "classpath" in entry
                else entry.get("external_dependencies")
            ) or ()
            if isinstance(raw_cp, str):
                cp_items = [part for part in raw_cp.split(os.pathsep) if part]
            else:
                cp_items = [str(part) for part in raw_cp]
            resolved_cp: list[Path] = []
            for cp_item in cp_items:
                cp_path = Path(cp_item).expanduser()
                if not cp_path.is_absolute():
                    cp_path = (anchor / cp_path).resolve()
                else:
                    cp_path = cp_path.resolve()
                resolved_cp.append(cp_path)
            raw_opts = entry.get("compiler_options", ())
            if isinstance(raw_opts, str):
                opts = tuple(raw_opts.split())
            else:
                opts = tuple(str(opt) for opt in raw_opts)
            required = bool(entry.get("required", True))
            raw_mode = entry.get("concurrency_mode")
            concurrency_mode = None if raw_mode is None else str(raw_mode).strip() or None
            specs.append(
                ModuleSpec(
                    id=mod_id,
                    source=src_path,
                    entry_class=str(raw_entry),
                    dependencies=deps,
                    classpath=tuple(resolved_cp),
                    compiler_options=opts,
                    required=required,
                    concurrency_mode=concurrency_mode,
                )
            )
        return cls(modules=tuple(specs))

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> ModuleManifest:
        manifest_path = Path(path).expanduser().resolve()
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Module manifest not found: {manifest_path}")
        raw_text = manifest_path.read_text(encoding="utf-8")
        suffix = manifest_path.suffix.lower()
        if suffix == ".toml":
            parsed: Any = tomllib.loads(raw_text)
        elif suffix == ".json":
            parsed = json.loads(raw_text)
        else:
            raise ValueError(f"Unsupported manifest format {manifest_path.suffix!r} (expected .json or .toml)")
        if not isinstance(parsed, Mapping):
            raise TypeError("Manifest file root must be a table or JSON object")
        return cls.from_mapping(parsed, base_dir=manifest_path.parent)

    @classmethod
    def discover(
        cls,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec],
    ) -> ModuleManifest:
        if isinstance(source, ModuleManifest):
            return source
        if not isinstance(source, (str, os.PathLike)):
            return cls(modules=tuple(source))
        root = Path(source).expanduser().resolve()
        if root.is_file():
            return cls.from_file(root)
        if not root.is_dir():
            raise FileNotFoundError(f"Module discovery root does not exist: {root}")

        for manifest_name in _MULTI_MODULE_FILENAMES:
            candidate = root / manifest_name
            if candidate.is_file():
                return cls.from_file(candidate)

        for single_name in _SINGLE_MODULE_FILENAMES:
            single_file = root / single_name
            if single_file.is_file():
                return cls.from_file(single_file)

        per_dir_specs: list[ModuleSpec] = []
        seen_ids: set[str] = set()
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            for meta_name in _SINGLE_MODULE_FILENAMES:
                meta_file = child / meta_name
                if meta_file.is_file():
                    sub_manifest = cls.from_file(meta_file)
                    for spec in sub_manifest.modules:
                        if spec.id in seen_ids:
                            raise _msjr_error(
                                f"Duplicate module identifier discovered: {spec.id!r}",
                                code="MSJR_DUPLICATE_MODULE",
                                module_id=spec.id,
                            )
                        seen_ids.add(spec.id)
                        per_dir_specs.append(spec)
                    break
        if per_dir_specs:
            return cls(modules=tuple(per_dir_specs))

        # Auto-discover Java directories containing classes implementing ModuleEntrypoint.
        discovered: list[ModuleSpec] = []
        candidate_roots = [d for d in sorted(root.iterdir()) if d.is_dir() and any(d.rglob("*.java"))]
        if not candidate_roots and any(root.rglob("*.java")):
            candidate_roots = [root]
        for mod_root in candidate_roots:
            entry_classes: list[str] = []
            for java_file in sorted(mod_root.rglob("*.java")):
                text = java_file.read_text(encoding="utf-8")
                match_class = _ENTRYPOINT_CLASS_RE.search(text)
                if match_class:
                    cls_name = match_class.group(1)
                    match_pkg = _PACKAGE_RE.search(text)
                    fqcn = f"{match_pkg.group(1)}.{cls_name}" if match_pkg else cls_name
                    entry_classes.append(fqcn)
            if not entry_classes:
                continue
            mod_id = mod_root.name
            if mod_id in seen_ids:
                raise _msjr_error(
                    f"Duplicate module identifier discovered: {mod_id!r}",
                    code="MSJR_DUPLICATE_MODULE",
                    module_id=mod_id,
                )
            seen_ids.add(mod_id)
            discovered.append(
                ModuleSpec(
                    id=mod_id,
                    source=mod_root,
                    entry_class=entry_classes[0],
                    required=True,
                )
            )
        return cls(modules=tuple(discovered))


@dataclass(frozen=True, slots=True)
class ResolvedModuleGraph:
    """Topologically sorted module DAG grouped into parallel execution waves."""

    specs: dict[str, ModuleSpec]
    ordered: tuple[ModuleSpec, ...]
    waves: tuple[tuple[ModuleSpec, ...], ...]


def resolve_module_graph(manifest: ModuleManifest) -> ResolvedModuleGraph:
    """Validate dependencies and produce deterministic topological execution waves."""
    specs: dict[str, ModuleSpec] = {}
    for spec in manifest.modules:
        if spec.id in specs:
            raise _msjr_error(
                f"Duplicate module identifier: {spec.id!r}",
                code="MSJR_DUPLICATE_MODULE",
                module_id=spec.id,
            )
        specs[spec.id] = spec

    in_degree: dict[str, int] = {mod_id: 0 for mod_id in specs}
    dependents: dict[str, list[str]] = {mod_id: [] for mod_id in specs}
    for spec in specs.values():
        seen_deps: set[str] = set()
        for dep_id in spec.dependencies:
            if dep_id == spec.id:
                raise _msjr_error(
                    f"Circular module dependency detected: {spec.id} -> {spec.id}",
                    code="MSJR_CIRCULAR_DEPENDENCY",
                    module_id=spec.id,
                )
            if dep_id not in specs:
                raise _msjr_error(
                    f"Module {spec.id!r} depends on unknown module {dep_id!r}",
                    code="MSJR_MISSING_DEPENDENCY",
                    module_id=spec.id,
                )
            if dep_id in seen_deps:
                continue
            seen_deps.add(dep_id)
            dependents[dep_id].append(spec.id)
            in_degree[spec.id] += 1

    ready = sorted(mod_id for mod_id, deg in in_degree.items() if deg == 0)
    waves: list[tuple[ModuleSpec, ...]] = []
    ordered: list[ModuleSpec] = []
    while ready:
        wave_specs = tuple(specs[mod_id] for mod_id in ready)
        waves.append(wave_specs)
        ordered.extend(wave_specs)
        next_ready: list[str] = []
        for mod_id in ready:
            for dep_owner in dependents[mod_id]:
                in_degree[dep_owner] -= 1
                if in_degree[dep_owner] == 0:
                    next_ready.append(dep_owner)
        ready = sorted(next_ready)

    if len(ordered) != len(specs):
        cycle = _find_dependency_cycle(specs, set(specs) - {s.id for s in ordered})
        cycle_text = " -> ".join(cycle) if cycle else ", ".join(sorted(set(specs) - {s.id for s in ordered}))
        raise _msjr_error(
            f"Circular module dependency detected: {cycle_text}",
            code="MSJR_CIRCULAR_DEPENDENCY",
            module_id=cycle[0] if cycle else None,
        )
    return ResolvedModuleGraph(specs=specs, ordered=tuple(ordered), waves=tuple(waves))


def _find_dependency_cycle(specs: Mapping[str, ModuleSpec], unresolved: set[str]) -> list[str]:
    state: dict[str, int] = {}
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for dep in specs[node].dependencies:
            if dep not in unresolved:
                continue
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                idx = stack.index(dep)
                return stack[idx:] + [dep]
            if dep_state == 0:
                found = dfs(dep)
                if found is not None:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in sorted(unresolved):
        if state.get(node, 0) == 0:
            found = dfs(node)
            if found is not None:
                return found
    return []


@dataclass(frozen=True, slots=True)
class PreloadProgressEvent:
    """Structured progress update emitted during precompilation or preloading."""

    phase: str
    message: str
    total: int
    completed: int
    current_module: str | None = None
    cache_hits: int = 0
    cache_misses: int = 0
    elapsed_ms: float = 0.0
    module_duration_ms: float | None = None
    percent: float = 0.0
    error: str | None = None
    is_terminal: bool = False


@dataclass(frozen=True, slots=True)
class ProgressConfig:
    """Configuration for precompile/preload user feedback."""

    mode: ProgressMode = "silent"
    prefix: str = "[MSJR]"
    verbosity: ProgressVerbosity = "normal"
    min_interval_ms: float = 100.0
    use_color: bool = True
    colors: Mapping[str, str] | None = None
    callback: Callable[[PreloadProgressEvent], Any] | None = None

    def __post_init__(self) -> None:
        if self.mode not in ("chat", "console", "callback", "silent"):
            raise ValueError(f"Unsupported progress mode: {self.mode!r}")
        if self.verbosity not in ("minimal", "normal", "verbose"):
            raise ValueError(f"Unsupported progress verbosity: {self.verbosity!r}")
        if self.min_interval_ms < 0:
            raise ValueError("min_interval_ms must be non-negative")


class ProgressReporter:
    """Rate-limited, fault-isolated feedback emitter for chat, console, and callbacks."""

    def __init__(self, config: ProgressConfig | None = None) -> None:
        self.config = config or ProgressConfig()
        self._lock = threading.Lock()
        self._last_emit_ns = 0
        self.emitted_messages: list[str] = []
        self.events: list[PreloadProgressEvent] = []
        self.dropped_callback_errors = 0

    def emit(self, event: PreloadProgressEvent) -> None:
        with self._lock:
            self.events.append(event)
            always_emit = event.phase in (
                "init",
                "discovered",
                "ready",
                "failed",
                "cancelled",
                "error",
            ) or event.is_terminal or event.error is not None
            if self.config.verbosity == "minimal" and not always_emit:
                emit_text = False
            else:
                now_ns = time.monotonic_ns()
                min_ns = int(self.config.min_interval_ms * 1_000_000)
                if always_emit or (now_ns - self._last_emit_ns) >= min_ns:
                    self._last_emit_ns = now_ns
                    emit_text = True
                else:
                    emit_text = False

        if self.config.callback is not None and (
            self.config.mode == "callback" or emit_text
        ):
            try:
                self.config.callback(event)
            except Exception:  # noqa: BLE001 - user progress callbacks must never break runtime ops.
                with self._lock:
                    self.dropped_callback_errors += 1

        if not emit_text or self.config.mode in ("silent", "callback"):
            return

        rendered = self._format_message(event)
        with self._lock:
            self.emitted_messages.append(rendered)
        if self.config.mode == "console":
            print(rendered, flush=True)
        elif self.config.mode == "chat":
            with suppress(Exception):
                import minescript  # type: ignore[import-not-found]

                minescript.echo(rendered)

    def _format_message(self, event: PreloadProgressEvent) -> str:
        palette = _DEFAULT_CHAT_COLORS if self.config.mode == "chat" else _DEFAULT_ANSI_COLORS
        custom = self.config.colors or {}

        def c(key: str) -> str:
            if not self.config.use_color:
                return ""
            return str(custom.get(key, palette.get(key, "")))

        reset = c("reset")
        prefix_str = f"{c('prefix')}{self.config.prefix}{reset}" if self.config.prefix else ""
        tone_key = {
            "ready": "ready",
            "failed": "failed",
            "cancelled": "warn",
            "error": "error",
            "discovered": "info",
            "init": "info",
        }.get(event.phase, "step")
        if event.phase == "compiled" and event.cache_hits > 0 and "cache hit" in event.message:
            tone_key = "cache_hit"
        body = f"{c(tone_key)}{event.message}{reset}"
        if self.config.verbosity == "verbose" and event.total > 0:
            stats = (
                f" [{event.completed}/{event.total} {event.percent:.0f}% "
                f"hits={event.cache_hits} misses={event.cache_misses} "
                f"{event.elapsed_ms:.1f}ms]"
            )
            body = f"{body}{c('step')}{stats}{reset}"
        return f"{prefix_str} {body}".strip()


class PreloadCancelToken:
    """Thread-safe cooperative cancellation token for precompile and preload operations."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self, operation: str = "preload") -> None:
        if self._event.is_set():
            raise _msjr_error(f"MSJR {operation} cancelled", code="MSJR_CANCELLED")


@dataclass(frozen=True, slots=True)
class ModuleLoadRecord:
    """Execution record for a single module during precompilation or preloading."""

    module_id: str
    status: Literal["COMPILED", "CACHED", "LOADED", "FAILED", "SKIPPED", "CANCELLED"]
    required: bool
    fingerprint: str = ""
    classes_dir: Path | None = None
    cache_hit: bool = False
    compile_ms: float = 0.0
    load_ms: float = 0.0
    concurrency_mode: str = ""
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PrecompileReport:
    """Aggregate report returned by ``Runtime.precompile_all()``."""

    status: Literal["READY", "FAILED", "CANCELLED"]
    session_id: str
    total_modules: int
    compiled_count: int
    failed_count: int
    cache_hits: int
    cache_misses: int
    total_ms: float
    records: Mapping[str, ModuleLoadRecord]
    failed_optional: Mapping[str, str] = field(default_factory=dict)
    failed_required: Mapping[str, str] = field(default_factory=dict)


class PreloadedModules(Mapping[str, "Module"]):
    """Immutable typed collection of loaded modules returned by ``Runtime.preload_all()``."""

    def __init__(
        self,
        modules: Mapping[str, Module],
        *,
        report: PrecompileReport,
        records: Mapping[str, ModuleLoadRecord],
        failed_optional: Mapping[str, str] | None = None,
    ) -> None:
        self._modules: dict[str, Module] = dict(modules)
        self.report = report
        self.records: dict[str, ModuleLoadRecord] = dict(records)
        self.failed_optional: dict[str, str] = dict(failed_optional or {})

    def __getitem__(self, key: str) -> Module:
        return self._modules[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._modules)

    def __len__(self) -> int:
        return len(self._modules)

    def require(self, module_id: str) -> Module:
        if module_id not in self._modules:
            raise KeyError(f"Required module {module_id!r} is not loaded")
        return self._modules[module_id]

    @property
    def cache_hits(self) -> int:
        return self.report.cache_hits

    @property
    def cache_misses(self) -> int:
        return self.report.cache_misses

    @property
    def total_ms(self) -> float:
        return self.report.total_ms


class PreloadHandle:
    """Handle for ``Runtime.preload_all_async()`` with progress, wait, await, and cancel."""

    def __init__(
        self,
        cancel_token: PreloadCancelToken,
        reporter: ProgressReporter,
    ) -> None:
        self._cancel_token = cancel_token
        self._reporter = reporter
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._result: PreloadedModules | None = None
        self._error: BaseException | None = None
        self._thread: threading.Thread | None = None

    def _bind_thread(self, thread: threading.Thread) -> None:
        self._thread = thread

    def _resolve(self, result: PreloadedModules) -> None:
        with self._lock:
            self._result = result
            self._done.set()

    def _reject(self, exc: BaseException) -> None:
        with self._lock:
            self._error = exc
            self._done.set()

    def cancel(self) -> None:
        self._cancel_token.cancel()

    @property
    def cancelled(self) -> bool:
        return self._cancel_token.cancelled

    def done(self) -> bool:
        return self._done.is_set()

    @property
    def progress(self) -> PreloadProgressEvent | None:
        with self._reporter._lock:
            return self._reporter.events[-1] if self._reporter.events else None

    @property
    def events(self) -> tuple[PreloadProgressEvent, ...]:
        with self._reporter._lock:
            return tuple(self._reporter.events)

    def result(self, timeout: float | None = None) -> PreloadedModules:
        if not self._done.wait(timeout=timeout):
            raise TimeoutError("Timed out waiting for async preload")
        with self._lock:
            if self._error is not None:
                raise self._error
            assert self._result is not None
            return self._result

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)

    def __await__(self) -> Generator[Any, None, PreloadedModules]:
        async def _wait() -> PreloadedModules:
            while not self._done.is_set():
                await asyncio.sleep(0.01)
            return self.result(timeout=0)

        return _wait().__await__()


def _read_bridge_task_snapshot(
    runtime: Runtime, bridge: Any, task_id: int, *, module_id: str | None = None
) -> dict[str, Any]:
    snapshot = runtime._invoke_with_long_args(bridge.task, task_id)
    if isinstance(snapshot, dict):
        return snapshot
    try:
        state = runtime._invoke(snapshot.state)
        result = runtime._invoke(snapshot.result)
        error = runtime._invoke(snapshot.error)
        if runtime._minescript is not None:
            state = runtime._unbox_value(state, module_id=module_id)
            result = runtime._unbox_value(result, module_id=module_id)
            error = runtime._unbox_value(error, module_id=module_id)
        return {"state": state, "result": result, "error": error}
    finally:
        if runtime._minescript is not None and hasattr(snapshot, "id"):
            runtime._release_java_object(snapshot)


def _poll_precompile_wave(
    runtime: Runtime,
    bridge: Any,
    task_map: dict[int, ModuleSpec],
    cancel_token: PreloadCancelToken,
    deadline_monotonic: float | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], bool]:
    """Wait using bounded batch polling until all wave tasks terminate or cancel."""
    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    remaining = dict(task_map)
    cancelled = False
    poll_tasks_fn = getattr(bridge, "pollTasksJson", None)
    cancel_fn = getattr(bridge, "cancelTask", None)
    forget_fn = getattr(bridge, "forgetTask", None)
    delay = 0.002

    while remaining:
        if cancel_token.cancelled or (
            deadline_monotonic is not None and time.monotonic() >= deadline_monotonic
        ):
            cancelled = True
            for tid in list(remaining):
                if cancel_fn is not None:
                    with suppress(Exception):
                        runtime._unbox_value(runtime._invoke_with_long_args(cancel_fn, tid))
            break

        completed_tids: list[int] = []
        if poll_tasks_fn is not None:
            csv = ",".join(str(tid) for tid in remaining)
            raw_json = str(runtime._unbox_value(runtime._invoke(poll_tasks_fn, csv)))
            snapshots = json.loads(raw_json)
            for item in snapshots:
                tid = int(item["id"])
                state = item["state"]
                if state in ("SUBMITTED", "RUNNING"):
                    continue
                spec = remaining[tid]
                if state == "SUCCEEDED":
                    full = _read_bridge_task_snapshot(runtime, bridge, tid, module_id=spec.id)
                    parsed = json.loads(str(full["result"]))
                    results[spec.id] = parsed
                else:
                    err_text = str(item.get("error") or f"Precompile ended in state {state}")
                    errors[spec.id] = err_text
                completed_tids.append(tid)
        else:
            for tid, spec in list(remaining.items()):
                full = _read_bridge_task_snapshot(runtime, bridge, tid, module_id=spec.id)
                state = full["state"]
                if state in ("SUBMITTED", "RUNNING"):
                    continue
                if state == "SUCCEEDED":
                    results[spec.id] = json.loads(str(full["result"]))
                else:
                    errors[spec.id] = str(full.get("error") or f"Precompile ended in state {state}")
                completed_tids.append(tid)

        for tid in completed_tids:
            remaining.pop(tid, None)
            if forget_fn is not None:
                with suppress(Exception):
                    runtime._unbox_value(runtime._invoke_with_long_args(forget_fn, tid))

        if remaining:
            time.sleep(delay)
            delay = min(0.025, delay * 1.5)

    return results, errors, cancelled


def _transitive_dependencies(specs: Mapping[str, ModuleSpec], spec: ModuleSpec) -> tuple[str, ...]:
    ordered: list[str] = []
    seen: set[str] = set()

    def collect(deps: tuple[str, ...]) -> None:
        for dep in deps:
            if dep not in seen:
                seen.add(dep)
                ordered.append(dep)
            dep_spec = specs.get(dep)
            if dep_spec is not None:
                collect(dep_spec.dependencies)

    collect(spec.dependencies)
    return tuple(ordered)


def run_precompile_all(
    runtime: Runtime,
    source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec],
    *,
    progress: ProgressConfig | ProgressReporter | None = None,
    cancel_token: PreloadCancelToken | None = None,
    timeout: float | None = None,
    raise_on_error: bool = True,
) -> PrecompileReport:
    """Discover, resolve DAG dependencies, compile in parallel, and cache modules."""
    from . import _build_msjr_error

    runtime._check_open()
    bridge = runtime._require_bridge()
    reporter = progress if isinstance(progress, ProgressReporter) else ProgressReporter(progress)
    token = cancel_token or PreloadCancelToken()
    started = time.monotonic()
    deadline = None if timeout is None else started + timeout

    reporter.emit(
        PreloadProgressEvent(
            phase="init",
            message=f"MSJR {PRODUCT_VERSION} — {BRANDING} | Initializing Java runtime & precompiler...",
            total=0,
            completed=0,
        )
    )
    token.check("precompile")
    manifest = ModuleManifest.discover(source)
    graph = resolve_module_graph(manifest)
    total = len(graph.ordered)
    reporter.emit(
        PreloadProgressEvent(
            phase="discovered",
            message=f"Discovered {total} module(s) across {len(graph.waves)} dependency wave(s)",
            total=total,
            completed=0,
            elapsed_ms=(time.monotonic() - started) * 1000.0,
        )
    )

    records: dict[str, ModuleLoadRecord] = {}
    failed_optional: dict[str, str] = {}
    failed_required: dict[str, str] = {}
    compiled_dirs: dict[str, Path] = {}
    cache_hits = 0
    cache_misses = 0
    completed = 0
    cancelled = False

    submit_precompile_fn = getattr(bridge, "submitPrecompile", None)
    sync_precompile_fn = getattr(bridge, "precompile", None)

    for wave in graph.waves:
        if token.cancelled or (deadline is not None and time.monotonic() >= deadline):
            cancelled = True
            break

        ready_specs: list[ModuleSpec] = []
        for spec in wave:
            blocked_by = [
                dep for dep in spec.dependencies
                if dep in failed_required or dep in failed_optional or dep not in compiled_dirs
            ]
            if blocked_by:
                reason = f"Blocked by failed dependency: {', '.join(blocked_by)}"
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="SKIPPED",
                    required=spec.required,
                    error=reason,
                )
                if spec.required:
                    failed_required[spec.id] = reason
                else:
                    failed_optional[spec.id] = reason
                completed += 1
                continue
            ready_specs.append(spec)

        if not ready_specs:
            continue

        wave_names = ", ".join(s.id for s in ready_specs)
        reporter.emit(
            PreloadProgressEvent(
                phase="compiling",
                message=f"Compiling wave: {wave_names} ({completed}/{total})",
                total=total,
                completed=completed,
                current_module=ready_specs[0].id,
                cache_hits=cache_hits,
                cache_misses=cache_misses,
                elapsed_ms=(time.monotonic() - started) * 1000.0,
                percent=(completed / total * 100.0) if total else 100.0,
            )
        )

        if submit_precompile_fn is not None:
            task_map: dict[int, ModuleSpec] = {}
            for spec in ready_specs:
                dep_chain = _transitive_dependencies(graph.specs, spec)
                extra_paths = [str(compiled_dirs[dep]) for dep in dep_chain if dep in compiled_dirs]
                extra_paths.extend(str(p) for p in spec.classpath)
                extra_cp = os.pathsep.join(extra_paths)
                opts_json = json.dumps(list(spec.compiler_options))
                start_dl = 30_000 if timeout is None else max(50, min(300_000, int(timeout * 1000)))
                exec_dl = 0 if timeout is None else max(100, min(3_600_000, int(timeout * 1000)))
                req_id = uuid4().hex
                try:
                    raw_tid = runtime._invoke_with_long_args(
                        submit_precompile_fn,
                        runtime.session_id,
                        req_id,
                        spec.id,
                        str(spec.source),
                        extra_cp,
                        opts_json,
                        start_dl,
                        exec_dl,
                    )
                    tid = int(runtime._unbox_value(raw_tid, module_id=spec.id))
                    task_map[tid] = spec
                except Exception as exc:  # noqa: BLE001 - convert per-module failure into structured status
                    err_obj = _build_msjr_error(
                        f"Could not submit precompile for {spec.id!r}",
                        exc,
                        default_code="MSJR_PRECOMPILE_FAILED",
                        session_id=runtime.session_id,
                        module_id=spec.id,
                        operation="precompile",
                        request_id=req_id,
                        bridge=bridge,
                        invoke=runtime._invoke,
                        unbox=runtime._unbox_value,
                    )
                    records[spec.id] = ModuleLoadRecord(
                        module_id=spec.id,
                        status="FAILED",
                        required=spec.required,
                        error=str(err_obj),
                    )
                    if spec.required:
                        failed_required[spec.id] = str(err_obj)
                    else:
                        failed_optional[spec.id] = str(err_obj)
                    completed += 1
                    reporter.emit(
                        PreloadProgressEvent(
                            phase="error",
                            message=f"Compile failed for {spec.id}: {err_obj}",
                            total=total,
                            completed=completed,
                            current_module=spec.id,
                            cache_hits=cache_hits,
                            cache_misses=cache_misses,
                            elapsed_ms=(time.monotonic() - started) * 1000.0,
                            percent=(completed / total * 100.0) if total else 100.0,
                            error=str(err_obj),
                        )
                    )

            wave_results, wave_errors, wave_cancelled = _poll_precompile_wave(
                runtime, bridge, task_map, token, deadline
            )
            if wave_cancelled:
                cancelled = True
                break
        elif sync_precompile_fn is not None:
            wave_results = {}
            wave_errors = {}
            for spec in ready_specs:
                if token.cancelled or (deadline is not None and time.monotonic() >= deadline):
                    cancelled = True
                    break
                dep_chain = _transitive_dependencies(graph.specs, spec)
                extra_paths = [str(compiled_dirs[dep]) for dep in dep_chain if dep in compiled_dirs]
                extra_paths.extend(str(p) for p in spec.classpath)
                extra_cp = os.pathsep.join(extra_paths)
                opts_json = json.dumps(list(spec.compiler_options))
                try:
                    raw = str(
                        runtime._unbox_value(
                            runtime._invoke(
                                sync_precompile_fn, spec.id, str(spec.source), extra_cp, opts_json
                            ),
                            module_id=spec.id,
                        )
                    )
                    wave_results[spec.id] = json.loads(raw)
                except Exception as exc:  # noqa: BLE001
                    wave_errors[spec.id] = str(exc)
            if cancelled:
                break
        else:
            raise _msjr_error(
                "Bridge does not support module precompilation",
                code="MSJR_UNSUPPORTED",
            )

        for spec in ready_specs:
            if spec.id in wave_results:
                info = wave_results[spec.id]
                is_hit = bool(info.get("cache_hit", False))
                compile_ms = float(info.get("compile_ms", 0.0))
                classes_dir = Path(str(info["classes_dir"]))
                compiled_dirs[spec.id] = classes_dir
                if is_hit:
                    cache_hits += 1
                else:
                    cache_misses += 1
                completed += 1
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="CACHED" if is_hit else "COMPILED",
                    required=spec.required,
                    fingerprint=str(info.get("fingerprint", "")),
                    classes_dir=classes_dir,
                    cache_hit=is_hit,
                    compile_ms=compile_ms,
                )
                label = "cache hit" if is_hit else f"compiled in {compile_ms:.1f}ms"
                reporter.emit(
                    PreloadProgressEvent(
                        phase="compiled",
                        message=f"Prepared {spec.id} ({label})",
                        total=total,
                        completed=completed,
                        current_module=spec.id,
                        cache_hits=cache_hits,
                        cache_misses=cache_misses,
                        elapsed_ms=(time.monotonic() - started) * 1000.0,
                        module_duration_ms=compile_ms,
                        percent=(completed / total * 100.0) if total else 100.0,
                    )
                )
            elif spec.id in wave_errors:
                err_msg = wave_errors[spec.id]
                completed += 1
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="FAILED",
                    required=spec.required,
                    error=err_msg,
                )
                if spec.required:
                    failed_required[spec.id] = err_msg
                else:
                    failed_optional[spec.id] = err_msg
                reporter.emit(
                    PreloadProgressEvent(
                        phase="error",
                        message=f"Compile failed for {spec.id}: {err_msg}",
                        total=total,
                        completed=completed,
                        current_module=spec.id,
                        cache_hits=cache_hits,
                        cache_misses=cache_misses,
                        elapsed_ms=(time.monotonic() - started) * 1000.0,
                        percent=(completed / total * 100.0) if total else 100.0,
                        error=err_msg,
                    )
                )
        if failed_required:
            # Stop remaining downstream waves once any required module has failed.
            for later_spec in graph.ordered:
                if later_spec.id not in records:
                    records[later_spec.id] = ModuleLoadRecord(
                        module_id=later_spec.id,
                        status="SKIPPED",
                        required=later_spec.required,
                        error="Aborted after required compilation failure",
                    )
            break

    total_ms = (time.monotonic() - started) * 1000.0
    if cancelled:
        for spec in graph.ordered:
            if spec.id not in records:
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="CANCELLED",
                    required=spec.required,
                    error="Cancelled",
                )
        status: Literal["READY", "FAILED", "CANCELLED"] = "CANCELLED"
    elif failed_required:
        status = "FAILED"
    else:
        status = "READY"

    report = PrecompileReport(
        status=status,
        session_id=runtime.session_id,
        total_modules=total,
        compiled_count=len(compiled_dirs),
        failed_count=len(failed_required) + len(failed_optional),
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        total_ms=total_ms,
        records=records,
        failed_optional=failed_optional,
        failed_required=failed_required,
    )
    runtime.last_precompile_report = report

    if raise_on_error:
        if status == "CANCELLED":
            reporter.emit(
                PreloadProgressEvent(
                    phase="cancelled",
                    message=f"CANCELLED precompile after {total_ms:.1f}ms",
                    total=total,
                    completed=completed,
                    cache_hits=cache_hits,
                    cache_misses=cache_misses,
                    elapsed_ms=total_ms,
                    percent=(completed / total * 100.0) if total else 0.0,
                    error="Precompile cancelled",
                    is_terminal=True,
                )
            )
            raise _msjr_error("Precompilation cancelled", code="MSJR_CANCELLED")
        if status == "FAILED":
            first_id, first_err = next(iter(failed_required.items()))
            reporter.emit(
                PreloadProgressEvent(
                    phase="failed",
                    message=f"FAILED precompile on required module {first_id}: {first_err}",
                    total=total,
                    completed=completed,
                    current_module=first_id,
                    cache_hits=cache_hits,
                    cache_misses=cache_misses,
                    elapsed_ms=total_ms,
                    percent=(completed / total * 100.0) if total else 0.0,
                    error=first_err,
                    is_terminal=True,
                )
            )
            raise _msjr_error(
                f"Precompilation failed for required module {first_id!r}: {first_err}",
                code="MSJR_PRECOMPILE_FAILED",
                module_id=first_id,
            )

    if status == "READY":
        reporter.emit(
            PreloadProgressEvent(
                phase="ready",
                message=(
                    f"READY: precompiled {len(compiled_dirs)}/{total} module(s) "
                    f"(hits={cache_hits}, misses={cache_misses}) in {total_ms:.1f}ms"
                ),
                total=total,
                completed=total,
                cache_hits=cache_hits,
                cache_misses=cache_misses,
                elapsed_ms=total_ms,
                percent=100.0,
                is_terminal=True,
            )
        )
    return report


def run_preload_all(
    runtime: Runtime,
    source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec],
    *,
    progress: ProgressConfig | ProgressReporter | None = None,
    cancel_token: PreloadCancelToken | None = None,
    timeout: float | None = None,
) -> PreloadedModules:
    """Discover, parallel-compile, stage, initialize, and atomically register all modules."""
    from . import _build_msjr_error

    runtime._check_open()
    bridge = runtime._require_bridge()
    reporter = progress if isinstance(progress, ProgressReporter) else ProgressReporter(progress)
    token = cancel_token or PreloadCancelToken()
    started = time.monotonic()

    # Phase 1 & 2: Discover + DAG resolve + Parallel precompilation (zero init yet).
    precompile_report = run_precompile_all(
        runtime,
        source,
        progress=reporter,
        cancel_token=token,
        timeout=timeout,
        raise_on_error=True,
    )

    manifest = ModuleManifest.discover(source)
    graph = resolve_module_graph(manifest)
    total = len(graph.ordered)
    records: dict[str, ModuleLoadRecord] = dict(precompile_report.records)
    failed_optional: dict[str, str] = dict(precompile_report.failed_optional)
    failed_required: dict[str, str] = dict(precompile_report.failed_required)

    stage_fn = getattr(bridge, "stageModule", None)
    commit_fn = getattr(bridge, "commitGroup", None)
    rollback_fn = getattr(bridge, "rollbackGroup", None)
    handle_fn = getattr(bridge, "moduleHandle", None) or getattr(bridge, "activeModule", None)

    if stage_fn is None or commit_fn is None or rollback_fn is None or handle_fn is None:
        raise _msjr_error(
            "Bridge does not support atomic module-group preloading",
            code="MSJR_UNSUPPORTED",
        )

    # Phase 3: Topological staging & initialization without modifying active module registry.
    group_id = uuid4().hex
    staged_specs: list[ModuleSpec] = []
    loaded_count = 0
    try:
        for spec in graph.ordered:
            if token.cancelled or (timeout is not None and (time.monotonic() - started) >= timeout):
                raise _msjr_error("Preload cancelled before staging complete", code="MSJR_CANCELLED")
            prior = records.get(spec.id)
            if prior is not None and prior.status in ("FAILED", "SKIPPED", "CANCELLED"):
                continue
            blocked_deps = [
                dep for dep in spec.dependencies if dep in failed_optional or dep in failed_required
            ]
            if blocked_deps:
                reason = f"Skipped due to failed dependency: {', '.join(blocked_deps)}"
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="SKIPPED",
                    required=spec.required,
                    error=reason,
                )
                if spec.required:
                    failed_required[spec.id] = reason
                    raise _msjr_error(reason, code="MSJR_PRELOAD_FAILED", module_id=spec.id)
                failed_optional[spec.id] = reason
                continue

            reporter.emit(
                PreloadProgressEvent(
                    phase="staging",
                    message=f"Loading {spec.id} ({loaded_count}/{total})",
                    total=total,
                    completed=loaded_count,
                    current_module=spec.id,
                    cache_hits=precompile_report.cache_hits,
                    cache_misses=precompile_report.cache_misses,
                    elapsed_ms=(time.monotonic() - started) * 1000.0,
                    percent=(loaded_count / total * 100.0) if total else 100.0,
                )
            )

            extra_cp = os.pathsep.join(str(p) for p in spec.classpath)
            opts_json = json.dumps(list(spec.compiler_options))
            deps_csv = ",".join(spec.dependencies)
            try:
                raw_stage = str(
                    runtime._unbox_value(
                        runtime._invoke(
                            stage_fn,
                            group_id,
                            spec.id,
                            str(spec.source),
                            spec.entry_class,
                            extra_cp,
                            opts_json,
                            deps_csv,
                        ),
                        module_id=spec.id,
                    )
                )
                stage_info = json.loads(raw_stage)
                load_ms = float(stage_info.get("load_ms", 0.0))
                loaded_count += 1
                staged_specs.append(spec)
                compile_rec = records.get(spec.id)
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="LOADED",
                    required=spec.required,
                    fingerprint=str(stage_info.get("fingerprint", "")),
                    classes_dir=Path(str(stage_info["classes_dir"])),
                    cache_hit=compile_rec.cache_hit if compile_rec else False,
                    compile_ms=compile_rec.compile_ms if compile_rec else 0.0,
                    load_ms=load_ms,
                    concurrency_mode=str(stage_info.get("concurrency_mode", "")),
                )
                reporter.emit(
                    PreloadProgressEvent(
                        phase="loaded",
                        message=f"Loaded {spec.id} in {load_ms:.1f}ms",
                        total=total,
                        completed=loaded_count,
                        current_module=spec.id,
                        cache_hits=precompile_report.cache_hits,
                        cache_misses=precompile_report.cache_misses,
                        elapsed_ms=(time.monotonic() - started) * 1000.0,
                        module_duration_ms=load_ms,
                        percent=(loaded_count / total * 100.0) if total else 100.0,
                    )
                )
            except Exception as exc:
                err_obj = _build_msjr_error(
                    f"Could not initialize preloaded module {spec.id!r}",
                    exc,
                    default_code="MSJR_STAGE_FAILED",
                    session_id=runtime.session_id,
                    module_id=spec.id,
                    operation="stageModule",
                    bridge=bridge,
                    invoke=runtime._invoke,
                    unbox=runtime._unbox_value,
                )
                records[spec.id] = ModuleLoadRecord(
                    module_id=spec.id,
                    status="FAILED",
                    required=spec.required,
                    error=str(err_obj),
                )
                if spec.required:
                    failed_required[spec.id] = str(err_obj)
                    raise err_obj from exc
                failed_optional[spec.id] = str(err_obj)
                reporter.emit(
                    PreloadProgressEvent(
                        phase="error",
                        message=f"Optional module {spec.id} failed to initialize: {err_obj}",
                        total=total,
                        completed=loaded_count,
                        current_module=spec.id,
                        cache_hits=precompile_report.cache_hits,
                        cache_misses=precompile_report.cache_misses,
                        elapsed_ms=(time.monotonic() - started) * 1000.0,
                        error=str(err_obj),
                    )
                )

        if token.cancelled:
            raise _msjr_error("Preload cancelled before commit", code="MSJR_CANCELLED")

        # Phase 4: Atomic commit of all staged modules (if any remain).
        committed_modules: dict[str, Module] = {}
        if staged_specs:
            raw_committed = str(runtime._unbox_value(runtime._invoke(commit_fn, group_id)))
            committed_ids = json.loads(raw_committed)
            java_null_id = (
                getattr(runtime._minescript, "java_null", 0)
                if runtime._minescript is not None
                else 0
            )
            for mod_id in committed_ids:
                handle = runtime._invoke(handle_fn, mod_id)
                if handle is None or (
                    runtime._minescript is not None
                    and hasattr(handle, "id")
                    and handle.id == java_null_id
                ):
                    if handle is not None and hasattr(handle, "id"):
                        runtime._release_java_object(handle)
                    raise _msjr_error(
                        f"Bridge returned null handle for committed module {mod_id!r}",
                        code="MSJR_LOAD_FAILED",
                        module_id=mod_id,
                    )
                committed_modules[mod_id] = runtime._register_preloaded_module(mod_id, handle)

        total_ms = (time.monotonic() - started) * 1000.0
        final_report = PrecompileReport(
            status="READY",
            session_id=runtime.session_id,
            total_modules=total,
            compiled_count=len(staged_specs),
            failed_count=len(failed_optional),
            cache_hits=precompile_report.cache_hits,
            cache_misses=precompile_report.cache_misses,
            total_ms=total_ms,
            records=records,
            failed_optional=failed_optional,
            failed_required={},
        )
        runtime.last_preload_report = final_report
        reporter.emit(
            PreloadProgressEvent(
                phase="ready",
                message=(
                    f"READY: loaded {len(committed_modules)}/{total} module(s) "
                    f"(hits={precompile_report.cache_hits}, misses={precompile_report.cache_misses}) "
                    f"in {total_ms:.1f}ms"
                ),
                total=total,
                completed=total,
                cache_hits=precompile_report.cache_hits,
                cache_misses=precompile_report.cache_misses,
                elapsed_ms=total_ms,
                percent=100.0,
                is_terminal=True,
            )
        )
        return PreloadedModules(
            committed_modules,
            report=final_report,
            records=records,
            failed_optional=failed_optional,
        )
    except Exception as exc:
        with suppress(Exception):
            runtime._unbox_value(runtime._invoke(rollback_fn, group_id))
        total_ms = (time.monotonic() - started) * 1000.0
        is_cancel = getattr(exc, "code", None) == "MSJR_CANCELLED"
        final_status: Literal["FAILED", "CANCELLED"] = "CANCELLED" if is_cancel else "FAILED"
        runtime.last_preload_report = PrecompileReport(
            status=final_status,
            session_id=runtime.session_id,
            total_modules=total,
            compiled_count=precompile_report.compiled_count,
            failed_count=max(1, len(failed_required) + len(failed_optional)),
            cache_hits=precompile_report.cache_hits,
            cache_misses=precompile_report.cache_misses,
            total_ms=total_ms,
            records=records,
            failed_optional=failed_optional,
            failed_required=failed_required or {"preload": str(exc)},
        )
        reporter.emit(
            PreloadProgressEvent(
                phase="cancelled" if is_cancel else "failed",
                message=f"{final_status}: {exc}",
                total=total,
                completed=loaded_count,
                cache_hits=precompile_report.cache_hits,
                cache_misses=precompile_report.cache_misses,
                elapsed_ms=total_ms,
                percent=(loaded_count / total * 100.0) if total else 0.0,
                error=str(exc),
                is_terminal=True,
            )
        )
        raise


def start_preload_all_async(
    runtime: Runtime,
    source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec],
    *,
    progress: ProgressConfig | ProgressReporter | None = None,
    cancel_token: PreloadCancelToken | None = None,
    timeout: float | None = None,
) -> PreloadHandle:
    """Start precompiling and preloading in a single coordinated daemon thread."""
    runtime._check_open()
    reporter = progress if isinstance(progress, ProgressReporter) else ProgressReporter(progress)
    token = cancel_token or PreloadCancelToken()
    handle = PreloadHandle(token, reporter)

    def _runner() -> None:
        try:
            loaded = run_preload_all(
                runtime,
                source,
                progress=reporter,
                cancel_token=token,
                timeout=timeout,
            )
            handle._resolve(loaded)
        except BaseException as exc:  # noqa: BLE001 - propagate any preload failure via PreloadHandle
            handle._reject(exc)
        finally:
            runtime._discard_active_preload(handle)

    thread = threading.Thread(
        target=_runner,
        name=f"msjr-preload-{runtime.session_id[:8]}",
        daemon=True,
    )
    handle._bind_thread(thread)
    runtime._track_active_preload(handle)
    thread.start()
    return handle
