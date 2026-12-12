# 跟跑浏览器 / 跟跑助手

一个面向 Windows 桌面的跟跑视频浏览器工具，支持 B 站等网页视频的全局热键控制、窗口透明度调整、鼠标穿透和悬浮快捷栏。

当前版本：**V1.0.8**  
更新日期：**2026-10-18**

## 下载

Release 页面：<https://github.com/duojiaxiangcai778/genpao-browser/releases/latest>

| 文件 | 说明 |
|---|---|
| `genpao-assistant-v1.0.8.exe` | 主程序，双击运行（本地原始文件名 `跟跑助手.exe`） |

> 正式版 zip 只用于群内分发，不走 GitHub Release。
> GitHub 的 Release 附件名不支持中文字符，因此上传时使用英文文件名，内容与本地构建产物完全一致。

## 功能

- 全局热键控制播放/暂停、快进/快退、倍速、透明度。
- 一键隐藏 / 显示窗口（默认 `Ctrl+H`），隐藏时视频继续播放、热键继续可用。
- 强制置顶（默认开，`Ctrl+P` 开/关）：窗口始终压在最上层，隐藏再恢复也保持置顶。
- 基于 WebView2 打开网页视频。
- 顶部快捷栏和左侧边栏。
- 鼠标穿透模式，方便叠在其他窗口/游戏上使用。
- 配置保存到 `hotkeys.json`。
- 关闭时自动保存窗口位置、大小和最大化状态，下次打开自动恢复。
- 运行时自动创建 `data/` 保存 WebView2 用户数据。

## V1.0.8 更新

- 新增强制置顶：默认开启，`Ctrl+P` 一键开/关（左侧边栏 📌 按钮、设置面板勾选框同一个开关），
  状态写进 `hotkeys.json`（`topmost`）下次启动沿用；老配置由 `_load_config` 自动补齐
  `topmost` 与 `toggle_topmost` 两个键，用户不用手改。
- 修复“置顶其实没生效”（旧版日志里的 `警告：置顶最终未生效`）：
  1) 纯 Win32 `SetWindowPos(HWND_TOPMOST)` 无效——WinForms 会按自己的 `TopMost` 状态回写 z-order；
  2) 后台线程直接写 `window.on_top`（pywebview 的 setter 不做线程 marshal）只会改托管态，窗口实际不置顶；
  3) 单次 `Form.TopMost = True` 只设置样式位，窗口**不会进置顶带**。
  现在统一走 `_topmost_via_ui_thread()`：把 `Form.TopMost` 的赋值 marshal 到 WinForms UI 线程，
  并强制走一次真实状态翻转（`True` →0.2s→ `False` →0.2s→ `True`）才会被抬进置顶带，
  最后再补一发 Win32 置顶加固（这一步在托管态为 True 时有效，单独用无效）。
- 置顶验证升级：同时看 `WS_EX_TOPMOST` 样式位**和** z 序“置顶带”（`_in_topmost_band()`，
  只看样式位会漏掉“位设上了但没被抬升”的假置顶）；失败自动隔 3 秒重试 3 次，
  日志区分“已生效 / 已取消 / 最终未生效（来源：页面加载完成/热键切换/隐藏后恢复/设置保存）”。
- `Ctrl+H` 隐藏后恢复改走同一条置顶通道（原来是无效的 Win32 调用）；页面加载完成后也按当前
  置顶开关重新压一次。
- 左侧边栏新增 `[📌] 置顶` 按钮（绿色=置顶中/红色=未置顶），设置面板新增“窗口始终置顶”勾选与
  “强制置顶(开/关)”热键绑定项；`_save_settings` 顺手修了一处配置整份替换时丢 `topmost_mode` 的问题。
- 排查手法留档（探针脚本在 `%TEMP%\genpao_probe_topmost\`）：判定置顶别只看 `WS_EX_TOPMOST`，
  要用普通遮挡窗顶到非置顶带最前再比 z 序，否则“假置顶”会漏过去。
- 修复"跑一会儿就未响应"（2026-10-18 用户现场）：置顶改属性一旦发生在非 UI 线程就会
  死锁消息循环。两条错路都实测排掉了：① 后台线程直接 `window.on_top = X`（跨线程 .NET 属性）；
  ② 绕页面 JS 桥——pywebview 的桥回调跑在它自己的 `_call` 线程上，**不是** UI 线程
  （日志里 `ident` 与主线程不同），照样死。最终实现：**建窗时**按 `topmost` 开关设置
  （`create_window(on_top=…)`，全程不碰运行时属性），运行中 Ctrl+P 用
  `Control.Invoke` 投递到 UI 线程改（委托实现在独立模块 `源码\topmost_ui.py`，
  放 `__main__` 会让打包版关窗退不出去）。验证用 `SendMessageTimeout(WM_NULL, SMTO_ABORTIFHUNG)`
  判定"未响应"：真实页面导航×3 + 开关置顶 + 隐藏显示 + 60 秒浸泡 = 0 次未响应，关窗 1 秒退出。

- 打包版退出修复：置顶实现里改回**不造 .NET 委托**的写法（`window.on_top` 两连写 + Win32 升降）。
  早先用 `Form.Invoke(Action(py函数))` 会造一个“引用 Python 函数的 .NET 委托”，
  exe（PyInstaller）关窗时 pythonnet 关停卡住——实测窗口消失后进程 100 秒都不退，
  下次启动还会撞多实例互斥锁。改用无委托写法后 exe 关窗 ~2 秒正常退出。
- 全屏游戏里直接启动不再被拦（V1.0.8）：旧版检测到 `SHQueryUserNotificationState` 为
  2/3/4（全屏程序/独占全屏/投影）时，程序内每 5 秒弹一个“等待回到桌面”的置顶提示框、最多 4 轮；
  源码版启动器则是静等最多 40 秒。回看排查记录，“用户启动黑屏”的真凶其实是自己提权重启造成的
  双实例 + 杀软扫描单文件解压缺文件（都已在 V1.0.7 处理），全屏只是候选因素、不是充要条件。
  现在照常启动，桌面状态只写日志；真的起不来才走 `_try_self_heal`，那时才提示“按 Win 键切回桌面”。
- 窗口句柄链修复：`_get_hwnd()` 现在要求候选“活着 + 顶层窗口”，并把 pythonnet 的
  `System.IntPtr` 正确转成 int（旧代码用 `isinstance(hwnd, int)` 判不出来）。
  旧写法会认下刚被结束的旧实例残留窗口 / 早期临时句柄，导致置顶验证拿着死句柄
  反复误报“置顶最终未生效”（真实窗口其实已置顶）。另外把“按标题精确查找”提为首选：
  `native.Handle` 在启动瞬间指向的窗口会被 pywebview 重建一次，很快就失效。

## V1.0.7 更新

- 修复倍速热键“按了没反应、永远只有 1.0x”：`_inject_js` 里的“默认倍速保护”原来用 `MutationObserver` + `setInterval(3s)` 无条件把 `playbackRate` 改回 1.0，而 B站等页面每秒都在改动 DOM，于是热键调出的倍速不到一秒就被抹掉（热键本身一直正常触发，debug.log 可证）。现在只在 `loadstart` / `loadedmetadata`（真正换了一段媒体）时归一到 1.0x。
- 新增 `toggle_visibility` 热键（默认 `ctrl+h`）：一键隐藏窗口，再按一次原样显示；隐藏前先保存一次窗口状态，显示时用 `SW_SHOWNOACTIVATE` 不抢焦点并重新压置顶，隐藏超过 3 秒再显示时抖动 2px 强制刷新 WebView2 表面（同 V1.0.6 白屏手法）。旧配置会自动补齐这个热键（`_load_config` 的默认值合并）。
- 倍速 OSD 提示在网页全屏播放时也可见（原来固定挂在 `document.body` 上）。
- 去掉"提权重启"（V1.0.7）：原来是"非管理员启动 → 弹出是否以管理员身份重启 → ShellExecuteW runas
  → UAC → 提权实例"，一次启动变成**两个实例**（现场实测里"Failed to remove temporary directory"、
  启动慢、偶发缺文件/黑屏都出现在这条路径上）。热键用 RegisterHotKey，非管理员同样全局生效
  （实测：受限令牌下 `loaded=True` + 13 个热键注册成功），所以现在直接以当前权限运行，
  只在日志里记一行权限信息。
- 失败现场诊断（V1.0.7）：自愈前调用 `_log_startup_diagnostics()` 把 `_MEIPASS`、解压目录文件数、
  `_PYI_APPLICATION_HOME_DIR` / `_PYI_ARCHIVE_FILE` / `_MEIPASS` 环境变量、TEMP、是否管理员、exe 路径
  一次性写进 debug.log，下次定位不用猜。
- 发行两种包（2026-10-16 起）：**单文件版**（原来的单个 exe）与**目录版**
  （`跟跑助手.exe` + `_internal\`，`跟跑助手-onedir.spec` 构建）。目录版启动不解压临时文件，
  专门用于规避"单文件 exe 每次启动解压上千文件被杀软扫描/占用/删文件 → 缺动态库 →
  黑屏/启动失败"这一类故障（本机实测：失败实例的 `_MEIPASS` 里确实缺关键 DLL），**推荐分发目录版**。
- 启动失败可自愈（V1.0.7 重点）：已知三种早期失败——WebView2 控制器创建失败
  （`CreateCoreWebView2ControllerAsync` E_INVALIDARG，表现为黑窗）、WebView2 环境创建失败、
  `.NET runtime (coreclr)` 建不起来（表现为"启动失败"弹窗）——都归到 `_try_self_heal()`：
  保留现场日志（重试后改为追加写）→ 释放多实例互斥锁 → `os.startfile` 重启，最多 `_RETRY_MAX`=3 次，
  每次新实例先等 `min(2+attempt*4, 14)` 秒（6/10/14）再建窗口，等待期间用
  `MessageBoxTimeoutW` 弹一个自动关闭的"正在自动重试"提示框；3 次都失败才弹说明框。
  启动前另有 `_check_runtime_files()` 自检 `_MEIPASS` 里 WebView2/Python.Runtime 关键 DLL 是否齐全，
  缺了就按"解压包不完整"重试。
  根因线索（2026-10-16 本机实测）：单文件 exe 每次启动都要解压上千个文件，而本机唯一启用的
  安全软件是**腾讯电脑管家**（`QQPCRTP`，Defender 已关），其文件监控报告
  （`C:\ProgramData\Tencent\QQPCMgr\QMFilemonRep.ini`）显示同步扫描中有 29 次 >20ms、22 次 >50ms、
  9 次 >80ms、最长单文件 672ms，会占住刚解压出来的动态库 → `.NET`/`WebView2` 加载偶发失败；
  也解释了 `%TEMP%` 里留下的一堆删不掉的 `_MEI*` 目录（"Failed to remove temporary directory"）。
  处理建议：把软件所在文件夹加入安全软件信任区/白名单；若仍复发，下一步可考虑改 onedir 打包
  （不再有每次启动的解压）。exe 已打包全部 WebView2 组件（`webview\lib\Microsoft.Web.WebView2.*.dll`
  与三种架构 `WebView2Loader.dll`），唯一外部依赖是系统的 WebView2 Runtime。

## V1.0.6 更新

- 修复首次启动白屏：窗口保存状态为空时窗口从未收到尺寸变化，WebView2 渲染表面停在创建时的旧尺寸，整窗只剩背景色（页面其实已加载）。现在无论有无保存状态都会应用一次窗口几何，尺寸未变则抖动 2px 强制刷新。
- 白屏问题可诊断：把 pywebview 自身日志接入 `debug.log`（此前只写 stderr，打包后白屏没有任何线索）。

## V1.0.5 更新

- 修复打包版黑屏：WebView2 用户数据目录前置到 `%LOCALAPPDATA%\GenPaoBrowser_Data`，不再落在 PyInstaller 解压临时目录。
- 移除强制 GPU 光栅化/硬件解码参数，交给 WebView2 按显卡自动降级，避免部分驱动下渲染进程挂起。
- 关闭 `private_mode`，崩溃后登录状态可持久化。

## V1.0.4 更新

- 修复首次启动崩溃/卡死：WebView2 初始化失败不再静默崩溃，弹出提示并引导安装。
- 防止多实例冲突：添加全局互斥锁，禁止同时运行多个实例。
- 解决配置损坏问题：改用原子写入（先写临时文件再重命名），写入崩溃不会丢失设置。
- 优化 seek 合并定时器线程安全，退出时正确清理定时器。
- COM 初始化防重复，兼容更多 Windows 环境。

## V1.0.3 更新

- 新增保存/恢复窗口位置、大小和最大化状态。
- 设置保存时保留已有窗口状态配置。

## V1.0.2 更新

- 使用干净 Python 打包环境重新构建，exe 体积从约 63MB 降到约 17MB。
- 修复页面跳转后控制脚本可能不重新注入的问题。
- 加强热键格式校验，不支持的热键会在设置保存时提示。
- 加强窗口宽高、透明度级别输入校验。
- 修复管理员重启时参数拼接不稳的问题。
- 更新正式版 `操作说明.txt`。

## 本地开发环境

固定 Python/打包环境位置：

- Python：`D:\D\Python311\python.exe`
- 虚拟环境：`D:\D\PythonBuildEnv\venvs\genpao-browser`

首次准备：

```powershell
D:\D\Python311\python.exe -m venv D:\D\PythonBuildEnv\venvs\genpao-browser
D:\D\PythonBuildEnv\venvs\genpao-browser\Scripts\python.exe -m pip install -r requirements.txt
```

## 打包 exe

```powershell
D:\D\PythonBuildEnv\venvs\genpao-browser\Scripts\python.exe -m PyInstaller --clean --noconfirm 跟跑助手.spec
```

输出文件：

```text
dist\跟跑助手.exe
```

正式发布时，将 `dist\跟跑助手.exe` 复制为根目录 `跟跑助手.exe`，再制作正式版 zip。

## 正式版 zip 内容

正式版压缩包：

```text
跟跑浏览器正式版vV1.0.8（pc 金金村专用 群号：950610825）.zip
```

压缩包内只放：

```text
跟跑助手.exe
hotkeys.json
操作说明.txt
```

不内置 `data/`，因为它可能包含 Cookie、登录态、浏览历史等隐私数据。用户首次运行后会自动生成。

## 不提交到 GitHub 的内容

- `data/`：WebView2 用户数据，可能包含缓存、Cookie、登录态和浏览记录。
- `*.exe`、`*.zip`：本地发布产物。
- `build/`、`dist/`：PyInstaller 构建中间目录。
- `debug.log`、`*.log`：本地运行日志。
