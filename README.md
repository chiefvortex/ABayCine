# ABayCine v3.3 (Beta) — Sony α7C Cinema Suite (FW 2.03)

**[English](#english) | [Tiếng Việt](#tiếng-việt)**

> [!WARNING]
> **BETA SOFTWARE / PHIÊN BẢN BETA:** This is an early experimental personal open-source project provided **"as-is"** (so far only tested on short clips; long-duration recording stability & thermals have **not** been thoroughly tested yet). Expect occasional bugs — use at your own risk (Pure RAM mode writes 0 bytes to Flash; pull battery 5s to return to stock).
>
> *Đây là dự án cá nhân đang ở giai đoạn **Beta** chia sẻ phi lợi nhuận ("as-is"), hiện mới chỉ test thử trên các clip ngắn (chưa kiểm chứng quay dài/nhiệt độ thực chiến). Khuyên dùng chế độ **Pure RAM** (tháo pin 5 giây về zin 100%).*

> **Pure-RAM Cinema Mod, Custom LUT Studio (`.CUBE → .BIN`), and Standalone Windows App exclusively for Sony α7C (`ILCE-7C`) Firmware `2.03` (`39119_08.2026013101`).**

---

<a id="english"></a>
## 🇬🇧 English

### ✨ Key Features

#### 1. Upgraded Video Bitrates (Real-time VENC RAM Patch)
Adjustable live inside **`3 CINE → Bitrate`** on the camera:

| Menu Display (`3 CINE → Bitrate`) | XAVC S 4K (set `100M` in Sony menu) | XAVC S HD 50p/60p (set `50M` in Sony menu) | XAVC S HD 100p/120p (set `100M` in Sony menu) |
| :--- | :---: | :---: | :---: |
| **`STOCK`** | **100 Mbps** (Stock) | **50 Mbps** (Stock) | **100 Mbps** (Stock) |
| **`150M/100M`** | **150 Mbps** ✅ | **100 Mbps** *(untested)* | **150 Mbps** *(untested)* |
| **`200M/120M`** | **200 Mbps** ✅ | **120 Mbps** *(untested)* | **180 Mbps** *(untested)* |

> *Reading the label (`4K / 1080p60`): The number **before `/`** is your **4K** bitrate (`150M` or `200M`), and the number **after `/`** is your **1080p 50p/60p** bitrate (`100M` or `120M`). **Note:** `1080p 100p/120p` is NOT `100M/120M` — it boosts to **`150M` / `180M`** (omitted from the on-camera label due to menu width). Always select Sony's highest stock bitrate slot (**4K 100M**, **1080p 50p/60p 50M**, or **100p/120p 100M**) in the native Sony Menu so the numbers match 1:1. A **UHS-II V60 / V90** SD card is recommended for **4K 200M** and **1080p 120p 180M**.*
> *Testing status: **4K 150M / 200M** and **1080p 60p 4:2:2 @ STOCK (50M)** have been verified on short test clips. **1080p 50p/60p (100M/120M)**, **1080p 100p/120p (150M/180M)**, and combining **4:2:2 + 100M/120M** are implemented in code but **not yet hardware-verified** (1080p 24p/25p/30p currently stay at stock bitrate).*

#### 2. 1080p 4:2:2 Recording (`High 4:2:2` Profile 122)
- Toggle inside **`3 CINE → 1080p 10b 4:2:2`** (supports **1080p 24p / 25p / 30p / 50p / 60p**; intentionally excluded from 100p/120p for 100% stability).
- **100% Honest Technical Details:**
  - **Chroma Subsampling:** **True 4:2:2** (doubles vertical chroma resolution vs stock 4:2:0 — cleaner edges, text, skin transitions, and chroma keying).
  - **Encoder Bitstream:** `High 4:2:2` Profile (122), `yuv422p10le` (10-bit H.264 encoder pipeline helps reduce compression rounding/banding; combining with `100M/120M` bitrate is experimental/untested).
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
3. Run **`ABayCine_v33.exe`** → choose **`Pure RAM (Recommended)`** or **`Auto-Boot`** → click **`Install to Camera`** → unplug USB when complete.
4. **Controls on Camera:**
   - **Swipe down from top edge** = Open/close **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 SYS`).
   - **Swipe right from left edge** = Open **LookPicker (18 Film LUTs)**.
   - **Half-press shutter** = Exit overlay immediately.
   > ⚠️ **Trash Button & Playback Note:** Starting in `v3.3`, **`4 SYS → Trash/C -> Menu`** defaults to **`OFF`** so the Trash button works 100% natively as **Delete** in Playback! If you turn it `ON` and find it interferes with deleting photos/videos in Playback, simply go to **`4 SYS` (Tab 4) → `Trash/C -> Menu: OFF`** and use **Swipe Top** to open ABayCine Menu instead.

---

<a id="tiếng-việt"></a>
## 🇻🇳 Tiếng Việt

### ✨ Tính năng chính

#### 1. Nâng cấp Video Bitrate (VENC RAM Patch trực tiếp)
Chỉnh ngay trong menu **`3 CINE → Bitrate`** trên máy ảnh:

| Hiển thị (`3 CINE → Bitrate`) | XAVC S 4K (chọn `100M` ở menu Sony) | XAVC S HD 50p/60p (chọn `50M` ở menu Sony) | XAVC S HD 100p/120p (chọn `100M` ở menu Sony) |
| :--- | :---: | :---: | :---: |
| **`STOCK`** | **100 Mbps** (Zin) | **50 Mbps** (Zin) | **100 Mbps** (Zin) |
| **`150M/100M`** | **150 Mbps** ✅ | **100 Mbps** *(chưa test)* | **150 Mbps** *(chưa test)* |
| **`200M/120M`** | **200 Mbps** ✅ | **120 Mbps** *(chưa test)* | **180 Mbps** *(chưa test)* |

> *Cách đọc nhanh (`4K / 1080p60`): Số **trước dấu `/`** là bitrate khi quay **4K** (`150M` hoặc `200M`), số **sau dấu `/`** là bitrate khi quay **1080p 50p/60p** (`100M` hoặc `120M`). **Lưu ý:** Riêng **1080p 100p/120p** KHÔNG phải `100M/120M` mà sẽ tăng lên **`150M` / `180M`** (bị lược trên màn hình máy ảnh do khung menu hẹp). Hãy luôn chọn sẵn mức bitrate cao nhất trong menu gốc Sony (**4K 100M**, **1080p 50p/60p 50M**, hoặc **100p/120p 100M**) để thông số trên menu `3 CINE` khớp 1:1. Khuyên dùng thẻ **UHS-II V60 / V90** khi quay **4K 200M** và **1080p 120p 180M**.*
> *Trạng thái kiểm thử: Đã xác nhận quay thực tế (clip ngắn) ở **4K 150M / 200M** và **1080p 60p 4:2:2 ở mức STOCK (50M)**. Các mức **1080p 50p/60p (100M/120M)**, **1080p 100p/120p (150M/180M)** và **kết hợp 4:2:2 + 100M/120M** hiện mới có trong code, **chưa test thực tế trên máy** (1080p 24p/25p/30p hiện giữ nguyên bitrate gốc).*

#### 2. Quay 1080p 4:2:2 (`High 4:2:2` Profile 122)
- Bật trong **`3 CINE → 1080p 10b 4:2:2`** (hỗ trợ **1080p 24p / 25p / 30p / 50p / 60p**, không áp dụng cho 100p/120p để đảm bảo ổn định 100%).
- **Thông số kỹ thuật minh bạch 100%:**
  - **4:2:2 thật:** Gấp đôi độ phân giải màu dọc so với 4:2:0 gốc — viền màu, chữ và chroma key sắc nét hơn hẳn.
  - **Encoder 10-bit H.264 (`yuv422p10le`):** Giảm sai số làm tròn/banding khi nén ở vùng chuyển sắc (việc kết hợp thêm `100M/120M` hiện chưa test thực tế).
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
2. Mở **`ABayCine_v33.exe`** → chọn **`Thử trên RAM (Khuyên dùng)`** hoặc **`Auto-Boot`** → bấm **`Nạp vào Máy ảnh`** → rút cáp USB và dùng ngay.
3. **Thao tác trên máy:**
   - **Vuốt từ mép trên màn hình xuống** = Mở / đóng **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 SYS`).
   - **Vuốt từ mép trái màn hình sang** = Mở nhanh **LookPicker (18 Film LUTs)**.
   - **Nhấn nửa cò chụp** = Thoát menu nổi ngay lập tức.
   > ⚠️ **Lưu ý quan trọng về nút Thùng rác (Trash) trong Playback:** Từ bản `v3.3`, mục **`4 SYS → Trash/C -> Menu`** được **TẮT sẵn (`OFF`)** để khi vào xem lại ảnh/video (**Playback**), nút Thùng rác hoạt động 100% như nút **Xóa zin** của Sony! Nếu bạn từng bật tùy chọn này lên và thấy bất tiện khi xóa ảnh, hãy vào **`4 SYS` (mục số 4) → tắt `Trash/C -> Menu: OFF`** rồi dùng thao tác **vuốt từ mép trên xuống** để mở Cine Menu.

---

## 🗺️ Roadmap (Upcoming / Dự kiến phát triển)

*All future features will strictly remain **Pure-RAM / safety-first** with hardware signature verification:*

- [ ] **LCD Hardware Color Calibration (`ScreenCal`)** — Fix the α7C LCD green/yellow tint directly via hardware registers (port from `waisiwei17/sony-a7c-open-plugin` to FW 2.03).
- [ ] **Custom Electronic Shutter Sound (`ShutterSound`)** — 3 built-in tones + custom `SD:/SOUNDS/*.bin` support.
- [ ] **In-Camera Lossless JPEG Aspect Crop (`AspectCrop`)** — 9 framing ratios including 65:24 XPan exported to `SD:/CROP/`.
- [ ] **Hidden Soft Skin Menu Unlock (`SoftSkinMenu`)** — Optional JPEG portrait softening toggle (with safe reset guard).
- [ ] **Focus Bracketing** — Pure user-space automated focus-stacking capture via `libObj.so`.
- [ ] **Native Playback Trash Guard** — Auto-detect Sony α7C Playback key ID so Trash always works as Delete in Playback without disabling `Trash/C -> Menu`.

---

## 🙏 Credits & Acknowledgments / Ghi nhận nguồn mở

ABayCine builds upon the incredible open-source reverse-engineering work of the Sony camera modding community:

- **[Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)** (`ma1co` & contributors, MIT License) — USB Mass Storage / Senser protocol (`vendor/pmca`).
- **[waisiwei17/sony-a7c-open-plugin](https://github.com/waisiwei17/sony-a7c-open-plugin)** (MIT License) — original Sony α7C open-plugin foundation, clean-room SD/ZVLOOK01 parser (`zvc_sd.h`), `zvc_fl4` ISP LUT interface, `MenuA7C2` & `MenuTouchFull` modules.
- **Sony BIONZ X Modding Community** (`QAQLeonard`, `nolan2628`, and contributors) — BIONZ X firmware & camera plugin research.
- See [LICENSE](LICENSE) (MIT) and [NOTICE](NOTICE) for full license details.

---

## 💬 Feedback & Bug Reports / Góp ý & Báo lỗi

Have feedback, suggestions, or bug reports after trying **ABayCine**? Drop a comment directly in the **[Feedback Thread (#1)](https://github.com/tinthien7918/ABayCine/issues/1)**!
*Bạn dùng thử **ABayCine** thấy ổn hay gặp lỗi gì cứ để lại bình luận trực tiếp tại **[Luồng Góp ý (#1)](https://github.com/tinthien7918/ABayCine/issues/1)** nhé!*

---

## ⚠️ Disclaimer / Miễn trừ trách nhiệm
For technical research and personal use on Sony α7C FW 2.03. Use at your own risk.
