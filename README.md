# PCMIOS — iPhone Mirror & Key/Mouse Mapper (MSI App Player-style)

Công cụ Windows xuất màn hình iPhone và ánh xạ bàn phím / chuột (`WASD`, `Aim X/Y 360°`, `Fire`, `Tap`, `Swipe`, gán phím 1-click) cho game mobile trên PC.

## 1. Build `pcmios.exe` trên Windows
```powershell
pip install -r requirements.txt  # hoặc dùng Python 3.12 đã cài sẵn dependencies
pyinstaller --noconfirm pcmios.spec
```

## 2. Build `WebDriverAgentRunner.ipa` cho iOS 15–26.x qua GitHub Actions
Trên iOS `< 27.0` (như iOS `26.1`), Apple chặn `CoreDevice HID`, nên cần **WebDriverAgent (WDA)** chạy trên iPhone (cổng `8100` qua USB):

1. Đẩy mã nguồn lên repo GitHub của bạn (chú ý `.gitignore` đã chặn sẵn `.p12`, `.mobileprovision`, `.ipa`, `dist/`).
2. Vào tab **Actions -> Build WebDriverAgent IPA (iOS) -> Run workflow**.
3. Workflow tự build **`WebDriverAgentRunner-unsigned.ipa`** từ source chính thức của Appium:
   - **Cách dễ nhất (khuyên dùng)**: Tải `WebDriverAgentRunner-unsigned.ipa` về rồi ký trực tiếp bằng **Esign** hoặc **Sideloadly** với file `.p12` + `.mobileprovision` của bạn (không cần đưa chứng chỉ lên mạng).
   - **Cách ký tự động trên GitHub**: Thêm vào `Settings -> Secrets and variables -> Actions` các secret `IOS_P12_BASE64`, `IOS_P12_PASSWORD`, `IOS_PROVISION_BASE64` (và tùy chọn `WDA_BUNDLE_ID`), rồi chạy lại workflow để tải `WebDriverAgentRunner-signed.ipa`.
4. Sau khi cài & chạy `WebDriverAgent` trên iPhone (ví dụ qua `go-ios` trên Windows với `ios tunnel start` + `ios runwda ...`), cắm cáp USB và bấm **Kết nối** trong `PCMIOS` — app tự nhận `WDA USB` ở cổng `8100`.
