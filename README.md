# ABayCine v3.0 — Sony α7C Cinema Suite (FW 2.03)

**[English](#english) | [Tiếng Việt](#tiếng-việt)**

> **Pure-RAM Cinema Mod, Custom LUT Studio (`.CUBE → .BIN`), and Standalone Windows App exclusively for Sony α7C (`ILCE-7C`) Firmware `2.03` (`39119_08.2026013101`).**
> *Zero Flash writes in Pure RAM mode — pull the battery for 5 seconds to return 100% to factory stock.*

---

<a id="english"></a>
## 🇬🇧 English

### ✨ Key Features

#### 1. Upgraded Video Bitrates (Real-time VENC RAM Patch)
Adjustable live inside **`3 CINE → Bitrate`** on the camera:

| Preset | XAVC S 4K (24p / 25p / 30p) | XAVC S HD (24p / 25p / 30p / 50p / 60p) | XAVC S HD (100p / 120p) |
| :--- | :---: | :---: | :---: |
| **Stock (Default)** | **100 Mbps** | **50 Mbps** | **100 Mbps** |
| **150M / 100M** | **150 Mbps** | **100 Mbps** | **150 Mbps** |
| **200M / 120M** | **200 Mbps** | **120 Mbps** | **180 Mbps** |

> *A **UHS-II V60 / V90** SD card is recommended for **4K 200 Mbps** recording.*

#### 2. 1080p 4:2:2 Recording (`High 4:2:2` Profile 122)
- Toggle inside **`3 CINE → 1080p 10b 4:2:2`** (supports **1080p 24p / 25p / 30p / 50p / 60p**; intentionally excluded from 100p/120p for 100% stability).
- **100% Honest Technical Details:**
  - **Chroma Subsampling:** **True 4:2:2** (doubles vertical chroma resolution vs stock 4:2:0 — cleaner edges, text, skin transitions, and chroma keying).
  - **Encoder Bitstream:** `High 4:2:2` Profile (122), `yuv422p10le` (10-bit H.264 encoder pipeline + 100M/120M bitrate significantly reduces compression banding).
  - **ISP Input Note:** The BIONZ X ISP YUV feed into VENC remains **8-bit (`val << 2`)** — this is **not True 10-bit sensor readout** like BIONZ XR bodies (α7C II / FX30).
  - **Low Rolling Shutter:** Stock Full-Frame 1080p on α7C natively runs IMX410 **3×3 Hardware Pixel Binning (`2000×1124`)** with 1.00× Full-Frame FOV and ~10ms rolling shutter.

#### 3. Custom LUT Studio (`.CUBE` / `.BIN` → SD `/ZVC/`)
- Built-in desktop **Color & LUTs** tab with **EN / VI** UI switcher.
- Import **1D/3D `.CUBE` (17/33/65)** or existing **`ZVLOOK01` `.BIN`** packs.
- Interactive **Live LUT Preview** (Split A/B slider + Strength), **96-Point BIONZ X Tone Curve**, and **3×3 Color Matrix (+1024)**.
- Auto-detects Sony SD cards and writes CRC32-verified **`/ZVC/ABAYCINE.BIN`** directly to your card.

#### 4. 16 Transparent Aspect Guides + 18 Built-in Film LUTs + Full Touch Menu
- **16 transparent Aspect Guides** floating cleanly over Sony's native Live View & HUD (`2.76:1`, `2.39:1`, `2.35:1`, `2.00:1`, `1.90:1`, `1.85:1`, `16:9`, `1.66:1`, `3:2`, `1.43:1`, `1.37:1`, `4:3`, `5:4`, `1:1`, `4:5`, `9:16`) + `Guide Matte` + `Markers` + `REC Tally Frame`.
- **18 Film LUTs** + **6-axis hardware ISP Tune** (`zvc_fl4_fw203.ko`) + SD `/ZVC/*.BIN` import.
- **Full Touch Menu** (`MenuTouchFull` + `MenuA7C2`).

### 🚀 Installation & Safety
1. **Requirements:** Sony α7C (`ILCE-7C`) on **FW 2.03**, Windows 10/11, USB-C data cable, Zadig (`libusb-win32` / `WinUSB`) driver, camera set to `USB Connection → Mass Storage`.
2. **CRITICAL USB Boot Order:**
   - **Unplug USB first**, power on the camera, and **wait until Live View appears (2–3 seconds)**.
   - **Then plug in the USB cable.** *(Booting with USB already plugged in prevents Sony from clocking the ISP, causing `zvc_fl4.ko` to reboot the camera during loading).*
3. Run **`ABayCine_v30.exe`** → choose **`Pure RAM (Recommended)`** or **`Auto-Boot`** → click **`Install to Camera`** → unplug USB when complete.
4. **Controls on Camera:** Swipe down from top edge = **ABayCine Menu** · Swipe right from left edge = **LookPicker** · Half-press shutter = exit overlay immediately. *(Tip: turn `4 SYS → Trash/C -> Menu: OFF` if you want the Trash button to always act as native Delete in Playback).*

---

<a id="tiếng-việt"></a>
## 🇻🇳 Tiếng Việt

### ✨ Tính năng chính

#### 1. Nâng cấp Video Bitrate (VENC RAM Patch trực tiếp)
Chỉnh ngay trong menu **`3 CINE → Bitrate`** trên máy ảnh:

| Mức (Preset) | XAVC S 4K (24p / 25p / 30p) | XAVC S HD (24p / 25p / 30p / 50p / 60p) | XAVC S HD (100p / 120p) |
| :--- | :---: | :---: | :---: |
| **Stock (Mặc định)** | **100 Mbps** | **50 Mbps** | **100 Mbps** |
| **150M / 100M** | **150 Mbps** | **100 Mbps** | **150 Mbps** |
| **200M / 120M** | **200 Mbps** | **120 Mbps** | **180 Mbps** |

> *Khuyên dùng thẻ nhớ **UHS-II V60 / V90** khi quay mức **4K 200 Mbps**.*

#### 2. Quay 1080p 4:2:2 (`High 4:2:2` Profile 122)
- Bật trong **`3 CINE → 1080p 10b 4:2:2`** (hỗ trợ **1080p 24p / 25p / 30p / 50p / 60p**, không áp dụng cho 100p/120p để đảm bảo ổn định 100%).
- **Thông số kỹ thuật minh bạch 100%:**
  - **4:2:2 thật:** Gấp đôi độ phân giải màu dọc so với 4:2:0 gốc — viền màu, chữ và chroma key sắc nét hơn hẳn.
  - **Encoder 10-bit H.264 (`yuv422p10le`) + 100M/120M:** Giảm mạnh banding khi nén ở vùng chuyển sắc.
  - **Lưu ý nguồn ISP:** Đường dẫn YUV từ ISP vào VENC của BIONZ X vẫn là **8-bit (`val << 2`)** — **không phải True 10-bit từ cảm biến** như α7C II / FX30.
  - **Rolling Shutter thấp (~10ms):** 1080p Full-Frame zin trên α7C đã chạy sẵn **3×3 Hardware Pixel Binning (`2000×1124`)** của IMX410, giữ nguyên góc rộng 1.00× Full-Frame.

#### 3. Custom LUT Studio (`.CUBE` / `.BIN` → Thẻ SD `/ZVC/`)
- Tab **`Màu & LUTs`** tích hợp sẵn trong app Windows (hỗ trợ chuyển ngôn ngữ **EN / VI**).
- Import file **`.CUBE` (1D/3D 17/33/65)** hoặc gói **`.BIN` (`ZVLOOK01`)**, xem trước **Live Split A/B Preview**, biểu đồ **Tone Curve 96 điểm** và **Ma trận màu 3×3 (+1024)**.
- Tự nhận thẻ nhớ SD Sony và chép thẳng gói **`/ZVC/ABAYCINE.BIN`** đã kiểm định CRC32.

#### 4. 16 Khung tỉ lệ trong suốt + 18 Film LUTs + Full Touch Menu
- **16 khung Aspect Guides** nổi trong suốt trên Live View & HUD gốc Sony (`2.76:1`, `2.39:1`, `2.35:1`, `2.00:1`, `1.90:1`, `1.85:1`, `16:9`, `1.66:1`, `3:2`, `1.43:1`, `1.37:1`, `4:3`, `5:4`, `1:1`, `4:5`, `9:16`).
- **18 màu phim điện ảnh** + **6 trục chỉnh ISP phần cứng** + nạp gói màu thẻ SD `/ZVC/*.BIN`.
- **Cảm ứng toàn bộ Menu Sony** (`MenuTouchFull` + `MenuA7C2`).

### 🚀 Hướng dẫn cài đặt an toàn
1. **Quy trình cắm cáp USB (QUAN TRỌNG):** **Rút cáp USB ra trước** → bật máy chờ lên **Live View (2–3 giây)** → **sau đó mới cắm cáp USB** (chế độ Mass Storage).
2. Mở **`ABayCine_v30.exe`** → chọn **`Thử trên RAM (Khuyên dùng)`** hoặc **`Auto-Boot`** → bấm **`Nạp vào Máy ảnh`** → rút cáp USB và dùng ngay.
3. **Thao tác trên máy:** Vuốt từ mép trên xuống = **ABayCine Menu** · Vuốt từ mép trái sang = **LookPicker** · Nhấn nửa cò chụp = thoát menu nổi ngay. *(Mẹo: tắt `4 SYS → Trash/C -> Menu: OFF` nếu muốn nút Thùng rác trong Playback luôn là nút Xóa zin).*

---

## 🗺️ Roadmap (Upcoming / Dự kiến phát triển)

*All future features will strictly remain **Pure-RAM / safety-first** with hardware signature verification:*

- [ ] **LCD Hardware Color Calibration (`ScreenCal`)** — Fix the α7C LCD green/yellow tint directly via hardware registers (port from `waisiwei17/sony-a7c-open-plugin` to FW 2.03).
- [ ] **Custom Electronic Shutter Sound (`ShutterSound`)** — 3 built-in tones + custom `SD:/SOUNDS/*.bin` support.
- [ ] **In-Camera Lossless JPEG Aspect Crop (`AspectCrop`)** — 9 framing ratios including 65:24 XPan exported to `SD:/CROP/`.
- [ ] **Hidden Soft Skin Menu Unlock (`SoftSkinMenu`)** — Optional JPEG portrait softening toggle (with safe reset guard).
- [ ] **Focus Bracketing** — Pure user-space automated focus-stacking capture via `libObj.so`.
- [ ] **Native Playback Trash Guard** — Auto-detect Sony α7C Playback key ID so Trash always works as Delete in Playback without disabling `Trash/C -> Menu`.
- [ ] **Community Contributions Welcome!** Pull Requests, FW 2.03 ports, and `.CUBE` LUT packs from the Sony BIONZ X community are always welcome under the MIT License.

---

## 🙏 Credits & Acknowledgments / Ghi nhận nguồn mở

ABayCine builds upon the incredible open-source reverse-engineering work of the Sony camera modding community:

- **[Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)** (`ma1co` & contributors, MIT License) — USB Mass Storage / Senser protocol (`vendor/pmca`).
- **[waisiwei17/sony-a7c-open-plugin](https://github.com/waisiwei17/sony-a7c-open-plugin)** (MIT License) — original Sony α7C open-plugin foundation, clean-room SD/ZVLOOK01 parser (`zvc_sd.h`), `zvc_fl4` ISP LUT interface, `MenuA7C2` & `MenuTouchFull` modules.
- **Sony BIONZ X Modding Community** (`QAQLeonard`, `nolan2628`, and contributors) — BIONZ X firmware & camera plugin research.
- See [LICENSE](LICENSE) (MIT) and [NOTICE](NOTICE) for full license details.

---

## ⚠️ Disclaimer / Miễn trừ trách nhiệm
For technical research and personal use on Sony α7C FW 2.03. Use at your own risk.
