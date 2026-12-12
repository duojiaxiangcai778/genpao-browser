# -*- mode: python ; coding: utf-8 -*-
# 目录版（onedir）打包配置：不再生成"单文件自解压 exe"，而是把运行库放在
# exe 旁边的 _internal\ 里。启动时不需要往 %TEMP% 解压上千个文件，
# 从结构上避开"解压被杀软扫描/占用/删文件"导致的启动失败与黑窗。
# 用法（在 源码/ 目录）：
#   pyinstaller --clean --noconfirm 跟跑助手-onedir.spec
# 产物：dist\跟跑助手\ （跟跑助手.exe + _internal\ + hotkeys.json + 操作说明.txt）

import sys
import os

from PyInstaller.utils.win32.versioninfo import (
    VSVersionInfo, FixedFileInfo, StringFileInfo,
    StringTable, StringStruct, VarFileInfo, VarStruct,
)

try:
    from PyInstaller.utils.hooks import collect_all
    _wb2_datas, _wb2_binaries, _wb2_hidden = collect_all('webview')
    print(f"[spec-onedir] collect_all('webview'): datas={len(_wb2_datas)} binaries={len(_wb2_binaries)} hidden={len(_wb2_hidden)}")
except Exception as _ce:
    print(f"[spec-onedir] collect_all('webview') 失败: {_ce}")
    _wb2_datas, _wb2_binaries, _wb2_hidden = [], [], []

_version_file = os.path.join(os.getcwd(), 'exe_version.py')
try:
    with open(_version_file, 'r', encoding='utf-8') as _f:
        _code = compile(_f.read(), _version_file, 'exec')
    _ns = {
        'VSVersionInfo': VSVersionInfo,
        'FixedFileInfo': FixedFileInfo,
        'StringFileInfo': StringFileInfo,
        'StringTable': StringTable,
        'StringStruct': StringStruct,
        'VarFileInfo': VarFileInfo,
        'VarStruct': VarStruct,
    }
    exec(_code, _ns)
    version_info = _ns.get('version_info')
except Exception as _ve:
    print(f"Version info load failed: {_ve}")
    version_info = None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=_wb2_binaries,
    # 注意：目录版不把 hotkeys.json 打进 _internal\（配置本来就放在 exe 同目录，
    # 首次运行会自动生成默认配置；发布包里由打包脚本放一份在 exe 旁边）
    # icon.ico 打进去（落在 _internal\icon.ico）：程序用它设标题栏/任务栏图标
    # （源码模式默认会显示 pythonw.exe 的 Python 图标，见 main._icon_file）
    datas=_wb2_datas + [('icon.ico', '.')],
    hiddenimports=['webview', 'pynput', 'topmost_ui', 'tkinter.commondialog', 'tkinter.messagebox', 'tkinter.ttk', 'email', 'email.mime', 'email.mime.text', 'email.mime.multipart', 'http.server', 'http.client', 'socketserver', 'concurrent.futures', 'asyncio'] + _wb2_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter.test', 'test', 'unittest', 'pydoc',
        'distutils', 'setuptools', 'wheel', 'pip',
        'numpy', 'matplotlib', 'PIL', 'pandas',
        'turtle',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,          # 目录版：运行库交给 COLLECT
    name='跟跑助手',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
    version=version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='跟跑助手',
)
