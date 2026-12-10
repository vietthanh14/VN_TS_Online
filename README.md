# VN_TS_Online — APK Đa Ngôn Ngữ (VN / TH / EN) cho TSM TW & TSN TW

Dự án đóng gói APK đa ngôn ngữ độc lập cho **吞食天地M Đài Loan (`TSM TW`)** và **吞食天地N Đài Loan (`TSN TW`)** với 3 bản ngôn ngữ **Tiếng Việt (`VN`)**, **Tiếng Thái (`TH`)** và **Tiếng Anh (`EN`)**, chạy trực tiếp trên giả lập Android (LDPlayer, MuMu, BlueStacks, Nox...) và điện thoại Android:

- **1 file APK duy nhất** — không cần Root, không cần chạy tool PC kèm theo.
- **Cài song song với bản gốc và cài song song giữa các ngôn ngữ**:
  - `TSM TW`: `mycard.chinesegamer.tsm.vn` (`VN`), `mycard.chinesegamer.tsm.th` (`TH`), `mycard.chinesegamer.tsm.en` (`EN`)
  - `TSN TW`: `net.chinesegamer.tsn.vn` (`VN`), `net.chinesegamer.tsn.th` (`TH`), `net.chinesegamer.tsn.en` (`EN`)
- **Tự bảo vệ khi game update**: chỉ áp dụng gói ngôn ngữ khớp đúng `DataVer`; nếu game vừa bảo trì lên `DataVer` mới hơn mà chưa có bản dịch mới, game tự dùng tạm file gốc từ máy chủ chính thức để không lỗi/crash.
- **Tự cập nhật bản dịch online (OTA)** qua GitHub Releases (`ota_manifest.json` + `vndata_<game>_<lang>_<data_ver>.zip`) mà không cần cài lại APK khi có bản dịch mới hoặc bản sửa dịch mới.

---

## Hướng dẫn cài đặt cho người chơi

1. Tải đúng file APK theo game và ngôn ngữ bạn muốn tại mục **Releases**:
   - **TSM TW**: `TSM_TW_VN_v2.7.apk` / `TSM_TW_TH_v2.7.apk` / `TSM_TW_EN_v2.7.apk`
   - **TSN TW**: `TSN_TW_VN_v1.15.apk` / `TSN_TW_TH_v1.15.apk` / `TSN_TW_EN_v1.15.apk`
2. Kéo thả file APK vào giả lập (hoặc cài trực tiếp trên Android) — giữ nguyên bản gốc hoặc các bản ngôn ngữ khác chạy song song bình thường.
3. Mở game và chờ tải tài nguyên ở lần chạy đầu (~1 GB từ máy chủ chính thức của ChineseGamer).

### Lưu ý quan trọng
- **Đăng nhập**: Dùng tài khoản/mật khẩu **ChineseGamer (MyCard)** bình thường. Không dùng được Google Sign-In hoặc nạp qua Google Play trên bản cài song song.
- **Nếu tự copy dữ liệu tải sẵn từ bản gốc cho nhanh**: Chỉ copy các thư mục dữ liệu/ảnh (`CompreseData`, `Data`, `ETCJmg`, `ETCPmg`, `Ensign`, `Jma`, `Lua`, `Sty`, các file `*.unity3d`, `*.zfp`, `*.dat`). **Tuyệt đối không copy thư mục `il2cpp/` và `Setting.txt`**.

---

## Hướng dẫn cho người duy trì (Build & Phát hành OTA)

### Yêu cầu môi trường
- Python 3.10+ (`cryptography`, `lz4`)
- JDK 17+ (`javac`, `keytool`)
- Android SDK (`platforms/android-36/android.jar`, `build-tools/36.0.0/{d8,zipalign,apksigner,aapt2}`)
- Có sẵn `base.apk`, thư mục `AssetBundles` gốc và bộ dữ liệu dịch tại `OpenTSBot/localization/` (cấu hình trong `games.json`).

### Lệnh build cả 2 game x 3 ngôn ngữ (6 APK + 6 gói OTA)
```bash
python -X utf8 scripts/prepare_vndata.py --game all --lang all
python -X utf8 scripts/build_apk.py --game all --lang all
```
Hoặc lọc riêng từng game/ngôn ngữ (`--game tsm_tw|tsn_tw|all --lang vi|th|en|all`). Thành phẩm nằm trong `dist/`:
- `dist/TSM_TW_{VN,TH,EN}_v2.7.apk`
- `dist/TSN_TW_{VN,TH,EN}_v1.15.apk`
- `dist/vndata_{tsm_tw,tsn_tw}_{vi,th,en}_<data_ver>.zip`
- `dist/ota_manifest.json`

### Phát hành cập nhật bản dịch online (OTA)
1. Cập nhật bản dịch trong `OpenTSBot/localization/` (và cập nhật `data_ver` trong `games.json` nếu game nâng phiên bản dữ liệu).
2. Chạy `python -X utf8 scripts/prepare_vndata.py --game all --lang all` — script tự phát hiện thay đổi nội dung để tự tăng `revision` và cập nhật `dist/ota_manifest.json` (giữ nguyên `revision` nếu gói zip không đổi).
3. Tạo Release mới trên GitHub và đính kèm `dist/ota_manifest.json` cùng các file `dist/vndata_*.zip` (kèm thêm APK nếu có `exe_ver` mới, ký bằng cùng `keystore/` để người chơi cài đè không mất dữ liệu).

> **Bảo mật**: Không bao giờ commit thư mục `keystore/`, file `*.apk`, `build/` hoặc `dist/` vào git (đã chặn sẵn trong `.gitignore`).
