## Summary

<!-- Describe what this pull request changes and which project (e.g. MSJR) it affects. -->

## Related Issue(s)

- Closes #

## Validation Checklist

- [ ] No private developer configs, credentials, personal paths, virtual environments, or build outputs are included
- [ ] Java build and tests pass (`pwsh -File MSJR/scripts/build.ps1` or JDK 25 `javac` + test suite)
- [ ] Python tests, `ruff`, `mypy`, and `compileall` pass inside `MSJR/`
- [ ] Public documentation matches implemented public APIs and clearly separates offline verification from live Minecraft validation
- [ ] Changes preserve Minecraft thread affinity, crash fault isolation, and MineScript access policies
