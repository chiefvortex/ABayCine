# ABayCine v4.4.1 (Beta) — Sony α7C (ILCE-7C FW 2.03) Open Plugin & Cinema Suite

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

#### 1. Upgraded Video Bitrates & Pro 4:2:2 (4K + 1080p High 4:2:2 10-bit Coded) — NEW in v4.4!
Adjustable live inside **`3 CINE → Bitrate`** and **`3 CINE → Chroma 10b 4:2:2`** on the camera (proper HRD `c1/c2` exponent scaling + `04/06` chroma descriptor):

| Menu Display (`3 CINE → Bitrate`) | XAVC S 4K (`100M` slot) | XAVC S HD 24–60p (`50M` slot) | XAVC S HD 100p/120p (`100M` slot) |
| :--- | :---: | :---: | :---: |
| **`STOCK`** | **100 Mbps** (Stock) | **50 Mbps** (Stock) | **100 Mbps** (Stock) |
| **`150/100/150`** | **150 Mbps** ✅ | **100 Mbps** | **150 Mbps** |
| **`200/194/200`** | **200 Mbps** ✅ | **194 Mbps** | **200 Mbps** |

- **`Chroma 10b 4:2:2` (`OFF` / `1080p` / `4K + HD`):**
  - **`4K + HD` (NEW in v4.4 — Hardware Verified!):** Unlocks **4K 24p/25p/30p High 4:2:2 (`Profile 122`, `yuv422p10le`) @ up to 200 Mbps** (`198–207 Mb/s` MediaInfo verified on real α7C FW 2.03!) as well as all 1080p `50M` and `100p/120p 100M` presets.
  - **100% Honest Technical Details:** **True 4:2:2 chroma subsampling** + **10-bit H.264 encoder pipeline** (`yuv422p10le`, reduces compression banding). The BIONZ X ISP YUV input remains **8-bit** (not True 10-bit sensor readout like BIONZ XR bodies).

#### 2. Open Gate 3:2 (4K 24p Full-Sensor Readout) — NEW in v4.4! (Hardware Verified!)
- Toggle inside **`3 CINE → Open Gate 3:2`** (`OFF` / `ON (4K24)`).
- Reads the **full 3:2 height of the IMX410 sensor** at **XAVC S 4K 24p (NTSC)** and squeezes it into a standard `3840×2160` file (works simultaneously with **4K 200M High 4:2:2 10-bit** — hardware verified on real α7C FW 2.03!).
- **How to Use Safely (IMPORTANT — Why you must follow this exact order):**
  1. Set camera to **NTSC**, **XAVC S 4K · 24p 100M**.
  2. Switch the mode dial to a **Photo mode (`P/A/S/M`)** → open **`3 CINE`** → turn **`Open Gate 3:2 = ON (4K24)`**.
  3. Turn the mode dial to **Movie** — the camera reloads the full 3:2 sensor readout!
  - **Why not toggle in Movie mode or switch to 30p/HD/120p/PAL while ON?** The IMX410 sensor & DFE pipeline only load these timing/window tables when entering Movie mode, and R726 targets the 4K 24p NTSC timing path. Toggling while already in Movie Live View/REC — or switching to 30p/HD/120p/PAL while ON — causes mismatched sensor/FE timing, leading to **no effect, glitches, or a camera freeze**. *(100% Pure RAM: if it ever freezes, pull battery → flip power ON 5s to drain capacitor → OFF → wait 10s → reinsert battery to return to 100% stock.)*
- **Auto `3:2 File Aspect Tag` (NEW in v4.4.1 — Hardware Verified!):** Automatically hooks `libmpr.so`'s MP4 `tkhd` serializer at runtime to tag Open Gate clips as **`Display aspect ratio : 3:2` (`3840 × 2560`)** (and proxy `1280 × 853`), so media players & NLEs automatically display proper 3:2 proportions! *(For editors that ignore the MP4 display tag, e.g. Premiere Pro: create a `3840 × 2560` sequence, uncheck Uniform Scale, and set Scale Height = `118.52%`.)*

| Stock 16:9 (`C2168.MP4` — Top & Bottom Cropped) | Open Gate 3:2 + 4K 200M 4:2:2 (`C2169.MP4` — Full 3:2 Sensor) |
| :---: | :---: |
| ![Stock 16:9](docs/images/cam_opengate_stock_169.jpg) | ![Open Gate 3:2](docs/images/cam_opengate_32_422.jpg) |

#### 2b. Hardware LCD False Color + 15-Step IRE Legend (Monitor-Only) — NEW in v4.4! (Hardware Verified!)
- Toggle inside **`2 LOOK → False Color LCD`** (`OFF` / **`REC.709`** / **`S-LOG3`** / **`ATOMOS`** / **`SKIN`**).
- **100% Monitor-Only (Rear LCD Hardware VPH `0xF3445000`):** Zeroes the LCD chroma corrector (`R = G = B = Y` pure luminance) and loads a 3×33-knot RGB exposure palette directly into the rear LCD hardware LUT — **zero impact on recorded video, photos, or HDMI!**
- Includes a live **15-step greyscale IRE Legend (`20 · 40 · 60 · 80 · 100`)** at the bottom of Live View that passes through the same hardware LUT so the legend matches the live exposure bands 1:1.

| Hardware LCD False Color — `REC.709` | Hardware LCD False Color — `S-LOG3` |
| :---: | :---: |
| ![False Color Rec.709](docs/images/cam_falsecolor_rec709.jpg) | ![False Color S-Log3](docs/images/cam_falsecolor_slog3.jpg) |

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
- **5-Tab Floating Menu** (Open via **Trash/C** in Live View or **Swipe Down** from top edge; never replaces Sony's stock menu):
  - **`1 HUD`:** 16 transparent **Aspect Guides** (`2.76:1`, `2.39:1`, `16:9`, `4:5`, `9:16`, etc.), **Guide Matte** (`LINE` / `DIM 50%`), **Markers** (`CROSS`, `CORNERS`, `BOTH`), and **Cinema HUD** (`OFF`, `BIG 6 HOME`, `MINI HUD`, `REC TALLY`).
  - **`2 LOOK`:** Open **LookPicker (18 Film LUTs)**, quick **LUT Strength** (`10%–100%`), **A/B Bypass LUT** (`ORIG` vs `LUT ON`), and **Disable LUT**.
  - **`3 CINE`:** **Bitrate** (`STOCK`, `150/100/150`, `200/120/180`), **1080p 10b 4:2:2** toggle, **REC Auto Lock** (`OFF / AWB / AE / AWB+AE`), and **Reset All Mods**.
  - **`4 PHOTO`:** **Double Exposure (24MP)**, **Auto 2-Shot**, **Preview Double**, and **Focus Bracketing** (`SOON`).
  - **`5 SYS`:** Toggle **Trash/C → Menu**, **Swipe Left → Look**, **Swipe Top → Menu**, and **Close**.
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
3. Run **`ABayCine_v441.exe`** → choose **`Pure RAM (Recommended)`** or **`Auto-Boot`** → click **`Install to Camera`** → unplug USB when complete.
   - **Auto-Boot Note & Freeze Recovery:** After installing **Auto-Boot**, pull the battery for ~5s, reinsert it, power ON, and wait ~5–10s for `Tab 7 (Mods)` and the mods to load. If the camera ever **freezes while using Auto-Boot** (e.g. from wrong Open Gate mode switching), **do not panic** — Open Gate, 4:2:2, Bitrate, and False Color **always boot `OFF` (stock)** in RAM; simply run a **Full Cold Reset** (**pull battery → flip power ON 5s to drain capacitor → flip OFF → wait 10s → reinsert battery**) to boot cleanly back to normal. To uninstall Auto-Boot completely, click **`Restore Stock`** in `ABayCine_v44.exe`. *(Always test new Beta features in **Pure RAM** first, and never unplug USB or pull the battery mid-install during Auto-Boot setup — there is no emergency brick-recovery flasher.)*
4. **Controls on Camera:**
   - **Trash/C button** (in Live View) or **Swipe down from top edge** = Open/close **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`). In **Playback**, Trash works 100% natively as **Delete**!
   - **Swipe right from left edge** = Open **LookPicker (18 Film LUTs)**.
   - **MENU → Tab 7 (`Mods`)** = Access `Screen Cal`, `Soft Skin Menu`, `Shutter Sound`, `Aspect Crop`, `Menu Touch Full`, `Menu A7C2`, and `CineA7C v3`.
   - **Half-press shutter** = Exit overlay immediately.

---

<a id="tiếng-việt"></a>
## 🇻🇳 Tiếng Việt

### ✨ Tính năng chính

#### 1. Nâng cấp Video Bitrate & Quay 4K / 1080p 4:2:2 (10-bit Coded) — MỚI ở v4.4!
Chỉnh ngay trong **`3 CINE → Bitrate`** và **`3 CINE → Chroma 10b 4:2:2`**:
- **Bitrate chuẩn HRD (`STOCK` / `150/100/150` / `200/194/200`):** 4K lên **200 Mbps**, 1080p 24–60p lên **194 Mbps**, 1080p 120p lên **200 Mbps**.
- **`Chroma 10b 4:2:2` (`OFF` / `1080p` / `4K + HD`):** Đã kiểm chứng thực tế trên α7C FW 2.03 quay **4K 24p/30p High 4:2:2 10-bit @ 198–207 Mb/s** mượt mà! *(4:2:2 thật + encoder 10-bit giảm banding; đầu vào ISP BIONZ X vẫn 8-bit).*

#### 2. Quay Open Gate 3:2 (4K 24p Full cảm biến) & Hardware LCD False Color — MỚI ở v4.4!
- **`3 CINE → Open Gate 3:2` (`OFF` / `ON (4K24)`):** Đọc **full chiều cao 3:2 cảm biến IMX410** ở `XAVC S 4K 24p 100M` (NTSC), chạy chung mượt mà với **4K 200M 4:2:2**! **Lưu ý QUAN TRỌNG:** chỉ bật/tắt khi xoay vòng chế độ ở **Chụp ảnh (`P/A/S/M`)**, sau đó xoay sang **Movie** để máy nạp cảm biến mới; **không bật/tắt khi đang đứng sẵn trong chế độ Quay phim** và **không đổi sang 30p/HD/120p/PAL lúc đang ON** *(vì cảm biến IMX410 chỉ đọc bảng timing lúc vừa vào Movie và bảng R726 chỉ khớp 4K 24p NTSC — làm ngược dễ gây lệch timing, không ăn hiệu ứng hoặc treo máy; nếu lỡ treo chỉ cần rút pin → gạt ON 5s xả tụ → OFF → đợi 10s → lắp pin lại là về zin 100%)*. Hậu kỳ tạo timeline `3840×2560`, tắt Uniform Scale, kéo **Scale Height = `118.52%`**.
- **`2 LOOK → False Color LCD` (`OFF` / `REC.709` / `S-LOG3` / `ATOMOS` / `SKIN`):** Chạy trực tiếp trên **phần cứng màn LCD (VPH `0xF3445000`)**, **0% ảnh hưởng file quay/chụp**, kèm thanh chú thích **15 mức xám IRE (`20–100`)** ngay ngoài Live View!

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
- **Menu nổi 5 Tab** (Mở bằng nút **Thùng rác/C** ngoài Live View hoặc **Vuốt từ mép trên xuống**; không làm mất Menu zin của Sony):
  - **`1 HUD`:** 16 khung **Aspect Guides** trong suốt (`2.76:1`, `2.39:1`, `16:9`, `4:5`, `9:16`...), **Guide Matte** (`LINE` / `DIM 50%`), **Markers** (`CROSS`, `CORNERS`, `BOTH`) và **Cinema HUD** (`OFF`, `BIG 6 HOME`, `MINI HUD`, `REC TALLY`).
  - **`2 LOOK`:** Mở **LookPicker (18 Film LUTs)**, chỉnh nhanh **LUT Strength** (`10%–100%`), **A/B Bypass LUT** (so sánh gốc vs LUT) và **Disable LUT**.
  - **`3 CINE`:** **Bitrate** (`STOCK`, `150/100/150`, `200/120/180`), bật/tắt **1080p 10b 4:2:2**, **REC Auto Lock** (`OFF / AWB / AE / AWB+AE`) và **Reset All Mods**.
  - **`4 PHOTO`:** **Double Exposure (24MP)**, **Auto 2-Shot**, **Preview Double** và **Focus Bracketing** (`SOON`).
  - **`5 SYS`:** Bật/tắt phím tắt **Trash/C → Menu**, **Swipe Left → Look**, **Swipe Top → Menu** và **Close**.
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
2. Mở **`ABayCine_v441.exe`** → chọn **`Thử trên RAM (Khuyên dùng)`** hoặc **`Auto-Boot`** → bấm **`Nạp vào Máy ảnh`** → rút cáp USB và dùng ngay.
   - **Lưu ý Auto-Boot & Cách xử lý khi treo máy:** Sau khi cài **Auto-Boot**, bạn phải **rút pin ~5s rồi lắp lại, bật máy và đợi ~5–10 giây** để mod tự nạp. Nếu chẳng may **bị treo máy khi đang dùng Auto-Boot** (ví dụ đổi nhầm mode lúc bật Open Gate), **đừng hoảng** — Open Gate, 4:2:2, Bitrate và False Color **luôn khởi động ở trạng thái `OFF` (zin)** trên RAM; chỉ cần **Full Cold Reset** (**rút pin → gạt nguồn ON 5s xả tụ → gạt OFF → đợi 10s → lắp pin lại**) là máy lên bình thường. Muốn gỡ hẳn Auto-Boot thì cắm USB bấm **`Restore Stock`** trong app. *(Khuyên test tính năng Beta mới bằng **Pure RAM** trước, và tuyệt đối không rút cáp USB hay tháo pin giữa chừng lúc đang nạp/gỡ Auto-Boot vì hiện chưa có công cụ cứu brick phần cứng.)*
3. **Thao tác trên máy:**
   - **Nút Thùng rác** (ngoài Live View) hoặc **Vuốt từ mép trên xuống** = Mở / đóng **ABayCine Menu** (`1 HUD · 2 LOOK · 3 CINE · 4 PHOTO · 5 SYS`). Trong **Playback**, nút Thùng rác hoạt động 100% như nút **Xóa ảnh zin**!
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
- [x] **Sony VENICE / FX6 `BIG 6 (Home)` Screen + `REC Auto AWB/AE Lock`** — Included in `v4.3`.
- [x] **4K 200Mbps High 4:2:2 (10-bit coded) + Open Gate 3:2 (4K 24p + Auto `3:2 File Tag`) + Hardware LCD False Color (`Rec.709 / S-Log3 / Atomos / Skin` + 15-step IRE Legend)** — Included in `v4.4 / v4.4.1` (Hardware Verified!).
- [ ] **Open Gate Live View Desqueeze & 6K Oversampled 4K 30p (No 1.2× Crop)** — Desqueezed rear LCD preview while shooting Open Gate + uncropped 4K 30p.
- [ ] **Monitor-Only S-Log/HLG LUT Preview & Focus Bracketing** — LCD-only display LUT monitoring via VPH + automated focus stacking (`4 PHOTO` tab).

---

## 🙏 Credits & Acknowledgments / Ghi nhận nguồn mở

ABayCine builds upon the incredible open-source reverse-engineering work of the Sony camera modding community:

- **[Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)** (`ma1co` & contributors, MIT License) — USB Mass Storage / Senser protocol (`vendor/pmca`).
- **[waisiwei17/sony-a7c-open-plugin](https://github.com/waisiwei17/sony-a7c-open-plugin)** (v0.5.1, PolyForm Noncommercial 1.0.0) & **[yyffqq261020-yu/sony-a7c-fw203-adapter](https://github.com/yyffqq261020-yu/sony-a7c-fw203-adapter)** — FW 2.03 runtime modules (`ScreenCal`, `ShutterSound`, `AspectCrop`, `MenuTouchFull`, `SoftSkinMenu` by `@reproducepark` PR #5), Sony SDS ADPCM encoder spec, and `zvc_fl4` interface.
- **[chanhf/sony-a7c-menu-touch-2.03](https://github.com/chanhf/sony-a7c-menu-touch-2.03)** — FW 2.03 live Playback state flag (`libObj + 0x13E90D0`).
- **[abetllacer/a7iii-mods-private](https://github.com/abetllacer/a7iii-mods-private)** (GPL-3.0) & **[AlphaPrism-dev/prism-research](https://github.com/AlphaPrism-dev/prism-research)** (`ivica00`, `AlexAzarcoya97`, MIT) — Pro 4:2:2 HRD `c1/c2` & `04/06` chroma descriptor, Open Gate 3:2 (`R726`) IMX410 sensor research, and Hardware LCD False Color palettes (`Rec.709`, `S-Log3`, `Atomos`, `Skin`) & 15-step greyscale legend design.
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
