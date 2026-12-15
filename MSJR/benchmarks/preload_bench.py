"""Reproducible offline JDK 25 benchmark for MSJR Precompile & Preload startup and parallelism."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_BENCH_JAVA = r"""
package bench;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.UUID;
import msjr.core.RuntimeBridge;

public final class PreloadBenchDriver {
  public static void main(String[] args) throws Exception {
    int moduleCount = Integer.parseInt(args[0]);
    int samples = Integer.parseInt(args[1]);
    String workerCsv = args[2];
    Path scratch = Files.createTempDirectory("msjr-preload-bench-");
    try {
      List<Path> moduleDirs = createModules(scratch.resolve("src"), moduleCount);
      double[] coldMs = new double[samples];
      double[] warmMs = new double[samples];

      for (int i = 0; i < samples; i++) {
        Path pCache = scratch.resolve("pcache-" + i);
        Path s1Cache = scratch.resolve("scache1-" + i);
        Path s2Cache = scratch.resolve("scache2-" + i);
        String cfg = "{\"worker_count\":4,\"minecraft_headroom_cores\":0,\"persistent_cache_root\":"
            + quote(pCache.toString()) + "}";

        long t0 = System.nanoTime();
        String g1 = UUID.randomUUID().toString();
        try (RuntimeBridge b1 = new RuntimeBridge(UUID.randomUUID().toString(), s1Cache.toString(), "", 32, cfg)) {
          String sess = extractSession(b1);
          List<Long> ids = new ArrayList<>();
          for (int m = 0; m < moduleCount; m++) {
            ids.add(b1.submitPrecompile(sess, UUID.randomUUID().toString(), "m" + m,
                moduleDirs.get(m).toString(), "", "[]", 30_000L, 30_000L));
          }
          awaitAll(b1, ids);
          for (int m = 0; m < moduleCount; m++) {
            b1.stageModule(g1, "m" + m, moduleDirs.get(m).toString(), "benchmod.M" + m, "", "[]", "");
          }
          b1.commitGroup(g1);
        }
        coldMs[i] = (System.nanoTime() - t0) / 1_000_000d;

        long t1 = System.nanoTime();
        String g2 = UUID.randomUUID().toString();
        try (RuntimeBridge b2 = new RuntimeBridge(UUID.randomUUID().toString(), s2Cache.toString(), "", 32, cfg)) {
          String sess = extractSession(b2);
          List<Long> ids = new ArrayList<>();
          for (int m = 0; m < moduleCount; m++) {
            ids.add(b2.submitPrecompile(sess, UUID.randomUUID().toString(), "m" + m,
                moduleDirs.get(m).toString(), "", "[]", 30_000L, 30_000L));
          }
          awaitAll(b2, ids);
          for (int m = 0; m < moduleCount; m++) {
            b2.stageModule(g2, "m" + m, moduleDirs.get(m).toString(), "benchmod.M" + m, "", "[]", "");
          }
          b2.commitGroup(g2);
        }
        warmMs[i] = (System.nanoTime() - t1) / 1_000_000d;
      }

      StringBuilder json = new StringBuilder();
      json.append('{');
      json.append("\"environment\":\"offline_jvm\"");
      json.append(",\"java_version\":").append(quote(System.getProperty("java.version")));
      json.append(",\"available_cpus\":").append(Runtime.getRuntime().availableProcessors());
      json.append(",\"module_count\":").append(moduleCount);
      json.append(",\"samples\":").append(samples);
      appendStats(json, "cold_preload_ms", coldMs);
      appendStats(json, "warm_preload_ms", warmMs);
      json.append(",\"parallel_precompile_workers\":{");
      String[] workers = workerCsv.split(",");
      for (int w = 0; w < workers.length; w++) {
        int workerCount = Integer.parseInt(workers[w].trim());
        double[] parMs = new double[samples];
        for (int i = 0; i < samples; i++) {
          Path sc = scratch.resolve("w-" + workerCount + "-" + i);
          String cfg = "{\"worker_count\":" + workerCount + ",\"minecraft_headroom_cores\":0}";
          long tw = System.nanoTime();
          try (RuntimeBridge bw = new RuntimeBridge(UUID.randomUUID().toString(), sc.toString(), "", 32, cfg)) {
            String sess = extractSession(bw);
            List<Long> ids = new ArrayList<>();
            for (int m = 0; m < moduleCount; m++) {
              ids.add(bw.submitPrecompile(sess, UUID.randomUUID().toString(), "m" + m,
                  moduleDirs.get(m).toString(), "", "[]", 30_000L, 30_000L));
            }
            awaitAll(bw, ids);
          }
          parMs[i] = (System.nanoTime() - tw) / 1_000_000d;
        }
        if (w > 0) json.append(',');
        json.append(quote(String.valueOf(workerCount))).append(":{");
        appendStatsNoLeadingComma(json, "wall_ms", parMs);
        double p50 = percentile(parMs, 0.50);
        double throughput = p50 > 0.0 ? (moduleCount / (p50 / 1000.0)) : 0.0;
        json.append(",\"throughput_modules_per_s\":").append(String.format(Locale.ROOT, "%.2f", throughput));
        json.append('}');
      }
      json.append("}}");
      System.out.println(json.toString());
    } finally {
      try (var walk = Files.walk(scratch)) {
        for (Path p : walk.sorted(java.util.Comparator.reverseOrder()).toList()) {
          Files.deleteIfExists(p);
        }
      }
    }
  }

  private static String extractSession(RuntimeBridge bridge) {
    String hello = bridge.hello();
    int idx = hello.indexOf("\"session\":\"") + "\"session\":\"".length();
    int end = hello.indexOf('"', idx);
    return hello.substring(idx, end);
  }

  private static void awaitAll(RuntimeBridge bridge, List<Long> ids) throws InterruptedException {
    String csv = String.join(",", ids.stream().map(String::valueOf).toList());
    while (true) {
      String poll = bridge.pollTasksJson(csv);
      if (!poll.contains("\"SUBMITTED\"") && !poll.contains("\"RUNNING\"")) break;
      Thread.sleep(2);
    }
  }

  private static List<Path> createModules(Path base, int count) throws IOException {
    List<Path> dirs = new ArrayList<>(count);
    for (int i = 0; i < count; i++) {
      Path dir = base.resolve("m" + i);
      Path pkg = dir.resolve("benchmod");
      Files.createDirectories(pkg);
      Files.writeString(pkg.resolve("M" + i + ".java"),
          "package benchmod;\nimport java.util.List;\nimport msjr.api.ModuleEntrypoint;\n"
              + "public final class M" + i + " implements ModuleEntrypoint {\n"
              + "  @Override public Object invoke(String op, List<Object> args) { return " + i + "; }\n"
              + "}\n");
      dirs.add(dir);
    }
    return dirs;
  }

  private static void appendStats(StringBuilder json, String name, double[] values) {
    json.append(',');
    appendStatsNoLeadingComma(json, name, values);
  }

  private static void appendStatsNoLeadingComma(StringBuilder json, String name, double[] values) {
    json.append(quote(name)).append(":{\"p50\":")
        .append(String.format(Locale.ROOT, "%.3f", percentile(values, 0.50)))
        .append(",\"p95\":")
        .append(String.format(Locale.ROOT, "%.3f", percentile(values, 0.95)))
        .append(",\"p99\":")
        .append(String.format(Locale.ROOT, "%.3f", percentile(values, 0.99)))
        .append('}');
  }

  private static double percentile(double[] values, double p) {
    double[] copy = values.clone();
    Arrays.sort(copy);
    if (copy.length == 0) return 0.0;
    int idx = Math.min(copy.length - 1, Math.max(0, (int) Math.ceil(copy.length * p) - 1));
    return copy[idx];
  }

  private static String quote(String s) {
    return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
  }
}
"""


def run_benchmark(*, modules: int, samples: int, workers: str) -> dict[str, Any]:
    msjr_root = Path(__file__).resolve().parents[1]
    jar_path = msjr_root / "dist" / "msjr-runtime.jar"
    if not jar_path.is_file():
        raise FileNotFoundError(f"Runtime JAR missing: {jar_path}. Run scripts/build.ps1 first.")

    config_file = msjr_root / "config" / "local.json"
    if config_file.is_file():
        cfg = json.loads(config_file.read_text(encoding="utf-8"))
        javac = Path(cfg["javac_executable"])
        java_exe = javac.with_name("java.exe")
    else:
        javac = msjr_root / "toolchain" / "temurin-25" / "jdk-25.0.5.1+2" / "bin" / "javac.exe"
        java_exe = javac.with_name("java.exe")

    scratch = Path(tempfile.mkdtemp(prefix="msjr-bench-driver-"))
    try:
        src_file = scratch / "bench" / "PreloadBenchDriver.java"
        src_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_text(_BENCH_JAVA, encoding="utf-8")
        classes = scratch / "classes"
        classes.mkdir(parents=True, exist_ok=True)

        subprocess.run(
            [str(javac), "--release", "25", "-classpath", str(jar_path), "-d", str(classes), str(src_file)],
            check=True,
        )
        cp = f"{jar_path}{os.pathsep}{classes}"
        proc = subprocess.run(
            [str(java_exe), "-classpath", cp, "bench.PreloadBenchDriver", str(modules), str(samples), workers],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        payload["host"] = {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python_version": platform.python_version(),
        }
        return payload
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark MSJR offline cold/warm/parallel preload.")
    parser.add_argument("--modules", type=int, default=6)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--workers", type=str, default="1,2,4")
    args = parser.parse_args()
    result = run_benchmark(modules=args.modules, samples=args.samples, workers=args.workers)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
