"""跟跑浏览器 - V1.0.8
核心能力：用 Windows 原生 RegisterHotKey API 注册全局热键，
解决 Edge/WebView2 焦点下键盘钩子容易被吞的问题。
V1.0.4 优化：修复首次打开崩溃卡死问题（WebView2 异常保护+多实例互斥锁+原子写入）。
V1.0.5 重构：WebView2 缓存目录前置到 %LOCALAPPDATA%（exe 黑屏修复）、移除强制 GPU
参数（交给 WebView2 按显卡自动降级）、private_mode=False（关闭崩溃/登录持久化）。
V1.0.6 修复：首次启动（window_state 为空）时窗口从未收到尺寸变化，WebView2 渲染表面
停在创建时的旧尺寸 → 整窗只剩背景色的"白屏"（页面其实已加载）。现在无论有无保存状态
都会应用一次窗口几何，尺寸未变则抖动 2px 强制刷新；并把 pywebview 自身日志接入
debug.log（此前只写 stderr，打包后白屏没有任何线索）。
V1.0.7 修复：倍速热键按了没反应/永远只有 1.0x —— 注入脚本里的"默认倍速保护"用
MutationObserver + setInterval(3s) 无条件把 playbackRate 改回 1.0，而 B 站等站点
每秒都在改 DOM，所以倍速在设置后不到一秒就被抹掉。现在只认 loadstart/loadedmetadata
（真正换了一段媒体）时才归一到 1.0x，用户手动调的倍速不再被覆盖。
V1.0.7 新增：Ctrl+H 一键隐藏 / 再现窗口（隐藏前自动存一次窗口位置）。
V1.0.8 新增：强制置顶（Ctrl+P 一键开/关，侧栏 📌 与设置勾选同一开关）。
V1.0.8 修复：置顶其实一直没生效——旧版延迟置顶用纯 Win32 SetWindowPos，会被 WinForms
按自己的 TopMost 状态回写（日志里的"置顶最终未生效"）。现在改成在窗口自己的 UI 线程里
改 Form.TopMost，并且必须走一次真实状态翻转（True→False→True）才会被抬进置顶带；
验证同时看样式位与 z 序置顶带。隐藏/显示（Ctrl+H）恢复时走同一条通道。"""
# ---- 环境初始化：必须在 import webview 之前执行（exe 打包黑屏修复）----
import os
import sys

# 1. 强制重定向 WebView2 用户数据目录到 AppData，
#    绕过 PyInstaller 解压临时目录（sys._MEIPASS）的权限黑洞
_WB2_DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
    "GenPaoBrowser_Data",
)
try:
    os.makedirs(_WB2_DATA_DIR, exist_ok=True)
except Exception:
    pass
os.environ["WEBVIEW2_USER_DATA_FOLDER"] = _WB2_DATA_DIR

# 2. 移除强制 GPU 光栅化/硬件解码参数：部分显卡驱动下会导致
#    exe 内 WebView2 渲染进程挂起 → 黑屏。交给 WebView2 自动降级。
os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)

# 2.1 自愈重试的"换环境重来"策略（2026-10-16）：
#     WebView2 控制器创建失败（值不在预期的范围内）在本机是"看机器当时状态"的偶发故障，
#     光靠等几秒重来没用，所以让重试本身换条件：
#       第 1 次：同正常启动
#       第 2 次起：关掉 GPU 合成（--disable-gpu），排除显卡 / 全屏游戏 / 录制软件抢资源的因素
#       第 3 次起：再换一份全新的浏览器数据目录，绕开 profile 或浏览器进程残留导致的失败
#     次数来自自愈重启标记（%TEMP% 下的 genpao_last_restart.txt，内容"次数 时间戳"）。
import pathlib as _pathlib
_RETRY_N = 0
try:
    _marker = _pathlib.Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".") / "genpao_last_restart.txt"
    if _marker.exists():
        _fields = _marker.read_text(encoding="utf-8").split()
        if len(_fields) >= 2:
            _RETRY_N = int(_fields[0])
except Exception:
    _RETRY_N = 0
if _RETRY_N >= 2:
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--disable-gpu --disable-gpu-compositing"
if _RETRY_N >= 3:
    _WB2_DATA_DIR = _WB2_DATA_DIR + "_retry"
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = _WB2_DATA_DIR

# 3. 固定使用 EdgeChromium 后端
os.environ["PYWEBVIEW_GUI"] = "edgechromium"

# 4. 清掉 PyInstaller 单文件版"传承"给子进程的解压目录变量。
#    引导器把解压目录地址放进我们的环境变量（_PYI_APPLICATION_HOME_DIR / _PYI_ARCHIVE_FILE），
#    只要本进程不主动清，任何由本进程拉起的实例都会**跳过自己的解压、复用它**；而本进程一退出，
#    引导器就把那个目录删掉 → 新实例缺文件（.NET / WebView2 起不来、黑窗）。
#    2026-10-16 现场日志实证：自愈重启出来的实例 _MEIPASS 与上一个实例是同一个目录，且只剩 19 个文件。
#    清掉之后，重启出来的实例会自己解压一份干净的。
_PYI_LEFTOVER = [v for v in ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE") if v in os.environ]
for _v in _PYI_LEFTOVER:
    os.environ.pop(_v, None)

# ---- 以下为标准库导入 ----
import ctypes
import ctypes.wintypes
import json
import logging
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

# win32 常量（避免额外依赖 pywin32）
WM_HOTKEY    = 0x0312
MB_OK               = 0x00000000
MB_OKCANCEL         = 0x00000001
MB_YESNO            = 0x00000004
MB_ICONERROR        = 0x00000010
MB_ICONQUESTION     = 0x00000020
MB_ICONWARNING      = 0x00000030
MB_ICONINFORMATION  = 0x00000040
MB_TOPMOST          = 0x00040000


def _messagebox_w(title, text, style=MB_OK | MB_ICONINFORMATION | MB_TOPMOST):
    """Win32 MessageBoxW — 不依赖 tkinter，可在主入口安全使用。"""
    return ctypes.windll.user32.MessageBoxW(None, text, title, style)


MOD_ALT      = 0x0001
MOD_CONTROL  = 0x0002
MOD_SHIFT    = 0x0004
MOD_WIN      = 0x0008
WS_EX_TRANSPARENT = 0x00000020

# 与主窗口共享"跟跑助手"字样的辅助窗口标题特征（设置/等待/无响应弹窗），
# 按标题取主窗口 HWND 时必须排除它们
_AUX_WINDOW_TITLE_MARKS = ("设置", "等待中", "无响应")

# 虚拟键码映射：配置键名 -> Windows VK_* 值
VK_MAP = {
    "a": 0x41, "b": 0x42, "c": 0x43, "d": 0x44, "e": 0x45,
    "f": 0x46, "g": 0x47, "h": 0x48, "i": 0x49, "j": 0x4A,
    "k": 0x4B, "l": 0x4C, "m": 0x4D, "n": 0x4E, "o": 0x4F,
    "p": 0x50, "q": 0x51, "r": 0x52, "s": 0x53, "t": 0x54,
    "u": 0x55, "v": 0x56, "w": 0x57, "x": 0x58, "y": 0x59, "z": 0x5A,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
    "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    "+": 0xBB, "=": 0xBB, "-": 0xBD,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC,
    ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "plus": 0xBB, "minus": 0xBD, "equal": 0xBB,
    # 小键盘（独立于字母区键位）
    "numpad_0": 0x60, "numpad_1": 0x61, "numpad_2": 0x62, "numpad_3": 0x63,
    "numpad_4": 0x64, "numpad_5": 0x65, "numpad_6": 0x66, "numpad_7": 0x67,
    "numpad_8": 0x68, "numpad_9": 0x69, "numpad_plus": 0x6B, "numpad_minus": 0x6D,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "home": 0x24, "end": 0x23,
    "prior": 0x21, "next": 0x22, "pageup": 0x21, "pagedown": 0x22,
    "insert": 0x2D, "delete": 0x2E,
    "space": 0x20, "return": 0x0D, "enter": 0x0D,
    "backspace": 0x08, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "f11": 0x7A, "f12": 0x7B,
}


def _is_frozen():
    return getattr(sys, "frozen", False)

_APP_DIR = os.path.dirname(sys.executable if _is_frozen() else __file__)


def _icon_file():
    """返回程序图标（icon.ico）的路径，找不到返回 None。

    2026-10-18 用户反馈："任务栏和软件表头都是默认头像"：源码模式跑的是 pythonw.exe，
    pywebview 在没给图标时会用 `ExtractIconW(sys.executable)` 去抠**解释器**的图标，
    于是标题栏/任务栏都是 Python 图标。修法是把 icon.ico 交给 `pywebview.start(icon=...)`
    （winforms 平台会执行 `Form.Icon = Icon(path)`，标题栏与任务栏一起生效）。
    搜索顺序：exe/源码同目录 → PyInstaller 解压目录（datas 里带了才有）。
    """
    for base in (_APP_DIR, getattr(sys, "_MEIPASS", "")):
        if not base:
            continue
        p = os.path.join(base, "icon.ico")
        if os.path.exists(p):
            return p
    return None


# ====================== WebView2 初始化失败的自愈 ======================
# 症状：窗口正常弹出、标题栏正常，客户区只有背景色（"黑窗"），日志里伴随
#   "WebView2 initialization failed with exception: 值不在预期的范围内。"
# 这是 WebView2 创建控制器（CreateCoreWebView2ControllerAsync）时的偶发失败，
# 发生在任何页面/注入代码运行之前，同一进程里没有重建控制器的官方接口，
# 最可靠的恢复是立刻换个进程重开（新进程里几乎必然成功）。
_TMP_DIR = os.environ.get("TEMP") or os.environ.get("TMP") or _APP_DIR
_RESTART_MARKER = pathlib.Path(_TMP_DIR) / "genpao_last_restart.txt"
_RETRY_MAX = 3            # 首次失败后最多自动重启几次
_RETRY_WINDOW = 180.0     # 秒：这段时间里的失败算同一轮，继续重试；超时算新的一轮
_RESTART_KEEP_LOG_WINDOW = 180.0  # 秒：这段时间内的日志改为追加，保住黑窗现场
_app_mutex_handle = None  # __main__ 里赋值；重启前必须先释放，否则新实例被判"已在运行"
_restart_in_progress = False


def _read_retry_state():
    """读重启标记，返回 (已重启次数, 该标记的年龄秒数)；没有/读不出返回 (0, None)。"""
    try:
        if not _RESTART_MARKER.exists():
            return 0, None
        parts = _RESTART_MARKER.read_text(encoding="utf-8").split()
        if not parts:
            return 0, None
        if len(parts) >= 2:
            attempt, ts = int(parts[0]), float(parts[1])
        else:
            attempt, ts = 0, float(parts[0])   # 兼容只有时间戳的旧格式
        return attempt, max(0.0, time.time() - ts)
    except Exception:
        return 0, None


def _retry_startup_delay():
    """重试实例开窗前先等一会儿：让上一个进程和它的 WebView2 浏览器子进程彻底退出，
    也给杀软留出扫完这次解压包的时间（实测某台机器的腾讯电脑管家会在解压后
    逐文件同步扫描，最长一次 600ms+，期间句柄被占，.NET/WebView2 加载会失败）。
    正常启动（没有标记）返回 0，不受影响。"""
    attempt, age = _read_retry_state()
    if age is None or age > _RETRY_WINDOW or attempt <= 0:
        return 0.0
    return float(min(2 + attempt * 4, 14))


def _notify_retry(attempt, seconds):
    """重试等待期间给个看得见的提示：自带超时的消息框，到点自己关，不用点。"""
    text = (f"内置浏览器启动失败，正在自动重试（第 {attempt}/{_RETRY_MAX} 次）…\n\n"
            f"约 {seconds:.0f} 秒后自动继续，请勿手动重开。\n\n"
            "如果当前正在全屏游戏/演示，按一下 Win 键（或 Alt+Tab）切回桌面，"
            "重试成功率更高。")
    try:
        ctypes.windll.user32.MessageBoxTimeoutW(
            None, text, "跟跑助手 · 自动重试", MB_OK | MB_ICONINFORMATION | MB_TOPMOST,
            0, int(seconds * 1000),
        )
    except Exception:
        time.sleep(seconds)


def _check_runtime_files():
    """打包版启动前自检：解压目录里关键文件是否齐全。

    一次性解压 exe 很容易被杀软扫描打断/占用，出现"解压不全"（实测见过只剩 19 个
    文件的 _MEI 目录），表现就是 .NET 运行时建不起来或 WebView2 初始化失败。
    缺失时走自愈重试（重试会重新解压一份）。返回缺失文件列表（空 = 正常）。
    """
    if not _is_frozen():
        return []
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return []
    need = [
        os.path.join("webview", "lib", "Microsoft.Web.WebView2.Core.dll"),
        os.path.join("webview", "lib", "runtimes", "win-x64", "native", "WebView2Loader.dll"),
        os.path.join("pythonnet", "runtime", "Python.Runtime.dll"),
    ]
    return [n for n in need if not os.path.exists(os.path.join(base, n))]


def _desktop_state():
    """返回 SHQueryUserNotificationState：2=全屏程序/演示中、3=独占全屏游戏、4=投影中、1/5=正常。
    实测（2026-10-16）：全屏/独占状态下创建 WebView2 控制器会抛"值不在预期的范围内" → 黑窗。"""
    try:
        st = ctypes.c_int(0)
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st))
        return int(st.value)
    except Exception:
        return 1


def _wait_for_normal_desktop(max_rounds=4, round_seconds=5):
    """**只记一句日志，不再拦启动**（2026-10-18 按用户反馈改）。

    旧版：全屏程序/独占全屏在前台时（state=2/3/4），每 5 秒弹一个置顶提示框、最多 4 轮，
    让用户"先切回桌面再启动"。用户原话："这个情况就不应该出现，我之前全屏也找常用啊"。
    而且回看排查记录：当年"用户启动黑屏"的真凶是**自己提权重启导致的双实例** +
    **杀软扫描单文件解压缺文件**（都已在 V1.0.7 修掉/规避），全屏只是候选因素、不是充要条件
    （实测全屏在前台直接启动也能正常起）。所以现在照常启动：
      * 起得来 → 相安无事，日志里留一行桌面状态备用；
      * 真起不来 → 走 _try_self_heal 自愈重试，那时才提示"按 Win 键切回桌面"（见 _notify_retry）。
    """
    state = _desktop_state()
    if state in (2, 3, 4):
        _log(f"桌面状态={state}（全屏程序/独占全屏/投影在前台），仍照常启动"
             "（起不来会自动重试，必要时再切回桌面）")
    return True


def _get_any_main_hwnd():
    """诊断用：找标题为"跟跑助手"的可见顶层窗口句柄（找不到返回 0）。"""
    try:
        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def _cb(h, _):
            buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetWindowTextW(h, buf, 256)
            if buf.value == "跟跑助手" and ctypes.windll.user32.IsWindowVisible(h):
                found.append(h)
            return True

        ctypes.windll.user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found[0] if found else 0
    except Exception:
        return 0


def _is_admin_safe():
    """是否以管理员权限运行（失败时按 False 处理，宁可走常规分支）。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _log_startup_diagnostics(reason):
    """失败时把关键现场一次性写进日志，下次不用猜：解压目录是否存在、里面有多少文件、
    PyInstaller 传下来的环境变量是什么、临时目录在哪、是不是管理员。"""
    try:
        base = getattr(sys, "_MEIPASS", None)
        parts = [f"原因={reason}", f"frozen={_is_frozen()}", f"_MEIPASS={base}"]
        if base:
            try:
                if os.path.isdir(base):
                    n = sum(len(fs) for _, _, fs in os.walk(base))
                    parts.append(f"解压目录文件数={n}")
                else:
                    parts.append("解压目录不存在")
            except Exception as e:
                parts.append(f"统计解压目录失败={e!r}")
        for v in ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_MEIPASS", "_MEIPASS2"):
            parts.append(f"{v}={os.environ.get(v)!r}")
        parts.append(f"TEMP={os.environ.get('TEMP')!r}")
        try:
            parts.append("管理员=" + str(bool(ctypes.windll.shell32.IsUserAnAdmin())))
        except Exception:
            pass
        parts.append(f"exe={sys.executable}")
        parts.append(f"桌面状态={_desktop_state()}（2/3/4=全屏程序/独占全屏/投影）")
        try:
            hwnd = _get_any_main_hwnd()
            if hwnd:
                dpi = ctypes.windll.user32.GetDpiForWindow(hwnd)
                ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
                fg = ctypes.windll.user32.GetForegroundWindow()
                cls = ctypes.create_unicode_buffer(128)
                ctypes.windll.user32.GetClassNameW(fg, cls, 128)
                parts.append(f"hwnd=0x{hwnd:X} dpi={dpi} exstyle=0x{ex & 0xffffffff:08x}"
                             f" 前台窗口类={cls.value}")
        except Exception as _e:
            parts.append(f"窗口信息读取失败={_e!r}")
        _log("启动失败现场: " + " | ".join(parts))
    except Exception:
        pass


def _try_self_heal(reason):
    """黑窗 / 启动失败的统一补救。返回 True = 已经起了新实例（调用方应尽快退出），
    返回 False = 这次救不了（已经弹框说明原因）。"""
    global _restart_in_progress, _app_mutex_handle
    if _restart_in_progress:
        return False
    _restart_in_progress = True
    _log_startup_diagnostics(reason)
    prev, age = _read_retry_state()
    same_round = age is not None and age <= _RETRY_WINDOW
    if same_round and prev >= _RETRY_MAX:
        _log(f"已自动重试 {prev} 次仍然失败，不再重启（{reason}）")
        elev_hint = ""
        try:
            if ctypes.windll.shell32.IsUserAnAdmin():
                elev_hint = ("\n\n注意：当前是以管理员身份运行的。本软件不需要管理员权限；"
                             "而且“管理员运行 + 窗口置顶”是 WebView2 的已知 bug"
                             "（官方 issue #486，会黑屏/启动失败）。"
                             "请关掉本窗口，改用普通方式双击运行。")
        except Exception:
            pass
        _messagebox_w(
            "内置浏览器启动失败",
            f"跟跑助手连续多次都无法启动内置浏览器。\n\n原因：{reason}\n\n"
            f"已经自动重试了 {prev} 次。常见原因：\n"
            "  · 安全软件（腾讯电脑管家等）拦住了软件的临时解压文件\n"
            "  · Microsoft Edge WebView2 Runtime 损坏或缺失\n"
            "  · 有独占全屏的游戏 / 显卡驱动异常 / 多屏或 DPI 变化\n\n"
            "建议按顺序试：\n"
            "  1) 在安全软件里把本软件所在文件夹加入信任区/白名单，再重开\n"
            "  2) 重启电脑后再打开\n"
            "  3) 仍不行就把同目录 debug.log 发给开发者（已保留失败现场）" + elev_hint,
            MB_OK | MB_ICONERROR | MB_TOPMOST,
        )
        _restart_in_progress = False
        return False
    attempt = (prev + 1) if same_round else 1
    _log(f"检测到{reason}，第 {attempt}/{_RETRY_MAX} 次自动重启")
    try:
        _RESTART_MARKER.write_text(f"{attempt} {time.time()}", encoding="utf-8")
    except Exception:
        pass
    if _app_mutex_handle:
        try:
            ctypes.windll.kernel32.CloseHandle(_app_mutex_handle)
        except Exception:
            pass
        _app_mutex_handle = None
    if not _restart_self():
        _log("自动重启失败，未起新实例")
        _restart_in_progress = False
        return False
    return True


def _restart_self():
    """重开自身，成功返回 True。打包版用 os.startfile：ShellExecute 起独立进程，
    不继承本进程的启动显示状态（避免"隐藏/最小化启动"传染给新窗口）。"""
    if not _is_frozen():
        _log("（开发模式不自动重启，请手动重开一次）")
        return False
    try:
        os.startfile(sys.executable)
        return True
    except Exception as e:
        _log(f"自动重启失败: {e}")
        return False


def _log_file_mode():
    """刚自动重启过就用追加模式（别把黑窗现场覆盖掉），否则每次启动新开一份日志。"""
    _, age = _read_retry_state()
    if age is not None and age < _RESTART_KEEP_LOG_WINDOW:
        return "a"
    return "w"


class _WebView2InitFailureHandler(logging.Handler):
    """把 pywebview 打出的初始化失败日志当黑窗信号，交给 _try_self_heal 重试。

    覆盖已知三种早期失败：WebView2 控制器创建失败、WebView2 环境创建失败、
    .NET 运行时（coreclr）建不起来——最后这种是解压包被杀软扫描打断的典型症状。"""

    _NEEDLES = ("WebView2 initialization failed",
                "Failed to create WebView2 environment",
                "Failed to create a .NET runtime")

    def emit(self, record):
        try:
            blob = record.getMessage() or ""
            if record.exc_info:
                blob += " " + "".join(logging.Formatter().formatException(record.exc_info))
            if not any(n in blob for n in self._NEEDLES):
                return
            if _try_self_heal("内置浏览器初始化失败（黑窗）"):
                time.sleep(0.5)
                os._exit(0)
        except Exception:
            pass


try:
    import webview as pywebview
    from pynput import keyboard  # 仅 HotkeyRecorder 使用
except ImportError as _ie:
    # 兜底：源码模式若被"没装依赖的 Python"接管（例如直接双击 main.py，系统 Python 没有 webview），
    # 自动改用开发/打包用的虚拟环境 Python 重启一次（源码版启动器用的就是它）。
    try:
        import subprocess as _sp
        _VENV_PYW = r"D:\D\PythonBuildEnv\venvs\genpao-browser\Scripts\pythonw.exe"
        _me = os.path.abspath(sys.executable).lower()
        if (not _is_frozen()) and os.path.exists(_VENV_PYW) and _me != _VENV_PYW.lower():
            _env = dict(os.environ)
            _cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "源码版配置", "hotkeys.json")
            if os.path.exists(_cfg):
                _env["GENPAO_CONFIG"] = os.path.abspath(_cfg)
            _sp.Popen([_VENV_PYW, os.path.abspath(__file__)] + sys.argv[1:],
                      cwd=os.path.dirname(os.path.abspath(__file__)), env=_env)
            sys.exit(0)
    except Exception:
        pass
    import traceback
    import time as _time   # 注意：模块级的 import time 在这段之后，这里必须自己导入
    _err_path = os.path.join(os.path.dirname(sys.executable if getattr(sys, "frozen", False) else __file__), "debug.log")
    with open(_err_path, "a", encoding="utf-8") as _f:
        _f.write(f"[{_time.strftime('%H:%M:%S')}] FATAL: 缺少必要依赖: {_ie}\n")
        _f.write(traceback.format_exc() + "\n")
    _messagebox_w("环境缺失",
                  f"缺少必要依赖: {_ie}\n\n"
                  "请用「启动跟跑助手-源码版.bat」启动（它会自动使用装了依赖的 Python 环境），\n"
                  "或者用 exe 版（启动跟跑助手.bat）。",
                  MB_OK | MB_ICONERROR | MB_TOPMOST)
    sys.exit(1)

LOG_PATH = os.path.join(_APP_DIR, "debug.log")
_config_write_lock = threading.Lock()  # 配置写入互斥锁
_logger = logging.getLogger("跟跑浏览器")
_logger.setLevel(logging.DEBUG)
if not _logger.handlers:
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8", mode=_log_file_mode())
    fh.setLevel(logging.DEBUG)
    sh = logging.StreamHandler()
    sh.setLevel(logging.DEBUG)
    fmt = logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s", datefmt="%H:%M:%S")
    fh.setFormatter(fmt); sh.setFormatter(fmt)
    _logger.addHandler(fh); _logger.addHandler(sh)

    # pywebview 自身的日志（WebView2 初始化失败、导航/渲染异常等）过去只写
    # stderr，打包成窗口程序后 stderr 无处可去 → 出白屏时 debug.log 里一条
    # 线索都没有。这里复用同一个 FileHandler 接进来（不能各开一个句柄，
    # 两个文件对象各持写入位置会互相覆盖日志内容）。
    _pw_logger = logging.getLogger("pywebview")
    _pw_logger.setLevel(logging.DEBUG)
    _pw_logger.addHandler(fh)
    # 同一路日志再挂一个"初始化失败"哨兵：黑窗时自动重启一次（见文件上方说明）
    _pw_logger.addHandler(_WebView2InitFailureHandler())

def _log(msg): _logger.info(msg)
def _logd(msg): _logger.debug(msg)
DEFAULT_CONFIG = {
    "homepage": "https://www.bilibili.com",
    "width": 1280, "height": 720,   # 默认 16:9
    "window_state": None,
    "lock_aspect_ratio": True,      # 拖动窗口时锁定 16:9 比例
    "opacity_levels": [1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1],
    "show_top_bar": True, "top_bar_auto_hide": True,
    # 窗口是否始终置顶（"强制置顶"，运行中可用 Ctrl+P 切换，会写回这里）。
    # 建窗时就按它设置（on_top=...）——这条路上不碰任何跨线程 .NET 调用。
    "topmost": True,
    "hotkeys": {
        "play_pause": "ctrl+space", "seek_forward": "ctrl+right", "seek_backward": "ctrl+left",
        "adjust_opacity_up": "ctrl+up", "adjust_opacity_down": "ctrl+down",
        "show_settings": "home",
        "speed_up": "ctrl++", "speed_down": "ctrl+-", "speed_reset": "ctrl+0",
        "browser_back": "ctrl+backspace", "toggle_top_bar": "insert",
        "toggle_click_through": "ctrl+t",
        "toggle_visibility": "ctrl+h",
        "toggle_topmost": "ctrl+p",
    }
}

_action_queue   = queue.Queue()
_hotkey_manager = None   # RegisterHotKey 监听器引用


# ====================== RegisterHotKey 全局热键实现 ======================
# 根因：pynput 的键盘钩子（WH_KEYBOARD_LL）在 Edge/WebView2 焦点下会被吞事件，
# 原因：Edge 的输入管道在更底层拦截了键盘事件，阻止钩子收到。
# 解决方案：改用 Windows RegisterHotKey API（工作于消息队列层，与键盘钩子完全独立）
# 限制：只支持 1 个修饰键组合 + 1 个主键（正好满足所有热键场景）


class RegisterHotkeyManager:
    """使用 Windows RegisterHotKey API 的全局热键管理器（独立线程消息循环）。"""

    def __init__(self):
        self.user32     = ctypes.windll.user32
        self._callbacks = {}   # {hotkey_id: (action_name, combo_str, app_ref_fn)}
        self._cb_lock = threading.Lock()  # _callbacks 线程安全锁
        self._next_id   = 1
        self._running   = False
        self._thread    = None

    @staticmethod
    def parse_combo(combo):
        """
        将 "ctrl+p"、"alt+right"、"ctrl++" 等字符串转为 (MOD_*, vk)。
        RegisterHotKey 只支持：修饰键（ALT/CTRL/SHIFT/WIN）+ 1 个主键。
        """
        if not combo:
            return None
        combo = combo.strip().lower()
        # "ctrl++" → split("+") 会得到 ["ctrl", "", ""]，需恢复末尾的 "+" 主键。
        # "ctrl+-" 过滤空字符串后已经是 ["ctrl", "-"]，不需要特殊处理。
        parts = [p.strip() for p in combo.split("+") if p.strip()]
        if combo.endswith("++"):
            parts.append("+")
        if not parts:
            return None

        mods = 0
        main = None
        for p in parts:
            if p == "alt":
                mods |= MOD_ALT
            elif p in ("ctrl", "control"):
                mods |= MOD_CONTROL
            elif p == "shift":
                mods |= MOD_SHIFT
            elif p in ("win", "cmd", "command"):
                mods |= MOD_WIN
            else:
                if main is not None:
                    return None   # 两个以上主键，不支持
                main = p

        if main is None:
            return None
        vk = VK_MAP.get(main)
        if vk is None:
            return None
        return (mods, vk)

    # ---- 注册必须在消息循环线程内调用（核心修复） ----

    def _register(self, action_name, combo, app_ref_fn):
        """在线程内执行 RegisterHotKey，确保消息投递到同一线程。"""
        hotkey_id = self._next_id
        self._next_id += 1
        parsed = self.parse_combo(combo)
        if parsed is None:
            _logd(f"热键无法注册（格式不支持）: {combo!r} ({action_name})")
            return
        mods, vk = parsed
        ok = self.user32.RegisterHotKey(None, hotkey_id, mods, vk)
        if ok:
            with self._cb_lock:
                self._callbacks[hotkey_id] = (action_name, combo, app_ref_fn)
            _logd(f"注册热键: {combo!r} -> id={hotkey_id} ({action_name})")
        else:
            _log(f"热键注册失败（可能被占用）: {combo!r} ({action_name})")

    def start(self, pending_registrations):
        """启动线程，在线程内完成注册+消息循环。"""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run,
            args=(pending_registrations,),
            name="HotkeyMsgLoop",
            daemon=True
        )
        self._thread.start()

    def stop(self):
        self._running = False
        with self._cb_lock:
            for hid in list(self._callbacks.keys()):
                self.user32.UnregisterHotKey(None, hid)
            self._callbacks.clear()
        # 发送 WM_QUIT 让 GetMessageA 返回 0，线程正常退出
        if self._thread and self._thread.ident and self._thread.is_alive():
            WM_QUIT = 0x0012
            ctypes.windll.user32.PostThreadMessageW(self._thread.ident, WM_QUIT, 0, 0)

    def _run(self, pending):
        """线程入口：先注册热键，再进入消息循环。"""
        for action, combo, app_ref_fn in pending:
            self._register(action, combo, app_ref_fn)
        registered = len(self._callbacks)
        _log(f"热键监听已启动（RegisterHotKey），共注册 {registered} 个热键")
        self._loop()

    def _loop(self):
        """Windows 消息循环，使用 PeekMessage 避免阻塞。"""
        msg = ctypes.wintypes.MSG()
        PM_REMOVE = 0x0001
        while self._running:
            # PeekMessage 非阻塞，有消息才处理，无消息时 sleep 1ms 降低 CPU
            ret = self.user32.PeekMessageA(ctypes.byref(msg), None, 0, 0, PM_REMOVE)
            if ret == 0:
                time.sleep(0.001)
                continue
            if msg.message == WM_HOTKEY:
                hid = msg.wParam
                with self._cb_lock:
                    cb_info = self._callbacks.get(hid)
                if cb_info:
                    action_name, combo, app_ref_fn = cb_info
                    self._dispatch(action_name, combo, app_ref_fn)
            elif msg.message == 0x0012:  # WM_QUIT
                break
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageA(ctypes.byref(msg))

    def _dispatch(self, action_name, combo, app_ref_fn):
        app = app_ref_fn()
        if app is None:
            return
        # 注意：这里不再按 app.is_settings_opened 提前 return——那个标志位一旦因为窗口
        # 被强杀/建到一半而变脏，设置热键会彻底失效（按了像没反应）。去重交给 Tk 侧：
        # _poll 里按"窗口是否真的还活着"判断并兜底清理。
        real_act = "open_settings" if action_name == "show_settings" else action_name
        # 队列上限保护：超过 50 个丢弃最早的，防止内存堆积
        if _action_queue.qsize() > 50:
            try:
                _action_queue.get_nowait()
            except queue.Empty:
                pass
        _action_queue.put(real_act)
        _log(f"热键触发: {combo!r} -> {real_act}")


# ====================== 热键校验（配置加载时用） ======================

def _validate_hotkey(combo):
    if not combo or not isinstance(combo, str):
        return False
    combo = combo.strip().lower()
    if not combo:
        return False
    if any(ord(c) < 32 for c in combo):
        return False
    return RegisterHotkeyManager.parse_combo(combo) is not None


# ====================== 主程序 ======================

class BrowserApp:
    # 配置文件位置：默认在 exe/源码同目录；可用环境变量 GENPAO_CONFIG 指到别处
    # （源码版启动器用它把配置放到独立位置，免得把"本机窗口位置"写进发布用配置里）
    CONFIG_FILE = os.environ.get("GENPAO_CONFIG") or os.path.join(_APP_DIR, "hotkeys.json")

    def __init__(self):
        self.config = self._load_config()
        self.window = None
        self.is_ghost_mode = False
        self.opacity_levels = self.config.get("opacity_levels", DEFAULT_CONFIG["opacity_levels"])
        self.opacity_index = 0
        self.current_opacity = self.opacity_levels[0]
        self.is_settings_opened = False
        self._last_action_time = {}   # action 节流用
        self._shutting_down = False
        self._last_bar_inject = 0
        self._bar_visible = False     # 横条显隐状态
        self._seek_accum = 0          # 快进/退累计偏移（毫秒合并用）
        self._seek_flush_scheduled = None  # 下次刷新时间（time.time）
        self._click_through = False   # 鼠标穿透状态
        self._topmost_wanted = bool(self.config.get("topmost", DEFAULT_CONFIG["topmost"]))
        self._window_hidden = False   # 窗口是否被"隐藏/显示"热键收起
        self._hidden_at = 0.0         # 隐藏时刻（用于判断是否需要刷新渲染表面）
        self._pending_actions = []    # 窗口就绪前缓存的热键动作
        self._pending_lock = threading.Lock()  # pending_actions 线程安全锁
        self._window_ready = False    # WebView2 窗口是否已就绪
        self._hwnd = None             # 缓存窗口句柄，避免每次 FindWindowW
        # 16:9 比例锁定状态（resized 事件 + 防抖校正实现，不碰 Win32 WndProc）
        self._lock_ratio = bool(self.config.get("lock_aspect_ratio", True))
        self._fix_timer = None        # 16:9 校正防抖定时器
        self._pending_size = None     # 待校正的 (width, height)

    def _load_config(self):
        if not os.path.exists(self.CONFIG_FILE):
            self._write_config(DEFAULT_CONFIG)
            return json.loads(json.dumps(DEFAULT_CONFIG))
        try:
            # utf-8-sig：同时兼容"无 BOM"和"带 BOM"（记事本、PowerShell 写出的 JSON 都带 BOM，
            # 按 utf-8 读会抛异常 → 静默退回默认配置，用户改的设置会看起来"没生效"）
            with open(self.CONFIG_FILE, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            for k, v in DEFAULT_CONFIG.items():
                if k not in data:
                    data[k] = v
            for k, v in DEFAULT_CONFIG["hotkeys"].items():
                if "hotkeys" not in data or k not in data["hotkeys"]:
                    if "hotkeys" not in data:
                        data["hotkeys"] = {}
                    data["hotkeys"][k] = v
                else:
                    existing = data["hotkeys"][k]
                    if not _validate_hotkey(existing):
                        _log(f"热键 {k} 格式损坏({existing!r})，已重置")
                        data["hotkeys"][k] = v
            for k in ("show_top_bar", "top_bar_auto_hide"):
                if k not in data:
                    data[k] = DEFAULT_CONFIG[k]
            # 清理已删除的键
            data["hotkeys"].pop("toggle_ghost", None)
            data.pop("topmost_mode", None)   # V1.0.8 起置顶时机固定为"建窗时设置"
            return data
        except Exception:
            return json.loads(json.dumps(DEFAULT_CONFIG))

    def _write_config(self, cfg):
        """原子写入配置文件：先写临时文件再重命名，防止崩溃导致文件损坏。"""
        with _config_write_lock:
            tmp_path = self.CONFIG_FILE + ".tmp"
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=2, ensure_ascii=False)
                os.replace(tmp_path, self.CONFIG_FILE)
            except Exception:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _apply_config(self, new_cfg):
        global _hotkey_manager
        self.config = new_cfg
        self._write_config(new_cfg)
        self.opacity_levels = new_cfg.get("opacity_levels", DEFAULT_CONFIG["opacity_levels"])
        self.opacity_index = 0
        self.current_opacity = self.opacity_levels[0]
        # 同步 16:9 比例锁定开关；从关闭切到开启时，立即把窗口调整为 16:9
        was_locked = self._lock_ratio
        self._lock_ratio = bool(new_cfg.get("lock_aspect_ratio", True))
        if self._lock_ratio and not was_locked:
            self._fit_ratio_now()
        if _hotkey_manager:
            old_mgr = _hotkey_manager
            old_mgr.stop()
            if old_mgr._thread:
                old_mgr._thread.join(timeout=2)
            _hotkey_manager = _build_hotkey_manager(self)
        # 强制置顶开关：设置界面里改完立即生效
        self._topmost_wanted = bool(new_cfg.get("topmost", DEFAULT_CONFIG["topmost"]))
        self._apply_topmost_async(self._topmost_wanted, source="设置保存")
        self._inject_bar()
        _log("配置已应用")

    def get_data_dir(self):
        return os.path.join(_APP_DIR, "data")

    # ---- 悬浮横条 ----

    KEY_DISPLAY_MAP = {
        "up": "⬆️", "down": "⬇️", "left": "⬅️", "right": "➡️",
        "space": "空格", "return": "↵ 回车", "enter": "↵ 回车",
        "backspace": "⌫ 退格", "tab": "⇥ Tab", "escape": "Esc",
        "delete": "Del", "home": "↖ Home", "end": "↘ End",
        "pageup": "⇞ 上页", "pagedown": "⇟ 下页", "insert": "Ins",
        "ctrl": "Ctrl", "alt": "Alt", "shift": "⇧ Shift", "win": "⊞ Win",
        "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4", "f5": "F5",
        "f6": "F6", "f7": "F7", "f8": "F8", "f9": "F9", "f10": "F10",
        "f11": "F11", "f12": "F12",
    }

    # 主窗口标题（_get_hwnd 的候选校验要用它：pywebview 还有个空标题的隐藏窗口）
    MAIN_TITLE = "跟跑助手"

    # 顶部横条定义（高频实时控制 + 网址跳转）
    TOP_BAR_DEFS = [
        ("play_pause",        "⏯", "播放",   "播放/暂停视频"),
        ("seek_backward",     "⏪", "快退",   "快退 5 秒"),
        ("seek_forward",      "⏩", "快进",   "快进 5 秒"),
    ]

    # 左侧边栏定义（低频状态切换）
    LEFT_BAR_DEFS = [
        ("adjust_opacity_up",   "📈", "透明+", "提高窗口透明度"),
        ("adjust_opacity_down", "📉", "透明-", "降低窗口透明度"),
        ("toggle_click_through", "🔒", "穿透", "切换鼠标穿透模式（Ctrl+T）"),
        ("toggle_topmost",      "📌", "置顶", "强制置顶：让窗口始终在最上层（Ctrl+P）"),
        ("open_settings",     "⚙",  "设置",   "打开设置面板"),
    ]

    def _format_hotkey_display(self, combo):
        if not combo:
            return ""
        parts = combo.lower().split("+")
        mods, mains = [], []
        for p in parts:
            p = p.strip()
            if p in ("ctrl", "alt", "shift", "win"):
                mods.append(self.KEY_DISPLAY_MAP.get(p, p.title()))
            else:
                mains.append(self.KEY_DISPLAY_MAP.get(p, p.upper() if p.startswith("f") else p.title()))
        joined = " + ".join(mods + mains)
        if len(parts) == 1 and parts[0] in self.KEY_DISPLAY_MAP:
            return self.KEY_DISPLAY_MAP[parts[0]]
        return joined

    def _bar_css(self):
        return r"""
        /* ===== 顶部横条 ===== */
        #__gt_bar { position: fixed; top: 0; left: 0; right: 0; height: 40px; z-index: 2147483646;
            display: flex; align-items: center; justify-content: center;
            font-family: "Microsoft YaHei","PingFang SC",sans-serif; font-size: 14px;
            color: rgba(205,214,244,0.9); pointer-events: auto; user-select: none;
            transform: translateY(0); transition: opacity 0.35s ease, transform 0.35s ease;
            background: linear-gradient(180deg, rgba(30,30,46,0.70) 0%, rgba(30,30,46,0.40) 100%);
            backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
            border-bottom: 1px solid rgba(137,180,250,0.15);
            box-shadow: 0 2px 20px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.05); }
        #__gt_bar.gt-hide { transform: translateY(-100%); opacity: 0; pointer-events: none; }
        .gt-bar-inner { display: flex; align-items: center; gap: 10px; padding: 0 14px; }
        .gt-bar-item { display: flex; align-items: center; gap: 6px; padding: 5px 12px;
            border-radius: 10px; cursor: pointer; transition: background 0.2s, color 0.2s;
            position: relative; white-space: nowrap; }
        .gt-bar-item:hover { background: rgba(137,180,250,0.18); color: #89b4fa; }
        .gt-bar-item:active { background: rgba(166,227,161,0.3); }
        .gt-icon { font-size: 15px; line-height: 1; }
        .gt-label { font-size: 12px; }
        .gt-key { font-size: 10px; color: rgba(108,112,134,0.9); background: rgba(49,50,68,0.8);
            padding: 1px 5px; border-radius: 3px; border: 1px solid rgba(108,112,134,0.3); }
        .gt-bar-item:hover .gt-key { color: rgba(137,180,250,0.8); border-color: rgba(137,180,250,0.4); }
        .gt-url-wrap { display: flex; align-items: center; gap: 6px; padding: 0 4px; flex-shrink: 0; }
        .gt-url-input { background: rgba(49,50,68,0.90); border: 1px solid rgba(137,180,250,0.45);
            border-radius: 6px; color: rgba(205,214,244,0.95); font-size: 12px;
            padding: 4px 12px; width: 280px; min-width: 180px; outline: none;
            font-family: "Microsoft YaHei","PingFang SC",sans-serif; }
        .gt-url-input:focus { border-color: rgba(137,180,250,0.8); background: rgba(49,50,68,0.95); box-shadow: 0 0 0 2px rgba(137,180,250,0.15); }
        .gt-url-input::placeholder { color: rgba(108,112,134,0.8); }
        .gt-url-btn { background: rgba(137,180,250,0.25); border: none; border-radius: 6px;
            color: #89b4fa; font-size: 12px; padding: 3px 10px; cursor: pointer;
            font-family: "Microsoft YaHei","PingFang SC",sans-serif; }
        .gt-url-btn:hover { background: rgba(137,180,250,0.4); }
        /* 穿透状态呼吸动画 */
        @keyframes gt-pulse { 0%,100% { opacity: 1; transform: scale(1); box-shadow: 0 0 0 0 rgba(166,227,161,0.4); } 50% { opacity: 0.65; transform: scale(1.08); box-shadow: 0 0 12px 3px rgba(166,227,161,0.35); } }
        .gt-clickthrough-active { animation: gt-pulse 1s infinite; }
        /* 置顶中：只在图标上做呼吸，避免和穿透按钮抢注意力 */
        @keyframes gt-pin-pulse { 0%,100% { opacity: 1; box-shadow: 0 0 0 0 rgba(137,180,250,0.4); } 50% { opacity: 0.7; box-shadow: 0 0 8px 2px rgba(137,180,250,0.35); } }
        .gt-topmost-active .gt-icon { animation: gt-pin-pulse 1.6s infinite; }
        /* 响应式 */
        @media (max-width: 650px) { .gt-label, .gt-key { display: none; } .gt-bar-item { padding: 5px 10px; } }
        @media (max-width: 520px) { .gt-url-input { width: 140px; } }
        @media (max-width: 440px) { .gt-url-wrap { display: none; } }

        /* ===== 左侧边栏 ===== */
        #__gt_leftbar { position: fixed; top: 0; left: 0; bottom: 0; width: 44px; z-index: 2147483645;
            display: flex; flex-direction: column; align-items: center; justify-content: center;
            font-family: "Microsoft YaHei","PingFang SC",sans-serif; font-size: 14px;
            color: rgba(205,214,244,0.9); pointer-events: auto; user-select: none;
            transform: translateX(0); transition: opacity 0.35s ease, transform 0.35s ease, width 0.35s ease;
            background: linear-gradient(90deg, rgba(30,30,46,0.70) 0%, rgba(30,30,46,0.40) 100%);
            backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
            border-right: 1px solid rgba(137,180,250,0.15);
            box-shadow: 2px 0 20px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.05); }
        #__gt_leftbar.gt-collapsed { transform: translateX(-100%); width: 44px; }
        #__gt_leftbar.gt-expanded { width: 80px; }
        .gt-leftbar-inner { display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 14px 0; }
        .gt-leftbar-item { display: flex; flex-direction: column; align-items: center; gap: 2px; padding: 8px 2px;
            border-radius: 10px; cursor: pointer; transition: background 0.2s, color 0.2s;
            white-space: nowrap; width: 100%; justify-content: center; }
        .gt-leftbar-item:hover { background: rgba(137,180,250,0.18); color: #89b4fa; }
        .gt-leftbar-item:active { background: rgba(166,227,161,0.3); }
        .gt-leftbar-item .gt-icon { font-size: 15px; line-height: 1; }
        .gt-leftbar-item .gt-label { font-size: 11px; }
        .gt-leftbar-item .gt-key { font-size: 9px; }
        /* 边栏收起时只显示图标 */
        #__gt_leftbar.gt-collapsed .gt-label,
        #__gt_leftbar.gt-collapsed .gt-key { display: none; }
        #__gt_leftbar.gt-collapsed .gt-leftbar-item { padding: 8px 0; justify-content: center; }
        """

    def _inject_bar(self):
        if not self.window:
            return
        if not self.config.get("show_top_bar", True):
            self._remove_bar()
            return
        # 注入频率限制：1 秒内不重复注入
        now = time.time()
        if now - self._last_bar_inject < 1.0:
            return
        self._last_bar_inject = now

        # 因为当前是由 _on_loaded 事件触发注入，说明 DOM 已绝对就绪
        # 直接检查 _window_ready 标志即可，不需要循环等待
        if not self._window_ready:
            return

        hk_cfg     = self.config.get("hotkeys", {})
        auto_hide  = self.config.get("top_bar_auto_hide", True)

        # ---- 构建顶部横条 HTML ----
        top_html = (
            '<div class="gt-url-wrap" title="输入网址按回车或点击跳转">'
            '<input class="gt-url-input" type="text" placeholder="输入网址..." />'
            '<button class="gt-url-btn">跳转</button></div>'
        )
        for act, icon, label, title in self.TOP_BAR_DEFS:
            hotkey_raw  = hk_cfg.get(act, "")
            hotkey_disp = self._format_hotkey_display(hotkey_raw)
            top_html += (
                f'<div class="gt-bar-item" data-action="{act}" title="{title}">'
                f'<span class="gt-icon">{icon}</span>'
                f'<span class="gt-label">{label}</span>'
                f'<span class="gt-key">{hotkey_disp}</span></div>'
            )

        # ---- 构建左侧边栏 HTML ----
        left_html = ""
        for act, icon, label, title in self.LEFT_BAR_DEFS:
            hotkey_raw  = hk_cfg.get(act, "")
            hotkey_disp = self._format_hotkey_display(hotkey_raw)
            extra_cls = " gt-clickthrough-active" if (act == "toggle_click_through" and self._click_through) else ""
            if act == "toggle_topmost" and self._topmost_wanted:
                extra_cls = " gt-topmost-active"
            left_html += (
                f'<div class="gt-leftbar-item{extra_cls}" data-action="{act}" title="{title}">'
                f'<span class="gt-icon">{icon}</span>'
                f'<span class="gt-label">{label}</span>'
                f'<span class="gt-key">{hotkey_disp}</span></div>'
            )

        import json as _json_mod
        css_json = _json_mod.dumps(self._bar_css())
        top_html_json = _json_mod.dumps(f'<div class="gt-bar-inner">{top_html}</div>')
        left_html_json = _json_mod.dumps(f'<div class="gt-leftbar-inner">{left_html}</div>')

        # 自动隐藏逻辑：不自动出现，只自动消失
        auto_hide_js = (
            r"""var gtHideTimer=null;
            function gtShow(){ bar.classList.remove('gt-hide'); lbar.classList.remove('gt-collapsed'); lbar.classList.add('gt-expanded'); }
            function gtHide(){ bar.classList.add('gt-hide'); lbar.classList.add('gt-collapsed'); lbar.classList.remove('gt-expanded'); }
            bar.addEventListener('mouseenter',function(){if(gtHideTimer){clearTimeout(gtHideTimer);gtHideTimer=null;}});
            bar.addEventListener('mouseleave',function(){gtHideTimer=setTimeout(gtHide,3000);});
            lbar.addEventListener('mouseenter',function(){if(gtHideTimer){clearTimeout(gtHideTimer);gtHideTimer=null;}});
            lbar.addEventListener('mouseleave',function(){gtHideTimer=setTimeout(gtHide,3000);});
            document.addEventListener('mousemove',function(e){
                if(e.clientY<=3 || e.clientX<=4){
                    gtShow();
                    if(gtHideTimer){clearTimeout(gtHideTimer);}
                    gtHideTimer=setTimeout(gtHide,3000);
                }
            });"""
            if auto_hide else ""
        )

        js = rf"""(function(){{
            function inject(){{
                if(!document.body){{setTimeout(inject,100);return;}}
                // 清理旧元素
                ['__gt_bar','__gt_leftbar','__gt_bar_style'].forEach(function(id){{
                    var el=document.getElementById(id);if(el)el.remove();
                }});
                var style=document.createElement('style');style.id='__gt_bar_style';style.textContent={css_json};
                document.head.appendChild(style);

                // 顶部横条
                var bar=document.createElement('div');bar.id='__gt_bar';
                bar.innerHTML={top_html_json};document.body.appendChild(bar);
                bar.querySelectorAll('.gt-bar-item').forEach(function(btn){{
                    btn.addEventListener('click',function(){{
                        var act=btn.dataset.action;
                        if(window.pywebview&&pywebview.api)pywebview.api.trigger_action(act);
                        btn.style.background='rgba(166,227,161,0.35)';
                        setTimeout(function(){{btn.style.background='';}},200);
                    }});
                }});
                var urlInput=bar.querySelector('.gt-url-input');
                var urlBtn=bar.querySelector('.gt-url-btn');
                if(urlInput&&urlBtn){{
                    urlBtn.addEventListener('click',function(){{
                        var url=urlInput.value.trim();
                        if(url){{
                            if(!url.match(/^https?:\/\//i))url='https://'+url;
                            if(window.pywebview&&pywebview.api)pywebview.api.navigate(url);
                        }}
                        urlBtn.style.background='rgba(166,227,161,0.35)';
                        setTimeout(function(){{urlBtn.style.background='';}},200);
                    }});
                    urlInput.addEventListener('keydown',function(e){{
                        if(e.key==='Enter'){{e.preventDefault();urlBtn.click();}}
                    }});
                }}
                bar.classList.add('gt-hide');

                // 左侧边栏
                var lbar=document.createElement('div');lbar.id='__gt_leftbar';
                lbar.innerHTML={left_html_json};document.body.appendChild(lbar);
                lbar.querySelectorAll('.gt-leftbar-item').forEach(function(btn){{
                    btn.addEventListener('click',function(){{
                        var act=btn.dataset.action;
                        if(window.pywebview&&pywebview.api)pywebview.api.trigger_action(act);
                        btn.style.background='rgba(166,227,161,0.35)';
                        setTimeout(function(){{btn.style.background='';}},200);
                    }});
                }});
                // 穿透按钮初始颜色
                var ctBtn=lbar.querySelector('.gt-leftbar-item[data-action="toggle_click_through"]');
                if(ctBtn)ctBtn.style.color='#f38ba8';
                // 置顶按钮初始颜色（绿=置顶中，红=未置顶）
                var tmBtn=lbar.querySelector('.gt-leftbar-item[data-action="toggle_topmost"]');
                if(tmBtn)tmBtn.style.color='{("#a6e3a1" if self._topmost_wanted else "#f38ba8")}';
                // 默认收起（只露细边暗示存在）
                lbar.classList.add('gt-collapsed');
                {auto_hide_js}
            }}
            inject();
        }})();"""
        try:
            self._js_bg(js)
            self._bar_visible = False
            _logd("_inject_bar JS 已投递（顶部横条+左侧边栏）")
        except Exception as e:
            _logd(f"_inject_bar error: {e}")

    def _toggle_bar(self):
        """切换横条显隐（Insert 键触发），左侧边栏同步联动。"""
        if not self.window:
            return
        self._bar_visible = not self._bar_visible
        try:
            self._js_bg(
                f"""var bar=document.getElementById('__gt_bar');
                var lbar=document.getElementById('__gt_leftbar');
                if(bar){{bar.classList.toggle('gt-hide', {str(not self._bar_visible).lower()});}}
                if(lbar){{
                    if({str(not self._bar_visible).lower()}){{
                        lbar.classList.add('gt-collapsed');
                        lbar.classList.remove('gt-expanded');
                    }}else{{
                        lbar.classList.remove('gt-collapsed');
                        lbar.classList.add('gt-expanded');
                    }}
                }}"""
            )
            _log(f"横条 {'显示' if self._bar_visible else '隐藏'}")
        except Exception as e:
            _logd(f"_toggle_bar error: {e}")

    def _remove_bar(self):
        if not self.window:
            return
        try:
            self._js_bg(
                "var b=document.getElementById('__gt_bar');if(b)b.remove();"
                "var l=document.getElementById('__gt_leftbar');if(l)l.remove();"
                "var s=document.getElementById('__gt_bar_style');if(s)s.remove();"
            )
        except Exception as e:
            _logd(f"_remove_bar error: {e}")

    # ---- 动作分发 ----

    def _window_alive(self):
        hwnd = self._get_hwnd()
        return hwnd is not None and ctypes.windll.user32.IsWindow(hwnd)

    def _dispatch(self, action):
        if self._shutting_down:
            return
        now = time.time()
        # 尝试获取 HWND（带缓存），用于判断是否可执行非 JS 操作
        hwnd = self._get_hwnd()

        # 依赖 JS 注入的操作
        if action in ("play_pause", "seek_forward", "seek_backward",
                       "speed_up", "speed_down", "speed_reset",
                       "browser_back", "toggle_top_bar"):
            if not self.window or not self._window_ready:
                with self._pending_lock:
                    self._pending_actions.append(action)
                _logd(f"热键缓存（JS 未就绪）: {action}")
                return

        # 仅依赖 HWND 的操作：有 HWND 就执行，不取 _window_ready
        elif action in ("adjust_opacity_up", "adjust_opacity_down",
                        "toggle_click_through", "toggle_visibility",
                        "toggle_topmost"):
            if not hwnd:
                with self._pending_lock:
                    self._pending_actions.append(action)
                _logd(f"热键缓存（HWND 未就绪）: {action}")
                return
            # HWND 存在 → 立即执行，不依赖窗口就绪标志

        # 快进/退：高频合并（通过 tkinter 线程调度，避免在 Timer 线程调 evaluate_js）
        if action in ("seek_forward", "seek_backward"):
            delta = 5 if action == "seek_forward" else -5
            self._seek_accum += delta
            self._seek_flush_scheduled = time.time() + 0.1
            return

        # 播放/暂停：节流 150ms
        if action == "play_pause":
            if now - self._last_action_time.get(action, 0) < 0.15:
                return
            self._js("if(v.paused)v.play();else v.pause();")
            self._osd("播放 / 暂停")
            self._last_action_time[action] = now
            return

        # 其他：节流 200ms
        if now - self._last_action_time.get(action, 0) < 0.2:
            return
        self._last_action_time[action] = now

        try:
            if action == "open_settings":
                # 重复触发保护：设置窗口已打开时直接忽略，避免连点按钮/重复热键
                # 导致队列里堆两份 open_settings，第二次在 _build_settings 尚未把
                # settings_win 赋值前被 tkinter 线程取出，从而再建一个空白窗口。
                if self.is_settings_opened:
                    _logd("设置窗口已打开，忽略重复 open_settings")
                    return
                self.is_settings_opened = True
            elif action == "close_settings":
                self.is_settings_opened = False
            elif action == "adjust_opacity_up":
                self._adj_opacity(1)
            elif action == "adjust_opacity_down":
                self._adj_opacity(-1)
            elif action == "quit":
                self._quit()
            elif action == "speed_up":
                self._speed(0.25)
            elif action == "speed_down":
                self._speed(-0.25)
            elif action == "speed_reset":
                self._js("v.playbackRate=1;")
                self._osd("倍速重置 1.0x")
            elif action == "browser_back":
                if self.window:
                    self._js_bg("history.back()")
                    self._osd("浏览器后退")
            elif action == "toggle_top_bar":
                self._toggle_bar()
            elif action == "toggle_click_through":
                self._toggle_click_through()
            elif action == "toggle_visibility":
                self._toggle_visibility()
            elif action == "toggle_topmost":
                self._toggle_topmost()
        except Exception as e:
            _log(f"_dispatch error ({action}): {e}")

    def _flush_seek(self):
        """将累计的快进/退偏移一次性应用到视频。"""
        if not self.window or self._seek_accum == 0:
            self._seek_accum = 0
            self._seek_flush_scheduled = None
            return
        offset = self._seek_accum
        self._seek_accum = 0
        self._seek_flush_scheduled = None
        js = f"""(function(){{
            var vs=document.querySelectorAll('video');if(!vs.length)return;
            var v=Array.from(vs).sort(function(a,b){{
                var ap=!a.paused,bp=!b.paused;
                if(ap&&!bp)return-1;if(!ap&&bp)return 1;
                return(b.videoWidth*b.videoHeight)-(a.videoWidth*a.videoHeight);
            }})[0];
            if(v){{v.currentTime=Math.max(0,Math.min(v.currentTime+{offset},v.duration||9999));}}
        }})();"""
        self._js_safe(js)
        _logd(f"seek 合并执行: {offset:+d}s")
        direction = "快进" if offset > 0 else "快退"
        self._osd(f"{direction} {abs(offset)}s")

    # ---- 视频控制 JS ----

    def _js(self, expr):
        if not self.window:
            return
        self._js_bg(f"""(function(){{
            var vs=document.querySelectorAll('video');if(!vs.length)return;
            var v=Array.from(vs).sort(function(a,b){{
                var ap=!a.paused,bp=!b.paused;
                if(ap&&!bp)return-1;if(!ap&&bp)return 1;
                return(b.videoWidth*b.videoHeight)-(a.videoWidth*a.videoHeight);
            }})[0];
            if(v){{{expr}}}
        }})();""")

    def _js_safe(self, js_code):
        """后台执行 JS。名字保留，语义见 _js_bg：绝不阻塞调用线程。

        以前是"起线程 + join(2s)"：虽然不会永久挂死，但仍会把 Tk 线程/热键线程
        拖住最多 2 秒（B 站页面忙的时候每次都撞满）——设置窗白屏卡死、连按热键
        像失灵就是这么来的。现在只投递、不等结果。
        """
        self._js_bg(js_code)

    def _js_bg(self, js_code):
        """后台执行 JS：不 join、绝不阻塞调用线程（调用方可能是 Tk 线程或热键线程）。

        为什么不能直接 evaluate_js：pywebview 的 JS 调用要回到主线程(WinForms)完成，
        主线程正忙（B 站页面在渲染/跑脚本）时调用方会被挂住——Tk 线程被挂住就表现为
        "设置窗口卡死/白屏、按钮全没反应"，热键线程被挂住就表现为"其他快捷键都不响应"。
        """
        if not self.window:
            return
        def _run():
            t0 = time.time()
            try:
                self.window.evaluate_js(js_code)
                dt = time.time() - t0
                if dt > 2.0:
                    _logd(f"_js_bg 慢调用（主线程忙）: {dt:.1f}s")
            except Exception as e:
                _logd(f"_js_bg error: {e}")
        try:
            threading.Thread(target=_run, daemon=True, name="JsBg").start()
        except Exception as e:
            _logd(f"_js_bg 起线程失败: {e}")

    def _speed(self, delta):
        if not self.window:
            return
        oid = "_gtosd"
        js = f"""(function(){{
            var vs=document.querySelectorAll('video');if(!vs.length)return;
            var v=Array.from(vs).sort(function(a,b){{
                var ap=!a.paused,bp=!b.paused;
                if(ap&&!bp)return-1;if(!ap&&bp)return 1;
                return(b.videoWidth*b.videoHeight)-(a.videoWidth*a.videoHeight);
            }})[0];
            if(!v)return;
            v.playbackRate=Math.max(0.25,Math.min(16,v.playbackRate+{delta}));
            var s=v.playbackRate.toFixed(2);
            var o=document.getElementById('{oid}');
            if(!o){{o=document.createElement('div');o.id='{oid}';
                Object.assign(o.style,{{position:'fixed',top:'50%',left:'50%',
                transform:'translate(-50%,-50%)',background:'rgba(20,20,30,0.92)',
                color:'#fff',padding:'10px 28px',borderRadius:'12px',
                fontSize:'20px',fontFamily:'微软雅黑,sans-serif',
                zIndex:2147483647,pointerEvents:'none',
                border:'1px solid rgba(137,180,250,0.5)',
                boxShadow:'0 4px 24px rgba(0,0,0,0.6)',
                textAlign:'center',minWidth:'120px'}});
                var fs=document.fullscreenElement||document.webkitFullscreenElement;
                (fs||document.body).appendChild(o);}}
            else{{
                // 全屏播放时 OSD 要挂在全屏元素里才看得见（同 _osd 的处理）
                var fsp=document.fullscreenElement||document.webkitFullscreenElement||document.body;
                if(o.parentNode!==fsp)fsp.appendChild(o);
            }}
            o.textContent='倍速: '+s+'x';o.style.opacity='1';
            clearTimeout(o._t);o._t=setTimeout(function(){{o.style.opacity='0';}},1000);
        }})();"""
        self._js_safe(js)

    def _osd(self, text):
        if not self.window:
            return
        oid = "_gtosd"
        esc_text = json.dumps(text)[1:-1]  # JSON 安全编码，自动转义引号/换行/反斜杠
        js = f"""(function(){{
            var o=document.getElementById('{oid}');
            if(!o){{o=document.createElement('div');o.id='{oid}';
                Object.assign(o.style,{{position:'fixed',top:'50%',left:'50%',
                transform:'translate(-50%,-50%)',background:'rgba(20,20,30,0.92)',
                color:'#fff',padding:'10px 28px',borderRadius:'12px',
                fontSize:'20px',fontFamily:'微软雅黑,sans-serif',
                zIndex:2147483647,pointerEvents:'none',
                border:'1px solid rgba(137,180,250,0.5)',
                boxShadow:'0 4px 24px rgba(0,0,0,0.6)',
                textAlign:'center',minWidth:'120px'}});
                var fs=document.fullscreenElement||document.webkitFullscreenElement;
                (fs||document.body).appendChild(o);}}
            else{{
                var fs=document.fullscreenElement||document.webkitFullscreenElement;
                var parent=fs||document.body;
                if(o.parentNode!==parent)parent.appendChild(o);
            }}
            o.textContent='{esc_text}';o.style.opacity='1';
            clearTimeout(o._t);o._t=setTimeout(function(){{o.style.opacity='0';}},1000);
        }})();"""
        self._js_safe(js)

    # ---- 窗口透明度（Windows API） ----

    @staticmethod
    def _hwnd_int(hwnd):
        """把候选句柄转成 int（pythonnet 的 native.Handle 是 System.IntPtr），失败返回 None。"""
        if not hwnd:
            return None
        try:
            return hwnd.ToInt64() if hasattr(hwnd, "ToInt64") else int(hwnd)
        except Exception:
            return None

    def _accept_hwnd(self, cand):
        """候选句柄校验：活着 + 顶层窗口 + 标题就是主窗口标题；合格返回 int 句柄。

        2026-10-18 实测踩坑：旧实现只判 `IsWindow`，于是认下了
          * 刚被结束的旧实例残留的窗口（标题同为"跟跑助手"，`IsWindow` 当时还是 True，
            几百毫秒后就被销毁）——日志 `窗口 HWND 已获取: 0x…` 记的就是它，
            置顶验证拿这个死句柄去读 `WS_EX_TOPMOST` 永远读不到，反复误报"置顶最终未生效"；
          * pythonnet 的 `IntPtr`（`isinstance(hwnd, int)` 判不出来，被整个跳过）；
          * pywebview 另一个"空标题、不可见"的 WindowsForms 窗口（`native.Handle` 在
            窗口重建后会指向它）——拿它当主窗口，透明度/穿透/几何/置顶全会打空。

        注意**不要求可见**：Ctrl+H 是故意把主窗口藏起来的，藏起来以后仍然要能
        找到它才能再显示回来（加过可见性校验，结果 Ctrl+H 之后所有 HWND 操作都摸不到窗口）。
        """
        hwnd = self._hwnd_int(cand)
        if not hwnd:
            return None
        user32 = ctypes.windll.user32
        # GetAncestor 默认返回 c_int 会把 64 位句柄截断，显式声明
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        if not user32.IsWindow(hwnd):
            return None
        # 顶层窗口：根窗口就是它自己（排除 WebView2/控件之类的子窗口）
        root = user32.GetAncestor(ctypes.c_void_p(hwnd), 2)  # GA_ROOT
        if (int(root) if root else 0) != hwnd:
            return None
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        if title.value != self.MAIN_TITLE:
            return None
        return hwnd

    def _hwnd_desc(self, hwnd):
        """给日志用：句柄的类名/标题（排错时一眼看出拿错窗口）。"""
        try:
            h = self._hwnd_int(hwnd)
            cls = ctypes.create_unicode_buffer(128)
            title = ctypes.create_unicode_buffer(128)
            ctypes.windll.user32.GetClassNameW(h, cls, 128)
            ctypes.windll.user32.GetWindowTextW(h, title, 128)
            vis = bool(ctypes.windll.user32.IsWindowVisible(h))
            return f"class={cls.value!r} title={title.value!r} visible={vis}"
        except Exception as e:
            return f"<{e}>"

    def _get_hwnd(self):
        """获取 pywebview 窗口的 HWND（带缓存，多方式兜底）。

        每个候选都要过 `_accept_hwnd`（活着 + 可见 + 顶层），不合格就继续兜底，
        免得把几何/透明度/穿透/置顶打到错窗口或死句柄上。
        """
        cached = self._accept_hwnd(self._hwnd)
        if cached:
            return cached
        if not self.window:
            return None
        # 方式1：FindWindowW 按标题精确查找。
        # 2026-10-18 起把它提到首位：native.Handle 在启动瞬间指向的窗口会被 pywebview
        # 重建一次（句柄换了、旧句柄很快失效），而按标题找到的始终是那扇真正可见的
        # WindowsForms 窗口（多次实测：它是唯一的、可见的、顶层同标题窗口）。
        try:
            u = ctypes.windll.user32
            u.FindWindowW.restype = ctypes.c_void_p   # 默认 c_int 会截断 64 位句柄
            u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            hwnd = self._accept_hwnd(u.FindWindowW(None, self.MAIN_TITLE))
            if hwnd:
                if hwnd != self._hwnd:
                    _logd(f"HWND 取到(FindWindowW): 0x{hwnd:X} {self._hwnd_desc(hwnd)}")
                self._hwnd = hwnd
                return hwnd
        except Exception:
            pass
        # 方式2：pywebview 5.3+ native.Handle（pythonnet 返回 IntPtr，_accept_hwnd 里转 int）
        try:
            native = self.window.native
            if native:
                for hattr in ("Handle", "handle", "hwnd", "native"):
                    cand = getattr(native, hattr, None)
                    hwnd = self._accept_hwnd(cand)
                    if hwnd:
                        if hwnd != self._hwnd:
                            _logd(f"HWND 取到({hattr}): 0x{hwnd:X} {self._hwnd_desc(hwnd)}")
                        self._hwnd = hwnd
                        return hwnd
                    elif cand:
                        _logd(f"HWND 候选不合格({hattr}): {self._hwnd_desc(cand)}")
        except Exception as e:
            _logd(f"HWND 方式2 异常: {e}")
        # 方式3：pywebview 内部属性（旧版本）
        for attr in ("_gui", "gui", "_window"):
            obj = getattr(self.window, attr, None)
            if obj:
                for hattr in ("hwnd", "handle", "native"):
                    hwnd = self._accept_hwnd(getattr(obj, hattr, None))
                    if hwnd:
                        if hwnd != self._hwnd:
                            _logd(f"HWND 取到({attr}.{hattr}): 0x{hwnd:X} {self._hwnd_desc(hwnd)}")
                        self._hwnd = hwnd
                        return hwnd
        # 方式4：EnumWindows 枚举所有窗口模糊匹配。
        # 注意必须排除自身辅助窗口："跟跑助手 · 设置" / "跟跑助手 - 等待中"
        # / "跟跑助手 - 无响应" 都含"跟跑助手"，一旦被认成主窗口，
        # 透明度、鼠标穿透、窗口几何都会打到错误的窗口上。
        # 多个候选时取面积最大的（主窗口），避免 result[0] 的随机性。
        result = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM
        )
        def cb(hwnd, _):
            buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            if "跟跑助手" in title and not any(m in title for m in _AUX_WINDOW_TITLE_MARKS):
                rect = self._get_window_rect(hwnd)
                area = (rect[2] * rect[3]) if rect else 0
                result.append((area, hwnd))
            return True
        ctypes.windll.user32.EnumWindows(EnumWindowsProc(cb), 0)
        if result:
            result.sort(reverse=True)
            self._hwnd = result[0][1]
            return self._hwnd
        return None

    def _get_window_placement(self):
        """读取窗口普通位置、大小和最大化状态，用于下次启动恢复。"""
        hwnd = self._get_hwnd()
        if not hwnd:
            return None

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long),
            ]

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint), ("flags", ctypes.c_uint),
                ("showCmd", ctypes.c_uint), ("ptMinPosition", POINT),
                ("ptMaxPosition", POINT), ("rcNormalPosition", RECT),
            ]

        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            return None
        rect = placement.rcNormalPosition
        width = max(400, rect.right - rect.left)
        height = max(300, rect.bottom - rect.top)
        return {
            "x": int(rect.left), "y": int(rect.top),
            "width": int(width), "height": int(height),
            "maximized": placement.showCmd == 3,
        }

    def _save_window_state(self):
        state = self._get_window_placement()
        if not state:
            return
        self.config["window_state"] = state
        self.config["width"] = state["width"]
        self.config["height"] = state["height"]
        self._write_config(self.config)
        _logd(f"窗口状态已保存: {state}")

    def _get_window_rect(self, hwnd):
        """返回窗口当前 (x, y, width, height)，失败返回 None。"""
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long),
            ]
        rect = RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return (int(rect.left), int(rect.top),
                int(rect.right - rect.left), int(rect.bottom - rect.top))

    def _restore_window_state(self):
        """应用窗口几何，并保证 WebView2 收到一次真实的尺寸变化。

        为什么"没有保存状态也要动一次窗口"：WebView2 的渲染表面是跟随窗口
        尺寸建立的，若窗口显示后从未收到过尺寸变化，表面会停在创建时的旧
        尺寸，整窗只剩默认底色（白屏），而页面其实已加载、JS 与热键都正常，
        表现出来就是"白屏卡死"。window_state 为空（首次启动、配置被重置）
        恰好会跳过这一步，所以首次打开最容易白屏。因此这里不再提前 return：
        没有保存状态就沿用当前位置与配置尺寸，尺寸确实没变时额外做一次
        2px 抖动，强制 WebView2 重建渲染表面。
        """
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        state = self.config.get("window_state")
        try:
            cur = self._get_window_rect(hwnd)
            if isinstance(state, dict):
                x = int(state.get("x", cur[0] if cur else 100))
                y = int(state.get("y", cur[1] if cur else 100))
                width = max(400, int(state.get("width", self.config.get("width", 1280))))
                height = max(300, int(state.get("height", self.config.get("height", 720))))
                maximized = bool(state.get("maximized"))
            else:
                # 首次启动：保持当前位置，套用配置里的默认尺寸
                x, y = (cur[0], cur[1]) if cur else (100, 100)
                width = max(400, int(self.config.get("width", DEFAULT_CONFIG["width"])))
                height = max(300, int(self.config.get("height", DEFAULT_CONFIG["height"])))
                maximized = False
                _logd("无窗口状态（首次启动），按默认尺寸应用几何")
            if self._lock_ratio and not maximized:
                width, height = self._ratio_size(width, height)
            ctypes.windll.user32.MoveWindow(hwnd, x, y, width, height, True)
            if cur and (width, height) == (cur[2], cur[3]):
                # 尺寸没变时 WebView2 不会重建渲染表面，抖动 2px 强制刷新
                ctypes.windll.user32.MoveWindow(hwnd, x, y, width, height + 2, True)
                ctypes.windll.user32.MoveWindow(hwnd, x, y, width, height, True)
                _logd("窗口尺寸未变化，已做 2px 抖动以强制刷新 WebView2 表面")
            if maximized:
                ctypes.windll.user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            _logd(f"窗口几何已应用: x={x} y={y} {width}x{height}"
                  + (f"（按16:9修正）" if self._lock_ratio and not maximized else ""))
        except Exception as e:
            _logd(f"_restore_window_state error: {e}")

    # ---- 16:9 比例锁定（resized 事件校正法，不碰 Win32 WndProc） ----

    def _ratio_size(self, w, h):
        """把窗口尺寸修正为 16:9（以宽为基准），最小不低于 533x300。

        533x300 是 16:9 且满足原窗口 400x300 下限的最小尺寸。
        """
        MINW, MINH = 533, 300
        RATIO = 16.0 / 9.0
        w = max(int(w), MINW)
        nh = int(round(w / RATIO))
        if nh < MINH:
            nh = MINH
            w = int(round(nh * RATIO))
        return w, nh

    def _on_window_resized(self, width, height):
        """窗口尺寸变化后，防抖 300ms 再按 16:9 校正（安全方案）。

        不实时校正（resize 会再触发 resized 形成高频振荡），而是：
        每次 resized 记录最新尺寸并重置定时器 → 用户停止拖动 300ms 后
        校正一次，实现"松手吸附 16:9"。全程用 Win32 MoveWindow（线程安全），
        完全不碰 WndProc 消息链，WebView2 渲染不受影响。
        """
        if not self._lock_ratio or not self.window:
            return
        self._pending_size = (int(width), int(height))
        if self._fix_timer:
            try:
                self._fix_timer.cancel()
            except Exception:
                pass
        self._fix_timer = threading.Timer(0.3, self._do_fix_ratio)
        self._fix_timer.daemon = True
        self._fix_timer.start()

    def _do_fix_ratio(self):
        """防抖到期后执行校正。Timer 线程调用，只用 Win32 API（线程安全）。"""
        if not self._lock_ratio or not self.window:
            return
        try:
            w, h = self._pending_size or (0, 0)
            expected_h = int(round(w * 9 / 16))
            if abs(h - expected_h) <= 3 or expected_h < 300:
                return  # 已在 16:9 容差内
            hwnd = self._get_hwnd()
            if not hwnd:
                return
            if ctypes.windll.user32.IsZoomed(hwnd):
                return  # 最大化不校正
            class _R(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
            rect = _R()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return
            ctypes.windll.user32.MoveWindow(
                hwnd, rect.left, rect.top, w, expected_h, True
            )
            _log(f"16:9 校正(松手吸附): {w}x{h} -> {w}x{expected_h}")
        except Exception as e:
            _logd(f"_do_fix_ratio error: {e}")

    def _fit_ratio_now(self):
        """把当前窗口立即调整为 16:9（保留左上角位置；最大化时不处理）。"""
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        class _R(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
        rect = _R()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        if user32.IsZoomed(hwnd):
            return  # 最大化状态不调整
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        nw, nh = self._ratio_size(w, h)
        if (nw, nh) != (w, h):
            user32.MoveWindow(hwnd, rect.left, rect.top, nw, nh, True)
            _log(f"已按 16:9 调整当前窗口: {w}x{h} -> {nw}x{nh}")

    def _set_window_alpha(self, ratio):
        """设置窗口整体透明度 0.0~1.0（SetLayeredWindowAttributes）。"""
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        ex_style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not (ex_style & WS_EX_LAYERED):
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED
            )
        alpha = max(0, min(255, int(ratio * 255)))
        ctypes.windll.user32.SetLayeredWindowAttributes(hwnd, 0, alpha, 2)

    def _set_click_through(self, enabled):
        """设置窗口穿透。WS_EX_TRANSPARENT 需要有 WS_EX_LAYERED 配
        合才能在焦点状态下生效，否则点击会被窗口吞掉。"""
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        ex_style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enabled:
            ex_style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
        else:
            ex_style &= ~WS_EX_TRANSPARENT
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
        ctypes.windll.user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0,
            0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED
        )

    def _toggle_click_through(self):
        """切换鼠标穿透状态。"""
        self._click_through = not self._click_through
        self._set_click_through(self._click_through)
        status = "开启" if self._click_through else "关闭"
        self._osd(f"鼠标穿透：{status}")
        _log(f"鼠标穿透 {status}")
        # 开启穿透时把焦点推回桌面，让透传立即生效
        if self._click_through:
            # 用多种方式强制失焦
            ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)
            ctypes.windll.user32.SetForegroundWindow(
                ctypes.windll.user32.GetDesktopWindow()
            )
            hwnd = self._get_hwnd()
            if hwnd:
                ctypes.windll.user32.SendMessageW(hwnd, 0x0008, 0, 0)  # WM_KILLFOCUS
        self._update_clickthrough_ui()

    # ---- 一键隐藏 / 显示窗口（同一个热键来回切） ----

    def _toggle_visibility(self):
        """隐藏整个窗口，再按一次原样回来。

        只用 Win32（不经过 pywebview），所以任何线程都能调；隐藏期间
        热键照常工作（RegisterHotKey 是系统级，与窗口可见性无关）。

        隐藏前先存一次窗口状态：万一隐藏期间被强杀，位置也不会丢。
        显示时用 SW_SHOWNOACTIVATE 不抢焦点（游戏在前台时不想被拽出去），
        并重新压一次置顶；长时间隐藏后 WebView2 可能不再重画，故抖动
        2px 强制刷新渲染表面（同 V1.0.6 白屏修复手法）。
        """
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        SW_HIDE, SW_SHOWNOACTIVATE, SW_RESTORE = 0, 4, 9
        try:
            # 最小化的窗口 IsWindowVisible 也是 True，那种情况要"恢复"而不是"隐藏"，
            # 否则按 Ctrl+H 会把最小化窗口再藏起来，看起来像热键失灵。
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                self._save_window_state()
                user32.ShowWindow(hwnd, SW_HIDE)
                self._window_hidden = True
                self._hidden_at = time.time()
                _log("窗口已隐藏（Ctrl+H 再来一次可恢复）")
            else:
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_RESTORE)
                else:
                    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                # 显示后重新压一次置顶：必须走 UI 线程改 Form.TopMost——纯 Win32 的
                # SetWindowPos(HWND_TOPMOST) 在 WinForms 下会被按 TopMost 状态回写（实测无效）。
                if self._topmost_wanted:
                    self._apply_topmost_async(True, source="隐藏后恢复")
                hidden_for = time.time() - self._hidden_at if self._window_hidden else 0.0
                self._window_hidden = False
                _log(f"窗口已显示（已隐藏 {hidden_for:.1f}s）")
                if hidden_for > 3 and not user32.IsZoomed(hwnd):
                    rect = self._get_window_rect(hwnd)
                    if rect:
                        x, y, w, h = rect
                        user32.MoveWindow(hwnd, x, y, w, h + 2, True)
                        user32.MoveWindow(hwnd, x, y, w, h, True)
                        _logd("显示后抖动 2px 以强制刷新 WebView2 表面")
        except Exception as e:
            _log(f"_toggle_visibility error: {e}")

    def _update_clickthrough_ui(self):
        """同步左侧边栏穿透按钮的颜色状态（后台执行，不阻塞热键 / Tk 线程）。"""
        if not self.window:
            return
        color = "#a6e3a1" if self._click_through else "#f38ba8"  # 绿=穿透，红=关闭
        self._js_bg(f"""(function(){{
            var items=document.querySelectorAll('.gt-leftbar-item[data-action=\"toggle_click_through\"]');
            items.forEach(function(btn){{
                btn.style.color='{color}';
                if({str(self._click_through).lower()}){{
                    btn.classList.add('gt-clickthrough-active');
                }}else{{
                    btn.classList.remove('gt-clickthrough-active');
                }}
            }});
        }})();""")

    def _adj_opacity(self, direction):
        if not self.window:
            return
        self.opacity_index = (self.opacity_index + direction) % len(self.opacity_levels)
        self.current_opacity = self.opacity_levels[self.opacity_index]
        self._set_window_alpha(self.current_opacity)
        pct = int(self.current_opacity * 100)
        self._osd(f"透明度：{pct}%")

    def _navigate(self, url):
        if not self.window:
            return
        try:
            self.window.load_url(url)
            _log(f"跳转: {url}")
        except Exception as e:
            _logd(f"_navigate error: {e}")

    def _quit(self):
        self._shutting_down = True
        self._seek_accum = 0
        self._seek_flush_scheduled = None
        global _hotkey_manager
        if _hotkey_manager:
            try:
                _hotkey_manager.stop()
            except Exception:
                pass
        if self.window:
            try:
                self._save_window_state()
                self.window.destroy()
            except Exception:
                pass

    def _on_closing(self):
        self._save_window_state()

    def _inject_js(self, *args):
        if not self.window:
            return
        self._js_bg("""(function(){
            if(window.__gt_injected)return;
            window.__gt_injected=true;
            document.addEventListener('click',function(e){
                var a=e.target.closest('a');
                if(a&&a.href&&!a.href.startsWith('#')&&!a.href.startsWith('mailto:')){
                    e.preventDefault();window.location.href=a.href;
                }},true);
            window.open=function(u){if(u){window.location.href=u;return null;}return null;};
            // ===== 默认倍速：只在"新视频开始加载"时归一到 1.0x =====
            // 不能用 MutationObserver / setInterval 反复扫描重置：B 站等站点每秒
            // 都在改 DOM，那样会在用户按下倍速热键后不到一秒把 playbackRate 抹回
            // 1.0，表现出来就是"倍速热键没反应、永远只有 1.0x"。
            // 这里只认"换了一段媒体"的信号（loadstart / loadedmetadata），
            // 用户手动调出来的倍速不会再被覆盖。
            function resetVideoSpeed(e){
                var v=e.target;
                if(v&&v.tagName==='VIDEO')v.playbackRate=1.0;
            }
            document.addEventListener('loadstart',resetVideoSpeed,true);
            document.addEventListener('loadedmetadata',resetVideoSpeed,true);
        })();""")
        _logd("_inject_js 已投递（默认倍速仅在新视频加载时归一）")

    def _on_new_window(self, url):
        _log(f"new_window 拦截: {url}")
        try:
            self.window.load_url(url)
        except Exception:
            pass
        return False

    # ---- 强制置顶（Ctrl+P 切换；侧栏 📌 按钮 / 设置勾选同一状态） ----

    def _set_topmost_now(self, on):
        """把置顶/取消置顶投递到 **WinForms UI 线程**执行（`Control.Invoke`）。

        为什么只能这么做（2026-10-18 探针 1~9 + 用户两次"未响应"现场）：
          * 纯 Win32 `SetWindowPos` 自己升/降：都被 WinForms 按自己的 TopMost 状态回写掉
            （托管态=False 时升不上去，托管态=True 时降不下来）；
          * 从**任何非 UI 线程**（热键线程/Tk 线程/JS 桥的 `_call` 线程/我起的 TopMost 线程）
            写 `Form.TopMost` / `window.on_top`：跨线程改 .NET 属性，页面加载时
            消息循环死锁 → 窗口"未响应"（V1.0.7 踩过，这次又踩了一遍）；
          * 经页面 JS 桥也不行：pywebview 的桥回调跑在它自己的 `_call` 线程上，
            **不是** UI 线程（实测 ident 与主线程不同）；
          * 所以只有 `Control.Invoke(Action)` 这一条：委托在独立模块 `topmost_ui` 里
            （放 `__main__` 会让打包版关窗退不出去），执行时确实在 UI 线程上。
        配方（探针 6/8）：单发一次只改样式位、窗口不进置顶带，要走一次真实翻转
        `True` →0.3s→ `False` →0.3s→ `True`；关掉则 `False` 一步。
        """
        if not self.window:
            return False
        try:
            import topmost_ui
            native = self.window.native
        except Exception as e:
            _logd(f"置顶跳过（拿不到窗口对象/模块）: {e}")
            return False
        seq = ((True, 0.3), (False, 0.3), (True, 0.0)) if on else ((False, 0.0),)
        for value, gap in seq:
            try:
                topmost_ui.set_topmost(native, value)
            except Exception as e:
                _logd(f"置顶投递失败({value}): {e}")
                return False
            if gap:
                time.sleep(gap)
        return True

    @staticmethod
    def _in_topmost_band(hwnd):
        """窗口是否真的落在"置顶带"里（只看样式位会漏掉"位设上了但没被抬升"的假置顶）。

        判据：按 z 序枚举可见顶层窗口，找到第一个"非置顶"窗口 W（=普通带的最前面）；
        本窗口排在 W 前面才算在置顶带里。
        """
        WS_EX_TOPMOST = 0x8
        hwnd = BrowserApp._hwnd_int(hwnd)  # 兼容 pythonnet IntPtr
        seen = []
        user32 = ctypes.windll.user32
        EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool,
                                      ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def cb(h, _):
            if user32.IsWindowVisible(h):
                seen.append((h, bool(user32.GetWindowLongW(h, -20) & WS_EX_TOPMOST)))
            return True
        user32.EnumWindows(EnumProc(cb), 0)
        for h, tm in seen:
            if h == hwnd:
                return True
            if not tm:
                return False
        return False

    def _verify_topmost(self, hwnd, want, tries=8, gap=0.2):
        """确认置顶状态：开=样式位 + 真的在置顶带；关=样式位已清。"""
        WS_EX_TOPMOST = 0x8
        for _ in range(max(1, tries)):
            ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
            has_bit = bool(ex & WS_EX_TOPMOST)
            if want and has_bit:
                if not ctypes.windll.user32.IsWindowVisible(hwnd):
                    return True   # 被 Ctrl+H 藏着的窗口不在任何 z 序带里，只认样式位
                if self._in_topmost_band(hwnd):
                    return True
            if (not want) and not has_bit:
                return True
            time.sleep(gap)
        return False

    def _apply_topmost_async(self, on=True, source=""):
        """把置顶设置丢到后台线程执行——绝不阻塞热键线程 / Tk 线程 / 事件回调。

        真正动手的是 `_set_topmost_now`（Control.Invoke 投递到 WinForms UI 线程改 `Form.TopMost`）。
        这里负责：先快速核一下现状（已经是想要的状态就什么都不做，避免每次页面加载都折腾），
        需要改才投递 → 读回「样式位 + 置顶带」验证 → 失败隔 3 秒重试几次。
        """
        if not self.window:
            return
        tag = f"（{source}）" if source else ""

        def _work():
            hwnd = self._get_hwnd()
            if not hwnd:
                _logd(f"置顶跳过：拿不到 HWND{tag}")
                return
            if self._verify_topmost(hwnd, on, tries=1):
                _logd(f"置顶状态已经是{'开' if on else '关'}{tag}，无需操作")
                return
            self._set_topmost_now(on)
            if self._verify_topmost(hwnd, on):
                _log(f"置顶{'已生效' if on else '已取消'}{tag}")
                return
            for i in range(3):
                time.sleep(3)
                self._set_topmost_now(on)
                if self._verify_topmost(hwnd, on):
                    _log(f"置顶{'已生效' if on else '已取消'}{tag}（重试 {i + 1} 次后成功）")
                    return
            _log(f"警告：置顶{'设置' if on else '取消'}最终未生效{tag}——"
                 f"hwnd=0x{hwnd:X} {self._hwnd_desc(hwnd)} "
                 f"位={bool(ctypes.windll.user32.GetWindowLongW(hwnd, -20) & 0x8)} "
                 f"在置顶带={self._in_topmost_band(hwnd)}；窗口能正常用但不在最上层"
                 "（如果前台有独占全屏程序，切回桌面后可再按一次 Ctrl+P）")

        try:
            threading.Thread(target=_work, daemon=True, name="TopMost").start()
        except Exception as e:
            _logd(f"启动置顶线程失败: {e}")

    def _toggle_topmost(self):
        """切换"强制置顶"：让窗口始终压在最上层。"""
        self._topmost_wanted = not self._topmost_wanted
        self.config["topmost"] = self._topmost_wanted
        self._write_config(self.config)
        status = "开启" if self._topmost_wanted else "关闭"
        _log(f"强制置顶 {status}")
        if self._window_ready:
            self._osd(f"强制置顶：{status}")
        self._apply_topmost_async(self._topmost_wanted, source="热键切换")
        self._update_topmost_ui()

    def _update_topmost_ui(self):
        """同步左侧边栏置顶按钮的颜色状态（后台执行，不阻塞任何线程）。"""
        if not self.window:
            return
        color = "#a6e3a1" if self._topmost_wanted else "#f38ba8"  # 绿=置顶中，红=未置顶
        self._js_bg(f"""(function(){{
            var items=document.querySelectorAll('.gt-leftbar-item[data-action="toggle_topmost"]');
            items.forEach(function(btn){{
                btn.style.color='{color}';
                if({str(self._topmost_wanted).lower()}){{
                    btn.classList.add('gt-topmost-active');
                }}else{{
                    btn.classList.remove('gt-topmost-active');
                }}
            }});
        }})();""")

    def _on_loaded(self):
        """页面加载完成后重新注入横条。"""
        # 页面加载完成 → 控制器已建好，这时才是安全的置顶时机（也规避 WebView2 issue #486）。
        # 只起后台线程：回调里绝不做 sleep、也不直接碰 .NET 属性（会把消息循环卡死）；
        # 需要改 Form.TopMost 时统一交给 _set_topmost_now（后台线程里发 Invoke，不阻塞任何人；
        # 委托实现在独立模块 topmost_ui 里——放 __main__ 会让打包版关窗退不出去）。
        if self._topmost_wanted:
            self._apply_topmost_async(True, source="页面加载完成")
        # 页面真加载出来了 → 清掉"刚重启过"标记，之后若再黑窗还能自动重启
        try:
            if _RESTART_MARKER.exists():
                _RESTART_MARKER.unlink()
                _logd("已清除自动重启标记（页面加载成功）")
        except Exception:
            pass
        if hasattr(self, '_page_timer') and self._page_timer:
            self._page_timer.cancel()
            self._page_timer = None

        # 此时页面已经是主页，直接注入即可
        self._inject_js()
        self._inject_bar()
        _logd("页面加载完成，横条已重新注入")

    def start(self):
        data_dir = self.get_data_dir()
        if not os.path.exists(data_dir):
            os.makedirs(data_dir)
        # 注：WEBVIEW2_USER_DATA_FOLDER 已在模块顶部（import webview 之前）
        # 统一指向 %LOCALAPPDATA%\GenPaoBrowser_Data，这里不再覆盖；
        # 也不再加 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS 强制 GPU 加速
        # （部分显卡驱动下会导致 exe 内 WebView2 渲染挂起 → 黑屏）。
        _log(f"WebView2 数据目录: {os.environ.get('WEBVIEW2_USER_DATA_FOLDER')}")
        _log(f"配置文件: {self.CONFIG_FILE}")
        if _PYI_LEFTOVER:
            _logd(f"已清除 PyInstaller 继承的解压目录变量 {_PYI_LEFTOVER}（保证重启的实例自己重新解压）")

        # 解压包自检：单文件 exe 的解压目录被杀软扫描打断时会出现缺文件，
        # 表现为 .NET 运行时/WebView2 起不来（黑窗或"启动失败"弹窗）。
        # 缺文件就先走自愈重试（重试会重新解压一份干净的）。
        _missing = _check_runtime_files()
        if _missing:
            _log(f"启动包解压不完整，缺少: {', '.join(_missing)}")
            if _try_self_heal("启动包解压不完整"):
                time.sleep(0.5)
                os._exit(0)

        js_api = JsApi()
        try:
            # 直接获取主页 URL
            _homepage = self.config.get("homepage", DEFAULT_CONFIG["homepage"])

            # 默认窗口尺寸：无保存状态且锁定比例时，按 16:9 兜底
            _init_w = int(self.config.get("width", DEFAULT_CONFIG["width"]))
            _init_h = int(self.config.get("height", DEFAULT_CONFIG["height"]))
            if self._lock_ratio and not self.config.get("window_state"):
                _init_w, _init_h = self._ratio_size(_init_w, _init_h)

            # 全屏游戏/独占全屏状态下建 WebView2 会失败 → 先等桌面恢复（见 _wait_for_normal_desktop）
            _wait_for_normal_desktop()

            # 置顶时机：**建窗时**就按当前开关设置（见下面 _on_top_now）。
            # 历史教训：以前默认 deferred（建普通窗口，加载后再改 TopMost）——
            #   * 纯 Win32 SetWindowPos 会被 WinForms 按自己的状态回写，等于没设；
            #   * 从后台线程写 window.on_top / Form.TopMost 会让消息循环死锁（"未响应"）。
            # 建窗时设置是唯一既不碰跨线程 .NET、又不依赖运行时改属性的路子。
            # 建窗就按当前开关设置 TopMost：这是唯一不碰跨线程 .NET 的置顶方式，
            # 也是"以前一直能用"的那种行为（旧 deferred 模式靠加载后再改属性，
            # 那条路要么被 WinForms 回写、要么把消息循环卡死）。
            # 注意 webview2 issue #486（TopMost + 管理员权限 → 黑窗）只在这个组合下出现，
            # V1.0.7 起程序已不再自行提权重启，普通权限/管理员手动运行都正常。
            _on_top_now = bool(self._topmost_wanted)
            self.window = pywebview.create_window(
                "跟跑助手",
                url=_homepage,              # 直接传入目标网址
                background_color='#1e1e2e', # 设置深色背景，防止白屏闪烁
                width=_init_w,
                height=_init_h,
                min_size=(400, 300),
                on_top=_on_top_now,         # 建窗即按"强制置顶"开关设置（这是唯一不碰跨线程 .NET 的置顶方式）
                js_api=js_api,
            )
            _log(f"强制置顶={'开' if _on_top_now else '关'}（建窗时设置 TopMost）")
        except Exception as e:
            _log(f"创建 WebView2 窗口失败: {e}")
            _messagebox_w("启动失败",
                f"无法创建 WebView2 窗口。\n请确保已安装 WebView2 Runtime。\n\n错误: {e}",
                MB_OK | MB_ICONERROR | MB_TOPMOST)
            sys.exit(1)
        try:
            self.window.events.new_window += self._on_new_window
        except AttributeError:
            _log("当前 pywebview 版本不支持 new_window 事件")
        self.window.events.loaded += self._on_loaded
        try:
            # 16:9 锁比：监听窗口尺寸变化后校正（安全方案，不碰 WndProc）
            self.window.events.resized += self._on_window_resized
        except AttributeError:
            _log("当前 pywebview 版本不支持 resized 事件，16:9 拖动锁比不可用")
        try:
            self.window.events.closing += self._on_closing
        except AttributeError:
            _log("当前 pywebview 版本不支持 closing 事件")

        # 绑定 shown 事件：强制任务栏显示图标
        def _on_shown():
            """窗口显示后，强制在任务栏显示图标（解决无边框窗口不显示任务栏的问题）"""
            _log("窗口 shown 事件触发，尝试强制任务栏显示")
            try:
                hwnd = self._get_hwnd()
                if hwnd:
                    user32 = ctypes.windll.user32
                    GWL_EXSTYLE = -20
                    WS_EX_APPWINDOW = 0x00040000
                    WS_EX_TOOLWINDOW = 0x00000080

                    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                    # 移除 ToolWindow，添加 AppWindow
                    style = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
                    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

                    # 修改扩展样式后，必须调用 SetWindowPos 触发重绘（FRAMECHANGED），否则WebView2必定白屏或假死
                    user32.SetWindowPos(
                        hwnd, 0, 0, 0, 0, 0,
                        0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED
                    )
                    _log("已强制添加 WS_EX_APPWINDOW 样式并刷新帧，任务栏应显示图标")
            except Exception as e:
                _logd(f"强制任务栏显示失败: {e}")

        try:
            self.window.events.shown += _on_shown
        except AttributeError:
            _log("当前 pywebview 版本不支持 shown 事件")

        _start_timeout = [None]  # 闭包可写引用

        def _on_start_timeout():
            """pywebview.start 超过 20 秒仍未调用 on_start → 白屏超时保护"""
            _log("启动超时：WebView2 窗口初始化超过 20 秒")
            _messagebox_w("启动超时",
                "跟跑助手启动时间过长。\n\n"
                "可能原因：\n"
                "1. WebView2 Runtime 未安装或损坏\n"
                "2. 网络连接问题\n"
                "3. 系统资源不足\n\n"
                "请检查后重试。",
                MB_OK | MB_ICONWARNING | MB_TOPMOST)
            os._exit(1)

        def on_start():
            # 取消启动超时定时器
            if _start_timeout[0]:
                _start_timeout[0].cancel()
                _start_timeout[0] = None

            _log("on_start 回调已触发")

            # 等待 HWND 出现（最多 2 秒）
            hwnd = None
            for attempt in range(20):  # 20 * 100ms = 2s
                hwnd = self._get_hwnd()
                if hwnd:
                    _log(f"窗口 HWND 已获取: 0x{hwnd:X}（尝试 {attempt+1} 次）")
                    break
                time.sleep(0.1)

            if not hwnd:
                _log("警告：获取 HWND 失败，但继续运行（依赖 loaded 事件）")

            # 标记窗口就绪（非 JS 操作可用）
            self._window_ready = True
            _log("窗口已就绪 (_window_ready = True)")

            # 恢复窗口状态（锁定比例开启时按 16:9 修正尺寸）
            self._restore_window_state()

            # 置顶已经在建窗时设置好了（on_top=_on_top_now）。运行中改置顶（Ctrl+P）
            # 由 _set_topmost_now → Control.Invoke 投递到 UI 线程改属性（见该函数注释）。

            # 重放缓存中的非 JS 操作（穿透/透明度）
            with self._pending_lock:
                pending = self._pending_actions[:]
                self._pending_actions.clear()
            for action in pending:
                if action in ("adjust_opacity_up", "adjust_opacity_down",
                              "toggle_click_through", "toggle_topmost"):
                    _log(f"重放（HWND 就绪）: {action}")
                    self._dispatch(action)

            # 跳转已移至 _on_loaded，等待深色加载页完全渲染后再跳转
            _log("on_start 完成（跳转已移至 _on_loaded）")

        # 启动超时保护：20 秒后如果 on_start 还没被调用则提示并退出
        _start_timeout[0] = threading.Timer(20.0, _on_start_timeout)
        _start_timeout[0].daemon = True
        _start_timeout[0].start()

        _log("=" * 40)
        _log(f"启动 | 热键：{self.config.get('hotkeys')}")
        try:
            # private_mode=False + storage_path：修复打包后关闭崩溃（pywebview 5.4 的
            # clear_user_data 在 private_mode=True 时访问已释放的 CoreWebView2 崩溃），
            # 同时让 cookies/登录状态持久化、数据目录固定在项目 data。
            pywebview.start(
                on_start,
                private_mode=False,
                storage_path=_WB2_DATA_DIR,
                # 窗口图标：不传的话源码模式会显示 pythonw.exe 的 Python 图标
                icon=_icon_file(),
            )
        except Exception as e:
            # 取消超时定时器（如果有的话）
            if _start_timeout[0]:
                _start_timeout[0].cancel()
            _log(f"WebView2 启动失败: {e}")
            # .NET 运行时建不起来 / WebView2 起不来，都先走自愈重试，
            # 别直接甩一个"请确保已安装 WebView2 Runtime"的框给用户
            if _try_self_heal(f"WebView2 启动失败（{e}）"):
                time.sleep(0.5)
                os._exit(0)
            _messagebox_w("启动失败",
                f"WebView2 启动时发生错误。\n请确保已安装 WebView2 Runtime。\n\n错误: {e}",
                MB_OK | MB_ICONERROR | MB_TOPMOST)
            sys.exit(1)


# ====================== JS API（暴露给网页） ======================

class JsApi:
    def open_settings(self):
        _action_queue.put("open_settings")

    def quit_app(self):
        _action_queue.put("quit")

    def trigger_action(self, action_name):
        if _action_queue.qsize() > 50:
            return
        if action_name == "show_settings":
            action_name = "open_settings"
        _action_queue.put(action_name)

    def navigate(self, url):
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            _log(f"navigate 拒绝非 HTTP URL: {url!r}")
            return
        _action_queue.put(("navigate", url))


# ====================== Tkinter 子线程 ======================


def tkinter_thread(app):
    # 初始化 COM 为 STA，与 WebView2 的 COM 线程模型兼容
    COINIT_APARTMENTTHREADED = 2
    try:
        ctypes.windll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()
    settings_win = None
    _last_open_settings = [0.0]  # 防抖：记录上次 open_settings 的时间戳

    # 超时退出按钮：如果窗口长时间未就绪，显示一个退出按钮
    _timeout_btn = [None]
    _window_check_count = [0]

    def _poll_body():
        nonlocal settings_win

        # 检测窗口是否长时间未就绪，显示退出按钮
        if not app._window_ready:
            _window_check_count[0] += 1
            # 10 秒后显示退出按钮（25ms * 400 = 10s）
            if _window_check_count[0] == 400 and _timeout_btn[0] is None:
                _log("窗口初始化超时，显示退出按钮")
                try:
                    # 创建一个小型退出窗口
                    _timeout_win = tk.Toplevel(root)
                    _timeout_win.title("跟跑助手 - 等待中")
                    _timeout_win.geometry("300x100")
                    _timeout_win.attributes("-topmost", True)
                    _timeout_win.configure(bg="#1e1e2e")
                    _timeout_win.protocol("WM_DELETE_WINDOW", lambda: None)  # 禁止关闭

                    tk.Label(_timeout_win, text="窗口初始化中...",
                             bg="#1e1e2e", fg="#cdd6f4",
                             font=("微软雅黑", 10)).pack(pady=(15, 10))

                    def _force_exit():
                        _log("用户点击强制退出按钮")
                        try:
                            app._quit()
                        except:
                            pass
                        os._exit(1)

                    _btn = tk.Button(_timeout_win, text="强制退出",
                                     command=_force_exit,
                                     bg="#f38ba8", fg="#1e1e2e",
                                     font=("微软雅黑", 10, "bold"),
                                     padx=20, pady=5)
                    _btn.pack(pady=5)
                    _timeout_btn[0] = _timeout_win
                except Exception as e:
                    _logd(f"创建退出按钮失败: {e}")

        # 窗口就绪后关闭退出按钮
        if app._window_ready and _timeout_btn[0] is not None:
            try:
                _timeout_btn[0].destroy()
            except:
                pass
            _timeout_btn[0] = None

        # 检测窗口是否无响应（僵尸状态）
        if app._window_ready and app._window_alive():
            try:
                # 检查窗口是否响应（通过 SendMessage 发送 WM_NULL）
                hwnd = app._get_hwnd()
                if hwnd:
                    # 使用 SendMessageTimeout 检测窗口响应
                    SMTO_ABORTIFHUNG = 0x0002
                    result = ctypes.windll.user32.SendMessageTimeoutW(
                        hwnd, 0x0000, 0, 0, SMTO_ABORTIFHUNG, 1000, None
                    )
                    if result == 0:
                        # 窗口无响应
                        _log("检测到窗口无响应，可能已卡死")
                        if _timeout_btn[0] is None:
                            try:
                                _timeout_win = tk.Toplevel(root)
                                _timeout_win.title("跟跑助手 - 无响应")
                                _timeout_win.geometry("300x100")
                                _timeout_win.attributes("-topmost", True)
                                _timeout_win.configure(bg="#1e1e2e")
                                _timeout_win.protocol("WM_DELETE_WINDOW", lambda: None)

                                tk.Label(_timeout_win, text="窗口无响应",
                                         bg="#1e1e2e", fg="#f38ba8",
                                         font=("微软雅黑", 10)).pack(pady=(15, 10))

                                def _force_exit2():
                                    _log("用户点击强制退出按钮（窗口无响应）")
                                    os._exit(1)

                                _btn = tk.Button(_timeout_win, text="强制退出",
                                                 command=_force_exit2,
                                                 bg="#f38ba8", fg="#1e1e2e",
                                                 font=("微软雅黑", 10, "bold"),
                                                 padx=20, pady=5)
                                _btn.pack(pady=5)
                                _timeout_btn[0] = _timeout_win
                            except Exception as e:
                                _logd(f"创建退出按钮失败: {e}")
            except Exception as e:
                _logd(f"检测窗口响应失败: {e}")

        # 主动探测 HWND：一旦 pywebview 创建窗口就尝试获取，不等 on_start
        if not app._window_ready and app.window:
            hwnd = app._get_hwnd()
            if hwnd and app._pending_actions:
                pending_now = []
                with app._pending_lock:
                    pending_now = [a for a in app._pending_actions
                                   if a in ("adjust_opacity_up", "adjust_opacity_down",
                                            "toggle_click_through")]
                    app._pending_actions = [a for a in app._pending_actions
                                            if a not in pending_now]
                for a in pending_now:
                    _log(f"HWND 就绪，提前执行: {a}")
                    app._dispatch(a)
        # 处理热键队列
        processed = 0
        while processed < 20:
            try:
                action = _action_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                if action == "open_settings":
                    # 防抖：1 秒内重复触发（webview 双击/事件重复派发）直接忽略
                    _now = time.time()
                    if _now - _last_open_settings[0] < 1.0:
                        _logd("设置窗口触发过于频繁，忽略（防抖）")
                        continue
                    _last_open_settings[0] = _now
                    if settings_win is not None:
                        try:
                            # 只有"Tk 认为在、OS 层面也真在"才算已打开；
                            # 僵尸窗口（外框被销毁）落到下面走清理 + 重建
                            if settings_win.winfo_exists() and _settings_window_alive(settings_win):
                                settings_win.deiconify()
                                settings_win.lift()
                                settings_win.focus_force()
                                continue
                        except Exception:
                            pass
                        settings_win = None
                    # 兜底清理：销毁所有"跟跑助手 · 设置"窗口（保留 keep_win）
                    # 路径 1: tk 优雅销毁；路径 2: Win32 DestroyWindow 强制销毁
                    # （tk 状态混乱时 title()/destroy() 抛异常，Win32 路径仍能清理）
                    _purged = _purge_settings_windows(settings_win, root)
                    if _purged:
                        _log(f"已清 {_purged} 个跟跑助手 · 设置 窗口")
                    # 走到这里 = 没有"活着的"设置窗口（可能刚清理掉脏状态），
                    # 这一轮必须真建一个新窗口，否则会出现"点了没反应、设置再也打不开"
                    app.is_settings_opened = True
                    try:
                        settings_win = _build_settings(
                            root, app,
                            lambda: _action_queue.put("close_settings")
                        )
                    except Exception as e:
                        # _build_settings 可能在 widget 创建中途抛异常，但 Toplevel
                        # 已经创建出来——必须销毁并清状态，避免留下孤儿窗口
                        _log(f"创建设置窗口失败: {e}")
                        app.is_settings_opened = False
                        settings_win = None
                        raise
                elif action == "close_settings":
                    app.is_settings_opened = False
                    if settings_win is not None:
                        try:
                            if settings_win.winfo_exists():
                                settings_win.destroy()
                        except Exception:
                            pass
                        settings_win = None
                elif action == "quit":
                    app._quit()
                    try:
                        root.quit()
                    except Exception:
                        pass
                elif isinstance(action, tuple) and action[0] == "navigate":
                    app._navigate(action[1])
                else:
                    app._dispatch(action)
            except Exception as e:
                _log(f"_poll 处理 action 异常: {e}")
        # 检查 seek 合并是否到期（在 tkinter 线程执行，避免在 Timer 线程调 evaluate_js）
        if app._seek_flush_scheduled and time.time() >= app._seek_flush_scheduled:
            try:
                app._flush_seek()
            except Exception as e:
                _logd(f"_flush_seek error: {e}")

    def _poll():
        # 轮询是"设置窗口 / 穿透 / 快进合并 / 退出"这些动作的唯一执行入口。
        # body 里万一有没预料到的异常也不能让 root.after 断链——一旦断链，UI 侧从此
        # 完全不响应，表现就是"设置打不开、穿透不生效、其他快捷键像失灵"。
        try:
            _poll_body()
        except Exception as e:
            _log(f"_poll 异常（已兜住，轮询继续）: {e}")
        finally:
            root.after(25, _poll)

    root.after(25, _poll)
    root.mainloop()


# ====================== 热键录制组件（pynput，仅在 Tk 设置窗口内使用） ======================

class HotkeyRecorder(tk.Frame):
    MOD_MAP = {
        "alt_l": "alt", "alt_r": "alt", "alt": "alt",
        "ctrl_l": "ctrl", "ctrl_r": "ctrl", "ctrl": "ctrl",
        "shift_l": "shift", "shift_r": "shift", "shift": "shift",
        "cmd_l": "win", "cmd_r": "win", "cmd": "win",
    }
    VK_MAP = {
        0x20: "space", 0x0D: "return", 0x08: "backspace", 0x09: "tab", 0x1B: "escape",
        0x2E: "delete", 0x21: "pageup", 0x22: "pagedown", 0x23: "end", 0x24: "home",
        0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down", 0x2D: "insert",
        0x30: "0", 0x31: "1", 0x32: "2", 0x33: "3", 0x34: "4",
        0x35: "5", 0x36: "6", 0x37: "7", 0x38: "8", 0x39: "9",
        0x41: "a", 0x42: "b", 0x43: "c", 0x44: "d", 0x45: "e",
        0x46: "f", 0x47: "g", 0x48: "h", 0x49: "i", 0x4A: "j",
        0x4B: "k", 0x4C: "l", 0x4D: "m", 0x4E: "n", 0x4F: "o",
        0x50: "p", 0x51: "q", 0x52: "r", 0x53: "s", 0x54: "t",
        0x55: "u", 0x56: "v", 0x57: "w", 0x58: "x", 0x59: "y", 0x5A: "z",
        0x70: "f1", 0x71: "f2", 0x72: "f3", 0x73: "f4", 0x74: "f5", 0x75: "f6",
        0x76: "f7", 0x77: "f8", 0x78: "f9", 0x79: "f10", 0x7A: "f11", 0x7B: "f12",
        0xBD: "-", 0xBB: "=", 0xDB: "[", 0xDD: "]", 0xDC: "\\\\",
        0xBA: ";", 0xDE: "'", 0xBC: ",", 0xBE: ".", 0xBF: "/", 0xC0: "`",
        0x6B: "+", 0x6D: "-",  # numpad +/-
    }

    def __init__(self, parent, initial_value="", width=18):
        super().__init__(parent, bg="#1e1e2e")
        self.value    = tk.StringVar(value=initial_value)
        self._original   = initial_value
        self._recording  = False
        self._pressed    = set()
        self._listener   = None
        self._timeout_id = None
        self._win_ref    = None

        self.entry = tk.Entry(
            self, textvariable=self.value, width=width, state="readonly",
            readonlybackground="#313244", foreground="#cdd6f4", insertbackground="#cdd6f4",
            relief="flat", highlightthickness=1, highlightbackground="#45475a",
            highlightcolor="#89b4fa",
            font=("微软雅黑", 10), justify="center"
        )
        self.entry.pack(side="left")
        self.entry.bind("<Double-Button-1>", self._enable_manual_edit)

        self.btn = tk.Button(
            self, text="修改", command=self._toggle_record,
            bg="#45475a", fg="#cdd6f4",
            activebackground="#585b70", activeforeground="#cdd6f4",
            font=("微软雅黑", 10), cursor="hand2",
            relief="flat", borderwidth=0, padx=10, pady=2
        )
        self.btn.pack(side="left", padx=(6, 0))

    def set_window_ref(self, win):
        self._win_ref = win

    def _key_name(self, key):
        name = getattr(key, "name", str(key)).lower()
        if name in self.MOD_MAP:
            return self.MOD_MAP[name]
        try:
            vk = getattr(key, "vk", None)
        except AttributeError:
            pass
        if hasattr(key, "vk") and key.vk is not None:
            nk = self._numpad_map.get(key.vk)
            if nk:
                return nk
            return self.VK_MAP.get(key.vk, f"vk{key.vk}")
        return name.lower()

    _numpad_map = {
        0x60: "numpad_0", 0x61: "numpad_1", 0x62: "numpad_2", 0x63: "numpad_3",
        0x64: "numpad_4", 0x65: "numpad_5", 0x66: "numpad_6", 0x67: "numpad_7",
        0x68: "numpad_8", 0x69: "numpad_9",
        0x6A: "numpad_multiply", 0x6B: "numpad_plus", 0x6D: "numpad_minus",
        0x6E: "numpad_decimal", 0x6F: "numpad_divide",
    }

    def _enable_manual_edit(self, event=None):
        self._do_stop()
        self.entry.config(state="normal", foreground="#a6e3a1")
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        self.btn.config(text="确定", command=self._confirm_manual)

    def _confirm_manual(self):
        self._original = self.value.get().strip().lower()
        self.entry.config(state="readonly", foreground="#cdd6f4")
        self.btn.config(text="修改", command=self._toggle_record)

    def _toggle_record(self):
        if self._recording:
            self._do_stop()
        else:
            self._start_record()

    def _start_record(self):
        self._recording = True
        self._pressed.clear()
        self._original = self.value.get()
        self.value.set("请按快捷键...")
        self.entry.config(readonlybackground="#313244", fg="#89b4fa")
        self.btn.config(text="取消", bg="#f38ba8", fg="#1e1e2e")
        self._listener = keyboard.Listener(
            on_press=self._on_keypress, on_release=self._on_keyrelease,
            suppress=False, daemon=True
        )
        self._listener.start()
        if self._win_ref and self._win_ref.winfo_exists():
            self._timeout_id = self._win_ref.after(10000, self._do_stop)

    def _do_stop(self):
        if not self._recording:
            return
        self._recording = False
        if self._timeout_id and self._win_ref and self._win_ref.winfo_exists():
            self._win_ref.after_cancel(self._timeout_id)
            self._timeout_id = None
        if self._listener:
            self._listener.stop()
            self._listener = None
        self.value.set(self._original)
        self.entry.config(readonlybackground="#313244", fg="#cdd6f4")
        self.btn.config(text="修改", bg="#45475a", fg="#cdd6f4")

    def _finish(self, combo):
        if not self._recording:
            return
        self._original = combo
        self.value.set(combo)
        self._recording = False
        if self._timeout_id and self._win_ref and self._win_ref.winfo_exists():
            self._win_ref.after_cancel(self._timeout_id)
            self._timeout_id = None
        if self._listener:
            self._listener.stop()
            self._listener = None
        if self._win_ref and self._win_ref.winfo_exists():
            self._win_ref.after(0, self._update_ui_after_record)

    def _update_ui_after_record(self):
        self.entry.config(readonlybackground="#313244", fg="#cdd6f4")
        self.btn.config(text="修改", bg="#45475a", fg="#cdd6f4")

    def _on_keypress(self, key):
        if not self._recording:
            return
        k = self._key_name(key)
        if not k:
            return
        self._pressed.add(k)
        combo = self._format_combo(self._pressed)
        if combo and self._win_ref and self._win_ref.winfo_exists():
            self._win_ref.after(0, lambda c=combo: self.value.set(c))

    def _on_keyrelease(self, key):
        if not self._recording:
            return
        k = self._key_name(key)
        if k in self._pressed:
            combo = self._format_combo(self._pressed)
            if combo:
                self._finish(combo)
                return
        self._pressed.discard(k)

    @staticmethod
    def _format_combo(pressed):
        order = ("ctrl", "alt", "shift", "win")
        mods  = [m for m in order if m in pressed]
        mains = pressed - set(order)
        if not mains:
            return None
        main = sorted(mains)[0]
        if not mods:
            return main
        return "+".join(mods + [main])

    def get(self):
        return self.value.get().strip().lower()


# ====================== 设置窗口 ======================

def _purge_settings_windows(keep_win, tk_root, title="跟跑助手 · 设置"):
    """销毁所有名为 title 的设置窗口（保留 keep_win）。

    双路径兜底：
    1) tk 路径：遍历 root.winfo_children() 里的 Toplevel，destroy() 优雅销毁
    2) Win32 路径：EnumWindows 找本进程同标题可见窗口，DestroyWindow 强制销毁
    （tk 状态混乱导致 title()/destroy() 抛异常时，路径 2 仍能兜底清理）
    """
    purged = 0
    keep_hwnd = 0
    if keep_win is not None:
        try:
            # winfo_id() 是 Tk 客户端子窗口，EnumWindows 看到的是外框，要取 GetParent 才对得上
            keep_hwnd = ctypes.windll.user32.GetParent(keep_win.winfo_id()) or keep_win.winfo_id()
        except Exception:
            keep_hwnd = 0
    # 路径 1：tk 优雅销毁
    try:
        children = list(tk_root.winfo_children())
    except Exception:
        children = []
    for w in children:
        try:
            if not isinstance(w, tk.Toplevel) or w is keep_win:
                continue
        except Exception:
            continue
        try:
            if not w.winfo_exists():
                continue
        except Exception:
            continue
        # 僵尸窗口：外框已经被销毁、Tk 还留着记录。这种窗口 title() 读出来是空串，
        # 按标题筛会被漏掉，必须单独判死并销毁，否则"设置窗口已打开"状态永远清不掉。
        if not _settings_window_alive(w):
            try:
                w.destroy()
                purged += 1
            except Exception:
                pass
            continue
        try:
            if w.title() != title:
                continue
        except Exception:
            continue
        try:
            w.destroy()
            purged += 1
        except Exception:
            pass
    # 路径 2：Win32 强制销毁（本进程内、同标题、可见窗口）
    try:
        my_pid = ctypes.windll.kernel32.GetCurrentProcessId()
        hwnds = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        def _cb(hwnd, _):
            pid = ctypes.wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != my_pid or not ctypes.windll.user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == title:
                hwnds.append(hwnd)
            return True

        ctypes.windll.user32.EnumWindows(_cb, 0)
        for h in hwnds:
            if h == keep_hwnd:
                continue
            try:
                if ctypes.windll.user32.IsWindow(h):
                    ctypes.windll.user32.DestroyWindow(h)
                    purged += 1
            except Exception:
                pass
    except Exception:
        pass
    return purged


def _settings_window_alive(win):
    """设置窗口在 OS 层面是否还活着。

    Tk 的 winfo_exists() 对"外框已被 Win32 销毁"的僵尸窗口仍返回真；只信它会让
    "设置窗口已打开"的状态永远成立，之后再点设置热键/侧栏按钮就毫无反应。
    winfo_id() 给的是 Tk 客户端子窗口，外框要用 GetParent 取。
    """
    try:
        wid = win.winfo_id()
        wrapper = ctypes.windll.user32.GetParent(wid) or wid
        return bool(ctypes.windll.user32.IsWindow(wrapper)
                    and ctypes.windll.user32.IsWindow(wid))
    except Exception:
        return False


def _settings_position(app, ww, wh):
    """设置窗口落点：居中在**主窗口所在那块屏幕**上（贴着主窗口出现）。

    老写法固定按主屏(SM_CXSCREEN)居中：主窗口放副屏时，设置窗口会跑到另一块显示器上，
    看着就是"设置窗和主窗口脱离、卡在（主屏）左上角"。现在按主窗口所在显示器的工作区
    居中，并夹回工作区内，避免跑到屏幕外或压住任务栏。
    """
    user32 = ctypes.windll.user32
    work = None
    hwnd = None
    try:
        hwnd = app._get_hwnd()
    except Exception:
        hwnd = None

    if hwnd:
        try:
            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.wintypes.DWORD),
                    ("rcMonitor", ctypes.wintypes.RECT),
                    ("rcWork", ctypes.wintypes.RECT),
                    ("dwFlags", ctypes.wintypes.DWORD),
                ]
            MONITOR_DEFAULTTONEAREST = 2
            hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    work = (int(mi.rcWork.left), int(mi.rcWork.top),
                            int(mi.rcWork.right - mi.rcWork.left),
                            int(mi.rcWork.bottom - mi.rcWork.top))
        except Exception:
            work = None
    if not work:
        work = (0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))

    target = None
    try:
        if hwnd:
            rect = app._get_window_rect(hwnd)
            if rect and rect[2] > 1 and rect[3] > 1:
                target = (rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
    except Exception:
        target = None
    if target is None:
        target = (work[0] + work[2] // 2, work[1] + work[3] // 2)

    px = target[0] - ww // 2
    py = target[1] - wh // 2
    wx, wy, w_area, h_area = work
    px = max(wx, min(px, wx + w_area - ww))
    py = max(wy, min(py, wy + h_area - wh))
    return int(px), int(py)


def _build_settings(tk_root, app, on_close_callback):
    win = tk.Toplevel(tk_root)
    # 先藏起来把内容全部建好，最后一步再定位 + 显示（见 _populate_settings 末尾）。
    # 老写法是"先映射（默认落点常在屏幕左上角）→ 再 update_idletasks → 再 geometry 挪走"，
    # 中间任何一步被打断，窗口就停在左上角且半白，看着就是"设置卡死在左上角"。
    try:
        win.withdraw()
    except Exception:
        pass
    try:
        _populate_settings(win, tk_root, app, on_close_callback)
    except Exception:
        # widget 构建中途失败：销毁半成品 Toplevel，避免留下空白孤儿窗口
        # —— 下次再点设置就不会出现"一个完整 + 一个空白"的脏状态
        try:
            win.destroy()
        except Exception:
            pass
        raise
    return win


def _populate_settings(win, tk_root, app, on_close_callback):
    win.title("跟跑助手 · 设置")
    win.resizable(False, False)
    win.attributes("-topmost", True)
    win.protocol("WM_DELETE_WINDOW", on_close_callback)
    try:
        ico = _icon_file()
        if ico:
            win.iconbitmap(ico)
    except Exception:
        pass
    win.configure(bg="#1e1e2e")

    s = ttk.Style(win)
    s.theme_use("clam")
    s.configure("TFrame", background="#1e1e2e")
    s.configure("TLabel", background="#1e1e2e", foreground="#cdd6f4", font=("微软雅黑", 10))
    s.configure("Head.TLabel", background="#1e1e2e", foreground="#89b4fa",
                 font=("微软雅黑", 11, "bold"))
    s.configure("TEntry", fieldbackground="#313244", foreground="#cdd6f4",
                 insertcolor="#cdd6f4", borderwidth=0, relief="flat")
    s.configure("TButton", background="#89b4fa", foreground="#1e1e2e",
                 font=("微软雅黑", 10, "bold"), borderwidth=0, relief="flat", padding=6)
    s.map("TButton", background=[("active", "#74c7ec"), ("pressed", "#585b70")])
    s.configure("Save.TButton", background="#a6e3a1", foreground="#1e1e2e",
                font=("微软雅黑", 11, "bold"), padding=8)
    s.map("Save.TButton", background=[("active", "#94e2d5"), ("pressed", "#585b70")])
    s.configure("TNotebook", background="#1e1e2e", borderwidth=0)
    s.configure("TNotebook.Tab", background="#313244", foreground="#cdd6f4",
                font=("微软雅黑", 10), padding=[12, 6])
    s.map("TNotebook.Tab",
          background=[("selected", "#89b4fa")],
          foreground=[("selected", "#1e1e2e")])

    outer = ttk.Frame(win, padding=20)
    outer.pack(fill="both", expand=True)

    nb = ttk.Notebook(outer)
    nb.pack(fill="both", expand=True)

    tab_gen = ttk.Frame(nb, padding=16)
    tab_hk  = ttk.Frame(nb, padding=16)
    nb.add(tab_gen, text="  常规  ")
    nb.add(tab_hk,  text="  热键  ")

    # 常规
    ttk.Label(tab_gen, text="常规设置", style="Head.TLabel").grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))

    rows = [
        ("启动主页",   "homepage",       36),
        ("窗口宽度",   "width",          10),
        ("窗口高度",   "height",         10),
        ("透明度级别", "opacity_levels", 28),
    ]
    gen_vars = {}
    for i, (label, key, w) in enumerate(rows, 1):
        ttk.Label(tab_gen, text=label).grid(row=i, column=0, sticky="w", pady=4)
        val = app.config.get(key, DEFAULT_CONFIG[key])
        if key == "opacity_levels":
            val = ", ".join(str(v) for v in val)
        elif key in ("width", "height"):
            val = str(val)
        var = tk.StringVar(value=val)
        gen_vars[key] = var
        ttk.Entry(tab_gen, textvariable=var, width=w).grid(
            row=i, column=1, sticky="w", padx=(12, 0), pady=4)
    tab_gen.columnconfigure(1, weight=1)

    sep_row = len(rows) + 2
    ttk.Separator(tab_gen, orient="horizontal").grid(
        row=sep_row, column=0, columnspan=2, sticky="ew", pady=(12, 8))

    var_show_bar  = tk.BooleanVar(value=app.config.get("show_top_bar", True))
    var_auto_hide = tk.BooleanVar(value=app.config.get("top_bar_auto_hide", True))
    var_lock_ratio = tk.BooleanVar(value=app.config.get("lock_aspect_ratio", True))

    def _chk(parent, text, v):
        return tk.Checkbutton(
            parent, text=text, variable=v,
            bg="#1e1e2e", fg="#cdd6f4", selectcolor="#313244",
            activebackground="#1e1e2e", activeforeground="#cdd6f4",
            font=("微软雅黑", 10), cursor="hand2"
        )

    _chk(tab_gen, "显示顶部快捷栏", var_show_bar).grid(
        row=sep_row + 1, column=0, columnspan=2, sticky="w", pady=2)
    _chk(tab_gen, "自动隐藏快捷栏（鼠标离开 3 秒后）", var_auto_hide).grid(
        row=sep_row + 2, column=0, columnspan=2, sticky="w", pady=2)
    _chk(tab_gen, "锁定窗口比例 16:9（拖动窗口大小时保持宽屏）", var_lock_ratio).grid(
        row=sep_row + 3, column=0, columnspan=2, sticky="w", pady=2)
    ttk.Label(tab_gen,
        text="关闭后可自由拉伸窗口大小",
        foreground="#6c7086", background="#1e1e2e",
        font=("微软雅黑", 9)
    ).grid(row=sep_row + 4, column=0, columnspan=2, sticky="w", padx=(22, 0), pady=(0, 4))
    gen_vars["show_top_bar"]        = var_show_bar
    gen_vars["top_bar_auto_hide"]   = var_auto_hide
    gen_vars["lock_aspect_ratio"]   = var_lock_ratio

    # 强制置顶（可在运行中按热键切换；这里改的是"下次启动时的默认状态"并立即生效）
    var_topmost = tk.BooleanVar(value=app.config.get("topmost", DEFAULT_CONFIG["topmost"]))
    _topmost_hk = app.config.get("hotkeys", {}).get(
        "toggle_topmost", DEFAULT_CONFIG["hotkeys"]["toggle_topmost"])
    _chk(tab_gen, f"窗口始终置顶（强制置顶，{app._format_hotkey_display(_topmost_hk)} 可随时切换）",
         var_topmost).grid(row=sep_row + 5, column=0, columnspan=2, sticky="w", pady=2)
    gen_vars["topmost"] = var_topmost

    # 热键
    ttk.Label(tab_hk, text="热键绑定", style="Head.TLabel").grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))

    hk_labels = {
        "play_pause":          "播放/暂停",
        "seek_forward":        "快进5秒",
        "seek_backward":       "快退5秒",
        "adjust_opacity_up":   "透明度+",
        "adjust_opacity_down": "透明度-",
        "show_settings":       "打开设置",
        "speed_up":            "倍速+0.25",
        "speed_down":          "倍速-0.25",
        "speed_reset":         "倍速重置(ctrl+0)",
        "browser_back":        "浏览器后退",
        "toggle_top_bar":      "显示/隐藏横条",
        "toggle_click_through": "切换鼠标穿透",
        "toggle_visibility":   "隐藏/显示窗口",
        "toggle_topmost":      "强制置顶(开/关)",
    }
    hk_recorders = {}
    hk_cfg = app.config.get("hotkeys", DEFAULT_CONFIG["hotkeys"])
    for i, (key, label) in enumerate(hk_labels.items(), 1):
        ttk.Label(tab_hk, text=label).grid(row=i, column=0, sticky="w", pady=3)
        recorder = HotkeyRecorder(
            tab_hk,
            initial_value=hk_cfg.get(key, DEFAULT_CONFIG["hotkeys"][key]),
        )
        recorder.set_window_ref(win)
        recorder.grid(row=i, column=1, sticky="w", padx=(12, 0), pady=3)
        hk_recorders[key] = recorder

    ttk.Label(tab_hk,
        text="提示：点击「修改」后按组合键录制；双击输入框可手动输入",
        foreground="#6c7086", background="#1e1e2e",
        font=("微软雅黑", 9)
    ).grid(row=len(hk_labels) + 1, column=0, columnspan=2, sticky="w", pady=(10, 0))
    tab_hk.columnconfigure(1, weight=1)

    btn_frame = ttk.Frame(outer)
    btn_frame.pack(fill="x", pady=(14, 0))
    ttk.Button(btn_frame, text="取消", command=on_close_callback).pack(side="right", padx=(8, 0))
    ttk.Button(btn_frame, text="保存并应用", style="Save.TButton",
        command=lambda: _save_settings(win, gen_vars, hk_recorders, app, on_close_callback)
    ).pack(side="right")

    win.update_idletasks()
    # 此时窗口还是隐藏状态：winfo_width/height 给的是 Tk 的初始尺寸(200x200)，
    # 布局算出来的真实尺寸要用 winfo_reqwidth/reqheight（即客户端尺寸）。
    ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
    if ww <= 1 or wh <= 1:
        ww, wh = win.winfo_width(), win.winfo_height()
    px, py = _settings_position(app, ww, wh)
    win.geometry(f"{ww}x{wh}+{px}+{py}")
    win.deiconify()          # 位置定好之后再显示，避免"先在默认落点露一下再挪走"
    win.lift()
    win.focus_force()
    _log(f"创建设置窗口（几何 {ww}x{wh}+{px}+{py}）")
    return win


def _save_settings(win, gen_vars, hk_recorders, app, on_close_callback):
    try:
        width = int(gen_vars["width"].get().strip())
        height = int(gen_vars["height"].get().strip())
        opacity_levels = [float(v.strip()) for v in gen_vars["opacity_levels"].get().split(",") if v.strip()]
    except ValueError as e:
        messagebox.showerror("格式错误", f"数值错误：{e}", parent=win)
        return
    if width < 400 or height < 300:
        messagebox.showerror("格式错误", "窗口宽度至少 400，高度至少 300。", parent=win)
        return
    if not opacity_levels or any(v < 0.1 or v > 1.0 for v in opacity_levels):
        messagebox.showerror("格式错误", "透明度级别必须是 0.1 到 1.0 之间的数字，且不能为空。", parent=win)
        return
    hotkeys = {k: v.get() for k, v in hk_recorders.items()}
    invalid_hotkeys = [k for k, v in hotkeys.items() if not _validate_hotkey(v)]
    if invalid_hotkeys:
        messagebox.showerror("格式错误", f"存在不支持的热键：{', '.join(invalid_hotkeys)}", parent=win)
        return
    new_cfg = {
        "homepage":       gen_vars["homepage"].get().strip() or DEFAULT_CONFIG["homepage"],
        "width":          width,
        "height":         height,
        "window_state":   app.config.get("window_state"),
        "lock_aspect_ratio": bool(gen_vars["lock_aspect_ratio"].get()),
        "opacity_levels": opacity_levels,
        "show_top_bar":      bool(gen_vars["show_top_bar"].get()),
        "top_bar_auto_hide":  bool(gen_vars["top_bar_auto_hide"].get()),
        # 窗口置顶开关要原样带回：new_cfg 是"整份替换"，漏掉的键会被默认值顶掉
        "topmost":           bool(gen_vars["topmost"].get()),
        "hotkeys": hotkeys,
    }
    app._apply_config(new_cfg)
    messagebox.showinfo("已保存", "设置已保存！", parent=win)
    on_close_callback()
    _log("配置已保存")


# ====================== 热键管理器工厂 ======================

def _build_hotkey_manager(app):
    """用 RegisterHotKey API 注册全局热键。"""
    manager = RegisterHotkeyManager()
    hk_cfg  = app.config.get("hotkeys", DEFAULT_CONFIG["hotkeys"])
    pending = []
    for action, combo in hk_cfg.items():
        if not _validate_hotkey(combo):
            _logd(f"热键跳过（格式无效）: {action} = {combo!r}")
            continue
        pending.append((action, combo, lambda ap=app: ap))
    if not pending:
        _log("警告：没有有效热键可注册")
        return manager
    manager.start(pending)
    return manager


# ====================== 主入口 ======================

if __name__ == "__main__":
    # 安装全局未捕获异常处理器（用日志 + MessageBoxW，不碰 tkinter）
    def _global_excepthook(exc_type, exc_value, exc_traceback):
        import traceback
        err_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        try:
            _log(f"未捕获异常: {err_msg}")
        except Exception:
            pass
        try:
            _messagebox_w("程序异常",
                f"跟跑助手遇到未捕获的异常:\\n\\n{exc_value}\\n\\n请查看 debug.log 获取详情。",
                MB_OK | MB_ICONERROR | MB_TOPMOST)
        except Exception:
            pass
    sys.excepthook = _global_excepthook

    def is_admin():
        try:
            return ctypes.windll.shell32.IsUserAnAdmin()
        except Exception:
            return False

    # 注意：v1.0.7 起不再弹"是否以管理员身份重新启动"。
    # 理由：热键走的是 RegisterHotKey（系统级），非管理员同样全局生效（连游戏全屏、
    # 管理员窗口上都能触发）；而那个"提权重启"会让同一次启动变成**两个实例**
    # （非提权实例 + UAC 之后的提权实例），现场实测里"Failed to remove temporary
    # directory"、启动慢、偶发缺文件/黑屏全都出现在这条路径上（用户的启动=双击走这里，
    # 我的测试=本来就是管理员不走这里）。想以管理员运行的用户，自己右键以管理员身份运行即可。
    _log("权限：%s（热键用 RegisterHotKey，非管理员同样全局生效，不再自动提权重启）"
         % ("管理员" if is_admin() else "普通用户"))

    # 全局互斥锁：使用系统级 Mutex 精准判断程序是否真正在运行
    # 崩溃的进程会自动释放内核对象，不会导致新实例误判
    _app_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "GenpaoBrowser_Mutex_Unique")
    _last_error = ctypes.windll.kernel32.GetLastError()

    # ERROR_ALREADY_EXISTS = 183，说明已有实例在运行
    if _last_error == 183:
        _log("检测到已有实例在运行，退出")
        _messagebox_w("已运行", "跟跑助手已在运行中，不能同时打开多个实例。",
                      MB_OK | MB_ICONWARNING | MB_TOPMOST)
        sys.exit(0)

    # 必须保持对 mutex 的引用，防止被 Python 垃圾回收机制销毁
    _ = _app_mutex
    # 自愈重启要用到句柄（先释放锁再开新实例），这里交给模块级变量保管
    _app_mutex_handle = _app_mutex

    # 自愈重启后的这一次启动：先等几秒再开窗，让上一个进程（及其 WebView2 子进程）
    # 彻底退出、也让杀软扫完这次解压包。正常启动没有重启标记，这里不会等待。
    _retry_attempt, _retry_age = _read_retry_state()
    _retry_delay = _retry_startup_delay()
    if _retry_delay > 0:
        _log(f"检测到这是自愈后的重试（第 {_retry_attempt} 次），等待 {_retry_delay:.0f} 秒再创建窗口")
        _notify_retry(_retry_attempt, _retry_delay)

    app = BrowserApp()

    tk_thr = threading.Thread(target=tkinter_thread, args=(app,), name="TkThread", daemon=True)
    tk_thr.start()

    # 启动 RegisterHotKey 全局热键（独立线程消息循环）
    _hotkey_manager = _build_hotkey_manager(app)

    # pywebview 在主线程阻塞
    app.start()
