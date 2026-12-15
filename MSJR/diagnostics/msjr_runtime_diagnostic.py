"""Read-only MineScript runtime probe; it does not change Minecraft state."""

# MineScript exposes its script API from the `minescript` module. Broad exception
# capture is intentional so denied/unavailable probes are reported, not hidden.
# ruff: noqa: BLE001

import json
import os
import platform
import sys

import minescript


def java_text(value):
    if value is None or value == minescript.java_null:
        return None
    unboxed = minescript.java_unbox(value)
    if unboxed is not None:
        value_type, primitive = unboxed
        if value_type == "null":
            return None
        return str(primitive)
    return minescript.java_to_string(value)


def java_reference_available(value):
    if value is None or value == minescript.java_null:
        return False
    unboxed = minescript.java_unbox(value)
    return unboxed is None or unboxed[0] != "null"


def attempt(result, key, operation):
    try:
        result[key] = operation()
    except Exception as exc:
        message = str(exc)
        result[key] = {
            "status": "DENIED_OR_UNAVAILABLE" if "denied" in message.lower() else "ERROR",
            "exception": type(exc).__name__,
            "message": message[:500],
        }


info = minescript.version_info()
report = {
    "schema": "msjr-runtime-diagnostic-v1",
    "python": {
        "version": sys.version,
        "implementation": platform.python_implementation(),
        "executable": sys.executable,
    },
    "minescript": {
        "minecraft_version": info.minecraft,
        "version": info.minescript,
        "mod_loader": info.mod_loader,
        "launcher": info.launcher,
        "os_name": info.os_name,
        "os_version": info.os_version,
        "minecraft_runtime_class_name": info.minecraft_class_name,
        "pyjinn_version": info.pyjinn,
    },
    "java": {},
}


def system_property(name):
    system = minescript.java_class("java.lang.System")
    value = minescript.java_call_method(
        minescript.java_null,
        minescript.java_member(system, "getProperty"),
        minescript.java_string(name),
    )
    return java_text(value)


attempt(report["java"], "version", lambda: system_property("java.version"))
attempt(report["java"], "vendor", lambda: system_property("java.vendor"))
attempt(report["java"], "home", lambda: system_property("java.home"))


def context_classloader():
    thread_class = minescript.java_class("java.lang.Thread")
    thread = minescript.java_call_method(
        minescript.java_null, minescript.java_member(thread_class, "currentThread")
    )
    loader = minescript.java_call_method(
        thread, minescript.java_member(thread_class, "getContextClassLoader")
    )
    return java_text(loader)


attempt(report["java"], "context_classloader", context_classloader)


def boot_module_count():
    layer_class = minescript.java_class("java.lang.ModuleLayer")
    layer = minescript.java_call_method(
        minescript.java_null, minescript.java_member(layer_class, "boot")
    )
    modules = minescript.java_call_method(
        layer, minescript.java_member(layer_class, "modules")
    )
    set_class = minescript.java_class("java.util.Set")
    count = minescript.java_call_method(
        modules, minescript.java_member(set_class, "size")
    )
    return {"count": java_text(count), "modules": java_text(modules)[:4000]}


attempt(report["java"], "boot_module_count", boot_module_count)


def compiler_available():
    provider = minescript.java_class("javax.tools.ToolProvider")
    compiler = minescript.java_call_method(
        minescript.java_null, minescript.java_member(provider, "getSystemJavaCompiler")
    )
    return java_reference_available(compiler)


attempt(report["java"], "system_compiler_available", compiler_available)


for class_name, label in (
    ("net.minescript.common.Minescript", "minescript_class_visible"),
    ("org.pyjinn.interpreter.Script", "pyjinn_class_visible"),
    ("net.minecraft.client.Minecraft", "named_minecraft_class_visible"),
):
    attempt(
        report["java"],
        label,
        lambda name=class_name: minescript.java_class(name) is not None,
    )


report["notes"] = [
    "Java access checks are left unchanged; DENIED_OR_UNAVAILABLE is a valid diagnostic result.",
    "Static Java method calls use MineScript's null receiver handle (0); instance calls use object handles.",
    "Java null results are checked through MineScript java_unbox before string conversion.",
    "Minecraft class-name probing uses the documented named class; mappings may require a different runtime name.",
    "This probe does not compile, load, or execute custom bytecode.",
]

report_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "msjr_runtime_diagnostic_latest.json")
try:
    with open(report_path, "w", encoding="utf-8") as report_file:
        json.dump(report, report_file, indent=2, ensure_ascii=False)
        report_file.write("\n")
    report["report_file"] = report_path
except Exception as exc:
    report["report_file_error"] = f"{type(exc).__name__}: {exc}"

print(json.dumps(report, indent=2, ensure_ascii=False))
