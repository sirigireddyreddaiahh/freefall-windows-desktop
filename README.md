# Freefall Windows Desktop (Hybrid Workspace)

Combines **Freefall** (`walidboulanouar/freefall`) as the multi-model brain, safety gate, and MCP engine with **Opensky** (`saadkamal/opensky`) and a custom Windows desktop GUI.

## Repository Layout
- `freefall/` — Upstream Freefall submodule (Python brain, safety gate, MCP, Windows client)
- `opensky-ui/` — Upstream Opensky submodule (Windows floating bar & voice UI)
- `desktop-wrapper/` — Ready-to-run macOS-style Windows desktop app (`run_desktop.bat`, `build_exe.bat`)
- `bridge/` — Local HTTP bridge (`127.0.0.1:8767`) for routing external UI/voice commands into Freefall

## Quick Start (Windows)
1. Install `Freefall-windows-x64.msi` (v0.3.0) so `C:\Program Files\Freefall` is available.
2. Launch the desktop app immediately: double-click `desktop-wrapper\run_desktop.bat`.
3. Or compile a standalone `.exe` + Desktop & Start Menu shortcuts: double-click `desktop-wrapper\build_exe.bat`.

## Pull Upstream Updates
```powershell
git submodule update --remote --merge
```
