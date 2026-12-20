# Security & Hardware Safety Policy

## Supported Versions

| Version | Camera / Firmware | Supported |
| :--- | :--- | :---: |
| `v4.3.x` (Beta) | Sony ILCE-7C — FW `2.03` (`39119_08.2026013101`) | ✅ |
| `< v4.3` | Sony ILCE-7C — FW `2.03` | ❌ |
| Other models / FWs | Any other Sony body or firmware version | ❌ |

## Hardware Safety Principles

- **Pure-RAM Mode (Recommended):** Writes 0 bytes to camera Flash. Pulling the battery for ~5 seconds returns the camera to 100% factory stock.
- **Auto-Boot Mode:** Writes only to `/setting/a7c_boot` and `/etc/ld.so.preload` (never modifies Sony firmware partitions) and can be reversed via **Restore Stock** in the desktop app.
- **Soft Skin Note:** Always set `Soft Skin Effect → Off` on camera before restoring stock or pulling the battery.

## Reporting a Safety or Security Issue

If you discover a crash, brick risk, memory corruption, or security vulnerability in ABayCine or its desktop deployer:
- Please open a **GitHub Security Advisory** (Private Vulnerability Reporting) or create a clear bug report in [GitHub Issues](https://github.com/tinthien7918/ABayCine/issues) with your exact firmware version, mode (Pure-RAM vs Auto-Boot), and steps to reproduce.
