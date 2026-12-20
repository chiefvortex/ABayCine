# Contributing to ABayCine

Thank you for your interest in contributing to **ABayCine** (Sony α7C `ILCE-7C` FW 2.03 Cinema & Photo Suite)!

## Safety First (Mandatory Rules)

1. **Firmware Version Guard:** All memory/kernel patches must strictly target Sony `ILCE-7C` FW `2.03` (`39119_08.2026013101`) with signature verification. Never write untested addresses to Flash.
2. **Pure-RAM First:** New features must be tested in **Pure-RAM** mode before being included in **Auto-Boot**.
3. **ARM Build Safety:** Firmware `.c` files calling `libObj.so` must compile with `-Os` (never `-O2`) so RLC1 literal-pool relocations stay intact (`0 bad movt`).
4. **Honest Reporting:** Clearly mark any feature that has not yet been hardware-verified on a real α7C body.

## How to Contribute

1. Fork the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Keep firmware C sources in `firmware_src/` synced with any rebuilt `payload/CineA7C_v3.mod`.
3. Open a Pull Request describing what changed, what was tested on hardware, and any known limitations.

## License

By contributing to ABayCine, you agree that your contributions will be licensed under the **GNU General Public License v3.0 (GPL-3.0)** (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).
