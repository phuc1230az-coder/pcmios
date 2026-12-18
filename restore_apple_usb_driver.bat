@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Hay chuot phai vao file nay va chon "Run as administrator"!
    pause
    exit /b 1
)
echo Dang go driver Zadig libusb-win32 (oem37.inf) de khoi phuc Apple Mobile Device USB Driver...
pnputil /delete-driver oem37.inf /uninstall /force
echo.
echo Xong! Hay rut cap USB iPhone ra cam lai, sau do mo pcmios.exe.
pause
