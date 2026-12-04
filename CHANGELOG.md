# Changelog

All notable changes to this project are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/) and this
project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Project bootstrap: packaging (`uv`/hatchling), `trove` entry point, MIT license.
- Cross-platform environment detection (OS, CPU, RAM, GPU, disks, tools).
- Hardware-aware model profiles with safe universal fallback.
- CLI: `trove --version`, `trove doctor`, `trove setup`, `trove models`.
- TOML configuration load/save and hardware-derived config.
- Pytest suite with mocked hardware probes; GitHub Actions CI (Win/macOS/Linux).

[Unreleased]: https://github.com/chahmed12/trove/commits/main
