# ABayCine v4.3.1 (Beta) — Sony α7C Cinema & Photo Suite (FW 2.03)

**[English](#english) | [Tiếng Việt](#tiếng-việt)**

> [!WARNING]
> **BETA SOFTWARE / PHIÊN BẢN BETA:** This is an early experimental personal open-source project provided **"as-is"** (so far only tested on short clips; long-duration recording stability & thermals have **not** been thoroughly tested yet). Expect occasional bugs — use at your own risk (Pure RAM mode writes 0 bytes to Flash; pull battery 5s to return to stock).
>
> *Đây là dự án cá nhân đang ở giai đoạn **Beta** chia sẻ phi lợi nhuận ("as-is"), hiện mới chỉ test thử trên các clip ngắn (chưa kiểm chứng quay dài/nhiệt độ thực chiến). Khuyên dùng chế độ **Pure RAM** (tháo pin 5 giây về zin 100%).*

> **Pure-RAM Cinema Mod, Custom LUT Studio (`.CUBE → .BIN`), and Standalone Windows App exclusively for Sony α7C (`ILCE-7C`) Firmware `2.03` (`39119_08.2026013101`).**

### 📸 Screenshots & Sample

| Color & LUT Studio (EN / VI) | Shutter Sound Studio (`.WAV/.MP3 → .BIN`) |
| :---: | :---: |
| ![Color & LUT Studio](docs/images/ui_luts.jpg) | ![Shutter Sound Studio](docs/images/ui_shutter.jpg) |

| Mod & Firmware Deployer (Pure RAM / Auto-Boot) | In-Camera 24MP Double Exposure Sample |
| :---: | :---: |
| ![Mod & Firmware Deployer](docs/images/ui_deploy.jpg) | ![24MP Double Exposure Sample](docs/images/sample_double_exposure_v2.jpg) |

---

<a id="english"></a>
## 🇬🇧 English

### ✨ Key Features

#### 1. Upgraded Video Bitrates (Real-time VENC RAM Patch)
Adjustable live inside **`3 CINE → Bitrate`** on the camera:

| Menu Display (`3 CINE → Bitrate`) | XAVC S 4K (set `100M` in Sony menu) | XAVC S HD 50p/60p (set `50M` in Sony menu) | XAVC S HD 100p/120p (set `100M` in Sony menu) |
| :--- | :---: | :---: | :---: |
| **`STOCK`** | **100 Mbps** (Stock) | **50 Mbps** (Stock) | **100 Mbps** (Stock) |
| **`150/100/150`** | **150 Mbps** ✅ | **100 Mbps** *(untested)* | **150 Mbps** *(untested)* |
| **`200/120/180`** | **200 Mbps** ✅ | **120 Mbps** *(untested)* | **180 Mbps** *(untested)* |

> *Reading the label (`4K / 1080p60 / 1080p120`): Starting in `v4.0`, the on-camera label shows all 3 tiers explicitly (`150/100/150` and `200/120/180`). Always select Sony's highest stock bitrate slot (**4K 100M**, **1080p 50p/60p 50M**, or **100p/120p 100M**) in the native Sony Menu so the numbers match 1:1. A **UHS-II V60 / V90** SD card is recommended for **4K 200M** and **1080p 120p 180M**.*
> *Testing status: **4K 150M / 200M** and **1080p 60p 4:2:2 @ STOCK (50M)** have been verified on short test clips. **1080p 50p/60p (100M/120M)**, **1080p 100p/120p (150M/180M)**, and combining **4:2:2 + 100M/120M** are implemented in code but **not yet hardware-verified** (1080p 24p/25p/30p currently stay at stock bitrate).*

#### 2. 1080p 4:2:2 Recording (`High 4:2:2` Profile 122)
- Toggle inside **`3 CINE → 1080p 10b 4:2:2`** — applies to Sony's **1080p `50M` presets** (`24p / 25p / 30p / 50p / 60p 50M`; intentionally excluded from `25M` and `100p/120p` for stability).
- **Fixed in `v4.2`:**
  - **Works in both Pure RAM & Auto-Boot:** `a7c_bootd.elf` now loads `cine_venc.ko` automatically on boot.
  - **Mode-switch freeze fixed:** Switching between `25M ↔ 50M` or turning the mode dial while `4:2:2` is ON no longer freezes the camera (`kTableAFhd50` is kept stock).
- **100% Honest Technical Details:**
  - **Chroma Subsampling:** **True 4:2:2** (doubles vertical chroma resolution vs stock 4:2:0 — cleaner edges, text, skin transitions, and chroma keying).
  - **Encoder Bitstream:** `High 4:2:2` Profile (122), `yuv422p10le` (10-bit H.264 encoder pipeline helps reduce compression rounding/banding; combining with `100M/120M` bitrate is experimental/untested).
  - **ISP Input Note:** The BIONZ X ISP YUV feed into VENC remains **8-bit (`val << 2`)** — this is **not True 10-bit sensor readout** like BIONZ XR bodies (α7C II / FX30).
  - **Low Rolling Shutter:** Stock Full-Frame 1080p on α7C natively runs IMX410 **3×3 Hardware Pixel Binning (`2000×1124`)** with 1.00× Full-Frame FOV and ~10ms rolling shutter.

  ![MediaInfo 1080p60 High 4:2:2 10-bit H.264](docs/images/mediainfo_1080p60_422.jpg)

#### 3. Custom LUT Studio (`.CUBE` / `.BIN` → SD `/ZVC/`)
- Built-in desktop **Color & LUTs** tab with **EN / VI** UI switcher.
- Import **1D/3D `.CUBE` (17/33/65)** or existing **`ZVLOOK01` `.BIN`** packs.
- Interactive **Live LUT Preview** (Split A/B slider + Strength), **96-Point BIONZ X Tone Curve**, and **3×3 Color Matrix (+1024)**.
- Auto-detects Sony SD cards and writes CRC32-verified **`/ZVC/ABAYCINE.BIN`** directly to your card.

#### 4. In-Camera 24MP Double Exposure Studio (`4 PHOTO` Tab — NEW in v4.1!)
- **Full 24MP (`6000×4000`) In-Camera Blending** saved directly to **`SD:/DOUBLE/DBL_XXXX.JPG`** (zero PC needed, < 1.2 MB streaming RAM, non-blocking UI).
- **Auto 2-Shot Mode + Live View Ghost Overlay:** Shoot Photo 1 → translucent 55% **Ghost Overlay** appears right over Sony Live View for precision framing → shoot Photo 2 → auto-blends and pops up **In-Camera Preview**!
- **5 Standard Blend Modes + 10%–100% Opacity:** `SCREEN`, `AVERAGE` (fast 4:2:2 DCT-domain path), `BRIGHT` (Lighten), `ADDITIVE` (Add), and `DARK` (Darken).
- **Standalone 5-Tab Menu:** `1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`.
- **Real-World Speed & Testing Note (tested in Pure-RAM mode on a UHS-II V60 SD card; Auto-Boot not yet tested on v4.1):** Processing is ~5–27s depending on mode & card speed — Ghost Overlay after Shot 1 takes **~5–10s** to appear, full 24MP blend + save + auto-preview after Shot 2 takes **~15–25s**, and opening **Preview Double** from the menu takes **~5–10s** to load.

#### 5. Sony VENICE / FX6 `BIG 6 (Home)` Screen & `REC Auto AWB/AE Lock` (NEW in v4.3!)
- **Authentic Sony VENICE / FX6 `BIG 6 (Home)` Full-Screen UI (`1 HUD → Cinema HUD → BIG 6 HOME`):**
  - Displays live **Bitrate**, **ISO** (incl. `AUTO`), **Shutter Speed**, **Iris (F-stop)**, **Active Look/LUT**, **White Balance (Preset / Kelvin)**, **Timecode (`TCG`)**, **Live `Stby` / `REC`**, **Exact Battery `%`**, and **30fps 2-Channel Audio VU Meter (15 dB segments + Sony hardware Peak Hold)**.
  - **One-Tap Native Menu Jump + Auto-Return:** Tap **ISO**, **Shutter**, or **WB** to jump straight into Sony's native adjustment screen — press **OK** or **MENU** to automatically return to **BIG 6** with updated values!
  - **Direct Controls:** Tap **Bitrate** to cycle `STOCK / 150M / 200M`, tap **Look** to open **LookPicker**, select **Iris** and turn the **Control Wheel** to adjust F-stop live right on Big 6, or tap **Lock** to cycle `OFF / AWB / AE / BOTH`.
- **Live View `MINI HUD` + Real `REC Tally` (`1 HUD → Cinema HUD → MINI HUD / REC TALLY`):** Clean cinema status bar on Live View + bright red border tally while recording.
- **REC Auto AWB/AE Lock (`3 CINE → REC Auto Lock`):** Automatically locks White Balance (`AWB`), Exposure (`AE`), or both (`AWB+AE`) the instant recording starts, and automatically unlocks when recording stops *(implemented, not yet hardware-tested)*.

| Sony VENICE / FX6 `BIG 6 (Home)` Screen on α7C (Live Audio VU + Telemetry) |
| :---: |
| ![BIG 6 Home Screen](docs/images/cam_big6_home.jpg) |

#### 6. ABayCine 5-Tab On-Camera Menu & LookPicker (18 LUTs + 6-Axis ISP Tune)
- **5-Tab Floating Menu** (Open via **Trash/C** in Live View or **Swipe Left** from right edge; never replaces Sony's stock menu):
  - **`1 HUD`:** 16 transparent **Aspect Guides** (`2.76:1`, `2.39:1`, `16:9`, `4:5`, `9:16`, etc.), **Guide Matte** (`LINE` / `DIM 50%`), **Markers** (`CROSS`, `CORNERS`, `BOTH`), and **Cinema HUD** (`OFF`, `BIG 6 HOME`, `MINI HUD`, `REC TALLY`).
  - **`2 LOOK`:** Open **LookPicker (18 Film LUTs)**, quick **LUT Strength** (`10%–100%`), **A/B Bypass LUT** (`ORIG` vs `LUT ON`), and **Disable LUT**.
  - **`3 CINE`:** **Bitrate** (`STOCK`, `150/100/150`, `200/120/180`), **1080p 10b 4:2:2** toggle, **REC Auto Lock** (`OFF / AWB / AE / AWB+AE`), and **Reset All Mods**.
  - **`4 PHOTO`:** **Double Exposure (24MP)**, **Auto 2-Shot**, **Preview Double**, and **Focus Bracketing** (`SOON`).
  - **`5 SYS`:** Toggle **Trash/C → Menu**, **Swipe Left → Look**, **Swipe Right → Menu**, and **Close**.
- **LookPicker (`2 LOOK` or Swipe Right from left edge):** Switch between **18 built-in Film LUTs**, fine-tune **6 hardware ISP axes** (`Contrast`, `Saturation`, `Highlight`, `Shadow`, `Fade`, `Strength`), or **Import** custom `.BIN` packs from `SD:/ZVC/`. *(LUTs are baked directly into the hardware BIONZ X ISP pipeline — they are saved straight into **out-of-camera JPEGs** and MP4 video on your SD card, while RAW `.ARW` remains 100% untouched.)*

| In-Camera JPEG Sample (`Leica High-Contrast BW` LUT) |
| :---: |
| ![JPEG Sample 1](docs/images/sample_lut_jpeg_1.jpg) |

| `1 HUD` (2.76:1 + Dim 50%) | `2 LOOK` (18 LUTs) | `3 CINE` (Bitrate & 4:2:2) | `4 PHOTO` (Double Exposure) |
| :---: | :---: | :---: | :---: |
| ![HUD](docs/images/cam_aspect_276.jpg) | ![Look List](docs/images/cam_look_list.jpg) | ![Cine Menu](docs/images/cam_menu_cine.jpg) | ![Photo Menu](docs/images/cam_menu_photo.jpg) |

| LookPicker 6-Axis ISP Tune | LookPicker Import (`/ZVC/`) | Double Exposure Studio | `5 SYS` Settings |
| :---: | :---: | :---: | :---: |
| ![Look Tune](docs/images/cam_look_tune.jpg) | ![Look Import](docs/images/cam_look_import.jpg) | ![Double Studio](docs/images/cam_double_studio.jpg) | ![Sys Menu](docs/images/cam_menu_sys.jpg) |

#### 7. Bundled Community FW 2.03 Suite (`Tab 7 Mods` — 100% English UI) & Shutter Sound Studio
> *Attribution & Testing Note: The modules below (`ScreenCal`, `SoftSkinMenu`, `ShutterSound`, `AspectCrop`, `MenuTouchFull`, `MenuA7C2`) are **ported/bundled and translated to English from community open-source projects** (see Credits below) — not written from scratch by ABayCine. Testing status: **`SoftSkinMenu`** verified working; **`ScreenCal`** opens cleanly (not thoroughly tested yet); **`ShutterSound`** and **`AspectCrop`** are **not yet hardware-tested**.*
- **How to Access:** Press **MENU → Tab 7 (`Mods` ★)** on the camera.
- **Screen Cal (`ScreenCal.mod`):** 8-axis hardware LCD color calibration (`R/G/B` gain, `Temp`, `Gamma`, `Sat`, `Hue`, `Bright`) + sRGB D65 presets to fix the α7C's green/yellow LCD tint (monitor-only, 0 effect on JPEG/RAW/Video) — *menu opens, not thoroughly tested yet*.
- **Soft Skin Menu (`SoftSkinMenu.mod`):** Unlocks Sony's hidden native `Soft Skin Effect` (`Off / Low / Mid / High`) inside `📷1 → Tab 14 (Shooting Assist)` — *verified working ✅*. *(⚠️ Important: set `Soft Skin Effect → Off` on camera before restoring stock or pulling the battery!)*
- **Shutter Sound Studio (`ShutterSound.mod` + Desktop Tab):** Convert any `.WAV / .MP3` shutter sound to **Sony SDS ADPCM (24 kHz)**, preview how it sounds on α7C, and push directly to **`SD:/SOUNDS/*.bin`**, then select it on camera — *not yet hardware-tested*.
- **Aspect Crop (`AspectCrop.mod`):** In-camera lossless JPEG aspect crop (`XPan 65:24`, `2.39:1`, `4:5`, `9:16`, etc. → `SD:/CROP/`) — *not yet hardware-tested*.
- **Menu A7C2 (`MenuA7C2.mod`):** Adds an α7C II-style modern vertical tab layout overlay inside the camera menu.
- **Full Touch Menu (`MenuTouchFull` v0.5.1) & Native Playback Trash/Delete Fix:** Enables touch navigation across Sony's stock menus, paired with ABayCine's hardware Playback guard (`libObj + 0x13E90D0 == 0x100`) so **Trash/C** opens Cine Menu in Live View and always acts as native **Delete** in Playback!

| `Tab 7 (Mods)` | `Screen Cal` (8-Axis) | `Shutter Sound` | `Aspect Crop` |
| :---: | :---: | :---: | :---: |
| ![Tab Mods](docs/images/cam_tab_mods.jpg) | ![Screen Cal](docs/images/cam_screencal.jpg) | ![Shutter Sound](docs/images/cam_shuttersound.jpg) | ![Aspect Crop](docs/images/cam_aspectcrop.jpg) |

| `Soft Skin` (`📷1 → Shooting Assist`) | `Soft Skin` (ON) | `Menu A7C2` |
| :---: | :---: | :---: |
| ![Soft Skin Menu](docs/images/cam_softskin_menu.jpg) | ![Soft Skin On](docs/images/cam_softskin_on.jpg) | ![Menu A7C2](docs/images/cam_menu_a7c2.jpg) |

### 🚀 Installation & Safety
1. **Requirements:** Sony α7C (`ILCE-7C`) on **FW 2.03**, Windows 10/11, USB-C data cable, Zadig (`libusb-win32` / `WinUSB`) driver, camera set to `USB Connection → Mass Storage`.
2. **CRITICAL USB Boot Order:**
   - **Unplug USB first**, power on the camera, and **wait until Live View appears (2–3 seconds)**.
   - **Then plug in the USB cable.** *(Booting with USB already plugged in prevents Sony from clocking the ISP, causing `zvc_fl4.ko` to reboot the camera during loading).*
3. Run **`ABayCine_v431.exe`** → choose **`Pure RAM (Recommended)`** or **`Auto-Boot`** → click **`Install to Camera`** → unplug USB when complete.
   - **Auto-Boot Note:** After installing **Auto-Boot**, mods do **not** activate immediately and a normal power switch OFF/ON is not enough — you must **pull the battery out for ~5s, reinsert it, power ON, and wait ~5–10 seconds** for `Tab 7 (Mods)` and the mods to load.
4. **Controls on Camera:**
   - **Trash/C button** (in Live View) or **Swipe left from right edge** = Open/close **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`). In **Playback**, Trash works 100% natively as **Delete**!
   - **Swipe right from left edge** = Open **LookPicker (18 Film LUTs)**.
   - **MENU → Tab 7 (`Mods`)** = Access `Screen Cal`, `Soft Skin Menu`, `Shutter Sound`, `Aspect Crop`, `Menu Touch Full`, `Menu A7C2`, and `CineA7C v3`.
   - **Half-press shutter** = Exit overlay immediately.

---

<a id="tiếng-việt"></a>
## 🇻🇳 Tiếng Việt

### ✨ Tính năng chính

#### 1. Nâng cấp Video Bitrate (VENC RAM Patch trực tiếp)
Chỉnh ngay trong menu **`3 CINE → Bitrate`** trên máy ảnh:

| Hiển thị (`3 CINE → Bitrate`) | XAVC S 4K (chọn `100M` ở menu Sony) | XAVC S HD 50p/60p (chọn `50M` ở menu Sony) | XAVC S HD 100p/120p (chọn `100M` ở menu Sony) |
| :--- | :---: | :---: | :---: |
| **`STOCK`** | **100 Mbps** (Zin) | **50 Mbps** (Zin) | **100 Mbps** (Zin) |
| **`150/100/150`** | **150 Mbps** ✅ | **100 Mbps** *(chưa test)* | **150 Mbps** *(chưa test)* |
| **`200/120/180`** | **200 Mbps** ✅ | **120 Mbps** *(chưa test)* | **180 Mbps** *(chưa test)* |

> *Cách đọc nhanh (`4K / 1080p60 / 1080p120`): Từ bản `v4.0`, menu trên máy hiển thị đủ cả 3 mức (`150/100/150` và `200/120/180`). Hãy luôn chọn sẵn mức bitrate cao nhất trong menu gốc Sony (**4K 100M**, **1080p 50p/60p 50M**, hoặc **100p/120p 100M**) để thông số trên menu `3 CINE` khớp 1:1. Khuyên dùng thẻ **UHS-II V60 / V90** khi quay **4K 200M** và **1080p 120p 180M**.*
> *Trạng thái kiểm thử: Đã xác nhận quay thực tế (clip ngắn) ở **4K 150M / 200M** và **1080p 60p 4:2:2 ở mức STOCK (50M)**. Các mức **1080p 50p/60p (100M/120M)**, **1080p 100p/120p (150M/180M)** và **kết hợp 4:2:2 + 100M/120M** hiện mới có trong code, **chưa test thực tế trên máy** (1080p 24p/25p/30p hiện giữ nguyên bitrate gốc).*

#### 2. Quay 1080p 4:2:2 (`High 4:2:2` Profile 122)
- Bật trong **`3 CINE → 1080p 10b 4:2:2`** — áp dụng cho các preset **1080p `50M`** (`24p / 25p / 30p / 50p / 60p 50M`; không áp dụng cho `25M` và `100p/120p` để đảm bảo chất lượng & ổn định).
- **Đã khắc phục triệt để từ `v4.2`:**
  - **Chạy được cả Pure RAM lẫn Auto-Boot:** `a7c_bootd.elf` đã tự động nạp `cine_venc.ko` lúc khởi động.
  - **Hết hoàn toàn lỗi treo khi đổi chế độ:** Chuyển đổi qua lại `25M ↔ 50M` hoặc xoay vòng chế độ lúc đang bật `4:2:2 ON` không còn bị treo máy nữa.
- **Thông số kỹ thuật minh bạch 100%:**
  - **4:2:2 thật:** Gấp đôi độ phân giải màu dọc so với 4:2:0 gốc — viền màu, chữ và chroma key sắc nét hơn hẳn.
  - **Encoder 10-bit H.264 (`yuv422p10le`):** Giảm sai số làm tròn/banding khi nén ở vùng chuyển sắc (việc kết hợp thêm `100M/120M` hiện chưa test thực tế).
  - **Lưu ý nguồn ISP:** Đường dẫn YUV từ ISP vào VENC của BIONZ X vẫn là **8-bit (`val << 2`)** — **không phải True 10-bit từ cảm biến** như α7C II / FX30.
  - **Rolling Shutter thấp (~10ms):** 1080p Full-Frame zin trên α7C đã chạy sẵn **3×3 Hardware Pixel Binning (`2000×1124`)** của IMX410, giữ nguyên góc rộng 1.00× Full-Frame.

#### 3. Custom LUT Studio (`.CUBE` / `.BIN` → Thẻ SD `/ZVC/`)
- Tab **`Màu & LUTs`** tích hợp sẵn trong app Windows (hỗ trợ chuyển ngôn ngữ **EN / VI**).
- Import file **`.CUBE` (1D/3D 17/33/65)** hoặc gói **`.BIN` (`ZVLOOK01`)**, xem trước **Live Split A/B Preview**, biểu đồ **Tone Curve 96 điểm** và **Ma trận màu 3×3 (+1024)**.
- Tự nhận thẻ nhớ SD Sony và chép thẳng gói **`/ZVC/ABAYCINE.BIN`** đã kiểm định CRC32.

#### 4. Phơi sáng kép 24MP ngay trên máy (`4 PHOTO` — MỚI ở v4.1!)
- **Ghép ảnh Double Exposure 24MP (`6000×4000`) trực tiếp trên máy ảnh**, lưu vào **`SD:/DOUBLE/DBL_XXXX.JPG`** (không cần máy tính, chỉ tốn < 1.2 MB RAM).
- **Auto 2-Shot + Lớp bóng mờ Ghost Overlay trên Live View:** Chụp tấm 1 → tự hiện **lớp bóng mờ 55%** đè lên Live View để canh bố cục → chụp tấm 2 → tự động ghép 24MP và tự bật **Preview ngay trên LCD**!
- **5 chế độ hòa trộn + chỉnh Opacity 10%–100%:** `SCREEN`, `AVERAGE` *(đường chạy DCT 4:2:2 nhanh hơn)*, `BRIGHT` (Lighten), `ADDITIVE` (Add), `DARK` (Darken).
- **Menu 5 tab gọn gàng:** `1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`.
- **Lưu ý tốc độ & kiểm thử (mới test ở chế độ Pure-RAM trên thẻ SD V60; chưa test chế độ Auto-Boot trên v4.1):** Tổng thời gian xử lý khoảng **5–27 giây** tùy chế độ & tốc độ thẻ — ảnh bóng mờ **Ghost Overlay** sau tấm 1 mất **~5–10 giây** để hiện lên Live View; sau tấm 2 mất **~15–25 giây** để ghép xong 24MP, lưu vào thẻ và tự hiện Preview; bấm nút **Preview** trong menu mất khoảng **5–10 giây** để tải ảnh lên.

#### 5. Màn hình `BIG 6 (Home)` chuẩn Sony VENICE / FX6 & `REC Auto AWB/AE Lock` (MỚI ở v4.3!)
- **Màn hình toàn phần `BIG 6 (Home)` phong cách Sony VENICE / FX6 (`1 HUD → Cinema HUD → BIG 6 HOME`):**
  - Hiển thị trực tiếp **Bitrate**, **ISO** (kèm `AUTO`), **Tốc độ màn trập (Shutter)**, **Khẩu độ (Iris)**, **Màu LUT đang bật**, **Cân bằng trắng (WB / Kelvin)**, **Timecode (`TCG`)**, trạng thái **`Stby` / `REC`**, **% Pin chuẩn xác**, và **2 cột Audio VU 30fps (15 vạch dB + Peak Hold phần cứng Sony)**.
  - **Chạm mở thẳng menu gốc Sony + Tự động quay lại BIG 6:** Chạm vào **ISO**, **Shutter** hoặc **WB** để mở đúng màn hình chỉnh gốc của Sony — bấm **OK** hoặc **MENU** sẽ tự quay lại **BIG 6** với thông số mới!
  - **Thao tác nhanh:** Chạm **Bitrate** để đổi `STOCK / 150M / 200M`, chạm **Look** để mở **LookPicker**, chọn ô **Iris** rồi xoay **bánh xe Control Wheel** để đổi khẩu trực tiếp trên Big 6, hoặc chạm **Lock** để chọn `OFF / AWB / AE / BOTH`.
- **`MINI HUD` Live View + `REC Tally` thật (`1 HUD → Cinema HUD → MINI HUD / REC TALLY`):** Thanh thông số nhỏ gọn ngoài Live View + viền đỏ báo quay thật.
- **Khóa tự động AWB/AE khi bấm quay (`3 CINE → REC Auto Lock`):** Tự động khóa Cân bằng trắng (`AWB`), Phơi sáng (`AE`) hoặc cả hai (`AWB+AE`) ngay khi bấm REC và tự mở khóa khi dừng quay *(đã tích hợp, chưa test thực tế)*.

#### 6. Menu nổi 5 Tab trên máy & LookPicker (18 LUTs + Chỉnh ISP 6 trục)
- **Menu nổi 5 Tab** (Mở bằng nút **Thùng rác/C** ngoài Live View hoặc **Vuốt từ mép phải sang trái**; không làm mất Menu zin của Sony):
  - **`1 HUD`:** 16 khung **Aspect Guides** trong suốt (`2.76:1`, `2.39:1`, `16:9`, `4:5`, `9:16`...), **Guide Matte** (`LINE` / `DIM 50%`), **Markers** (`CROSS`, `CORNERS`, `BOTH`) và **Cinema HUD** (`OFF`, `BIG 6 HOME`, `MINI HUD`, `REC TALLY`).
  - **`2 LOOK`:** Mở **LookPicker (18 Film LUTs)**, chỉnh nhanh **LUT Strength** (`10%–100%`), **A/B Bypass LUT** (so sánh gốc vs LUT) và **Disable LUT**.
  - **`3 CINE`:** **Bitrate** (`STOCK`, `150/100/150`, `200/120/180`), bật/tắt **1080p 10b 4:2:2**, **REC Auto Lock** (`OFF / AWB / AE / AWB+AE`) và **Reset All Mods**.
  - **`4 PHOTO`:** **Double Exposure (24MP)**, **Auto 2-Shot**, **Preview Double** và **Focus Bracketing** (`SOON`).
  - **`5 SYS`:** Bật/tắt phím tắt **Trash/C → Menu**, **Swipe Left → Look**, **Swipe Right → Menu** và **Close**.
- **LookPicker (`2 LOOK` hoặc Vuốt từ mép trái sang):** Chọn nhanh **18 màu phim điện ảnh**, tinh chỉnh **6 trục ISP phần cứng** (`Contrast`, `Saturation`, `Highlight`, `Shadow`, `Fade`, `Strength`), hoặc **Import** gói `.BIN` từ thẻ `SD:/ZVC/`.

#### 7. Bộ mở rộng cộng đồng FW 2.03 (`Tab 7 Mods` — 100% tiếng Anh) & Tạo Tiếng Màn Trập
> *Lưu ý nguồn gốc & kiểm thử: Các module dưới đây (`ScreenCal`, `SoftSkinMenu`, `ShutterSound`, `AspectCrop`, `MenuTouchFull`, `MenuA7C2`) được **port/tích hợp lại và Việt/Anh hóa từ dự án nguồn mở của cộng đồng** (xem mục Ghi nhận nguồn mở bên dưới), **không phải do ABayCine tự viết mới**. Trạng thái test thực tế: **`SoftSkinMenu`** đã test bật/tắt chạy bình thường ✅; **`ScreenCal`** mới mở thử menu (chưa test kỹ); **`ShutterSound`** và **`AspectCrop`** **chưa test thực tế**.*
- **Cách mở:** Bấm **MENU → Tab 7 (`Mods` ★)** trên máy ảnh.
- **Screen Cal (`ScreenCal.mod`):** Cân màu phần cứng màn hình LCD 8 trục (`R/G/B`, `Temp`, `Gamma`, `Sat`, `Hue`, `Bright`) + preset sRGB D65 (khắc phục ám xanh/vàng màn hình α7C, không ảnh hưởng file ảnh/video) — *mới mở thử, chưa test kỹ*.
- **Soft Skin Menu (`SoftSkinMenu.mod`):** Mở khóa mục làm mịn da zin **`Soft Skin Effect`** (`Off / Low / Mid / High`) trong `📷1 → Tab 14 (Shooting Assist)` — *đã test chạy bình thường ✅*. *(⚠️ Lưu ý: nhớ chỉnh `Soft Skin Effect → Off` trên máy trước khi Restore Stock hoặc tháo pin!)*
- **Shutter Sound Studio (`ShutterSound.mod` + Tab Desktop):** Nạp file `.WAV / .MP3` bất kỳ, cắt & nghe thử định dạng **Sony SDS ADPCM (24 kHz)** rồi chép thẳng vào **`SD:/SOUNDS/*.bin`** để chọn tiếng màn trập trên máy — *chưa test thực tế*.
- **Aspect Crop (`AspectCrop.mod`):** Crop JPEG không giảm chất lượng ngay trên máy (`XPan 65:24`, `2.39:1`, `4:5`, `9:16` → `SD:/CROP/`) — *chưa test thực tế*.
- **Menu A7C2 (`MenuA7C2.mod`):** Giao diện menu dọc phong cách α7C II.
- **Cảm ứng toàn bộ Menu (`MenuTouchFull` v0.5.1) & Fix triệt để nút Thùng rác trong Playback:** Cho phép chạm cảm ứng toàn bộ menu zin của Sony, kết hợp cờ phần cứng `libObj + 0x13E90D0 == 0x100` — ngoài Live View mở Cine Menu, vào Playback tự trả về nút Xóa ảnh zin 100%!

### 🚀 Hướng dẫn cài đặt an toàn
1. **Quy trình cắm cáp USB (QUAN TRỌNG):** **Rút cáp USB ra trước** → bật máy chờ lên **Live View (2–3 giây)** → **sau đó mới cắm cáp USB** (chế độ Mass Storage).
2. Mở **`ABayCine_v431.exe`** → chọn **`Thử trên RAM (Khuyên dùng)`** hoặc **`Auto-Boot`** → bấm **`Nạp vào Máy ảnh`** → rút cáp USB và dùng ngay.
   - **Lưu ý khi cài Auto-Boot:** Sau khi cài **Auto-Boot**, mod sẽ **không hiện liền** (tắt/bật công tắc nguồn bình thường cũng chưa nạp). Bạn phải **rút pin ra ~5 giây rồi lắp lại, bật máy lên và đợi khoảng 5–10 giây** thì `Tab 7 (Mods)` cùng các mod mới tự nạp lên!
3. **Thao tác trên máy:**
   - **Nút Thùng rác** (ngoài Live View) hoặc **Vuốt từ mép phải sang trái** = Mở / đóng **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`). Trong **Playback**, nút Thùng rác hoạt động 100% như nút **Xóa ảnh zin**!
   - **Vuốt từ mép trái sang** = Mở nhanh **LookPicker (18 Film LUTs)**.
   - **MENU → Tab 7 (`Mods`)** = Truy cập `Screen Cal`, `Soft Skin Menu`, `Shutter Sound`, `Aspect Crop`, `Menu Touch Full`, `Menu A7C2` và `CineA7C v3`.
   - **Nhấn nửa cò chụp** = Thoát menu nổi ngay lập tức.

---

## 🗺️ Roadmap (Upcoming / Dự kiến phát triển)

*All future features will strictly remain **Pure-RAM / safety-first** with hardware signature verification:*

- [x] **LCD Hardware Color Calibration (`ScreenCal`)** — Included in `v4.0` (100% English UI).
- [x] **Custom Electronic Shutter Sound (`ShutterSound` + Desktop Studio)** — Included in `v4.0` (`.WAV/.MP3 → SD:/SOUNDS/*.bin`).
- [x] **In-Camera Lossless JPEG Aspect Crop (`AspectCrop`)** — Included in `v4.0` (100% English UI).
- [x] **Hidden Soft Skin Menu Unlock (`SoftSkinMenu`)** — Included in `v4.0`.
- [x] **Native Playback Trash Guard** — Fixed in `v4.0` via live `libObj + 0x13E90D0` Playback flag.
- [x] **In-Camera 24MP Double Exposure Studio** — Included in `v4.1` (Auto 2-Shot + Live View Ghost Overlay + In-Camera Preview + 5 Blend Modes + Opacity).
- [x] **Sony VENICE / FX6 `BIG 6 (Home)` Screen + `REC Auto AWB/AE Lock`** — Included in `v4.3` (Live Shutter/Iris/ISO/WB/Batt%/TCG, 30fps 15-seg Audio VU + Peak Hold, native ISO/WB/Shutter jump with Auto-Return, live Iris wheel, and REC Auto Lock).
- [ ] **Monitor-Only S-Log/HLG LUT Preview & False Color** — LCD-only display monitoring without affecting recorded video + customizable Big 6 tile layout.
- [ ] **Playback AF Focus Box & Focus Bracketing** — Pure user-space automated focus stepping & stacking (`4 PHOTO` tab).

---

## 🙏 Credits & Acknowledgments / Ghi nhận nguồn mở

ABayCine builds upon the incredible open-source reverse-engineering work of the Sony camera modding community:

- **[Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)** (`ma1co` & contributors, MIT License) — USB Mass Storage / Senser protocol (`vendor/pmca`).
- **[waisiwei17/sony-a7c-open-plugin](https://github.com/waisiwei17/sony-a7c-open-plugin)** (v0.5.1, PolyForm Noncommercial 1.0.0) & **[yyffqq261020-yu/sony-a7c-fw203-adapter](https://github.com/yyffqq261020-yu/sony-a7c-fw203-adapter)** — FW 2.03 runtime modules (`ScreenCal`, `ShutterSound`, `AspectCrop`, `MenuTouchFull`, `SoftSkinMenu` by `@reproducepark` PR #5), Sony SDS ADPCM encoder spec, and `zvc_fl4` interface.
- **[chanhf/sony-a7c-menu-touch-2.03](https://github.com/chanhf/sony-a7c-menu-touch-2.03)** — FW 2.03 live Playback state flag (`libObj + 0x13E90D0`).
- **Sony BIONZ X Modding Community** (`QAQLeonard`, `nolan2628`, and contributors) — BIONZ X firmware & camera plugin research.
- See [LICENSE](LICENSE) (GPL-3.0) and [NOTICE](NOTICE) for full license & non-commercial third-party module details.

---

## 💬 Feedback & Bug Reports / Góp ý & Báo lỗi

Have feedback, suggestions, or bug reports after trying **ABayCine**? Drop a comment directly in the **[Feedback Thread (#1)](https://github.com/tinthien7918/ABayCine/issues/1)**!
*Bạn dùng thử **ABayCine** thấy ổn hay gặp lỗi gì cứ để lại bình luận trực tiếp tại **[Luồng Góp ý (#1)](https://github.com/tinthien7918/ABayCine/issues/1)** nhé!*

---

## ⚠️ Disclaimer / Miễn trừ trách nhiệm

- **English:** This project is an independent, non-commercial open-source research tool and is **not affiliated with, endorsed by, or connected to Sony Corporation** or any camera manufacturer. All trademarks belong to their respective owners. Software is provided **"AS-IS"** without any warranty of any kind. Modifying camera runtime memory or flash (Auto-Boot) carries inherent risks including crashes, data/SD corruption, overheating, or voiding your warranty. **You use this software entirely at your own risk**; the author and contributors accept no liability for any damage or loss.
- **Tiếng Việt:** Dự án này là công cụ nghiên cứu mã nguồn mở cá nhân, **phi lợi nhuận**, và **không liên kết hay được ủy quyền bởi Sony Corporation** hay bất kỳ hãng máy ảnh nào. Phần mềm được cung cấp nguyên trạng (**"AS-IS"**), không đi kèm bảo hành. Việc can thiệp RAM hoặc bộ nhớ máy (Auto-Boot) luôn tiềm ẩn rủi ro (treo máy, lỗi thẻ nhớ, quá nhiệt, mất bảo hành hãng...). **Người dùng tự chịu hoàn toàn trách nhiệm khi sử dụng**; tác giả và cộng đồng không chịu trách nhiệm cho bất kỳ hư hại hay mất mát dữ liệu nào phát sinh.
