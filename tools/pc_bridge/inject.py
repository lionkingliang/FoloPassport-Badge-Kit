"""把识别文本交付给电脑：写入剪贴板，Windows 下可模拟 Ctrl+V 粘贴到当前前台窗口。"""

from __future__ import annotations

import sys
import time

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
VK_Z = 0x5A
VK_RETURN = 0x0D
KEYEVENTF_KEYUP = 0x0002


def deliver_text(text: str, auto_paste: bool = True) -> str:
    """写入剪贴板；auto_paste 为真时再粘贴到当前前台窗口。

    返回 "clipboard+paste" / "clipboard" / "unsupported"。
    """
    if sys.platform != "win32":
        return "unsupported"
    copy_to_clipboard(text)
    if not auto_paste:
        return "clipboard"
    time.sleep(0.05)
    paste_from_clipboard()
    return "clipboard+paste"


def copy_to_clipboard(text: str) -> None:
    if sys.platform != "win32":
        raise OSError("剪贴板写入仅支持 Windows")
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.restype = ctypes.c_int

    data = (text + "\0").encode("utf-16-le")
    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        raise OSError("无法打开剪贴板")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise OSError("剪贴板内存分配失败")
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            raise OSError("剪贴板内存锁定失败")
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            raise OSError("写入剪贴板失败")
    finally:
        user32.CloseClipboard()


def get_clipboard_text() -> str:
    """读取剪贴板文本（用于验证）。非 Windows 返回空串。"""
    if sys.platform != "win32":
        return ""
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def paste_from_clipboard() -> None:
    if sys.platform != "win32":
        raise OSError("模拟粘贴仅支持 Windows")
    _send_ctrl_key(VK_V)


def undo_last() -> None:
    """模拟 Ctrl+Z，撤销当前前台窗口最近一次操作（用于撤销刚粘贴的文本）。"""
    if sys.platform != "win32":
        raise OSError("模拟撤销仅支持 Windows")
    _send_ctrl_key(VK_Z)


def send_enter() -> None:
    """模拟按下回车键（向当前前台窗口发送消息，如聊天窗口）。"""
    if sys.platform != "win32":
        raise OSError("模拟发送仅支持 Windows")
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint,
                                   ctypes.c_size_t]
    user32.keybd_event(VK_RETURN, 0, 0, 0)
    user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)


def _send_ctrl_key(vk: int) -> None:
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint,
                                   ctypes.c_size_t]
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
