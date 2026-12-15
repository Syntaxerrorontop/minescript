"""Run from the MineScript 5.1 Python subprocess after building the MSJR bridge."""

from pathlib import Path

from msjr import Runtime

example = Path(__file__).parent
bridge_jar = example / "msjr-runtime.jar"
with Runtime(bridge_jar=bridge_jar) as runtime:
    hello = runtime.load("hello", example / "java", "example.Hello")
    print(hello.call("greet", "MineScript"))
    print(hello.call("sum", 20, 22))
    print(runtime.metrics())
