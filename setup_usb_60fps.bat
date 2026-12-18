@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Hay chuot phai vao file nay va chon "Run as administrator"!
    pause
    exit /b 1
)
echo Dang tai va cai dat UsbDk 1.0.22 x64 (giu nguyen Apple USB Driver, mo quyen QuickTime USB 60 FPS)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://github.com/daynix/UsbDk/releases/download/v1.00-22/UsbDk_1.0.22_x64.msi' -OutFile '%TEMP%\UsbDk_1.0.22_x64.msi'"
if %errorlevel% neq 0 (
    echo Loi tai UsbDk! Kiem tra mang internet.
    pause
    exit /b 1
)
msiexec /i "%TEMP%\UsbDk_1.0.22_x64.msi" /passive /norestart
echo.
echo Hoan tat! Hay rut cap USB iPhone cam lai roi chon Video = "QuickTime USB" trong PCMIOS.
pause
