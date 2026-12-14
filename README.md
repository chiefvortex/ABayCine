# ABayCine — Sony α7C Cinema Suite (FW 2.03)

> **Pure-RAM Cinema Mod & Standalone Windows Installer exclusively for Sony α7C (`ILCE-7C`) Firmware `2.03` (`39119_08.2026013101`).**
> *0 bytes written to Flash in RAM mode — pull the battery for 5 seconds to return 100% to factory stock.*

---

## ✨ Tính năng chính (Key Features)

### 1. Nâng cấp Video Bitrate (Real-time VENC Patch)
Thay đổi trực tiếp trong menu **`3 CINE → Bitrate`** (áp dụng cho XAVC S 4K và XAVC S HD):

| Mức (Preset) | XAVC S 4K (24p / 25p / 30p) | XAVC S HD (24p / 25p / 30p / 50p / 60p) | XAVC S HD (100p / 120p) |
| :--- | :---: | :---: | :---: |
| **Stock (Mặc định)** | **100 Mbps** | **50 Mbps** | **100 Mbps** |
| **150M / 100M** | **150 Mbps** | **100 Mbps** | **150 Mbps** |
| **200M / 120M** | **200 Mbps** | **120 Mbps** | **180 Mbps** |

> *Khuyên dùng thẻ nhớ **UHS-II V60 / V90** khi quay mức **4K 200 Mbps**.*

### 2. Chế độ 1080p 4:2:2 (High 4:2:2 Profile 122)
- Bật trong **`3 CINE → 1080p 10b 4:2:2`** (hỗ trợ **1080p 24p / 25p / 30p / 50p / 60p**, không áp dụng cho 100p/120p để đảm bảo ổn định 100%).
- **Thông số kỹ thuật minh bạch (100% trung thực):**
  - **Chroma Subsampling:** **4:2:2 thật** (gấp đôi độ phân giải màu dọc so với 4:2:0 gốc — viền màu, chữ và chroma key sắc nét hơn rõ rệt).
  - **Encoder Bitstream:** `High 4:2:2` Profile (122), `yuv422p10le` (bộ mã hóa H.264 xử lý nội bộ 10-bit kết hợp bitrate 100M/120M giúp giảm mạnh banding khi nén).
  - **Lưu ý độ sâu bit ISP:** Đường dẫn YUV từ ISP đẩy vào VENC của BIONZ X vẫn là **8-bit (`val << 2`)** — **không phải True 10-bit từ cảm biến** như các dòng BIONZ XR (α7C II / FX30).
  - **Rolling Shutter thấp:** Trên α7C, chế độ 1080p Full-Frame zin đã sử dụng sẵn **3×3 Hardware Pixel Binning (`2000×1124`)** của cảm biến IMX410 (giữ nguyên góc rộng 1.00× Full-Frame, rolling shutter ~10ms).

### 3. 16 Khung tỉ lệ điện ảnh trong suốt (Transparent Aspect Guides)
- Nổi trong suốt trực tiếp trên Live View & HUD gốc Sony (không che icon thông số gốc, không khóa phím cứng).
- Hỗ trợ đủ **16 tỉ lệ chuẩn điện ảnh & mạng xã hội:** `2.76:1`, `2.39:1`, `2.35:1`, `2.00:1`, `1.90:1`, `1.85:1`, `16:9`, `1.66:1`, `3:2`, `1.43:1`, `1.37:1`, `4:3`, `5:4`, `1:1`, `4:5`, `9:16`.
- Kèm tùy chọn **Guide Matte (`LINE` / `DIM 50%`)**, **Markers (`CROSS` / `CORNERS` / `BOTH`)** và viền **REC Tally Frame**.

### 4. LookPicker — 18 Film LUTs + 6-Axis ISP Tune + Thẻ SD `/ZVC/`
- Tích hợp sẵn **18 màu phim điện ảnh** (Kodak, CineStill, Fuji...) xử lý trực tiếp bằng phần cứng ISP qua driver `zvc_fl4_fw203.ko`.
- Tinh chỉnh trực tiếp **6 trục màu phần cứng**: Contrast, Saturation, Highlight, Shadow, Fade, Strength (10%–100%) + so sánh nhanh **A/B Bypass**.
- Hỗ trợ nạp thêm gói màu tùy biến từ thẻ nhớ SD đặt trong thư mục `/ZVC/*.BIN`.

### 5. Full Touch Menu (`MenuTouchFull` + `MenuA7C2`)
- Mở khóa cảm ứng đầy đủ trong Menu Sony và giao diện điều hướng nhanh.

---

## 🚀 Hướng dẫn cài đặt & sử dụng (Installation)

### Yêu cầu
- Máy ảnh **Sony α7C (`ILCE-7C`)** đang chạy đúng Firmware **`2.03`**.
- Máy tính Windows 10/11 + cáp USB-C truyền dữ liệu.
- Driver **Zadig (`libusb-win32` / `WinUSB`)** cho Sony USB Mass Storage (`0x054C:0x0D29` và Service Mode `0x054C:0x0336`).
- Trên máy ảnh: `Menu → Setup → USB Connection → Mass Storage`.

### Quy trình nạp an toàn (QUAN TRỌNG!)
> ⚠️ **Lưu ý bắt buộc khi nạp `zvc_fl4.ko`:**
> 1. **Rút cáp USB ra trước**, bật nguồn máy ảnh và **chờ màn hình lên Live View (2–3 giây)**.
> 2. **Sau khi đã lên Live View** mới cắm cáp USB kết nối với PC. *(Nếu cắm sẵn cáp lúc bật nguồn, Sony không cấp clock cho ISP khiến máy tự khởi động lại lúc nạp driver màu).*

3. Mở **`ABayCine_v29.exe`** → chờ báo chấm xanh **Đã nhận Sony α7C (FW 2.03)**.
4. Chọn **`Thử trên RAM (Khuyên dùng)`** (thuần RAM, tắt máy/rút pin về zin) hoặc **`Auto-Boot`**.
5. Bấm **`Nạp ABayCine v29`** → chờ báo `HOÀN TẤT!` → rút cáp USB và sử dụng ngay.

### Khôi phục về zin 100%
- Nếu dùng chế độ **Thử trên RAM**: Chỉ cần tắt máy, tháo pin 5 giây là về zin 100%.
- Nếu dùng chế độ **Auto-Boot**: Cắm cáp USB → mở `ABayCine_v29.exe` → bấm **`Restore về zin`**.

---

## 🎮 Phím tắt & Thao tác nhanh trên máy ảnh
- **Vuốt từ mép trên màn hình xuống:** Mở / đóng **ABayCine Menu** (`1 HUD` · `2 LOOK` · `3 CINE` · `4 SYS`).
- **Vuốt từ mép trái màn hình sang phải:** Mở nhanh **LookPicker (18 Film LUTs)**.
- **Nút Trash (Thùng rác):** Bấm nhanh để mở Cine Menu (có thể tắt trong **`4 SYS → Trash/C -> Menu: OFF`** nếu bạn muốn nút Thùng rác trong Playback luôn hoạt động như nút Xóa zin của Sony, khi đó mở Cine Menu bằng thao tác vuốt từ mép trên xuống).
- **Nhấn nửa cò chụp (Half-press Shutter):** Thoát ngay menu nổi để quay/chụp tức thì.

---

## ⚠️ Miễn trừ trách nhiệm (Disclaimer)
Dự án này được phát triển cho mục đích nghiên cứu kỹ thuật và sử dụng cá nhân trên Sony α7C FW 2.03. Dù chế độ **Pure RAM** không ghi đè bất kỳ byte nào vào bộ nhớ Flash, người dùng tự chịu trách nhiệm khi sử dụng phần mềm không chính thức trên thiết bị của mình.
