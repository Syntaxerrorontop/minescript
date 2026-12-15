# MineScript Source Map

This project does not vendor upstream source. For local compatibility research, use temporary read-only checkouts outside tracked files and confirm the source tag matches the installed MineScript version.

## MineScript 5.1

- `common/src/main/java/net/minescript/common/`: script runtime, scheduling, subprocess configuration, bridge, and shared Minecraft abstractions.
- `common/src/main/resources/system/lib/`: Python modules and platform configuration distributed inside the MineScript jar.
- `fabric/src/main/java/`: Fabric integration.
- `forge/` and `neoforge/`: other loader integrations.
- `test/` and `docs/`: upstream integration scripts and user/API documentation.

For Python configuration, inspect `common/src/main/java/net/minescript/common/Config.java` and the matching `windows_config.txt` in the exact release source. The `python` config value becomes an external process command with `-u`; `PYTHONPATH` points to MineScript's own `system/lib` and `minescript` directories. This confirms subprocess compatibility mechanics, not live Java/Minecraft interoperation.

## Pyjinn

Pyjinn is a separate Java-hosted interpreter that MineScript may use for Java scripting. Its source is not required to run Python scripts and should not be checked into this repository.

## Official references

- [MineScript documentation](https://minescript.net/)
- [MineScript source repository](https://github.com/maxuser0/minescript)
- [Pyjinn source repository](https://github.com/maxuser0/pyjinn)
