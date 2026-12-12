# -*- coding: utf-8 -*-
"""在 WinForms UI 线程里设置窗口 TopMost。

**独立模块是故意的**：委托的目标函数如果定义在 `__main__`（main.py）里，PyInstaller
打包版关窗时 pythonnet 关停会卡死（实测：窗口 1 秒就消失，进程 100 秒退不出去）。
pywebview 自己造的委托都在 `webview.*` 模块里，从来没这问题，所以这里也按同样方式放。

用法（从任意后台线程）：
    topmost_ui.set_topmost(native_form, True)
"""
import clr  # noqa: F401  # 由 pywebview 载入的 .NET 运行时
from System import Action


def _apply_topmost(native_form, value):
    native_form.TopMost = bool(value)


def set_topmost(native_form, value):
    """把 `Form.TopMost = value` 投递到 UI 线程执行（阻塞到执行完）。

    从非 UI 线程直接改这个属性会让消息循环死锁（"未响应"），必须走 Invoke。
    """
    if native_form is None:
        return False
    if native_form.InvokeRequired:
        native_form.Invoke(Action(lambda: _apply_topmost(native_form, value)))
    else:
        _apply_topmost(native_form, value)
    return True
