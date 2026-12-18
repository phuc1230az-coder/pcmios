# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

datas = []
binaries = []
hiddenimports = ['PIL._tkinter_imaging', 'usb.backend.libusb1', 'httpx', 'bpylist2', 'opack2', 'construct', 'qh3', 'cryptography', 'ifaddr']
datas += collect_data_files('customtkinter')
datas += collect_data_files('pymobiledevice3')
hiddenimports += collect_submodules('pymobiledevice3.remote')
hiddenimports += collect_submodules('pymobiledevice3.services')
hiddenimports += collect_submodules('pymobiledevice3.cli')
hiddenimports += collect_submodules('pymobiledevice3.osu')
for _pkg in ('libusb', 'av', 'pmd_pytcp', 'pmd_net_addr', 'pmd_net_proto', 'sslpsk_pmd3', 'pytun_pmd3', 'developer_disk_image', 'bytestruct', 'remotezip2', 'ipsw_parser', 'pyimg4'):
    tmp_ret = collect_all(_pkg)
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
for _dist in (
    'pyimg4', 'ipsw-parser', 'pymobiledevice3', 'developer-disk-image',
    'pyiosbackup', 'pycrashreport', 'pykdebugparser', 'remotezip2',
    'apple-symbols', 'bytestruct', 'opack2', 'qh3', 'pmd-pytcp',
    'pmd-net-addr', 'pmd-net-proto', 'sslpsk-pmd3', 'pytun-pmd3',
    'httpx', 'av', 'customtkinter', 'pillow', 'pyusb', 'libusb',
    'cryptography', 'packaging', 'pydantic', 'click', 'typer', 'rich',
    'pylzss', 'lief', 'asn1', 'bpylist2', 'construct', 'ifaddr',
    'pkg-about', 'typer-injector', 'wsproto', 'xmltodict', 'requests',
):
    datas += copy_metadata(_dist)


a = Analysis(
    ['pcmios.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='pcmios',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
