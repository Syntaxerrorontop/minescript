"""Python SDK for the in-process MSJR Java runtime."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, Protocol, Self
from uuid import uuid4

from .discovery import (
    InstallationInfo,
    default_runtime_config,
    discover_installation,
    load_runtime_config,
)
from .preload import (
    ModuleLoadRecord,
    ModuleManifest,
    ModuleSpec,
    PrecompileReport,
    PreloadCancelToken,
    PreloadedModules,
    PreloadHandle,
    PreloadProgressEvent,
    ProgressConfig,
    ProgressMode,
    ProgressReporter,
    ResolvedModuleGraph,
    resolve_module_graph,
    resolve_progress_config,
    run_precompile_all,
    run_preload_all,
    start_preload_all_async,
)
from .version import PEP440_VERSION, PRODUCT_VERSION, check_runtime_compatibility

__version__ = PRODUCT_VERSION

__all__ = [
    "PEP440_VERSION",
    "PRODUCT_VERSION",
    "InstallationInfo",
    "MSJRError",
    "Module",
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
    "Runtime",
    "__version__",
    "default_runtime_config",
    "discover_installation",
    "load_runtime_config",
    "resolve_default_temp_root",
    "resolve_module_graph",
]

_DIAGNOSTIC_PREFIX = "MSJR_ERR_V1|"


def _is_usable_temp_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = Path(tempfile.mkdtemp(prefix=".msjr-probe-", dir=str(path)))
        try:
            os.listdir(probe)
        finally:
            with suppress(OSError):
                probe.rmdir()
        return True
    except OSError:
        return False


def _windows_local_appdata() -> Path | None:
    if os.name != "nt":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        buf = ctypes.create_unicode_buffer(260)
        hresult = windll.shell32.SHGetFolderPathW(0, 0x001C, 0, 0, buf)
        if hresult == 0 and buf.value:
            return Path(buf.value)
    except OSError:
        return None
    return None


def _is_inside_windows_dir(path: Path, windows_dir: Path | None) -> bool:
    if windows_dir is None:
        return False
    try:
        resolved = path.resolve(strict=False)
        return resolved == windows_dir or windows_dir in resolved.parents
    except OSError:
        return False


def resolve_default_temp_root() -> Path:
    """Resolve a user-writable temporary root outside protected Windows directories."""
    windows_dir: Path | None = None
    if os.name == "nt":
        raw_win = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        with suppress(OSError):
            windows_dir = Path(raw_win).resolve(strict=False)

    candidates: list[tuple[Path, bool]] = []
    explicit = os.environ.get("MSJR_TEMP_DIR")
    if explicit:
        candidates.append((Path(explicit).expanduser(), True))

    for var in ("TMPDIR", "TEMP", "TMP"):
        raw = os.environ.get(var)
        if raw:
            candidates.append((Path(raw).expanduser() / "msjr", False))

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append((Path(local_app_data).expanduser() / "Temp" / "msjr", False))

    win_local = _windows_local_appdata()
    if win_local is not None:
        candidates.append((win_local / "Temp" / "msjr", False))

    with suppress(RuntimeError, OSError):
        candidates.append((Path.home() / ".msjr" / "tmp", False))

    with suppress(OSError):
        candidates.append((Path.cwd() / ".msjr-tmp", False))

    candidates.append((Path(tempfile.gettempdir()) / "msjr", False))

    for candidate, allow_windows_dir in candidates:
        if not allow_windows_dir and _is_inside_windows_dir(candidate, windows_dir):
            continue
        if _is_usable_temp_dir(candidate):
            return candidate
    return candidates[-1][0]


def _rmdir_with_retry(path: Path, *, max_attempts: int = 5, base_delay: float = 0.015) -> bool:
    for attempt in range(1, max_attempts + 1):
        try:
            if not path.exists():
                return True
            path.rmdir()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt >= max_attempts:
                return False
            time.sleep(min(0.1, base_delay * attempt))
    return not path.exists()


def _verify_disk_manifest(directory: Path, manifest_path: Path) -> bool:
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return False
    try:
        expected: dict[str, str] = {}
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split(" ", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                return False
            expected[parts[1]] = parts[0]
        actual = sorted(
            (p for p in directory.rglob("*.class") if p.is_file()),
            key=lambda p: p.relative_to(directory).as_posix(),
        )
        if len(actual) != len(expected):
            return False
        for cls_file in actual:
            rel = cls_file.relative_to(directory).as_posix()
            if expected.get(rel) != hashlib.sha256(cls_file.read_bytes()).hexdigest():
                return False
        return True
    except OSError:
        return False


class MSJRError(RuntimeError):
    """MSJR operation failed. Underlying Java diagnostics are retained in the message."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MSJR_ERROR",
        java_type: str | None = None,
        detail: str | None = None,
        stack_trace: tuple[str, ...] = (),
        session_id: str | None = None,
        module_id: str | None = None,
        operation: str | None = None,
        request_id: str | None = None,
        task_id: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.java_type = java_type
        self.detail = detail if detail is not None else message
        self.stack_trace = tuple(stack_trace)
        self.session_id = session_id
        self.module_id = module_id
        self.operation = operation
        self.request_id = request_id
        self.task_id = task_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "java_type": self.java_type,
            "message": str(self),
            "detail": self.detail,
            "stack_trace": list(self.stack_trace),
            "session_id": self.session_id,
            "module_id": self.module_id,
            "operation": self.operation,
            "request_id": self.request_id,
            "task_id": self.task_id,
        }


def _extract_diagnostic_payload(raw_text: str) -> dict[str, Any] | None:
    idx = raw_text.find(_DIAGNOSTIC_PREFIX)
    if idx < 0:
        return None
    tail = raw_text[idx + len(_DIAGNOSTIC_PREFIX) :]
    try:
        parsed, _ = json.JSONDecoder().raw_decode(tail)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _build_msjr_error(
    prefix: str,
    exc: Exception,
    *,
    default_code: str = "MSJR_ERROR",
    session_id: str | None = None,
    module_id: str | None = None,
    operation: str | None = None,
    request_id: str | None = None,
    task_id: int | None = None,
    bridge: Any | None = None,
    invoke: Any | None = None,
    unbox: Any | None = None,
) -> MSJRError:
    raw = str(exc)
    payload = _extract_diagnostic_payload(raw)
    if payload is None and bridge is not None:
        last_error_fn = getattr(bridge, "lastErrorJson", None)
        if last_error_fn is not None:
            try:
                raw_last = invoke(last_error_fn) if invoke is not None else last_error_fn()
                if unbox is not None and hasattr(raw_last, "id"):
                    raw_last = unbox(raw_last)
                if isinstance(raw_last, str) and raw_last:
                    candidate = _extract_diagnostic_payload(raw_last)
                    if candidate is not None and (
                        request_id is None
                        or candidate.get("request_id") in (None, request_id)
                    ):
                        payload = candidate
            except Exception:  # noqa: BLE001 - diagnostic lookup must never mask the primary error.
                payload = None
    if payload is None:
        return MSJRError(
            f"{prefix}: {exc}",
            code=default_code,
            java_type=getattr(exc, "type", None),
            detail=raw,
            session_id=session_id,
            module_id=module_id,
            operation=operation,
            request_id=request_id,
            task_id=task_id,
        )
    detail = str(payload.get("message") or raw)
    java_type = payload.get("java_type")
    code = str(payload.get("code") or default_code)
    frames = tuple(str(item) for item in (payload.get("stack_trace") or ()))
    summary = f"{prefix}: [{code}] {java_type}: {detail}" if java_type else f"{prefix}: [{code}] {detail}"
    return MSJRError(
        summary,
        code=code,
        java_type=str(java_type) if java_type else None,
        detail=detail,
        stack_trace=frames,
        session_id=str(payload.get("session_id") or session_id)
        if (payload.get("session_id") or session_id)
        else None,
        module_id=str(payload.get("module_id") or module_id)
        if (payload.get("module_id") or module_id)
        else None,
        operation=str(payload.get("operation") or operation)
        if (payload.get("operation") or operation)
        else None,
        request_id=str(payload.get("request_id") or request_id)
        if (payload.get("request_id") or request_id)
        else None,
        task_id=int(payload["task_id"])
        if isinstance(payload.get("task_id"), int)
        else task_id,
    )


def _json_size_view(value: Any, *, depth: int = 0) -> Any:
    if depth > 16:
        raise ValueError("argument structure exceeds nesting limit")
    if hasattr(value, "id") and hasattr(value, "ref"):
        return "<java-handle>"
    if type(value).__name__ == "Float" and hasattr(value, "value"):
        return float(value.value)
    if isinstance(value, (list, tuple)):
        return [_json_size_view(item, depth=depth + 1) for item in value]
    if isinstance(value, Mapping):
        return {
            str(key): _json_size_view(item, depth=depth + 1)
            for key, item in value.items()
        }
    return value


class _Bridge(Protocol):
    def protocolVersion(self) -> int: ...
    def capabilities(self) -> str: ...
    def hello(self) -> str: ...
    def metrics(self) -> str: ...
    def load(self, module_id: str, source_root: str, class_name: str) -> Any: ...
    def call(self, module_handle: Any, operation: str, arguments: list[Any]) -> Any: ...
    def request(self, session_id: str, request_id: str, module_handle: Any,
                operation: str, arguments: Any) -> Any: ...
    def submit(self, module_handle: Any, operation: str, arguments: Any,
               start_deadline_ms: int) -> int: ...
    def submitRequest(self, session_id: str, request_id: str, module_handle: Any,
                      operation: str, arguments: Any, start_deadline_ms: int) -> int: ...
    def submitWithOptions(self, session_id: str, request_id: str, module_handle: Any,
                          operation: str, arguments: Any, start_deadline_ms: int,
                          execution_deadline_ms: int, priority: int) -> int: ...
    def moduleCapabilities(self, module_id: str) -> str: ...
    def clientRequest(self, module_handle: Any, capability: str, arguments: Any) -> Any: ...
    def clientRequestEnvelope(self, session_id: str, request_id: str,
                              module_handle: Any, capability: str, arguments: Any) -> Any: ...
    def task(self, task_id: int) -> Any: ...
    def pollTasksJson(self, task_ids_csv: str) -> str: ...
    def cancelTask(self, task_id: int) -> bool: ...
    def forgetTask(self, task_id: int) -> bool: ...
    def clearQuarantine(self, module_id: str) -> bool: ...
    def lastErrorJson(self) -> str: ...
    def unload(self, module_id: str) -> None: ...
    def close(self) -> None: ...
    def callCount(self) -> int: ...
    def failureCount(self) -> int: ...
    def compilationCount(self) -> int: ...
    def cacheHitCount(self) -> int: ...
    def activeModuleCount(self) -> int: ...
    def queuedTaskCount(self) -> int: ...
    def workerCount(self) -> int: ...
    def outstandingTaskCount(self) -> int: ...


class Runtime:
    """Owns one independent Java module/cache session inside the Minecraft JVM.

    ``bridge_jar`` must point to a trusted MSJR bridge jar. Modules execute with the
    Minecraft process privileges and must also come from a trusted source tree.
    """

    protocol_version = 1
    capabilities = frozenset({"compile.java25", "module.invoke", "module.reload", "module.unload", "module.capabilities", "module.precompile", "module.preload", "client.request", "cache.sha256", "request.envelope", "task.submit", "task.cancel", "buffer.base64"})

    def __init__(
        self,
        bridge_jar: str | os.PathLike[str] | None = None,
        *,
        minescript_dir: str | os.PathLike[str] | None = None,
        java_dir: str | os.PathLike[str] | None = None,
        config_path: str | os.PathLike[str] | None = None,
        cache_root: str | os.PathLike[str] | None = None,
        persistent_cache_root: str | os.PathLike[str] | None = None,
        dependencies: tuple[str | os.PathLike[str], ...] = (),
        max_cache_entries: int | None = None,
        max_cache_bytes: int | None = None,
        worker_count: int | None = None,
        minecraft_headroom_cores: int | None = None,
        use_shared_pool: bool | None = None,
        max_concurrent_tasks: int | None = None,
        max_queued_tasks: int | None = None,
        max_retained_result_bytes: int | None = None,
        quarantine_threshold: int | None = None,
        max_message_bytes: int | None = None,
        max_buffer_bytes: int | None = None,
        default_feedback: ProgressMode | None = None,
        strict_version_check: bool | None = None,
        _bridge: _Bridge | None = None,
    ) -> None:
        from .protocol import MAX_BUFFER_BYTES, MAX_MESSAGE_BYTES, _check_limit

        installation_info: InstallationInfo | None = None
        loaded_cfg: dict[str, Any] = {}
        if _bridge is None:
            if bridge_jar is None or minescript_dir is not None or config_path is not None:
                installation_info = discover_installation(
                    minescript_dir=minescript_dir,
                    config_path=config_path,
                )
        else:
            with suppress(MSJRError):
                if bridge_jar is None or minescript_dir is not None or config_path is not None:
                    installation_info = discover_installation(
                        minescript_dir=minescript_dir,
                        config_path=config_path,
                    )
        if installation_info is not None and installation_info.config_path is not None:
            loaded_cfg = load_runtime_config(
                installation_info.config_path,
                base_dir=installation_info.msjr_dir,
            )

        self.installation_info = installation_info
        self.java_dir: Path | None = (
            Path(java_dir).expanduser().resolve()
            if java_dir is not None
            else (installation_info.java_dir if installation_info is not None else None)
        )
        self._default_feedback: ProgressMode = (
            default_feedback
            if default_feedback is not None
            else loaded_cfg.get("default_feedback", "silent")
        )
        self._strict_version_check: bool = (
            bool(strict_version_check)
            if strict_version_check is not None
            else bool(loaded_cfg.get("strict_version_check", True))
        )

        resolved_bridge_jar: str | os.PathLike[str] | None = (
            bridge_jar
            if bridge_jar is not None
            else (installation_info.runtime_jar if installation_info is not None else None)
        )
        resolved_persistent = (
            persistent_cache_root
            if persistent_cache_root is not None
            else (
                installation_info.persistent_cache_dir
                if installation_info is not None
                else None
            )
        )

        eff_max_cache_entries = (
            max_cache_entries
            if max_cache_entries is not None
            else int(loaded_cfg.get("max_cache_entries", 16))
        )
        eff_max_cache_bytes = (
            max_cache_bytes
            if max_cache_bytes is not None
            else int(loaded_cfg.get("max_cache_bytes", 64 * 1024 * 1024))
        )
        eff_worker_count = (
            worker_count
            if worker_count is not None
            else (int(loaded_cfg["worker_count"]) if loaded_cfg.get("worker_count", 0) > 0 else None)
        )
        eff_headroom = (
            minecraft_headroom_cores
            if minecraft_headroom_cores is not None
            else int(loaded_cfg.get("minecraft_headroom_cores", 2))
        )
        eff_shared_pool = (
            use_shared_pool
            if use_shared_pool is not None
            else bool(loaded_cfg.get("use_shared_pool", True))
        )
        eff_concurrent = (
            max_concurrent_tasks
            if max_concurrent_tasks is not None
            else (
                int(loaded_cfg["max_concurrent_tasks"])
                if loaded_cfg.get("max_concurrent_tasks", 0) > 0
                else None
            )
        )
        eff_queued = (
            max_queued_tasks
            if max_queued_tasks is not None
            else int(loaded_cfg.get("max_queued_tasks", 256))
        )
        eff_retained = (
            max_retained_result_bytes
            if max_retained_result_bytes is not None
            else int(loaded_cfg.get("max_retained_result_bytes", 32 * 1024 * 1024))
        )
        eff_quarantine = (
            quarantine_threshold
            if quarantine_threshold is not None
            else int(loaded_cfg.get("quarantine_threshold", 16))
        )

        if isinstance(eff_max_cache_entries, bool) or eff_max_cache_entries < 1:
            raise ValueError("max_cache_entries must be positive")
        if isinstance(eff_max_cache_bytes, bool) or eff_max_cache_bytes < 1024:
            raise ValueError("max_cache_bytes must be at least 1024 bytes")
        if eff_worker_count is not None and (isinstance(eff_worker_count, bool) or eff_worker_count < 1):
            raise ValueError("worker_count must be positive when provided")
        if isinstance(eff_headroom, bool) or eff_headroom < 0:
            raise ValueError("minecraft_headroom_cores must be non-negative")
        if eff_concurrent is not None and (isinstance(eff_concurrent, bool) or eff_concurrent < 1):
            raise ValueError("max_concurrent_tasks must be positive when provided")
        if isinstance(eff_queued, bool) or eff_queued < 1:
            raise ValueError("max_queued_tasks must be positive")
        if isinstance(eff_retained, bool) or eff_retained < 1024:
            raise ValueError("max_retained_result_bytes must be at least 1024 bytes")
        if isinstance(eff_quarantine, bool) or eff_quarantine < 0:
            raise ValueError("quarantine_threshold must be non-negative")

        requested_message_bytes = (
            MAX_MESSAGE_BYTES if max_message_bytes is None else max_message_bytes
        )
        requested_buffer_bytes = (
            min(MAX_BUFFER_BYTES, requested_message_bytes)
            if max_buffer_bytes is None
            else max_buffer_bytes
        )
        _check_limit(requested_message_bytes, MAX_MESSAGE_BYTES, "max_message_bytes")
        _check_limit(requested_buffer_bytes, MAX_BUFFER_BYTES, "max_buffer_bytes")
        if requested_buffer_bytes > requested_message_bytes:
            raise ValueError("max_buffer_bytes cannot exceed max_message_bytes")

        self._closed = False
        self._owned_temp_parent: Path | None = None
        self.last_shutdown_error: Exception | None = None
        self.shutdown_status: dict[str, Any] = {
            "closed": False,
            "cleanup_status": "OPEN",
            "reason": "",
            "deferred_paths": [],
            "deferred_count": 0,
            "quarantined_tasks": 0,
        }
        if cache_root is None:
            temp_root = resolve_default_temp_root()
            self._owned_temp_parent = Path(tempfile.mkdtemp(prefix="msjr-session-", dir=str(temp_root)))
            cache_path = self._owned_temp_parent
        else:
            cache_path = Path(cache_root).expanduser().resolve()
            cache_path.mkdir(parents=True, exist_ok=True)
        self.session_id = uuid4().hex
        cache_path = cache_path / self.session_id
        cache_path.mkdir(parents=True, exist_ok=False)
        self._session_cache_path = cache_path
        self._persistent_cache_path = (
            Path(resolved_persistent).expanduser().resolve()
            if resolved_persistent is not None
            else None
        )
        if self._persistent_cache_path is not None:
            self._persistent_cache_path.mkdir(parents=True, exist_ok=True)

        config_payload: dict[str, Any] = {
            "worker_count": eff_worker_count or 0,
            "minecraft_headroom_cores": eff_headroom,
            "use_shared_pool": eff_shared_pool,
            "max_queue_size": eff_queued,
            "max_queued_tasks": eff_queued,
            "max_concurrent_tasks": eff_concurrent or 0,
            "max_retained_result_bytes": eff_retained,
            "max_cache_bytes": eff_max_cache_bytes,
            "max_message_bytes": requested_message_bytes,
            "max_buffer_bytes": requested_buffer_bytes,
            "quarantine_threshold": eff_quarantine,
        }
        if self._persistent_cache_path is not None:
            config_payload["persistent_cache_root"] = str(self._persistent_cache_path)
        config_json = json.dumps(config_payload, separators=(",", ":"))

        self._modules: dict[str, Module] = {}
        self._bridge_lock = threading.RLock()
        self._active_preloads: set[PreloadHandle] = set()
        self.last_precompile_report: PrecompileReport | None = None
        self.last_preload_report: PrecompileReport | None = None
        self._minescript = None
        self._loader = None
        self._bridge = _bridge
        self.runtime_version: str | None = None
        if self._bridge is None:
            try:
                self._bridge, self._loader, self._minescript = self._connect(
                    resolved_bridge_jar,
                    cache_path,
                    dependencies,
                    eff_max_cache_entries,
                    self.session_id,
                    config_json,
                )
            except Exception:
                with suppress(OSError):
                    self._session_cache_path.rmdir()
                if self._owned_temp_parent is not None:
                    with suppress(OSError):
                        self._owned_temp_parent.rmdir()
                raise
        bridge = self._require_bridge()
        hello_method = getattr(bridge, "hello", None)
        if hello_method is not None:
            try:
                from .protocol import hello, negotiate

                local = hello(
                    self.session_id,
                    self.capabilities,
                    max_message_bytes=requested_message_bytes,
                    max_buffer_bytes=requested_buffer_bytes,
                )
                remote_raw = self._unbox_value(self._invoke(hello_method))
                remote = json.loads(str(remote_raw))
                remote_runtime_ver = remote.get("runtime_version")
                self.runtime_version = str(remote_runtime_ver) if remote_runtime_ver else None
                if self._strict_version_check:
                    check_runtime_compatibility(self.runtime_version)
                self.negotiated_protocol = negotiate(
                    local, remote, required={"compile.java25", "module.invoke"}
                )
                self.negotiated_capabilities = self.negotiated_protocol.capabilities
            except MSJRError:
                self.close()
                raise
            except Exception as exc:
                self.close()
                raise MSJRError(
                    f"Bridge protocol negotiation failed: {exc}",
                    code="MSJR_HANDSHAKE_FAILED",
                    session_id=self.session_id,
                ) from exc
        else:
            version = getattr(self._bridge, "protocolVersion", lambda: self.protocol_version)()
            if version != self.protocol_version:
                self.close()
                raise MSJRError(
                    f"Bridge protocol {version} is incompatible with SDK protocol {self.protocol_version}",
                    code="MSJR_PROTOCOL_MISMATCH",
                    session_id=self.session_id,
                )
            names = getattr(self._bridge, "capabilities", lambda: "")()
            self.negotiated_capabilities = frozenset(filter(None, names.split(",")))

    @staticmethod
    def _connect(
        bridge_jar,
        cache_path,
        dependencies,
        max_cache_entries,
        session_id,
        config_json="{}",
    ):
        try:
            import minescript  # type: ignore[import-not-found]

            from java import AutoReleasePool, JavaClass, JavaObject  # type: ignore[import-not-found]
        except ImportError as exc:
            raise MSJRError("Runtime must be created inside MineScript's Python environment") from exc
        jar = Path(bridge_jar or os.environ.get("MSJR_BRIDGE_JAR", "")).expanduser().resolve()
        if not jar.is_file():
            raise MSJRError(f"MSJR bridge jar not found: {jar}. Set MSJR_BRIDGE_JAR or pass bridge_jar.")
        loader = None
        bridge = None
        try:
            with minescript.script_loop:
                file = JavaClass("java.io.File")(str(jar))
                url = file.toURI().toURL()
                url_array_class = JavaClass("java.net.URL")
                url_array_id = minescript.java_new_array(url_array_class.id, url.id)
                if type(url_array_id) is not int or url_array_id == 0:
                    raise MSJRError("Failed to allocate Java URL[] array for bridge loader")
                url_array = JavaObject(url_array_id)
                minescript_class = JavaClass("net.minescript.common.Minescript")
                parent = minescript_class.class_.getClassLoader()
                loader_class = JavaClass("java.net.URLClassLoader")
                loader_constructor = minescript.java_ctor(loader_class.id)
                try:
                    loader_id = minescript.java_new_instance(
                        loader_constructor, url_array.id, parent.id
                    )
                finally:
                    minescript.java_release(loader_constructor)
                if type(loader_id) is not int or loader_id == 0:
                    raise MSJRError("Failed to create URLClassLoader for MSJR bridge jar")
                loader = JavaObject(loader_id)

                bridge_class = loader.loadClass("msjr.core.RuntimeBridge")
                if bridge_class is None or getattr(bridge_class, "id", 0) == 0:
                    raise MSJRError("RuntimeBridge class could not be loaded from MSJR bridge jar")
                bridge_constructor = minescript.java_ctor(bridge_class.id)
                dependency_path = os.pathsep.join(str(Path(p).resolve()) for p in dependencies)
                try:
                    with AutoReleasePool() as auto:
                        constructor_args = (
                            session_id,
                            str(cache_path),
                            dependency_path,
                            max_cache_entries,
                            config_json,
                        )
                        handles = tuple(auto.to_java_handle(value) for value in constructor_args)
                        bridge_id = minescript.java_new_instance(bridge_constructor, *handles)
                finally:
                    minescript.java_release(bridge_constructor)
                if type(bridge_id) is not int or bridge_id == 0:
                    raise MSJRError("RuntimeBridge constructor returned null handle")
                bridge = JavaObject(bridge_id)
                return bridge, loader, minescript
        except MSJRError:
            if bridge is not None:
                with suppress(Exception), minescript.script_loop:
                    bridge.close()
            if loader is not None:
                with suppress(Exception), minescript.script_loop:
                    loader.close()
            raise
        except Exception as exc:
            if bridge is not None:
                with suppress(Exception), minescript.script_loop:
                    bridge.close()
            if loader is not None:
                with suppress(Exception), minescript.script_loop:
                    loader.close()
            raise _build_msjr_error(
                "Could not initialize Java bridge",
                exc,
                default_code="MSJR_INIT_FAILED",
                session_id=session_id,
            ) from exc

    def _check_open(self) -> None:
        if self._closed:
            raise MSJRError("Runtime is closed")

    def _require_bridge(self) -> _Bridge:
        bridge = self._bridge
        if bridge is None:
            raise MSJRError("Java bridge is unavailable")
        return bridge

    def load(
        self,
        name: str,
        source: str | os.PathLike[str] | None = None,
        entry_class: str | None = None,
    ) -> Module:
        """Compile and load a Java module by manifest name or explicit source & entry class."""
        self._check_open()
        bridge = self._require_bridge()
        if not name:
            raise ValueError("name must be non-empty")
        if (source is None) != (entry_class is None):
            raise ValueError(
                "Both source and entry_class must be provided together, or omit both to load from java_dir"
            )
        if source is None and entry_class is None:
            if self.java_dir is None or not self.java_dir.is_dir():
                raise MSJRError(
                    f"Cannot load module {name!r} by name: no Java directory was discovered or configured",
                    code="MSJR_JAVA_DIR_MISSING",
                    session_id=self.session_id,
                    module_id=name,
                )
            manifest = ModuleManifest.discover(self.java_dir)
            matches = [spec for spec in manifest.modules if spec.id == name]
            if not matches:
                available = ", ".join(sorted(spec.id for spec in manifest.modules)) or "<none>"
                raise MSJRError(
                    f"Java module {name!r} was not found under {self.java_dir} (available: {available})",
                    code="MSJR_MODULE_NOT_FOUND",
                    session_id=self.session_id,
                    module_id=name,
                )
            if len(matches) > 1:
                raise MSJRError(
                    f"Ambiguous module registration for {name!r} under {self.java_dir}",
                    code="MSJR_DUPLICATE_MODULE",
                    session_id=self.session_id,
                    module_id=name,
                )
            spec = matches[0]
            if spec.dependencies or spec.classpath or spec.compiler_options:
                graph = resolve_module_graph(manifest)
                needed_ids: set[str] = {name}
                stack = list(spec.dependencies)
                while stack:
                    dep_id = stack.pop()
                    if dep_id not in needed_ids:
                        needed_ids.add(dep_id)
                        dep_spec = graph.specs.get(dep_id)
                        if dep_spec is not None:
                            stack.extend(dep_spec.dependencies)
                sub_manifest = ModuleManifest(
                    modules=tuple(item for item in graph.ordered if item.id in needed_ids)
                )
                return self.preload_all(sub_manifest)[name]
            source = spec.source
            entry_class = spec.entry_class

        assert source is not None and entry_class is not None
        if not entry_class:
            raise ValueError("entry_class must be non-empty")
        try:
            with self._bridge_lock:
                if self._minescript is None:
                    handle = bridge.load(name, str(Path(source).resolve()), entry_class)
                else:
                    with self._minescript.script_loop:
                        handle = bridge.load(name, str(Path(source).resolve()), entry_class)
        except MSJRError:
            raise
        except Exception as exc:
            raise _build_msjr_error(
                f"Could not load module {name!r}",
                exc,
                default_code="MSJR_LOAD_FAILED",
                session_id=self.session_id,
                module_id=name,
                operation="load",
                bridge=bridge,
                invoke=self._invoke,
                unbox=self._unbox_value,
            ) from exc
        module = Module(self, name, handle)
        previous = self._modules.get(name)
        self._modules[name] = module
        if previous is not None:
            failures = previous._invalidate_and_close_resources()
            if failures:
                raise MSJRError(
                    f"Module {name!r} was replaced, but resource cleanup failed: "
                    + "; ".join(str(failure) for failure in failures)
                )
        return module

    def _resolve_default_source(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None,
    ) -> str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec]:
        if source is not None:
            return source
        if self.java_dir is None:
            raise MSJRError(
                "No Java source directory discovered or configured; pass a directory/manifest or initialize Runtime inside a valid MSJR installation",
                code="MSJR_JAVA_DIR_MISSING",
                session_id=self.session_id,
            )
        return self.java_dir

    def precompile_all(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
        raise_on_error: bool = True,
    ) -> PrecompileReport:
        """Discover, DAG-resolve, compile in parallel, and cache modules without initializing."""
        resolved_source = self._resolve_default_source(source)
        resolved_progress = resolve_progress_config(feedback, progress)
        return run_precompile_all(
            self,
            resolved_source,
            progress=resolved_progress,
            cancel_token=cancel_token,
            timeout=timeout,
            raise_on_error=raise_on_error,
        )

    def preload_all(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
    ) -> PreloadedModules:
        """Discover, parallel-compile, stage, initialize, and atomically register modules."""
        resolved_source = self._resolve_default_source(source)
        resolved_progress = resolve_progress_config(feedback, progress)
        return run_preload_all(
            self,
            resolved_source,
            progress=resolved_progress,
            cancel_token=cancel_token,
            timeout=timeout,
        )

    def preload_cache(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
    ) -> PreloadedModules:
        """Precompile and preload discovered modules using the installed persistent cache."""
        effective_feedback = (
            feedback if feedback is not None or progress is not None else self._default_feedback
        )
        return self.preload_all(
            source,
            feedback=effective_feedback,
            progress=progress,
            cancel_token=cancel_token,
            timeout=timeout,
        )

    def preload_all_async(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
    ) -> PreloadHandle:
        """Start asynchronous parallel compilation and atomic preloading with progress and cancel."""
        resolved_source = self._resolve_default_source(source)
        resolved_progress = resolve_progress_config(feedback, progress)
        return start_preload_all_async(
            self,
            resolved_source,
            progress=resolved_progress,
            cancel_token=cancel_token,
            timeout=timeout,
        )

    def preload_cache_async(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
    ) -> PreloadHandle:
        """Asynchronous equivalent of ``Runtime.preload_cache()``."""
        effective_feedback = (
            feedback if feedback is not None or progress is not None else self._default_feedback
        )
        return self.preload_all_async(
            source,
            feedback=effective_feedback,
            progress=progress,
            cancel_token=cancel_token,
            timeout=timeout,
        )

    def clear_cache(self) -> dict[str, Any]:
        """Remove MSJR-owned persistent cache entries safely without touching Java sources."""
        self._check_open()
        cache_dir = self._persistent_cache_path
        cleared_entries = 0
        cleared_bytes = 0
        deferred_paths: list[str] = []
        if cache_dir is not None and cache_dir.is_dir():
            resolved_root = cache_dir.resolve()
            for child in list(resolved_root.iterdir()):
                if not child.is_dir() or child.is_symlink():
                    continue
                is_cache_entry = (
                    (child / ".msjr-manifest").is_file()
                    or child.name.startswith(".publish-")
                    or (len(child.name) == 64 and all(c in "0123456789abcdef" for c in child.name))
                )
                if not is_cache_entry:
                    continue
                entry_bytes = sum(
                    f.stat().st_size for f in child.rglob("*") if f.is_file()
                )
                try:
                    shutil.rmtree(child)
                    cleared_entries += 1
                    cleared_bytes += entry_bytes
                except OSError:
                    deferred_paths.append(str(child))
        return {
            "persistent_cache_dir": str(cache_dir) if cache_dir is not None else None,
            "cleared_entries": cleared_entries,
            "cleared_bytes": cleared_bytes,
            "deferred_paths": deferred_paths,
        }

    def rebuild_cache(
        self,
        source: str | os.PathLike[str] | ModuleManifest | Iterable[ModuleSpec] | None = None,
        *,
        feedback: ProgressMode | ProgressConfig | ProgressReporter | Callable[[PreloadProgressEvent], Any] | None = None,
        progress: ProgressConfig | ProgressReporter | None = None,
        cancel_token: PreloadCancelToken | None = None,
        timeout: float | None = None,
    ) -> PreloadedModules:
        """Clear persistent compiled cache entries and rebuild all discovered modules."""
        self.clear_cache()
        return self.preload_cache(
            source,
            feedback=feedback,
            progress=progress,
            cancel_token=cancel_token,
            timeout=timeout,
        )

    def cache_status(self) -> dict[str, Any]:
        """Report persistent disk cache state along with current session cache metrics."""
        self._check_open()
        session_metrics = self.metrics()
        cache_dir = self._persistent_cache_path
        valid_entries = 0
        corrupted_entries = 0
        persistent_bytes = 0
        if cache_dir is not None and cache_dir.is_dir():
            for child in cache_dir.iterdir():
                if not child.is_dir() or child.is_symlink():
                    continue
                if child.name.startswith("."):
                    continue
                persistent_bytes += sum(
                    f.stat().st_size for f in child.rglob("*") if f.is_file()
                )
                manifest = child / ".msjr-manifest"
                if _verify_disk_manifest(child, manifest):
                    valid_entries += 1
                else:
                    corrupted_entries += 1
        return {
            "persistent_cache_dir": str(cache_dir) if cache_dir is not None else None,
            "persistent_entries": valid_entries + corrupted_entries,
            "persistent_valid_entries": valid_entries,
            "persistent_corrupted_entries": corrupted_entries,
            "persistent_bytes": persistent_bytes,
            "session_cache_entries": int(session_metrics.get("cache_entries", 0)),
            "session_cache_bytes": int(session_metrics.get("cache_bytes", 0)),
            "session_cache_hits": int(session_metrics.get("cache_hits", 0)),
            "session_cache_misses": int(session_metrics.get("cache_misses", 0)),
            "session_compilations": int(session_metrics.get("compilations", 0)),
        }

    def _register_preloaded_module(self, name: str, handle: Any) -> Module:
        module = Module(self, name, handle)
        with self._bridge_lock:
            previous = self._modules.get(name)
            self._modules[name] = module
        if previous is not None:
            previous._invalidate_and_close_resources()
        return module

    def _track_active_preload(self, handle: PreloadHandle) -> None:
        with self._bridge_lock:
            self._active_preloads.add(handle)

    def _discard_active_preload(self, handle: PreloadHandle) -> None:
        with self._bridge_lock:
            self._active_preloads.discard(handle)

    def unload(self, name: str) -> None:
        self._check_open()
        module = self._modules.pop(name, None)
        if module is not None:
            failures = module._invalidate_and_close_resources()
            try:
                self._unbox_value(self._invoke(self._require_bridge().unload, name), module_id=name)
            except Exception as exc:  # noqa: BLE001 - bridge wrappers expose varied Java exceptions.
                failures.append(exc)
            if failures:
                raise MSJRError(
                    f"Could not unload module {name!r}: "
                    + "; ".join(str(failure) for failure in failures)
                ) from failures[0]

    def clear_quarantine(self, name: str) -> bool:
        """Clear a module generation's fault quarantine in Java if supported."""
        self._check_open()
        bridge = self._require_bridge()
        method = getattr(bridge, "clearQuarantine", None)
        if method is None:
            return False
        try:
            raw = self._invoke(method, name)
            raw = self._unbox_value(raw, module_id=name)
            return bool(raw)
        except Exception as exc:
            raise _build_msjr_error(
                f"Could not clear quarantine for module {name!r}",
                exc,
                default_code="MSJR_QUARANTINE_CLEAR_FAILED",
                session_id=self.session_id,
                module_id=name,
                operation="clear_quarantine",
                bridge=bridge,
                invoke=self._invoke,
                unbox=self._unbox_value,
            ) from exc

    def submit(
        self,
        module: Module,
        operation: str,
        *arguments: Any,
        start_deadline_ms: int = 30_000,
        execution_deadline_ms: int | None = None,
        priority: int = 0,
    ):
        """Submit bounded Java work.

        ``start_deadline_ms`` bounds queue wait time; ``execution_deadline_ms``
        (if given) triggers cooperative interruption and ``TIMED_OUT`` status.
        """
        self._check_open()
        if module._runtime is not self or module._closed:
            raise MSJRError("Module is not active in this runtime session")
        if isinstance(start_deadline_ms, bool) or start_deadline_ms < 1 or start_deadline_ms > 300_000:
            raise ValueError("start_deadline_ms must be between 1 and 300000")
        if execution_deadline_ms is not None and (
            isinstance(execution_deadline_ms, bool)
            or execution_deadline_ms < 1
            or execution_deadline_ms > 3_600_000
        ):
            raise ValueError("execution_deadline_ms must be between 1 and 3600000")
        if isinstance(priority, bool) or not isinstance(priority, int) or priority < -100 or priority > 100:
            raise ValueError("priority must be an integer between -100 and 100")
        bridge = self._require_bridge()
        if "task.submit" not in self.negotiated_capabilities:
            raise MSJRError("Bridge does not advertise task.submit")
        req_id = uuid4().hex
        call_arguments = None
        try:
            if len(arguments) > 65_536:
                raise ValueError("too many arguments in one call")
            prepared = tuple(self._prepare_argument(value) for value in arguments)
            from .protocol import request

            envelope = request(
                self.session_id,
                req_id,
                operation,
                _json_size_view(prepared),
                max_bytes=self._max_message_bytes,
            )
            call_arguments = self._marshal_arguments(prepared, already_prepared=True)
            submit_with_options = getattr(bridge, "submitWithOptions", None)
            submit_request = getattr(bridge, "submitRequest", None)
            if submit_with_options is not None:
                raw_task_id = self._invoke_with_long_args(
                    submit_with_options,
                    envelope["session"],
                    envelope["id"],
                    module._handle,
                    envelope["op"],
                    call_arguments,
                    start_deadline_ms,
                    0 if execution_deadline_ms is None else execution_deadline_ms,
                    priority,
                )
            elif submit_request is not None:
                raw_task_id = self._invoke_with_long_args(
                    submit_request,
                    envelope["session"],
                    envelope["id"],
                    module._handle,
                    envelope["op"],
                    call_arguments,
                    start_deadline_ms,
                )
            else:
                raw_task_id = self._invoke_with_long_args(
                    bridge.submit,
                    module._handle,
                    envelope["op"],
                    call_arguments,
                    start_deadline_ms,
                )
            raw_task_id = self._unbox_value(raw_task_id, module_id=module.name)
            task_id = int(raw_task_id)
            getter = bridge.task

            def invoke_task(function, *args):
                snapshot = self._invoke_with_long_args(function, *args)
                function_name = getattr(function, "member_name", None) or getattr(function, "__name__", None)
                if function is getter or function_name == "task":
                    if isinstance(snapshot, dict):
                        return snapshot
                    try:
                        state = self._invoke(snapshot.state)
                        result = self._invoke(snapshot.result)
                        error = self._invoke(snapshot.error)
                        terminated_fn = getattr(snapshot, "terminated", None)
                        quarantined_fn = getattr(snapshot, "quarantined", None)
                        terminated = self._invoke(terminated_fn) if callable(terminated_fn) else None
                        quarantined = self._invoke(quarantined_fn) if callable(quarantined_fn) else None
                        if self._minescript is not None:
                            state = self._unbox_value(state, module_id=module.name)
                            result = self._unbox_value(result, module_id=module.name)
                            error = self._unbox_value(error, module_id=module.name)
                            if terminated is not None:
                                terminated = self._unbox_value(terminated, module_id=module.name)
                            if quarantined is not None:
                                quarantined = self._unbox_value(quarantined, module_id=module.name)
                        return {
                            "state": state,
                            "result": result,
                            "error": error,
                            "terminated": terminated,
                            "quarantined": quarantined,
                        }
                    finally:
                        if self._minescript is not None and hasattr(snapshot, "id"):
                            self._release_java_object(snapshot)
                if self._minescript is not None and hasattr(snapshot, "id"):
                    return self._unbox_value(snapshot, module_id=module.name)
                return snapshot

            from .tasks import RemoteTask

            return RemoteTask(bridge, task_id, invoke_task)
        except MSJRError:
            raise
        except Exception as exc:
            raise _build_msjr_error(
                "Could not submit Java task",
                exc,
                default_code="MSJR_TASK_SUBMIT_FAILED",
                session_id=self.session_id,
                module_id=module.name,
                operation=operation,
                request_id=req_id,
                bridge=bridge,
                invoke=self._invoke,
                unbox=self._unbox_value,
            ) from exc
        finally:
            self._release_java_object(call_arguments)

    def _release_java_object(self, value: Any) -> None:
        if self._minescript is None or value is None:
            return
        with self._bridge_lock:
            if hasattr(value, "ref") and getattr(value, "ref", None) is not None:
                with self._minescript.script_loop:
                    value.ref.decrement()
                    value.ref = None

    def _unbox_value(self, value: Any, *, module_id: str | None = None) -> Any:
        """Canonical Java-to-Python unboxing with deterministic handle release."""
        if self._minescript is None or value is None:
            return value
        if type(value).__name__ == "Float" and hasattr(value, "value"):
            return float(value.value)
        if not hasattr(value, "id"):
            return value
        with self._bridge_lock:
            java = self._minescript
            try:
                if value.id == getattr(java, "java_null", 0):
                    self._release_java_object(value)
                    return None
                type_info = self._invoke(java.java_type_info, value.id)
                class_name = type_info.get("class_name") if isinstance(type_info, dict) else None
                if class_name == "msjr.api.TypedBuffer":
                    try:
                        raw_envelope = self._invoke(value.encodeEnvelope)
                        envelope = str(self._unbox_value(raw_envelope, module_id=module_id))
                    finally:
                        self._release_java_object(value)
                    from .protocol import decode_buffer_envelope

                    return decode_buffer_envelope(
                        envelope,
                        max_bytes=self._max_buffer_bytes,
                    )
                if class_name in {"java.lang.Long", "java.lang.Short", "java.lang.Byte", "java.lang.Integer"}:
                    try:
                        return int(self._invoke(java.java_to_string, value.id))
                    finally:
                        self._release_java_object(value)
                if class_name == "java.lang.Boolean":
                    try:
                        return str(self._invoke(java.java_to_string, value.id)).strip().lower() == "true"
                    finally:
                        self._release_java_object(value)
                if class_name in {"java.lang.Character", "java.lang.String"}:
                    try:
                        return str(self._invoke(java.java_to_string, value.id))
                    finally:
                        self._release_java_object(value)
                if class_name in {"java.lang.Float", "java.lang.Double"}:
                    try:
                        with java.script_loop:
                            primitive = java.java_unbox(value.id, release=False)
                        if primitive is not None:
                            return float(primitive[1])
                        return float(self._invoke(java.java_to_string, value.id))
                    finally:
                        self._release_java_object(value)
                with java.script_loop:
                    primitive = java.java_unbox(value.id, release=False)
                if primitive is None:
                    return value
                try:
                    tag, unboxed = primitive
                    if tag == "null":
                        return None
                    if tag == "float":
                        return float(unboxed)
                    return unboxed
                finally:
                    self._release_java_object(value)
            except MSJRError:
                raise
            except Exception as exc:
                raise MSJRError(
                    f"Could not convert Java result: {exc}",
                    code="MSJR_MARSHAL_FAILED",
                    session_id=self.session_id,
                    module_id=module_id,
                ) from exc

    def _unbox_primitive(self, value: Any) -> Any:
        return self._unbox_value(value)

    def _invoke_with_long_args(self, function: Any, *args: Any) -> Any:
        """Invoke a bridge callable, boxing out-of-int32 Python ints as ``java_long``."""
        if self._minescript is None:
            return self._invoke(function, *args)
        with self._bridge_lock:
            from java import JavaObject  # type: ignore[attr-defined]

            temp_longs: list[Any] = []
            converted: list[Any] = []
            with self._minescript.script_loop:
                for value in args:
                    if type(value) is int and not (-(2**31) <= value <= 2**31 - 1):
                        if not (-(2**63) <= value <= 2**63 - 1):
                            raise ValueError("integer value exceeds signed 64-bit Java range")
                        obj = JavaObject(self._minescript.java_long(value))
                        temp_longs.append(obj)
                        converted.append(obj)
                    else:
                        converted.append(value)
            try:
                return self._invoke(function, *converted)
            finally:
                for obj in temp_longs:
                    with suppress(Exception):
                        self._release_java_object(obj)

    def _invoke(self, function, *args):
        with self._bridge_lock:
            if self._minescript is None:
                return function(*args)
            import java as java_bridge  # type: ignore[import-not-found]

            java_object = java_bridge.JavaObject
            before_counts: dict[int, tuple[Any, int]] = {}
            for value in args:
                if isinstance(value, java_object) and value.ref is not None:
                    before_counts.setdefault(id(value.ref), (value.ref, value.ref.count))
            try:
                with self._minescript.script_loop:
                    return function(*args)
            finally:
                if before_counts:
                    with self._minescript.script_loop:
                        for ref, count_before in before_counts.values():
                            while ref.count > count_before:
                                ref.decrement()

    def _marshal_arguments(
        self, arguments: tuple[Any, ...], *, already_prepared: bool = False
    ) -> Any:
        if len(arguments) > 65_536:
            raise ValueError("too many arguments in one call")
        converted = (
            arguments
            if already_prepared
            else tuple(self._prepare_argument(value) for value in arguments)
        )
        if self._minescript is None:
            return list(converted)
        minescript = self._minescript
        from java import AutoReleasePool, JavaClass, JavaObject  # type: ignore[attr-defined]

        total = [0]
        with minescript.script_loop, AutoReleasePool() as auto:
            map_class = None

            def to_handle(value: Any, depth: int) -> int:
                nonlocal map_class
                total[0] += 1
                if total[0] > 1_000_000 or depth > 16:
                    raise ValueError("argument structure exceeds size or nesting limits")
                if value is None:
                    return 0
                value_type = type(value)
                if value_type is bool:
                    return auto(minescript.java_bool(value))
                if value_type is int:
                    if -(2**31) <= value <= 2**31 - 1:
                        return auto(minescript.java_int(value))
                    if -(2**63) <= value <= 2**63 - 1:
                        return auto(minescript.java_long(value))
                    raise ValueError("integer value exceeds signed 64-bit Java range")
                if isinstance(value, (list, tuple)):
                    elements = [to_handle(element, depth + 1) for element in value]
                    return auto(minescript.java_new_array(0, *elements))
                if isinstance(value, Mapping):
                    if map_class is None:
                        map_class = JavaClass("java.util.LinkedHashMap")
                    java_map = map_class()
                    put_member = auto(minescript.java_member(java_map.id, "put", True))
                    for key, item in value.items():
                        key_handle = to_handle(str(key), depth + 1)
                        val_handle = to_handle(item, depth + 1)
                        result_handle = minescript.java_call_method(
                            java_map.id, put_member, key_handle, val_handle
                        )
                        if type(result_handle) is int and result_handle != 0:
                            minescript.java_release(result_handle)
                    map_id = java_map.id
                    java_map.ref = None
                    return auto(map_id)
                if isinstance(value, JavaObject):
                    return value.id
                return auto.to_java_handle(value)

            handles = [to_handle(value, 0) for value in converted]
            array_id = minescript.java_new_array(0, *handles)
        return JavaObject(array_id)

    def _prepare_argument(self, value: Any) -> Any:
        if isinstance(value, Mapping) and value.get("$msjr_buffer") == 1:
            if "buffer.base64" not in self.negotiated_capabilities:
                raise MSJRError("Bridge does not advertise buffer.base64")
            from .protocol import encode_buffer_envelope

            return encode_buffer_envelope(value, max_bytes=self._max_buffer_bytes)
        if type(value).__name__ == "Float" and hasattr(value, "value"):
            return float(value.value)
        if isinstance(value, list):
            return [self._prepare_argument(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._prepare_argument(item) for item in value)
        if isinstance(value, Mapping):
            return {key: self._prepare_argument(item) for key, item in value.items()}
        return value

    def client_capabilities(self, module: Module) -> frozenset[str]:
        self._check_module(module)
        if module._client_capabilities is not None:
            return module._client_capabilities
        bridge = self._require_bridge()
        if "module.capabilities" not in self.negotiated_capabilities:
            module._client_capabilities = frozenset()
            return module._client_capabilities
        method = getattr(bridge, "moduleCapabilities", None)
        if method is None:
            module._client_capabilities = frozenset()
            return module._client_capabilities
        try:
            raw = self._unbox_value(self._invoke(method, module.name), module_id=module.name)
            module._client_capabilities = frozenset(filter(None, str(raw).split(",")))
            return module._client_capabilities
        except Exception as exc:
            raise _build_msjr_error(
                f"Could not discover capabilities for module {module.name!r}",
                exc,
                default_code="MSJR_CAPABILITIES_FAILED",
                session_id=self.session_id,
                module_id=module.name,
                operation="moduleCapabilities",
                bridge=bridge,
                invoke=self._invoke,
                unbox=self._unbox_value,
            ) from exc

    def client_request(self, module: Module, capability: str, *arguments: Any) -> Any:
        self._check_module(module)
        if capability not in self.client_capabilities(module):
            raise MSJRError(f"Module {module.name!r} does not advertise {capability!r}")
        if "client.request" not in self.negotiated_capabilities:
            raise MSJRError("Bridge does not advertise client.request")
        bridge = self._require_bridge()
        method = getattr(bridge, "clientRequestEnvelope", None)
        envelope_method = method is not None
        if not envelope_method:
            method = getattr(bridge, "clientRequest", None)
        if method is None:
            raise MSJRError("Bridge does not support client service requests")
        req_id = uuid4().hex
        marshalled = None
        try:
            if len(arguments) > 65_536:
                raise ValueError("too many arguments in one call")
            prepared = tuple(self._prepare_argument(value) for value in arguments)
            from .protocol import request

            envelope = request(
                self.session_id,
                req_id,
                capability,
                _json_size_view(prepared),
                max_bytes=self._max_message_bytes,
            )
            marshalled = self._marshal_arguments(prepared, already_prepared=True)
            if envelope_method:
                result = self._invoke(
                    method,
                    envelope["session"],
                    envelope["id"],
                    module._handle,
                    capability,
                    marshalled,
                )
            else:
                result = self._invoke(method, module._handle, capability, marshalled)
            return module._unbox(result)
        except MSJRError:
            raise
        except Exception as exc:
            raise _build_msjr_error(
                f"Client request {capability!r} failed",
                exc,
                default_code="MSJR_CLIENT_REQUEST_FAILED",
                session_id=self.session_id,
                module_id=module.name,
                operation=capability,
                request_id=req_id,
                bridge=bridge,
                invoke=self._invoke,
                unbox=self._unbox_value,
            ) from exc
        finally:
            self._release_java_object(marshalled)

    def _check_module(self, module: Module) -> None:
        self._check_open()
        if module._runtime is not self or module._closed:
            raise MSJRError("Module is not active in this runtime session")

    @property
    def _max_message_bytes(self) -> int:
        from .protocol import MAX_MESSAGE_BYTES

        return getattr(getattr(self, "negotiated_protocol", None), "max_message_bytes", MAX_MESSAGE_BYTES)

    @property
    def _max_buffer_bytes(self) -> int:
        from .protocol import MAX_BUFFER_BYTES

        return getattr(getattr(self, "negotiated_protocol", None), "max_buffer_bytes", MAX_BUFFER_BYTES)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._bridge_lock:
            active_preloads = list(self._active_preloads)
            self._active_preloads.clear()
        for handle in active_preloads:
            handle.cancel()
        for handle in active_preloads:
            handle.join(timeout=1.0)
        failures: list[Exception] = []
        with self._bridge_lock:
            for module in self._modules.values():
                failures.extend(module._invalidate_and_close_resources())
            self._modules.clear()
        failure: Exception | None = failures[0] if failures else None
        status: dict[str, Any] = {
            "closed": True,
            "cleanup_status": "CLEANED",
            "reason": "",
            "deferred_paths": [],
            "deferred_count": 0,
            "quarantined_tasks": 0,
        }
        bridge = self._bridge
        self._bridge = None
        if bridge is not None:
            with self._bridge_lock:
                try:
                    if self._minescript is None:
                        bridge.close()
                    else:
                        with self._minescript.script_loop:
                            bridge.close()
                except Exception as exc:  # noqa: BLE001 - Java bridge wrappers raise varied exception types.
                    if failure is None:
                        failure = exc
                finally:
                    status_fn = getattr(bridge, "shutdownStatusJson", None)
                    if status_fn is not None:
                        with suppress(Exception):
                            if self._minescript is None:
                                raw_status = status_fn()
                            else:
                                with self._minescript.script_loop:
                                    raw_status = status_fn()
                            raw_status = self._unbox_value(raw_status)
                            parsed = json.loads(str(raw_status))
                            if isinstance(parsed, dict):
                                status = parsed
                    with suppress(Exception):
                        self._release_java_object(bridge)
        loader = self._loader
        self._loader = None
        if loader is not None and self._minescript is not None:
            with self._bridge_lock:
                try:
                    with self._minescript.script_loop:
                        loader.close()
                except Exception as exc:  # noqa: BLE001 - close the loader even if bridge shutdown failed.
                    if failure is None:
                        failure = exc
                finally:
                    with suppress(Exception):
                        self._release_java_object(loader)

        deferred_paths = [str(p) for p in status.get("deferred_paths", [])]
        if status.get("cleanup_status") != "DEFERRED":
            removed = _rmdir_with_retry(self._session_cache_path)
            if self._owned_temp_parent is not None and removed:
                _rmdir_with_retry(self._owned_temp_parent)
            if self._session_cache_path.exists():
                status["cleanup_status"] = "DEFERRED"
                if not status.get("reason"):
                    status["reason"] = "Session cache directory remains locked or non-empty"
                path_str = str(self._session_cache_path)
                if path_str not in deferred_paths:
                    deferred_paths.append(path_str)
        elif self._owned_temp_parent is not None and str(self._owned_temp_parent) not in deferred_paths:
            # Leave session directory intact for Java deferred cleanup, ensure status reflects deferral.
            pass
        status["closed"] = True
        status["deferred_paths"] = deferred_paths
        status["deferred_count"] = len(deferred_paths)
        self.shutdown_status = status

        if failure is not None:
            shutdown_exc = MSJRError(f"Runtime shutdown failed: {failure}")
            self.last_shutdown_error = shutdown_exc
            raise shutdown_exc from failure

    def metrics(self) -> dict[str, int | float]:
        """Return session counters and process-wide JVM heap estimates."""
        self._check_open()
        bridge = self._require_bridge()
        metrics_method = getattr(bridge, "metrics", None)
        if metrics_method is not None:
            try:
                raw_metrics = self._unbox_value(self._invoke(metrics_method))
                return json.loads(str(raw_metrics))
            except Exception as exc:
                raise MSJRError(f"Could not read runtime metrics: {exc}") from exc
        return {
            "calls": int(self._unbox_value(self._invoke(bridge.callCount))),
            "failures": int(self._unbox_value(self._invoke(bridge.failureCount))),
            "compilations": int(self._unbox_value(self._invoke(bridge.compilationCount))),
            "cache_hits": int(self._unbox_value(self._invoke(bridge.cacheHitCount))),
            "active_modules": int(self._unbox_value(self._invoke(bridge.activeModuleCount))),
            "queued_tasks": int(self._unbox_value(self._invoke(bridge.queuedTaskCount))),
            "worker_capacity": int(self._unbox_value(self._invoke(bridge.workerCount))),
            "outstanding_tasks": int(self._unbox_value(self._invoke(bridge.outstandingTaskCount))),
        }

    def __enter__(self) -> Self:
        self._check_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> Literal[False]:
        if exc_val is None:
            self.close()
            return False
        try:
            self.close()
        except Exception as close_exc:  # noqa: BLE001 - preserve active body exception
            self.last_shutdown_error = close_exc
            with suppress(Exception):
                exc_val.add_note(
                    f"MSJR shutdown error (suppressed to preserve primary exception): {close_exc}"
                )
        return False


class Module:
    """One loaded module generation owned by a Runtime."""

    def __init__(self, runtime: Runtime, name: str, handle: Any) -> None:
        self._runtime = runtime
        self.name = name
        self._handle = handle
        self._closed = False
        self._client_capabilities: frozenset[str] | None = None
        self._resources: dict[int, Any] = {}
        self._resources_lock = threading.Lock()

    def call(self, operation: str, *arguments: Any) -> Any:
        self._runtime._check_open()
        bridge = self._runtime._require_bridge()
        if self._closed:
            raise MSJRError(f"Module {self.name!r} is closed")
        req_id = uuid4().hex
        call_arguments = None
        try:
            if len(arguments) > 65_536:
                raise ValueError("too many arguments in one call")
            prepared = tuple(self._runtime._prepare_argument(value) for value in arguments)
            from .protocol import request

            envelope = request(
                self._runtime.session_id,
                req_id,
                operation,
                _json_size_view(prepared),
                max_bytes=self._runtime._max_message_bytes,
            )
            call_arguments = self._runtime._marshal_arguments(prepared, already_prepared=True)
            request_method = getattr(bridge, "request", None)
            if request_method is None:
                result = self._runtime._invoke(
                    bridge.call, self._handle, envelope["op"], call_arguments
                )
            else:
                result = self._runtime._invoke(
                    request_method,
                    envelope["session"],
                    envelope["id"],
                    self._handle,
                    envelope["op"],
                    call_arguments,
                )
            return self._unbox(result)
        except MSJRError:
            raise
        except Exception as exc:
            raise _build_msjr_error(
                f"Module {self.name!r} operation {operation!r} failed",
                exc,
                default_code="MSJR_CALL_FAILED",
                session_id=self._runtime.session_id,
                module_id=self.name,
                operation=operation,
                request_id=req_id,
                bridge=bridge,
                invoke=self._runtime._invoke,
                unbox=self._runtime._unbox_value,
            ) from exc
        finally:
            self._runtime._release_java_object(call_arguments)

    def _unbox(self, value):
        return self._runtime._unbox_value(value, module_id=self.name)

    def client_capabilities(self) -> frozenset[str]:
        return self._runtime.client_capabilities(self)

    def client_request(self, capability: str, *arguments: Any) -> Any:
        return self._runtime.client_request(self, capability, *arguments)

    def register_resource(self, resource: Any) -> None:
        """Transfer cleanup ownership to this module generation."""
        close = getattr(resource, "close", None)
        if not callable(close):
            raise TypeError("resource must provide close()")
        with self._resources_lock:
            unavailable = self._closed or self._runtime._closed
            if not unavailable:
                self._resources[id(resource)] = resource
        if unavailable:
            close()
            raise MSJRError(f"Module {self.name!r} is closed")

    def unregister_resource(self, resource: Any) -> None:
        """Release Runtime ownership after the resource closes itself."""
        with self._resources_lock:
            if self._resources.get(id(resource)) is resource:
                del self._resources[id(resource)]

    def _invalidate_and_close_resources(self) -> list[Exception]:
        with self._resources_lock:
            if self._closed:
                return []
            self._closed = True
            resources = tuple(self._resources.values())
            self._resources.clear()
        failures: list[Exception] = []
        for resource in resources:
            try:
                resource.close()
            except Exception as exc:  # noqa: BLE001 - keep closing remaining module resources.
                failures.append(exc)
        handle = self._handle
        self._handle = None
        if handle is not None and self._runtime._minescript is not None:
            try:
                self._runtime._release_java_object(handle)
            except Exception as exc:  # noqa: BLE001 - preserve cleanup errors without masking earlier ones.
                failures.append(exc)
        return failures
