# VN_TS_Online — Việt Hóa Portable APK cho TSM TW & TSN TW

Dự án đóng gói APK Việt hóa độc lập cho **吞食天地M Đài Loan (`TSM TW`)** và **吞食天地N Đài Loan (`TSN TW`)** trên giả lập Android (LDPlayer, MuMu, BlueStacks, Nox...) và điện thoại Android:

- **1 file APK duy nhất** — không cần Root, không cần Frida, không cần chạy tool PC kèm theo.
- **Cài song song với bản gốc** (`mycard.chinesegamer.tsm.vn` / `net.chinesegamer.tsn.vn`).
- **Tự bảo vệ khi game update (Version Guard)**: chỉ áp dụng gói Việt hóa đúng `DataVer`; nếu game vừa bảo trì lên `DataVer` mới hơn mà chưa có bản dịch mới, app tự dùng tạm file gốc từ CDN chính thức để không lỗi/crash.
- **Tự cập nhật gói Việt hóa online (OTA)** qua GitHub Releases (`ota_manifest.json` + `vndata_*.zip`) mà không cần cài lại APK khi có bản dịch mới.

---

## Hướng dẫn cài đặt cho người chơi

1. Tải file APK tại mục **Releases** trên GitHub:
   - **TSM TW**: `TSM_TW_VN_v2.7.apk`
   - **TSN TW**: `TSN_TW_VN_v1.15.apk`
2. Kéo thả file APK vào giả lập (hoặc cài trực tiếp trên Android) — giữ nguyên bản gốc vẫn chạy song song bình thường.
3. Mở game và chờ tải tài nguyên ở lần chạy đầu (~1 GB từ CDN chính thức của ChineseGamer).

### Lưu ý quan trọng
- **Đăng nhập**: Dùng tài khoản/mật khẩu **ChineseGamer (MyCard)** bình thường. Không dùng được Google Sign-In hoặc nạp qua Google Play trên bản cài song song.
- **Nếu tự copy cache từ bản gốc cho nhanh**: Chỉ copy các thư mục dữ liệu/ảnh (`CompreseData`, `Data`, `ETCJmg`, `ETCPmg`, `Ensign`, `Jma`, `Lua`, `Sty`, các file `*.unity3d`, `*.zfp`, `*.dat`). **Tuyệt đối không copy thư mục `il2cpp/` và `Setting.txt`** (vì `il2cpp/` chứa `global-metadata.dat` gốc chưa patch).

---

## Hướng dẫn cho người duy trì (Build & Phát hành OTA)

### Yêu cầu môi trường
- Python 3.10+ (`cryptography`, `lz4`)
- JDK 17+ (`javac`, `keytool`)
- Android SDK (`platforms/android-36/android.jar`, `build-tools/36.0.0/{d8,zipalign,apksigner,aapt2}`)
- Có sẵn `base.apk` và dữ liệu dịch nguồn từ `OpenTSBot/Data/` (cấu hình trong `games.json`).

### Lệnh build cho cả 2 game
```bash
python -X utf8 scripts/prepare_vndata.py --game all
python -X utf8 scripts/build_apk.py --game all
```
Hoặc build riêng từng game (`--game tsm_tw` / `--game tsn_tw`). Thành phẩm nằm trong `dist/`:
- `dist/TSM_TW_VN_v2.7.apk`
- `dist/TSN_TW_VN_v1.15.apk`
- `dist/vndata_tsm_tw_<data_ver>.zip`
- `dist/vndata_tsn_tw_<data_ver>.zip`
- `dist/ota_manifest.json`

### Phát hành cập nhật bản dịch online (OTA)
1. Cập nhật dữ liệu dịch bên `OpenTSBot/Data/` và tăng `revision` (hoặc `data_ver`) trong `games.json`.
2. Chạy `python -X utf8 scripts/prepare_vndata.py --game all`.
3. Tạo Release mới trên GitHub và đính kèm:
   - `dist/ota_manifest.json`
   - `dist/vndata_tsm_tw_<data_ver>.zip`
   - `dist/vndata_tsn_tw_<data_ver>.zip`
   - (Nếu có `ExeVer` mới: kèm thêm file APK build bằng cùng `keystore/vn_ts_online.keystore` để người chơi cài đè không mất dữ liệu).

> **Bảo mật**: Không bao giờ commit thư mục `keystore/`, file `*.apk`, `build/` hoặc `dist/` vào git (đã chặn sẵn trong `.gitignore`).
