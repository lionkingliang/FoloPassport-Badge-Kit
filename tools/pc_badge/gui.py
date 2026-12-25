#!/usr/bin/env python3
"""FoloPassport 工牌与语音 —— 电脑端图形界面（tkinter，纯标准库）。

用法：
  python tools/pc_badge/gui.py
  python tools/pc_badge/voice_bridge.py --gui
"""

from __future__ import annotations

import copy
import importlib.util
import os
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

if getattr(sys, "frozen", False):
    # PyInstaller 打包后：配置、卡片缓存与日志放在 exe 所在目录（便携模式）。
    HERE = Path(sys.executable).resolve().parent
else:
    HERE = Path(__file__).resolve().parent
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))

import asr  # noqa: E402
import asr_assets  # noqa: E402
import asr_manager  # noqa: E402
import badge_api  # noqa: E402
import badge_ble  # noqa: E402
import flash as bridge_flash  # noqa: E402
import settings as bridge_settings  # noqa: E402
import voice_bridge  # noqa: E402

# 配色（随身工牌新界面：暖白底 + 深墨绿主色）
BG = "#f1f5f3"
CARD = "#ffffff"
BORDER = "#dfe9e5"
TEXT = "#142722"
MUTED = "#7b8d88"
ACCENT = "#146b5a"
ACCENT_ACTIVE = "#0e574a"
ACCENT_DISABLED = "#9cc2b9"
GREEN = "#15803d"
AMBER = "#b45309"
RED = "#b91c1c"
RED_SOFT = "#f5a3a3"

# 工牌设备连接方式
BADGE_LINK_BLE = "蓝牙（无需热点）"
BADGE_LINK_HTTP = "Wi-Fi 热点（192.168.4.1）"

#: 状态 → (标题, 颜色, 说明)
STATE_STYLE = {
    "stopped": ("未启动", MUTED, "点击「开始聆听」连接设备"),
    "stopping": ("正在停止…", MUTED, "正在断开设备连接"),
    "scanning": ("正在搜索设备…", ACCENT, "请确认设备已开机并靠近电脑"),
    "searching": ("等待设备…", AMBER, "未找到设备，会自动重试；请确认设备已开机"),
    "connecting": ("正在连接…", ACCENT, "正在建立蓝牙连接"),
    "connected": ("已连接", GREEN, "按住设备上的 OK 键说话，松开后自动识别并粘贴；上键发送，下键清屏"),
    "recording": ("正在聆听…", RED, "松开 OK 键结束录音并自动识别"),
    "processing": ("正在识别…", ACCENT, "请稍候"),
    "error": ("连接异常", RED, "请检查设备与蓝牙连接"),
}


def pick_font(root: tk.Misc) -> str:
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        return "TkDefaultFont"
    for name in (
        "Microsoft YaHei UI",
        "Microsoft YaHei",
        "PingFang SC",
        "Noto Sans CJK SC",
        "WenQuanYi Micro Hei",
        "SimHei",
    ):
        if name in families:
            return name
    return "TkDefaultFont"


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


class App:
    def __init__(self, root: tk.Tk, config_path: Path) -> None:
        self.root = root
        self.config_path = config_path
        self.events: queue.Queue = queue.Queue()
        self.runner = voice_bridge.BridgeRunner(on_event=self.events.put)

        self.load_error = ""
        try:
            self.cfg = voice_bridge.load_config(
                str(config_path) if config_path.exists() else None
            )
        except SystemExit as exc:
            self.cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
            self.load_error = str(exc)

        self.base_state = "stopped"
        self.detail = ""
        self.recording = False
        self.rec_start: float | None = None
        self.processing = False
        self.processing_stage = ""
        self._stopping = False
        self._pending_restart = False
        self._listen_pending = False
        self._flashing = False
        self._flash_ports: list[dict] = []
        self._tray_icon = None
        self.history: list[dict] = []
        self.last_text = ""

        # 工牌卡片：本地缓存文件与内存状态（读取设备或离线编辑）
        self.badge_file = HERE / "badge_cards.json"
        self.badge_state = badge_api.default_state()
        self.badge_edit_index = 0
        self.badge_is_new = False
        self.badge_online = False
        self._badge_loading = False
        self.badge_image_bytes = None
        self.badge_image_slot = -1
        self.badge_image_photo = None
        self.badge_image_kind = "image"
        self.badge_contact_rows: list[dict] = []
        self._badge_image_seq = 0
        self.ui_scale = 1.0
        self._scroll_canvases: list[tk.Canvas] = []
        self._badge_body = None
        self._badge_body_mode = ""
        self._badge_left = None
        self._badge_edit = None
        self._badge_nfc = None
        self.badge_link = badge_ble.BleLink(on_state=self._on_badge_link_state)

        self.font_family = pick_font(root)
        self.f_title = tkfont.Font(root, family=self.font_family, size=16, weight="bold")
        self.f_state = tkfont.Font(root, family=self.font_family, size=12, weight="bold")
        self.f_body = tkfont.Font(root, family=self.font_family, size=10)
        self.f_small = tkfont.Font(root, family=self.font_family, size=9)
        self.f_result = tkfont.Font(root, family=self.font_family, size=13)
        self.f_log = tkfont.Font(root, family=self.font_family, size=9)

        self._build_style()
        self._build_ui()
        self._load_form(self.cfg)
        self._init_flash_tab()
        self._badge_init()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_status()
        self._update_controls()
        self._log("界面已就绪。点击「开始聆听」连接设备。")
        pcfg = self.cfg.get("polish") or {}
        if pcfg.get("enabled"):
            self._log(
                f"文本润色：已启用（模型 {pcfg.get('model') or 'deepseek-chat'}，"
                f"接口 {pcfg.get('base_url') or ''}）"
            )
        else:
            self._log("文本润色：未启用（可在设置页开启）")
        if self.load_error:
            self._log(f"配置文件读取失败，已使用默认设置: {self.load_error}")
            self._flash_hint("配置文件解析失败，已使用默认设置")
        if importlib.util.find_spec("bleak") is None:
            msg = "未检测到 bleak 依赖，需先执行: pip install -r tools/pc_badge/requirements.txt"
            self._log(msg)
            self._flash_hint(msg)
        self._poll()
        self._tick()

    # ---------- 样式与布局 ----------
    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        rowheight = max(26, int(self.f_body.metrics("linespace") * 1.7))
        style.configure(".", font=self.f_body, background=BG, foreground=TEXT)
        style.configure("TButton", font=self.f_body, padding=(12, 6), background="#ffffff",
                        foreground=TEXT, bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD)
        style.map("TButton", background=[("active", "#e9eef7")],
                  foreground=[("disabled", "#9aa3af")])
        style.configure("Accent.TButton", font=self.f_state, background=ACCENT,
                        foreground="#ffffff", padding=(20, 8), borderwidth=0,
                        bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT)
        style.map("Accent.TButton",
                  background=[("active", ACCENT_ACTIVE), ("disabled", ACCENT_DISABLED)],
                  foreground=[("disabled", "#ffffff")])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", font=self.f_body, padding=(18, 7),
                        background="#e8ecf2", foreground=MUTED)
        style.map("TNotebook.Tab", background=[("selected", CARD)],
                  foreground=[("selected", ACCENT)])
        style.configure("Treeview", font=self.f_body, rowheight=rowheight, background=CARD,
                        fieldbackground=CARD, foreground=TEXT, borderwidth=0)
        style.configure("Treeview.Heading", font=self.f_small, background="#eef1f5",
                        foreground=MUTED, relief="flat")
        style.map("Treeview", background=[("selected", "#dbe7ff")],
                  foreground=[("selected", TEXT)])
        style.configure("Card.TCheckbutton", background=CARD, foreground=TEXT, font=self.f_body)
        style.map("Card.TCheckbutton", background=[("active", CARD)])
        style.configure("Card.TRadiobutton", background=CARD, foreground=TEXT, font=self.f_body)
        style.map("Card.TRadiobutton", background=[("active", CARD)])
        style.configure("TEntry", padding=(6, 4))
        style.configure("TCombobox", padding=(6, 4))
        style.configure("Vertical.TScrollbar", background="#d7dce3", troughcolor=CARD)

    def _make_card(self, parent: tk.Misc) -> tk.Frame:
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)

    def _make_scroll_area(self, parent: tk.Misc, padx: int = 0, pady: int = 0,
                          on_resize=None) -> tk.Frame:
        """创建带纵向滚动条的页面容器，返回内层 Frame（内容宽度跟随窗口）。"""
        canvas = tk.Canvas(parent, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        inner = tk.Frame(canvas, bg=BG, padx=padx, pady=pady)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

        def _on_canvas_configure(event) -> None:
            canvas.itemconfigure(win, width=max(1, event.width))
            if on_resize is not None:
                try:
                    on_resize(event.width)
                except Exception:  # noqa: BLE001
                    pass

        canvas.bind("<Configure>", _on_canvas_configure)
        self._scroll_canvases.append(canvas)
        return inner

    def _on_scroll_wheel(self, event) -> None:
        """统一切换各页面滚动：滚轮在哪个可滚动页面上就滚动该页。"""
        if isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Treeview)):
            return
        if not self._scroll_canvases:
            return
        try:
            x, y = event.x_root, event.y_root
            canvas = None
            for c in self._scroll_canvases:
                if not c.winfo_ismapped():
                    continue
                cx, cy = c.winfo_rootx(), c.winfo_rooty()
                if cx <= x <= cx + c.winfo_width() and cy <= y <= cy + c.winfo_height():
                    canvas = c
                    break
            if canvas is None:
                return
            first, last = canvas.yview()
            if first <= 0.0 and last >= 1.0:
                return
            canvas.yview_scroll(int(-event.delta / 120), "units")
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=BG)
        container.pack(fill="both", expand=True, padx=14, pady=12)
        container.grid_rowconfigure(1, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._build_header(container)

        self.notebook = ttk.Notebook(container)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self._build_badge_tab(self.notebook)
        self._build_main_tab(self.notebook)
        self._build_settings_tab(self.notebook)
        self._build_flash_tab(self.notebook)
        self._build_log_tab(self.notebook)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.root.bind_all("<MouseWheel>", self._on_scroll_wheel)

        footer = tk.Frame(container, bg=BG)
        footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.hint_label = tk.Label(footer, text="", font=self.f_small, bg=BG, fg=MUTED,
                                   anchor="w", justify="left")
        self.hint_label.pack(side="left", fill="x", expand=True)
        tk.Label(footer, text=f"配置：{self.config_path}", font=self.f_small, bg=BG,
                 fg=MUTED).pack(side="right")

    def _build_header(self, parent: tk.Misc) -> None:
        header = tk.Frame(parent, bg=BG)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        header.grid_columnconfigure(0, weight=1)

        title_box = tk.Frame(header, bg=BG)
        title_box.grid(row=0, column=0, sticky="w")
        tk.Label(title_box, text="FoloPassport 工牌与语音", font=self.f_title, bg=BG,
                 fg=TEXT).pack(anchor="w")
        self._subtitle_full = ("工牌：连接设备热点编辑卡片并生成 NFC 写卡内容 ｜ "
                               "语音：按住设备 OK 键说话，松开后自动识别并粘贴")
        self._subtitle_mid = "工牌卡片编辑与 NFC 写卡 ｜ 按住设备 OK 说话，自动识别并粘贴"
        self._subtitle_short = "工牌卡片 ｜ 语音识别输入"
        self.subtitle_label = tk.Label(title_box, text=self._subtitle_full, font=self.f_small,
                                       bg=BG, fg=MUTED)
        self.subtitle_label.pack(anchor="w", pady=(2, 0))
        header.bind("<Configure>", self._on_header_configure)

        self.listen_btn = ttk.Button(header, text="开始聆听", style="Accent.TButton",
                                     command=self._toggle_listen)
        self.listen_btn.grid(row=0, column=1, sticky="e")

    def _on_header_configure(self, event) -> None:
        scale = max(1.0, float(self.ui_scale or 1.0))
        width = int(getattr(event, "width", 0) or 0)
        if width < int(820 * scale):
            text = self._subtitle_short
        elif width < int(1120 * scale):
            text = self._subtitle_mid
        else:
            text = self._subtitle_full
        if self.subtitle_label.cget("text") != text:
            self.subtitle_label.configure(text=text)

    # ---------- 工牌卡片页 ----------
    def _badge_init(self) -> None:
        """加载本地卡片缓存并刷新界面（本地文件不存在时使用默认卡片）。"""
        try:
            state = badge_api.load_local_state(self.badge_file)
        except ValueError as exc:
            state = None
            self._log(f"工牌本地缓存读取失败，已使用默认卡片: {exc}")
        if state is not None:
            self.badge_state = state
        self.badge_edit_index = self.badge_state["selected"]
        self.badge_is_new = False
        self._badge_load_settings_form()
        self._badge_refresh_list()
        self._badge_load_form(self.badge_edit_index)
        self._log(
            f"工牌：已加载本地卡片 {len(self.badge_state['cards'])} 张"
            f"（{self.badge_file.name}）"
        )

    def _badge_conn(self, text: str, color: str) -> None:
        self.badge_conn_label.configure(text=text, fg=color)

    def _badge_use_ble(self) -> bool:
        return self.var_badge_link_mode.get() == BADGE_LINK_BLE

    def _badge_update_link_hint(self) -> None:
        ble = self._badge_use_ble()
        self.badge_url_entry.configure(state="disabled" if ble else "normal")
        if ble:
            self.badge_conn_hint.configure(
                text="蓝牙同步：设备开机并停在工牌/功能/设置界面即可（进入热点模式时蓝牙会暂停）；"
                     "先点「连接设备」建立并保持连接，之后读取/同步/保存直接复用该连接；"
                     "附近有多台 FoloPassport 时会弹窗选择并记住设备地址（语音监听共用该绑定）；"
                     "图片/大头照上传与图片预览仍需改用 Wi-Fi 热点模式。")
        else:
            self.badge_conn_hint.configure(
                text="同步到 passport：设备单击 OK 打开功能页 → 选择「热点模式」按 OK 开启 → "
                     "电脑连接 Wi-Fi FoloBadge（密码 73915284）→ 点「连接热点」或直接点「同步本地到设备」"
                     "（先点「读取设备」会用设备内容覆盖本地编辑）")
        self._badge_update_connect_button()
        self._badge_update_bind_label()

    def _badge_update_connect_button(self) -> None:
        btn = getattr(self, "badge_connect_btn", None)
        if btn is None:
            return
        if self._badge_use_ble():
            btn.configure(text="断开连接" if self.badge_link.connected else "连接设备")
        else:
            btn.configure(text="断开连接" if self.badge_online else "连接热点")

    # ---------- 设备绑定（多设备选择/记住设备地址） ----------
    def _badge_bound_address(self) -> str:
        return str(self.cfg.get("device_address") or "").strip()

    def _badge_set_device_address(self, address: str) -> None:
        addr = str(address or "").strip()
        if addr == self._badge_bound_address():
            self._badge_update_bind_label()
            return
        self.cfg["device_address"] = addr
        try:
            bridge_settings.save_config_file(self.cfg, self.config_path)
        except Exception as exc:  # noqa: BLE001
            self._log(f"保存设备绑定失败: {exc}")
        self._badge_update_bind_label()

    def _badge_update_bind_label(self) -> None:
        label = getattr(self, "badge_bind_label", None)
        if label is None:
            return
        addr = self._badge_bound_address()
        if addr:
            label.configure(
                text=f"已绑定设备：蓝牙 {badge_ble.DEVICE_NAME}（{addr}）；工牌与语音监听共用该绑定")
        else:
            label.configure(text="未绑定设备：首次连接时会自动记住所选设备，多台设备时弹窗选择")
        state = "normal" if addr else "disabled"
        for name in ("badge_rebind_btn", "badge_unbind_btn"):
            btn = getattr(self, name, None)
            if btn is not None:
                btn.configure(state=state)

    def _badge_choose_device_dialog(self, devices: list[dict],
                                    current_address: str = "") -> str | None:
        """多台设备时弹窗选择要连接/绑定的设备，返回所选地址；取消返回 None。"""
        try:
            win = tk.Toplevel(self.root)
        except tk.TclError:
            return None
        win.title("选择 FoloPassport 设备")
        win.configure(bg=BG)
        try:
            win.transient(self.root)
        except tk.TclError:
            pass
        win.resizable(False, False)
        result = {"address": None}
        tk.Label(win, text="发现多台 FoloPassport 设备，请选择要连接并记住的设备：",
                 font=self.f_body, bg=BG, fg=TEXT).pack(anchor="w", padx=16, pady=(14, 6))

        def _rssi(d: dict) -> int:
            try:
                return int(d.get("rssi", -100))
            except (TypeError, ValueError):
                return -100

        ordered = sorted(devices, key=_rssi, reverse=True)
        box = tk.Listbox(win, font=self.f_body, height=min(8, max(3, len(ordered))),
                         width=60, activestyle="none", selectmode="browse",
                         exportselection=False)
        box.pack(fill="x", padx=16, pady=(0, 6))
        current = (current_address or "").lower()
        pref = 0
        for i, d in enumerate(ordered):
            addr = str(d.get("address") or "")
            name = str(d.get("name") or badge_ble.DEVICE_NAME)
            mark = "  （已绑定）" if addr.lower() == current else ""
            box.insert(tk.END, f"{name}   {addr}   信号 {_rssi(d)} dBm{mark}")
            if addr.lower() == current:
                pref = i
        if ordered:
            box.selection_set(pref)
            box.see(pref)
        tk.Label(win, text="提示：信号数值越接近 0 通常离电脑越近；选择后会记住该设备地址。",
                 font=self.f_small, bg=BG, fg=MUTED).pack(anchor="w", padx=16)
        btns = tk.Frame(win, bg=BG)
        btns.pack(fill="x", padx=16, pady=12)

        def confirm(_event=None) -> None:
            sel = box.curselection()
            if sel:
                result["address"] = str(ordered[int(sel[0])].get("address") or "")
            win.destroy()

        ttk.Button(btns, text="连接此设备", style="Accent.TButton",
                   command=confirm).pack(side="left")
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right")
        box.bind("<Double-1>", confirm)
        win.update_idletasks()
        try:
            win.geometry(f"+{self.root.winfo_rootx() + 120}+{self.root.winfo_rooty() + 120}")
        except tk.TclError:
            pass
        try:
            win.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(win)
        return result["address"] or None

    def _badge_pick_device(self, devices: list[dict],
                           force_choose: bool = False) -> str | None:
        """在 Tk 主线程根据扫描结果选定设备地址：已绑定在线则直接用，单台自动绑定，
        多台且未绑定（或绑定不在线）时弹窗选择并记住。返回 None 表示用户取消。"""
        if not devices:
            return ""
        bound = self._badge_bound_address()
        if not force_choose:
            if bound:
                for d in devices:
                    addr = str(d.get("address") or "")
                    if addr and addr.lower() == bound.lower():
                        return addr
            if len(devices) == 1:
                addr = str(devices[0].get("address") or "")
                if addr and addr.lower() != bound.lower():
                    self._badge_set_device_address(addr)
                    self._log(f"工牌：自动绑定设备 {addr}")
                return addr
        addr = self._badge_choose_device_dialog(devices, bound)
        if addr:
            if addr.lower() != bound.lower():
                self._badge_set_device_address(addr)
                self._log(f"工牌：已绑定设备 {addr}")
        return addr

    def _badge_run_ble(self, work, on_done) -> None:
        """确保蓝牙已连接（必要时扫描并按绑定/弹窗选择设备），再在后台执行 work(link)。"""
        if self.badge_link.connected:
            self._badge_run_async(lambda: work(self.badge_link), on_done)
            return

        def scan_worker():
            return badge_ble.scan_devices(badge_ble.SCAN_TIMEOUT)

        def scan_done(devices, error):
            if error is not None:
                on_done(None, error)
                return
            if not devices:
                on_done(None, badge_api.BadgeApiError(
                    "未找到设备蓝牙广播：请确认设备已开机并停在工牌/功能/设置界面"
                    "（热点模式下蓝牙会暂停），电脑蓝牙已打开且靠近设备；"
                    "若语音监听或另一个客户端正在占用，请先停止"))
                return
            try:
                address = self._badge_pick_device(devices)
            except Exception as exc:  # noqa: BLE001
                on_done(None, exc)
                return
            if address is None:
                self._badge_conn("已取消连接设备", MUTED)
                self._flash_hint("已取消选择设备")
                self._badge_update_connect_button()
                return
            if not address:
                on_done(None, badge_api.BadgeApiError("所选设备地址无效"))
                return

            def connect_worker():
                return self._badge_prepare_ble_link(address)

            def connect_done(_res, error2):
                if error2 is not None:
                    self._badge_update_connect_button()
                    on_done(None, error2)
                    return
                self.badge_online = True
                self._badge_update_connect_button()
                self._badge_run_async(lambda: work(self.badge_link), on_done)

            self._badge_run_async(connect_worker, connect_done)

        self._badge_run_async(scan_worker, scan_done)

    def _badge_change_device(self) -> None:
        """忽略当前绑定重新扫描并选择设备。"""
        self._badge_conn("正在扫描附近设备…", ACCENT)
        self._flash_hint("正在扫描附近的 FoloPassport 设备…")

        def scan_worker():
            return badge_ble.scan_devices(badge_ble.SCAN_TIMEOUT)

        def scan_done(devices, error):
            if error is not None:
                self._badge_conn(f"扫描失败：{error}", RED)
                self._flash_hint(f"扫描失败：{error}")
                return
            if not devices:
                self._badge_conn("未发现 FoloPassport 设备", RED)
                self._flash_hint("未发现 FoloPassport 设备，请确认设备已开机并靠近电脑")
                return
            address = self._badge_choose_device_dialog(devices, self._badge_bound_address())
            if not address:
                self._badge_conn("已取消更换设备", MUTED)
                self._flash_hint("已取消更换设备")
                return
            old = self._badge_bound_address()
            if old and address.lower() != old.lower() and self.badge_link.connected:
                try:
                    self.badge_link.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                self.badge_online = False
            self._badge_set_device_address(address)
            self._badge_conn(f"已绑定设备：{address}", GREEN)
            self._flash_hint(f"已绑定设备 {address}；点「连接设备」完成连接")
            self._log(f"工牌：绑定设备 {address}（原 {old or '未绑定'}）")
            self._badge_update_connect_button()

        self._badge_run_async(scan_worker, scan_done)

    def _badge_unbind_device(self) -> None:
        addr = self._badge_bound_address()
        if not addr:
            return
        if self.badge_link.connected:
            try:
                self.badge_link.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self.badge_online = False
        self._badge_set_device_address("")
        self._badge_conn("已解除设备绑定", MUTED)
        self._flash_hint("已解除设备绑定；下次连接会重新选择设备")
        self._log(f"工牌：解除设备绑定 {addr}")
        self._badge_update_connect_button()

    def _on_badge_link_state(self, connected: bool, detail: str) -> None:
        """蓝牙线程回调：通过事件队列转到 Tk 主线程更新界面。"""
        self.events.put({"type": "badge_link_state",
                         "connected": bool(connected), "detail": str(detail)})

    def _badge_link_state_ui(self, connected: bool, detail: str) -> None:
        if not self._badge_use_ble():
            return
        if connected:
            self.badge_online = True
            addr = self.badge_link.address or self._badge_bound_address()
            self._badge_conn(f"已连接：蓝牙 {badge_ble.DEVICE_NAME}"
                             + (f"（{addr}）" if addr else ""), GREEN)
        else:
            self.badge_online = False
            color = MUTED if detail == "已断开连接" else RED
            self._badge_conn(f"未连接：{detail}", color)
            self._log(f"工牌：蓝牙连接状态：{detail}")
        self._badge_update_connect_button()

    def _badge_prepare_ble_link(self, address: str | None = None) -> badge_ble.BleLink:
        """在工作线程中调用：先停止占用蓝牙的语音监听，再建立/复用持久蓝牙连接。"""
        if self.runner.running:
            try:
                self.runner.stop(timeout=4.0)
            except Exception:  # noqa: BLE001
                pass
        self.badge_link.connect(address=address or self._badge_bound_address() or None)
        return self.badge_link

    def _badge_toggle_connect(self) -> None:
        use_ble = self._badge_use_ble()
        if use_ble:
            if self.badge_link.connected:
                self._badge_conn("正在断开蓝牙连接…", ACCENT)

                def worker():
                    self.badge_link.disconnect()

                def done(_result, error):
                    if error is not None:
                        self._flash_hint(f"断开失败：{error}")
                    else:
                        self.badge_online = False
                        self._badge_conn("本地模式：蓝牙已断开，编辑后保存到本地", MUTED)
                        self._flash_hint("已断开设备蓝牙连接")
                    self._badge_update_connect_button()

                self._badge_run_async(worker, done)
                return
            self._badge_conn("正在搜索并连接设备蓝牙…", ACCENT)
            self._flash_hint("正在搜索并连接设备蓝牙…")

            def done(_result, error):
                if error is not None:
                    msg = str(error)
                    self.badge_online = False
                    self._badge_conn(f"蓝牙连接失败：{msg}", RED)
                    self._flash_hint(f"蓝牙连接失败：{msg}")
                    self._log(f"工牌：蓝牙连接失败: {msg}")
                    self._badge_show_ble_help("蓝牙连接失败", f"连接失败：{msg}")
                else:
                    self.badge_online = True
                    addr = self.badge_link.address or self._badge_bound_address()
                    self._badge_conn(f"已连接：蓝牙 {badge_ble.DEVICE_NAME}"
                                     + (f"（{addr}）" if addr else ""), GREEN)
                    self._flash_hint("蓝牙已连接，设备时间已同步；可点「读取设备」或「同步本地到设备」")
                    self._log(f"工牌：蓝牙已连接 {addr or ''}".strip())
                self._badge_update_connect_button()

            self._badge_run_ble(lambda _link: None, done)
            return

        if self.badge_online:
            self.badge_online = False
            self._badge_conn("本地模式：已断开设备连接", MUTED)
            self._flash_hint("已断开设备连接（热点连接为按需连接）")
            self._badge_update_connect_button()
            return
        base = self.var_badge_device_url.get()
        self._badge_conn("正在连接设备热点…", ACCENT)
        self._flash_hint("正在连接设备热点…")

        def worker_http():
            state = badge_api.fetch_state(base, timeout=5.0)
            try:
                badge_api.sync_time(base, timeout=5.0)
            except badge_api.BadgeApiError:
                pass
            return state

        def done_http(result, error):
            if error is not None:
                msg = str(error)
                self.badge_online = False
                self._badge_conn(f"连接热点失败：{msg}", RED)
                self._flash_hint(f"连接热点失败：{msg}")
                self._badge_show_conn_help("连接热点失败", f"连接失败：{msg}")
            else:
                self.badge_online = True
                self._badge_conn(
                    f"已连接：{badge_api.normalize_base_url(base)}", GREEN)
                self._flash_hint(
                    f"已连接设备热点（{len(result.get('cards', []))} 张卡片，已校时）")
            self._badge_update_connect_button()

        self._badge_run_async(worker_http, done_http)

    def _badge_on_link_changed(self, _event=None) -> None:
        if self.badge_link.connected:
            try:
                self.badge_link.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self.badge_online = False
        self._badge_update_link_hint()
        self._badge_conn("本地模式：已切换连接方式，点「连接设备」或「读取设备」连接设备", MUTED)
        if self.badge_image_slot >= 0 and self.badge_image_bytes is None:
            self._badge_reset_image_view()
            self._badge_maybe_load_image_preview()

    def _badge_relayout(self, width: int) -> None:
        """工牌页随窗口宽度自适应：足够宽时三栏并排，较窄时改为单栏纵向排列。"""
        body = self._badge_body
        if body is None or self._badge_left is None:
            return
        scale = max(1.0, float(self.ui_scale or 1.0))
        mode = "narrow" if width < int(900 * scale) else "wide"
        if mode == self._badge_body_mode:
            return
        self._badge_body_mode = mode
        left, edit, nfc = self._badge_left, self._badge_edit, self._badge_nfc
        for w in (left, edit, nfc):
            w.grid_forget()
        if mode == "narrow":
            body.grid_columnconfigure(0, weight=1, minsize=0)
            body.grid_columnconfigure(1, weight=0, minsize=0)
            body.grid_columnconfigure(2, weight=0, minsize=0)
            left.grid(row=0, column=0, sticky="ew")
            edit.grid(row=1, column=0, sticky="ew", pady=(10, 0))
            nfc.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        else:
            body.grid_columnconfigure(0, weight=0, minsize=int(290 * scale))
            body.grid_columnconfigure(1, weight=1, minsize=0)
            body.grid_columnconfigure(2, weight=1, minsize=0)
            left.grid(row=0, column=0, sticky="nsew")
            edit.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
            nfc.grid(row=0, column=2, sticky="nsew", padx=(10, 0))

    def _badge_show_ble_help(self, title: str, message: str) -> None:
        messagebox.showinfo(
            title,
            f"{message}\n\n蓝牙同步步骤：\n"
            "1. 确认设备已开机并停在工牌主界面（或功能页/设置页；热点模式下蓝牙暂停）；\n"
            "2. 确认电脑蓝牙已打开，设备靠近电脑（1 米内更稳）；\n"
            "3. 若另一个客户端窗口或「语音输入」正在占用蓝牙，请先退出/停止"
            "（点「连接设备」时会自动停止语音监听）；\n"
            "4. 点击「连接设备」建立并保持连接，或直接点「读取设备」/「同步本地到设备」；\n"
            "5. 附近有多台 FoloPassport 时，连接时会弹窗选择并记住设备地址（工牌与语音监听共用）；"
            "可在工牌页「更换设备」重新选择或「解除绑定」。\n\n"
            "说明：设备作为蓝牙外设只能被动等待电脑连接，无法主动连接电脑；"
            "图片/大头照上传仍需设备进入热点模式。",
            parent=self.root)

    def _badge_show_conn_help(self, title: str, message: str) -> None:
        messagebox.showinfo(
            title,
            f"{message}\n\n同步到 passport 的步骤：\n"
            "1. 在设备工牌界面单击 OK 打开功能页；\n"
            "2. 上/下键选择「热点模式」，按 OK 开启（设备屏幕显示热点已开启）；\n"
            "3. 电脑连接 Wi-Fi：FoloBadge，密码 73915284；\n"
            "4. 回到本页面直接点「同步本地到设备」，把本地编辑写入设备。\n\n"
            "注意：不要先点「读取设备」，它会用设备里的卡片覆盖本地编辑。\n"
            "说明：工牌卡片通过设备 Wi-Fi 热点 HTTP 接口同步；USB 串口只用于烧录固件和查看启动日志。",
            parent=self.root)

    def _build_badge_tab(self, notebook: ttk.Notebook) -> None:
        outer = tk.Frame(notebook, bg=BG)
        notebook.add(outer, text="工牌卡片")
        tab = self._make_scroll_area(outer, padx=12, pady=12,
                                     on_resize=self._badge_relayout)
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)

        # 连接卡
        conn = self._make_card(tab)
        conn.grid(row=0, column=0, sticky="ew")
        cinner = tk.Frame(conn, bg=CARD, padx=14, pady=10)
        cinner.pack(fill="both", expand=True)
        cinner.grid_columnconfigure(1, weight=1)
        tk.Label(cinner, text="连接方式", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        self.var_badge_link_mode = tk.StringVar(value=BADGE_LINK_BLE)
        self.badge_link_combo = ttk.Combobox(
            cinner, textvariable=self.var_badge_link_mode, state="readonly", width=24,
            values=[BADGE_LINK_BLE, BADGE_LINK_HTTP])
        self.badge_link_combo.grid(row=0, column=1, sticky="w")
        self.badge_link_combo.bind("<<ComboboxSelected>>", self._badge_on_link_changed)
        self.badge_connect_btn = ttk.Button(cinner, text="连接设备",
                                            command=self._badge_toggle_connect)
        self.badge_connect_btn.grid(row=0, column=2, padx=(8, 0))
        self.badge_read_btn = ttk.Button(cinner, text="读取设备",
                                         command=self._badge_read_device)
        self.badge_read_btn.grid(row=0, column=3, padx=(6, 0))
        self.badge_sync_btn = ttk.Button(cinner, text="同步本地到设备",
                                         command=self._badge_sync_to_device)
        self.badge_sync_btn.grid(row=0, column=4, padx=(6, 0))
        tk.Label(cinner, text="设备地址", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        self.var_badge_device_url = tk.StringVar(value=badge_api.DEFAULT_DEVICE_URL)
        self.badge_url_entry = ttk.Entry(
            cinner, textvariable=self.var_badge_device_url, state="disabled")
        self.badge_url_entry.grid(row=1, column=1, columnspan=4, sticky="ew", pady=(6, 0))
        self.badge_conn_label = tk.Label(
            cinner,
            text="本地模式：编辑后保存到本地 badge_cards.json；选择连接方式后点「连接设备」或「读取设备」",
            font=self.f_small, bg=CARD, fg=MUTED, anchor="w", justify="left")
        self.badge_conn_label.grid(row=2, column=0, columnspan=5, sticky="ew", pady=(6, 0))
        self.badge_conn_hint = tk.Label(
            cinner, text="", font=self.f_small, bg=CARD, fg=MUTED, anchor="w",
            justify="left", wraplength=960)
        self.badge_conn_hint.grid(row=3, column=0, columnspan=5, sticky="ew", pady=(2, 0))
        bindrow = tk.Frame(cinner, bg=CARD)
        bindrow.grid(row=4, column=0, columnspan=5, sticky="ew", pady=(6, 0))
        self.badge_bind_label = tk.Label(
            bindrow, text="", font=self.f_small, bg=CARD, fg=MUTED, anchor="w",
            justify="left")
        self.badge_bind_label.pack(side="left", fill="x", expand=True)
        self.badge_unbind_btn = ttk.Button(bindrow, text="解除绑定",
                                           command=self._badge_unbind_device)
        self.badge_unbind_btn.pack(side="right")
        self.badge_rebind_btn = ttk.Button(bindrow, text="更换设备",
                                           command=self._badge_change_device)
        self.badge_rebind_btn.pack(side="right", padx=(0, 6))
        self._badge_update_link_hint()

        # 三栏主体：左 = 卡片列表 + 设备设置；中 = 卡片编辑；右 = NFC 写卡内容
        body = tk.Frame(tab, bg=BG)
        body.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        body.grid_columnconfigure(0, weight=0, minsize=int(290 * self.ui_scale))
        body.grid_columnconfigure(1, weight=1)
        body.grid_columnconfigure(2, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self._badge_body = body

        # ---- 左栏 ----
        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew")
        self._badge_left = left

        listcard = self._make_card(left)
        listcard.pack(fill="x")
        lin = tk.Frame(listcard, bg=CARD, padx=10, pady=10)
        lin.pack(fill="both", expand=True)
        tk.Label(lin, text="卡片列表", font=self.f_body, bg=CARD, fg=TEXT).pack(anchor="w")
        self.badge_list = tk.Listbox(
            lin, width=30, height=8, font=self.f_body, activestyle="none",
            selectmode="browse", exportselection=False)
        self.badge_list.pack(fill="both", expand=True, pady=(6, 6))
        self.badge_list.bind("<<ListboxSelect>>", self._badge_on_list_select)
        row1 = tk.Frame(lin, bg=CARD)
        row1.pack(fill="x")
        self.badge_new_btn = ttk.Button(row1, text="新增", width=5,
                                        command=self._badge_new_card)
        self.badge_new_btn.pack(side="left")
        self.badge_del_btn = ttk.Button(row1, text="删除", width=5,
                                        command=self._badge_delete_card)
        self.badge_del_btn.pack(side="left", padx=(6, 0))
        self.badge_show_btn = ttk.Button(row1, text="设为显示",
                                         command=self._badge_select_card)
        self.badge_show_btn.pack(side="right")
        row2 = tk.Frame(lin, bg=CARD)
        row2.pack(fill="x", pady=(6, 0))
        ttk.Button(row2, text="导入 JSON…", command=self._badge_import_json).pack(side="left")
        ttk.Button(row2, text="导出 JSON…", command=self._badge_export_json).pack(
            side="left", padx=(6, 0))
        row3 = tk.Frame(lin, bg=CARD)
        row3.pack(fill="x", pady=(6, 0))
        ttk.Button(row3, text="备份（含图片）…",
                   command=self._badge_backup_to_file).pack(side="left")
        ttk.Button(row3, text="恢复备份…",
                   command=self._badge_restore_from_file).pack(side="left", padx=(6, 0))

        setcard = self._make_card(left)
        setcard.pack(fill="x", pady=(10, 0))
        sinner = tk.Frame(setcard, bg=CARD, padx=10, pady=8)
        sinner.pack(fill="both", expand=True)
        tk.Label(sinner, text="设备设置", font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=0, column=0, columnspan=4, sticky="w")
        tk.Label(sinner, text="熄屏", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=1, column=0, sticky="w", pady=(6, 0))
        self.var_badge_timeout = tk.StringVar(
            value=badge_api.TIMEOUT_LABELS[badge_api.DEFAULT_TIMEOUT])
        self.badge_timeout_combo = ttk.Combobox(
            sinner, textvariable=self.var_badge_timeout, state="readonly", width=8,
            values=[badge_api.TIMEOUT_LABELS[v] for v in badge_api.TIMEOUT_OPTIONS])
        self.badge_timeout_combo.grid(row=1, column=1, sticky="w", padx=(6, 12), pady=(6, 0))
        tk.Label(sinner, text="亮度", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=1, column=2, sticky="w", pady=(6, 0))
        self.var_badge_brightness = tk.StringVar(value="80%")
        self.badge_brightness_combo = ttk.Combobox(
            sinner, textvariable=self.var_badge_brightness, state="readonly", width=5,
            values=[f"{v}%" for v in badge_api.BRIGHTNESS_OPTIONS])
        self.badge_brightness_combo.grid(row=1, column=3, sticky="w", padx=(6, 0),
                                          pady=(6, 0))
        # 工牌左上角日期时间显示选项
        self.var_badge_show_date = tk.BooleanVar(
            value=badge_api.DEFAULT_SHOW_DATE)
        self.var_badge_show_lunar = tk.BooleanVar(
            value=badge_api.DEFAULT_SHOW_LUNAR)
        self.var_badge_time_mode = tk.StringVar(
            value=badge_api.TIME_MODE_LABELS[badge_api.DEFAULT_TIME_MODE])
        tk.Checkbutton(sinner, text="显示日期", variable=self.var_badge_show_date,
                       font=self.f_small, bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, highlightthickness=0, bd=0).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        tk.Checkbutton(sinner, text="显示农历", variable=self.var_badge_show_lunar,
                       font=self.f_small, bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, highlightthickness=0, bd=0).grid(
            row=2, column=2, columnspan=2, sticky="w", pady=(6, 0))
        tk.Label(sinner, text="时间", font=self.f_small, bg=CARD, fg=TEXT).grid(
            row=3, column=0, sticky="w", pady=(4, 0))
        self.badge_time_mode_combo = ttk.Combobox(
            sinner, textvariable=self.var_badge_time_mode, state="readonly", width=9,
            values=[badge_api.TIME_MODE_LABELS[v] for v in badge_api.TIME_MODE_OPTIONS])
        self.badge_time_mode_combo.grid(row=3, column=1, columnspan=3, sticky="w",
                                        padx=(6, 0), pady=(4, 0))
        self.badge_save_settings_btn = ttk.Button(sinner, text="保存设置",
                                                  command=self._badge_save_settings)
        self.badge_save_settings_btn.grid(row=4, column=0, columnspan=4, sticky="ew",
                                          pady=(8, 0))
        tk.Label(sinner, text="同时保存到设备 NVS 与本地缓存；离线时只更新本地。保存/读取/同步时会自动把电脑时间同步到设备。",
                 font=self.f_small, bg=CARD, fg=MUTED, anchor="w", justify="left",
                 wraplength=250).grid(row=5, column=0, columnspan=4, sticky="w",
                                      pady=(6, 0))

        # ---- 中栏：卡片编辑 ----
        right = self._make_card(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self._badge_edit = right
        rinner = tk.Frame(right, bg=CARD, padx=14, pady=10)
        rinner.pack(fill="both", expand=True)
        rinner.grid_columnconfigure(1, weight=1)
        self.badge_form_title = tk.Label(rinner, text="卡片编辑", font=self.f_body,
                                         bg=CARD, fg=TEXT)
        self.badge_form_title.grid(row=0, column=0, sticky="w")
        self.badge_form_state = tk.Label(rinner, text="", font=self.f_small,
                                         bg=CARD, fg=MUTED)
        self.badge_form_state.grid(row=0, column=1, sticky="e")

        type_labels = [badge_api.TYPE_NAMES[i] for i in badge_api.TYPE_DISPLAY_ORDER]
        self.var_badge_type = tk.StringVar(value=type_labels[0])
        self.var_badge_title = tk.StringVar()
        self.var_badge_name = tk.StringVar()
        self.var_badge_org = tk.StringVar()
        self.var_badge_role = tk.StringVar()
        self.var_badge_tel = tk.StringVar()
        self.var_badge_email = tk.StringVar()
        self.var_badge_url = tk.StringVar()
        self.var_badge_ssid = tk.StringVar()
        self.var_badge_pass = tk.StringVar()
        self.var_badge_wenc = tk.StringVar(value=badge_api.WIFI_ENC_NAMES[0])

        tk.Label(rinner, text="类型", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=1, column=0, sticky="w", pady=2, padx=(0, 8))
        self.badge_type_combo = ttk.Combobox(
            rinner, textvariable=self.var_badge_type, values=type_labels,
            state="readonly")
        self.badge_type_combo.grid(row=1, column=1, sticky="ew", pady=2)
        self.badge_type_combo.bind("<<ComboboxSelected>>",
                                   lambda *_: self._badge_on_type_changed())
        self.badge_title_label = tk.Label(rinner, text="卡片标题", font=self.f_body,
                                          bg=CARD, fg=TEXT)
        self.badge_title_label.grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
        self.badge_title_entry = ttk.Entry(rinner, textvariable=self.var_badge_title)
        self.badge_title_entry.grid(row=2, column=1, sticky="ew", pady=2)

        # 字段控件：按卡片类型显示/隐藏
        self.badge_field_widgets: dict[str, tuple] = {}

        def add_field(key: str, label_text: str, var: tk.Variable, sticky_label: str = "w"):
            row = 3 + len(self.badge_field_widgets)
            lb = tk.Label(rinner, text=label_text, font=self.f_body, bg=CARD, fg=TEXT)
            lb.grid(row=row, column=0, sticky=sticky_label, pady=2, padx=(0, 8))
            en = ttk.Entry(rinner, textvariable=var)
            en.grid(row=row, column=1, sticky="ew", pady=2)
            self.badge_field_widgets[key] = (row, lb, en, sticky_label)

        add_field("name", "姓名", self.var_badge_name)
        add_field("org", "部门", self.var_badge_org)
        add_field("role", "岗位", self.var_badge_role)
        add_field("tel", "电话号码", self.var_badge_tel)
        add_field("url", "网址", self.var_badge_url)
        add_field("ssid", "网络名称", self.var_badge_ssid)
        add_field("pass", "密码", self.var_badge_pass)

        row = 3 + len(self.badge_field_widgets)
        lb = tk.Label(rinner, text="加密方式", font=self.f_body, bg=CARD, fg=TEXT)
        lb.grid(row=row, column=0, sticky="w", pady=2, padx=(0, 8))
        wenc_combo = ttk.Combobox(rinner, textvariable=self.var_badge_wenc,
                                  values=badge_api.WIFI_ENC_NAMES, state="readonly")
        wenc_combo.grid(row=row, column=1, sticky="ew", pady=2)
        wenc_combo.bind("<<ComboboxSelected>>", lambda *_: self._badge_on_form_change())
        self.badge_field_widgets["wenc"] = (row, lb, wenc_combo, "w")

        row = 3 + len(self.badge_field_widgets)
        lb = tk.Label(rinner, text="文本", font=self.f_body, bg=CARD, fg=TEXT)
        lb.grid(row=row, column=0, sticky="nw", pady=2, padx=(0, 8))
        text_box = tk.Frame(rinner, bg=CARD)
        text_box.grid(row=row, column=1, sticky="ew", pady=2)
        self.badge_text = tk.Text(text_box, width=16, height=4, font=self.f_body,
                                  wrap="word", relief="solid", bd=1, highlightthickness=0)
        self.badge_text.pack(fill="x")
        self.badge_text.bind("<<Modified>>", self._badge_on_text_modified)
        self.badge_field_widgets["text"] = (row, lb, text_box, "nw")

        row = 3 + len(self.badge_field_widgets)
        lb = tk.Label(rinner, text="图片", font=self.f_body, bg=CARD, fg=TEXT)
        lb.grid(row=row, column=0, sticky="nw", pady=2, padx=(0, 8))
        img_box = tk.Frame(rinner, bg=CARD)
        img_box.grid(row=row, column=1, sticky="ew", pady=2)
        self.badge_image_btn = ttk.Button(img_box, text="选择图片…",
                                          command=self._badge_choose_image)
        self.badge_image_btn.pack(anchor="w")
        self.badge_image_label = tk.Label(img_box, text="未设置图片", font=self.f_small,
                                          bg=CARD, fg=MUTED, anchor="w", justify="left",
                                          wraplength=190)
        self.badge_image_label.pack(anchor="w", pady=(4, 0), fill="x")
        self.badge_image_preview = tk.Label(img_box, bg=CARD)
        self.badge_image_preview.pack(anchor="w", pady=(4, 0))
        self.badge_field_widgets["image"] = (row, lb, img_box, "nw")

        # 联系方式卡片：自定义字段编辑
        self.badge_contact_row = 3 + len(self.badge_field_widgets)
        self.badge_contact_frame = tk.Frame(rinner, bg=CARD)
        self.badge_contact_frame.grid(row=self.badge_contact_row, column=0, columnspan=2,
                                      sticky="ew", pady=(4, 2))
        tk.Label(self.badge_contact_frame,
                 text="联系方式已从个人名片独立出来；字段名与内容都可自由修改，最多 6 项。",
                 font=self.f_small, bg=CARD, fg=MUTED, anchor="w", justify="left",
                 wraplength=430).pack(fill="x")
        self.badge_contact_list = tk.Frame(self.badge_contact_frame, bg=CARD)
        self.badge_contact_list.pack(fill="x", pady=(6, 4))
        self.badge_contact_add_btn = ttk.Button(
            self.badge_contact_frame, text="＋ 添加字段",
            command=lambda: self._badge_contact_add_row("", "", focus=True))
        self.badge_contact_add_btn.pack(anchor="w")
        self.badge_contact_frame.grid_remove()

        btnrow = tk.Frame(rinner, bg=CARD)
        btnrow.grid(row=self.badge_contact_row + 1, column=0, columnspan=2,
                    sticky="ew", pady=(8, 0))
        self.badge_save_btn = ttk.Button(btnrow, text="保存卡片", style="Accent.TButton",
                                         command=self._badge_save_card)
        self.badge_save_btn.pack(side="left")
        self.badge_revert_btn = ttk.Button(btnrow, text="还原修改",
                                           command=self._badge_reload_form)
        self.badge_revert_btn.pack(side="left", padx=(6, 0))

        # ---- 右栏：NFC 写卡内容 ----
        nfccard = self._make_card(body)
        nfccard.grid(row=0, column=2, sticky="nsew", padx=(10, 0))
        self._badge_nfc = nfccard
        ninner = tk.Frame(nfccard, bg=CARD, padx=14, pady=10)
        ninner.pack(fill="both", expand=True)
        ninner.grid_columnconfigure(0, weight=1)
        nhead = tk.Frame(ninner, bg=CARD)
        nhead.grid(row=0, column=0, sticky="ew")
        tk.Label(nhead, text="NFC 写卡内容（当前编辑卡片）", font=self.f_small,
                 bg=CARD, fg=MUTED).pack(side="left")
        self.badge_nfc_size = tk.Label(nhead, text="", font=self.f_small,
                                       bg=CARD, fg=MUTED)
        self.badge_nfc_size.pack(side="right")
        self.badge_nfc_text = tk.Text(ninner, width=24, height=7, font=self.f_body,
                                      wrap="word", relief="solid", bd=1,
                                      highlightthickness=0)
        self.badge_nfc_text.grid(row=1, column=0, sticky="ew", pady=(6, 4))
        nbtn = tk.Frame(ninner, bg=CARD)
        nbtn.grid(row=2, column=0, sticky="ew")
        self.badge_copy_nfc_btn = ttk.Button(nbtn, text="复制整段内容",
                                             command=self._badge_copy_nfc)
        self.badge_copy_nfc_btn.pack(side="left")
        self.badge_nfc_type = tk.Label(nbtn, text="", font=self.f_small,
                                       bg=CARD, fg=MUTED)
        self.badge_nfc_type.pack(side="right")
        self.badge_nfc_hint = tk.Label(ninner, text="", font=self.f_small,
                                       bg=CARD, fg=MUTED, anchor="w", justify="left",
                                       wraplength=320)
        self.badge_nfc_hint.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.badge_nfc_fields_frame = tk.Frame(ninner, bg=CARD)
        self.badge_nfc_fields_frame.grid(row=4, column=0, sticky="ew", pady=(4, 0))
        self._badge_nfc_field_rows: list[tuple] = []
        for _ in range(8):
            rowf = tk.Frame(self.badge_nfc_fields_frame, bg=CARD)
            key_lb = tk.Label(rowf, text="", font=self.f_small, bg=CARD, fg=MUTED,
                              width=8, anchor="w")
            key_lb.pack(side="left")
            var = tk.StringVar()
            val_lb = tk.Label(rowf, textvariable=var, font=self.f_small, bg=CARD,
                              fg=TEXT, anchor="w", wraplength=190, justify="left")
            val_lb.pack(side="left", fill="x", expand=True)
            btn = ttk.Button(rowf, text="复制", width=5,
                             command=lambda v=var: self._copy_text(v.get(), "字段内容"))
            btn.pack(side="right")
            self._badge_nfc_field_rows.append((key_lb, val_lb, btn, var, rowf))

        for var in (self.var_badge_type, self.var_badge_title, self.var_badge_name,
                    self.var_badge_org, self.var_badge_role, self.var_badge_tel,
                    self.var_badge_email, self.var_badge_url, self.var_badge_ssid,
                    self.var_badge_pass, self.var_badge_wenc):
            var.trace_add("write", lambda *_: self._badge_on_form_change())

    # ---------- 工牌：表单与 NFC 预览 ----------
    def _badge_form_type(self) -> int:
        try:
            return badge_api.TYPE_NAMES.index(self.var_badge_type.get())
        except ValueError:
            return 0

    def _badge_form_wenc(self) -> int:
        try:
            return badge_api.WIFI_ENC_NAMES.index(self.var_badge_wenc.get())
        except ValueError:
            return 0

    def _badge_contact_add_row(self, label: str = "", value: str = "",
                               focus: bool = False) -> None:
        if len(self.badge_contact_rows) >= badge_api.CONTACT_MAX_FIELDS:
            self._flash_hint("联系方式最多添加 6 个字段")
            return
        row = tk.Frame(self.badge_contact_list, bg=CARD)
        drag = tk.Label(row, text="⋮⋮", font=self.f_small, bg=CARD, fg="#a7bab4", width=2)
        drag.pack(side="left")
        var_l = tk.StringVar(value=label)
        var_v = tk.StringVar(value=value)
        ent_l = ttk.Entry(row, textvariable=var_l, width=10)
        ent_l.pack(side="left", padx=(2, 4))
        ent_v = ttk.Entry(row, textvariable=var_v)
        ent_v.pack(side="left", fill="x", expand=True, padx=(0, 4))
        item = {"frame": row, "label_var": var_l, "value_var": var_v,
                "label_entry": ent_l, "value_entry": ent_v}
        tk.Button(row, text="↑", font=self.f_small, bg="#eef4f2", fg=TEXT,
                  relief="flat", width=2, cursor="hand2",
                  command=lambda it=item: self._badge_contact_move(it, -1)
                  ).pack(side="left", padx=1)
        tk.Button(row, text="↓", font=self.f_small, bg="#eef4f2", fg=TEXT,
                  relief="flat", width=2, cursor="hand2",
                  command=lambda it=item: self._badge_contact_move(it, 1)
                  ).pack(side="left", padx=1)
        tk.Button(row, text="×", font=self.f_small, bg="#fbf0ee", fg=RED,
                  relief="flat", width=2, cursor="hand2",
                  command=lambda it=item: self._badge_contact_remove(it)
                  ).pack(side="left", padx=(1, 0))
        self.badge_contact_rows.append(item)
        var_l.trace_add("write", lambda *_: self._badge_on_form_change())
        var_v.trace_add("write", lambda *_: self._badge_on_form_change())
        self._badge_contact_repack()
        self._badge_on_form_change()
        if focus:
            ent_l.focus_set()

    def _badge_contact_repack(self) -> None:
        for item in self.badge_contact_rows:
            item["frame"].pack_forget()
        for i, item in enumerate(self.badge_contact_rows):
            item["frame"].pack(fill="x", pady=3)
        self.badge_contact_add_btn.configure(
            state="disabled" if len(self.badge_contact_rows) >= badge_api.CONTACT_MAX_FIELDS
            else "normal")

    def _badge_contact_move(self, item: dict, delta: int) -> None:
        try:
            i = self.badge_contact_rows.index(item)
        except ValueError:
            return
        j = i + delta
        if not 0 <= j < len(self.badge_contact_rows):
            return
        rows = self.badge_contact_rows
        rows[i], rows[j] = rows[j], rows[i]
        self._badge_contact_repack()
        self._badge_on_form_change()

    def _badge_contact_remove(self, item: dict) -> None:
        try:
            self.badge_contact_rows.remove(item)
        except ValueError:
            return
        item["frame"].destroy()
        self._badge_contact_repack()
        self._badge_on_form_change()

    def _badge_contact_clear(self) -> None:
        for item in self.badge_contact_rows:
            item["frame"].destroy()
        self.badge_contact_rows = []

    def _badge_contact_values(self) -> list[dict]:
        fields: list[dict] = []
        for item in self.badge_contact_rows:
            label = item["label_var"].get().strip()
            value = item["value_var"].get().strip()
            if not label and not value:
                continue
            fields.append({"label": label, "value": value})
        return fields

    def _badge_current_form_card(self) -> dict:
        title = self.var_badge_title.get().strip()
        ctype = self._badge_form_type()
        if ctype in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD):
            url = str(self.badge_image_slot) if self.badge_image_slot >= 0 else ""
        elif ctype == badge_api.TYPE_URL:
            url = self.var_badge_url.get()
        else:
            url = ""
        fields = self._badge_contact_values() if ctype == badge_api.TYPE_CONTACT else []
        card = badge_api.normalize_card({
            "type": ctype,
            "title": title,
            "name": self.var_badge_name.get() if ctype == badge_api.TYPE_CARD else "",
            "org": self.var_badge_org.get() if ctype == badge_api.TYPE_CARD else "",
            "role": self.var_badge_role.get() if ctype == badge_api.TYPE_CARD else "",
            "tel": self.var_badge_tel.get() if ctype == badge_api.TYPE_TEL else "",
            "email": "",
            "url": url,
            "ssid": self.var_badge_ssid.get() if ctype == badge_api.TYPE_WIFI else "",
            "pass": self.var_badge_pass.get() if ctype == badge_api.TYPE_WIFI else "",
            "wenc": self._badge_form_wenc() if ctype == badge_api.TYPE_WIFI else 0,
            "text": self.badge_text.get("1.0", "end-1c") if ctype == badge_api.TYPE_TEXT else "",
            "fields": fields,
        })
        if not title:
            # 保留空标题用于 NFC 预览，与手机网页一致；保存时会自动补为类型名。
            card["title"] = ""
        return card

    def _badge_update_type_ui(self) -> None:
        ctype = self._badge_form_type()
        self.badge_image_kind = "avatar" if ctype == badge_api.TYPE_CARD else "image"
        visible = {
            "name": ctype == 0,
            "org": ctype == 0,
            "role": ctype == 0,
            "tel": ctype == 2,
            "url": ctype == 1,
            "ssid": ctype == 3,
            "pass": ctype == 3,
            "wenc": ctype == 3,
            "text": ctype == 4,
            "image": ctype in (0, 5),
        }
        for key, (row, lb, widget, sticky_label) in self.badge_field_widgets.items():
            if visible.get(key):
                lb.grid(row=row, column=0, sticky=sticky_label, pady=2, padx=(0, 8))
                widget.grid(row=row, column=1, sticky="ew", pady=2)
            else:
                lb.grid_remove()
                widget.grid_remove()
        # 个人名片与联系方式卡片使用固定标题（个人名片 / 联系方式）
        if ctype in (badge_api.TYPE_CARD, badge_api.TYPE_CONTACT):
            self.badge_title_label.grid_remove()
            self.badge_title_entry.grid_remove()
        else:
            self.badge_title_label.grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
            self.badge_title_entry.grid(row=2, column=1, sticky="ew", pady=2)
        if ctype == badge_api.TYPE_CONTACT:
            self.badge_contact_frame.grid(row=self.badge_contact_row, column=0, columnspan=2,
                                          sticky="ew", pady=(4, 2))
        else:
            self.badge_contact_frame.grid_remove()
        img_lb = self.badge_field_widgets["image"][1]
        if ctype == badge_api.TYPE_CARD:
            img_lb.configure(text="大头照")
            self.badge_image_btn.configure(text="选择/裁剪大头照…")
        else:
            img_lb.configure(text="图片")
            self.badge_image_btn.configure(text="选择图片…")

    def _badge_mark_dirty(self) -> None:
        if self.badge_is_new:
            self.badge_form_state.configure(text="新卡片（未保存）")
        else:
            self.badge_form_state.configure(text="有未保存修改")

    def _badge_on_type_changed(self) -> None:
        ctype = self._badge_form_type()
        self.badge_image_slot = -1
        self.badge_image_bytes = None
        self.badge_image_kind = "avatar" if ctype == badge_api.TYPE_CARD else "image"
        if ctype == badge_api.TYPE_CARD:
            self.badge_title_entry.delete(0, tk.END)
        elif ctype == badge_api.TYPE_CONTACT:
            self.badge_title_entry.delete(0, tk.END)
            if not self.badge_contact_rows:
                self._badge_loading = True
                try:
                    self._badge_contact_add_row("电话", "")
                    self._badge_contact_add_row("邮箱", "")
                    self._badge_contact_repack()
                finally:
                    self._badge_loading = False
        self._badge_on_form_change()
        self._badge_reset_image_view()

    def _badge_on_form_change(self) -> None:
        if self._badge_loading:
            return
        self._badge_update_type_ui()
        self._badge_update_nfc()
        ctype = self._badge_form_type()
        if ctype in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD) and self.badge_image_bytes is None:
            noun = "大头照" if ctype == badge_api.TYPE_CARD else "图片"
            if self.badge_image_slot >= 0:
                self.badge_image_label.configure(
                    text=f"已绑定{noun}槽位 {self.badge_image_slot}")
            else:
                self.badge_image_label.configure(text=f"未设置{noun}，选择后保存时上传")
        self._badge_mark_dirty()

    def _badge_on_text_modified(self, _event=None) -> None:
        if not self.badge_text.edit_modified():
            return
        self.badge_text.edit_modified(False)
        if not self._badge_loading:
            self._badge_on_form_change()

    def _badge_update_nfc(self) -> None:
        card = self._badge_current_form_card()
        res = badge_api.build_nfc(card)
        self.badge_nfc_type.configure(text=res["type_name"])
        if res["payload"]:
            size_text = f"预计 {res['size']} / {badge_api.NTAG213_NDEF_CAPACITY} 字节"
            if res["over"]:
                self.badge_nfc_size.configure(text=size_text + "（超出容量，请精简）", fg=RED)
            else:
                self.badge_nfc_size.configure(text=size_text, fg=MUTED)
        else:
            empty_text = ("不支持 NFC" if card["type"] == badge_api.TYPE_IMAGE
                          else "内容为空")
            self.badge_nfc_size.configure(text=empty_text, fg=MUTED)
        self.badge_nfc_text.configure(state="normal")
        self.badge_nfc_text.delete("1.0", tk.END)
        self.badge_nfc_text.insert("1.0", res["payload"])
        self.badge_nfc_text.configure(state="disabled")
        self.badge_nfc_hint.configure(text=res["hint"])
        fields = res["fields"]
        for i, (key_lb, _val_lb, _btn, var, rowf) in enumerate(self._badge_nfc_field_rows):
            if i < len(fields):
                key, value = fields[i]
                key_lb.configure(text=key)
                var.set(value)
                if not rowf.winfo_manager():
                    rowf.pack(fill="x")
            else:
                rowf.pack_forget()

    def _badge_copy_nfc(self) -> None:
        text = self.badge_nfc_text.get("1.0", "end-1c")
        if not text:
            self._flash_hint("没有可复制的写卡内容")
            return
        self._copy_text(text, "NFC 写卡内容")

    # ---------- 工牌：列表与表单 ----------
    def _badge_refresh_list(self) -> None:
        cards = self.badge_state["cards"]
        selected = self.badge_state["selected"]
        self.badge_list.delete(0, tk.END)
        for i, card in enumerate(cards):
            tname = badge_api.TYPE_NAMES[card["type"]]
            title = card["title"] or tname
            mark = "  ● 显示中" if i == selected else ""
            self.badge_list.insert(tk.END, f"{i + 1}. [{tname}] {title}{mark}")
        if not self.badge_is_new and 0 <= self.badge_edit_index < len(cards):
            self.badge_list.selection_clear(0, tk.END)
            self.badge_list.selection_set(self.badge_edit_index)
            self.badge_list.see(self.badge_edit_index)
        self.badge_del_btn.configure(
            state="disabled" if self.badge_is_new or len(cards) <= 1 else "normal")
        self.badge_show_btn.configure(
            state="disabled" if self.badge_is_new else "normal")

    def _badge_on_list_select(self, _event=None) -> None:
        sel = self.badge_list.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if not self.badge_is_new and idx == self.badge_edit_index:
            return
        self.badge_is_new = False
        self.badge_edit_index = idx
        self._badge_load_form(idx)
        self._badge_refresh_list()

    def _badge_load_form(self, index: int) -> None:
        cards = self.badge_state["cards"]
        if self.badge_is_new or index < 0 or index >= len(cards):
            card = badge_api.empty_card()
            title = ""
            form_title = "新增卡片"
            state_text = "新卡片（未保存）"
        else:
            card = cards[index]
            title = card["title"]
            form_title = f"卡片 {index + 1} / {len(cards)}"
            state_text = "显示中" if index == self.badge_state["selected"] else ""
        self._badge_loading = True
        try:
            self.badge_form_title.configure(text=form_title)
            self.badge_form_state.configure(text=state_text)
            self.var_badge_type.set(badge_api.TYPE_NAMES[card["type"]])
            self.var_badge_title.set(title)
            self.var_badge_name.set(card["name"])
            self.var_badge_org.set(card["org"])
            self.var_badge_role.set(card["role"])
            self.var_badge_tel.set(card["tel"])
            self.var_badge_email.set(card["email"])
            self.var_badge_url.set(card["url"] if card["type"] == badge_api.TYPE_URL else "")
            self.var_badge_ssid.set(card["ssid"])
            self.var_badge_pass.set(card["pass"])
            self.var_badge_wenc.set(badge_api.WIFI_ENC_NAMES[card["wenc"]])
            self.badge_text.delete("1.0", tk.END)
            self.badge_text.insert("1.0", card["text"])
            self.badge_text.edit_modified(False)
            self._badge_contact_clear()
            if card["type"] == badge_api.TYPE_CONTACT:
                fields = card.get("fields") or []
                if not fields:
                    self._badge_contact_add_row("电话", "")
                    self._badge_contact_add_row("邮箱", "")
                for item in fields:
                    self._badge_contact_add_row(item.get("label", ""), item.get("value", ""))
            self._badge_contact_repack()
        finally:
            self._badge_loading = False
        self.badge_image_bytes = None
        self.badge_image_kind = ("avatar" if card["type"] == badge_api.TYPE_CARD else "image")
        self.badge_image_slot = (
            badge_api.avatar_slot(card) if card["type"] == badge_api.TYPE_CARD
            else (badge_api.image_slot(card) if card["type"] == badge_api.TYPE_IMAGE else -1))
        self._badge_update_type_ui()
        self._badge_update_nfc()
        self._badge_reset_image_view()
        if card["type"] in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD):
            self._badge_maybe_load_image_preview()

    def _badge_reset_image_view(self) -> None:
        self.badge_image_photo = None
        self.badge_image_preview.configure(image="")
        ctype = self._badge_form_type()
        if ctype not in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD):
            self.badge_image_label.configure(text="")
            return
        noun = "大头照" if ctype == badge_api.TYPE_CARD else "图片"
        if self.badge_image_slot >= 0:
            if not self.badge_online:
                note = f"已绑定{noun}槽位（连接设备后读取预览）"
            elif self._badge_use_ble():
                note = f"已绑定{noun}槽位（蓝牙模式不读取图片）"
            else:
                note = f"正在读取设备{noun}…"
            self.badge_image_label.configure(text=note)
        else:
            self.badge_image_label.configure(text=f"未设置{noun}，选择后保存时上传")

    def _badge_show_image_bytes(self, data: bytes, note: str) -> None:
        try:
            from PIL import ImageTk
            if self.badge_image_kind == "avatar":
                img = badge_api.avatar_rgb565_to_image(data).resize((96, 128))
            else:
                img = badge_api.rgb565_to_image(data).resize((120, 120))
            self.badge_image_photo = ImageTk.PhotoImage(img)
            self.badge_image_preview.configure(image=self.badge_image_photo)
        except Exception:  # noqa: BLE001
            self.badge_image_photo = None
        self.badge_image_label.configure(text=note)

    def _badge_maybe_load_image_preview(self) -> None:
        ctype = self._badge_form_type()
        if ctype not in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD):
            return
        slot = self.badge_image_slot
        noun = "大头照" if ctype == badge_api.TYPE_CARD else "图片"
        if slot < 0:
            self.badge_image_label.configure(text=f"未设置{noun}，选择后保存时上传")
            return
        if not self.badge_online:
            self.badge_image_label.configure(text=f"已绑定{noun}槽位（连接设备后读取预览）")
            return
        if self._badge_use_ble():
            self.badge_image_label.configure(
                text=f"已绑定{noun}槽位（蓝牙模式不读取图片，需改用 Wi-Fi 热点模式）")
            return
        base = self.var_badge_device_url.get()
        self.badge_image_kind = "avatar" if ctype == badge_api.TYPE_CARD else "image"
        kind = self.badge_image_kind
        self._badge_image_seq += 1
        seq = self._badge_image_seq
        self.badge_image_label.configure(text=f"正在读取设备{noun}…")

        def work():
            return badge_api.fetch_image(base, slot, timeout=5.0, kind=kind)

        def done(result, error):
            if seq != self._badge_image_seq:
                return
            if error is not None:
                self.badge_image_label.configure(text=f"{noun}读取失败：{error}")
                return
            if self.badge_image_bytes is None and self.badge_image_slot == slot:
                self._badge_show_image_bytes(result, f"已读取设备{noun}（槽位 {slot}）")

        self._badge_run_async(work, done)

    def _badge_open_crop_dialog(self, img, width: int, height: int,
                                title_text: str, hint_text: str):
        """弹出裁剪对话框：拖动调整位置、滑块缩放，输出 width×height 图像。"""
        from PIL import Image, ImageTk

        if width == badge_api.BADGE_AVATAR_SIZE_W and height == badge_api.BADGE_AVATAR_SIZE_H:
            disp_w, disp_h = 144, 192
        else:
            disp_w, disp_h = width, height
        win = tk.Toplevel(self.root)
        win.title(title_text)
        win.configure(bg=BG)
        win.transient(self.root)
        win.resizable(False, False)
        state = {"zoom": 1.0, "cx": 0.5, "cy": 0.5, "drag": None, "photo": None,
                 "result": None}

        canvas = tk.Canvas(win, width=disp_w, height=disp_h, bg="#0b1220",
                           highlightthickness=1, highlightbackground=BORDER)
        canvas.pack(padx=16, pady=(14, 8))
        item = canvas.create_image(0, 0, anchor="nw")

        hint = tk.Label(win, text=hint_text, font=self.f_small, bg=BG, fg=MUTED,
                        wraplength=340, justify="left")
        hint.pack(padx=16, anchor="w")

        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", padx=16, pady=(8, 4))
        tk.Label(row, text="缩放", font=self.f_small, bg=BG, fg=MUTED).pack(side="left")
        zoom_var = tk.DoubleVar(value=100.0)
        zoom_lbl = tk.Label(row, text="缩放 100%", font=self.f_small, bg=BG, fg=MUTED,
                            width=10)
        zoom_lbl.pack(side="right")

        def render() -> None:
            try:
                cropped = badge_api.fit_image_rect(img, width, height, state["zoom"],
                                                   (state["cx"], state["cy"]))
                shown = cropped if (disp_w, disp_h) == (width, height) else cropped.resize(
                    (disp_w, disp_h), Image.Resampling.LANCZOS)
                state["photo"] = ImageTk.PhotoImage(shown)
                canvas.itemconfigure(item, image=state["photo"])
            except Exception:  # noqa: BLE001
                pass

        def on_zoom(_value=None) -> None:
            try:
                pct = float(zoom_var.get())
            except (tk.TclError, ValueError):
                pct = 100.0
            pct = max(100.0, min(300.0, pct))
            state["zoom"] = pct / 100.0
            zoom_lbl.configure(text=f"缩放 {int(round(pct))}%")
            render()

        scale = ttk.Scale(row, from_=100, to=300, variable=zoom_var,
                          orient="horizontal", command=lambda _v: on_zoom())
        scale.pack(side="left", fill="x", expand=True, padx=8)

        def on_down(ev) -> None:
            state["drag"] = {"x": ev.x, "y": ev.y, "cx": state["cx"], "cy": state["cy"]}

        def on_move(ev) -> None:
            drag = state["drag"]
            if not drag:
                return
            w, h = img.size
            base = max(width / w, height / h)
            zoom = base * state["zoom"]
            range_x = max(1e-3, w - width / zoom)
            range_y = max(1e-3, h - height / zoom)
            dx = (ev.x - drag["x"]) * width / disp_w
            dy = (ev.y - drag["y"]) * height / disp_h
            state["cx"] = min(1.0, max(0.0, drag["cx"] - dx / zoom / range_x))
            state["cy"] = min(1.0, max(0.0, drag["cy"] - dy / zoom / range_y))
            render()

        def on_up(_ev) -> None:
            state["drag"] = None

        canvas.bind("<ButtonPress-1>", on_down)
        canvas.bind("<B1-Motion>", on_move)
        canvas.bind("<ButtonRelease-1>", on_up)

        btns = tk.Frame(win, bg=BG)
        btns.pack(fill="x", padx=16, pady=(6, 14))

        def reset() -> None:
            zoom_var.set(100.0)
            state["zoom"] = 1.0
            state["cx"] = 0.5
            state["cy"] = 0.5
            zoom_lbl.configure(text="缩放 100%")
            render()

        def confirm() -> None:
            state["result"] = badge_api.fit_image_rect(img, width, height, state["zoom"],
                                                       (state["cx"], state["cy"]))
            win.destroy()

        def cancel() -> None:
            state["result"] = None
            win.destroy()

        ttk.Button(btns, text="确认裁剪", style="Accent.TButton",
                   command=confirm).pack(side="left")
        ttk.Button(btns, text="重置", command=reset).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="取消", command=cancel).pack(side="right")
        win.bind("<Escape>", lambda *_: cancel())
        win.protocol("WM_DELETE_WINDOW", cancel)
        render()
        win.update_idletasks()
        try:
            win.geometry(f"+{self.root.winfo_rootx() + 80}+{self.root.winfo_rooty() + 60}")
            win.grab_set()
        except tk.TclError:
            pass
        self.root.wait_window(win)
        return state["result"]

    def _badge_choose_image(self) -> None:
        ctype = self._badge_form_type()
        if ctype == badge_api.TYPE_CARD:
            width, height = badge_api.BADGE_AVATAR_SIZE_W, badge_api.BADGE_AVATAR_SIZE_H
            kind = "avatar"
            title_text = "裁剪大头照（96×128 彩色，3:4 竖版）"
            hint_text = ("在预览框内按住拖动调整位置，滑块缩放；框内即设备显示的 3:4 "
                         "圆角长方形大头照（左：大头照，右：个人信息）。")
        elif ctype == badge_api.TYPE_IMAGE:
            width, height = badge_api.BADGE_IMAGE_SIZE, badge_api.BADGE_IMAGE_SIZE
            kind = "image"
            title_text = "裁剪图片（176×176 彩色）"
            hint_text = "在预览框内按住拖动调整位置，滑块缩放；方框内即设备显示的 176×176 画面。"
        else:
            return
        path = filedialog.askopenfilename(
            parent=self.root, title="选择大头照" if kind == "avatar" else "选择图片",
            filetypes=[("图片文件", "*.png;*.jpg;*.jpeg;*.bmp;*.webp"),
                       ("所有文件", "*.*")])
        if not path:
            return
        try:
            from PIL import Image
            with Image.open(path) as src:
                img = src.convert("RGB")
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("图片处理失败", str(exc), parent=self.root)
            return
        cropped = self._badge_open_crop_dialog(img, width, height, title_text, hint_text)
        if cropped is None:
            return
        try:
            data = (badge_api.avatar_to_rgb565(cropped) if kind == "avatar"
                    else badge_api.image_to_rgb565(cropped))
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("图片处理失败", str(exc), parent=self.root)
            return
        self.badge_image_kind = kind
        self.badge_image_bytes = data
        noun = "大头照" if kind == "avatar" else "图片"
        self._badge_show_image_bytes(data, f"已选择并裁剪{noun}，保存时上传到设备（需在线）")
        self._badge_mark_dirty()

    def _badge_reload_form(self) -> None:
        if self.badge_is_new:
            self._badge_load_form(-1)
        else:
            self._badge_load_form(self.badge_edit_index)
        self._flash_hint("已还原当前表单内容")

    def _badge_load_settings_form(self) -> None:
        timeout_s = self.badge_state.get("timeout", badge_api.DEFAULT_TIMEOUT)
        self.var_badge_timeout.set(
            badge_api.TIMEOUT_LABELS.get(timeout_s, badge_api.TIMEOUT_LABELS[badge_api.DEFAULT_TIMEOUT]))
        brightness = int(self.badge_state.get("brightness", badge_api.DEFAULT_BRIGHTNESS))
        self.var_badge_brightness.set(f"{brightness}%")
        self.var_badge_show_date.set(bool(self.badge_state.get("show_date", True)))
        self.var_badge_show_lunar.set(bool(self.badge_state.get("show_lunar", True)))
        mode = int(self.badge_state.get("time_mode", badge_api.DEFAULT_TIME_MODE))
        self.var_badge_time_mode.set(
            badge_api.TIME_MODE_LABELS.get(mode, badge_api.TIME_MODE_LABELS[badge_api.DEFAULT_TIME_MODE]))

    def _badge_selected_time_mode(self) -> int:
        label = self.var_badge_time_mode.get()
        for value in badge_api.TIME_MODE_OPTIONS:
            if badge_api.TIME_MODE_LABELS[value] == label:
                return value
        return badge_api.DEFAULT_TIME_MODE

    def _badge_selected_timeout(self) -> int:
        label = self.var_badge_timeout.get()
        for value in badge_api.TIMEOUT_OPTIONS:
            if badge_api.TIMEOUT_LABELS[value] == label:
                return value
        return badge_api.DEFAULT_TIMEOUT

    def _badge_selected_brightness(self) -> int:
        text = self.var_badge_brightness.get().strip().rstrip("%")
        try:
            value = int(text)
        except ValueError:
            return badge_api.DEFAULT_BRIGHTNESS
        return badge_api.normalize_state({"brightness": value})["brightness"]

    def _badge_new_card(self) -> None:
        if len(self.badge_state["cards"]) >= badge_api.BADGE_MAX_CARDS:
            messagebox.showinfo(
                "卡片已满",
                f"最多保存 {badge_api.BADGE_MAX_CARDS} 张卡片，请先删除不用的卡片。",
                parent=self.root)
            return
        self.badge_is_new = True
        self.badge_edit_index = -1
        self.badge_list.selection_clear(0, tk.END)
        self._badge_refresh_list()
        self._badge_load_form(-1)

    # ---------- 工牌：本地缓存与设备同步 ----------
    def _badge_save_local(self) -> None:
        try:
            badge_api.save_local_state(self.badge_file, self.badge_state)
        except OSError as exc:
            self._log(f"工牌本地缓存写入失败: {exc}")

    def _badge_run_async(self, work, on_done) -> None:
        def runner():
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                result, error = None, exc
            else:
                error = None
            # 通过事件队列回到 Tk 主线程，避免后台线程直接调用 Tk 导致回调丢失。
            self.events.put({"type": "badge_done", "on_done": on_done,
                             "result": result, "error": error})
        threading.Thread(target=runner, name="badge-http", daemon=True).start()

    def _badge_apply_form_to_state(self) -> int | None:
        card = badge_api.normalize_card(self._badge_current_form_card())
        cards = self.badge_state["cards"]
        if self.badge_is_new:
            if len(cards) >= badge_api.BADGE_MAX_CARDS:
                messagebox.showinfo(
                    "卡片已满",
                    f"最多保存 {badge_api.BADGE_MAX_CARDS} 张卡片，请先删除不用的卡片。",
                    parent=self.root)
                return None
            cards.append(card)
            idx = len(cards) - 1
            self.badge_is_new = False
        else:
            idx = self.badge_edit_index
            if not 0 <= idx < len(cards):
                idx = 0
            cards[idx] = card
        self.badge_edit_index = idx
        self.badge_state["selected"] = min(self.badge_state["selected"], len(cards) - 1)
        return idx

    def _badge_save_card(self) -> None:
        ctype = self._badge_form_type()
        use_ble = self._badge_use_ble()
        if ctype in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD) and self.badge_image_bytes is not None:
            if not self.badge_online:
                messagebox.showinfo(
                    "需要连接设备",
                    "上传图片需要先让设备进入「热点模式」并点「读取设备」。",
                    parent=self.root)
                return
            if not use_ble:
                base = self.var_badge_device_url.get()
                data = self.badge_image_bytes
                slot = self.badge_image_slot
                kind = "avatar" if ctype == badge_api.TYPE_CARD else "image"
                noun = "大头照" if kind == "avatar" else "图片"
                self._badge_conn(f"正在上传{noun}到设备…", ACCENT)
                self._flash_hint(f"正在上传{noun}到设备…")

                def work():
                    return badge_api.upload_image(
                        base, slot if slot >= 0 else None, data, timeout=10.0, kind=kind)

                def done(result, error):
                    if error is not None:
                        self._badge_conn(f"{noun}上传失败：{error}", RED)
                        self._flash_hint(f"{noun}上传失败：{error}")
                        self._log(f"工牌：{noun}上传失败: {error}")
                        return
                    self.badge_image_slot = int(result)
                    self.badge_image_bytes = None
                    self._badge_conn(
                        f"已上传{noun}（槽位 {self.badge_image_slot}），正在保存卡片…", ACCENT)
                    self._badge_save_card()

                self._badge_run_async(work, done)
                return
            # 蓝牙模式不传图片：保留待上传数据，继续保存文字卡片信息。
        idx = self._badge_apply_form_to_state()
        if idx is None:
            return
        card = self.badge_state["cards"][idx]
        self._badge_save_local()
        self._badge_refresh_list()
        self._badge_load_form(idx)
        if not self.badge_online:
            self._badge_conn("本地模式：已保存到本地，未连接设备", MUTED)
            self._flash_hint("卡片已保存到本地缓存；连接设备后可点「同步本地到设备」")
            self._log(f"工牌：本地保存卡片 #{idx + 1}（{badge_api.TYPE_NAMES[card['type']]}）")
            return
        base = self.var_badge_device_url.get()

        def work(link):
            return badge_ble.save_card(card, index=idx, link=link)

        def work_http():
            return badge_api.save_card(base, card, index=idx, timeout=3.0)

        def done(result, error):
            if error is not None:
                msg = str(error)
                self._badge_conn(f"保存到设备失败：{msg}", RED)
                self._flash_hint(
                    f"保存到设备失败：{msg}（本地已保存；可点「同步本地到设备」）")
                self._log(f"工牌：保存到设备失败: {msg}")
                self._badge_update_connect_button()
                return
            self.badge_online = True
            link_name = (f"蓝牙 {badge_ble.DEVICE_NAME}" if use_ble
                         else badge_api.normalize_base_url(base))
            self._badge_conn(f"已连接：{link_name}（已保存卡片）", GREEN)
            self._badge_update_connect_button()
            note = ""
            if use_ble and ctype in (badge_api.TYPE_IMAGE, badge_api.TYPE_CARD) \
                    and self.badge_image_bytes is not None:
                note = "；新选的图片/大头照需改用热点模式上传"
            self._flash_hint(f"卡片已保存到设备（第 {idx + 1} 张）{note}")
            self._log(f"工牌：已保存卡片到设备 index={result}")

        self._badge_conn("正在保存到设备…", ACCENT)
        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_delete_card(self) -> None:
        if self.badge_is_new:
            self.badge_is_new = False
            self.badge_edit_index = 0
            self._badge_refresh_list()
            self._badge_load_form(0)
            return
        cards = self.badge_state["cards"]
        if len(cards) <= 1:
            messagebox.showinfo("无法删除", "至少要保留一张卡片。", parent=self.root)
            return
        idx = self.badge_edit_index
        if not 0 <= idx < len(cards):
            return
        if not messagebox.askyesno("删除卡片", f"确定删除「{cards[idx]['title']}」吗？",
                                   parent=self.root):
            return
        del cards[idx]
        if self.badge_state["selected"] == idx:
            self.badge_state["selected"] = min(idx, len(cards) - 1)
        elif self.badge_state["selected"] > idx:
            self.badge_state["selected"] -= 1
        self.badge_edit_index = min(idx, len(cards) - 1)
        self._badge_save_local()
        self._badge_refresh_list()
        self._badge_load_form(self.badge_edit_index)
        if not self.badge_online:
            self._flash_hint("卡片已从本地删除；连接设备后可点「同步本地到设备」")
            self._log(f"工牌：本地删除卡片 #{idx + 1}")
            return
        base = self.var_badge_device_url.get()
        use_ble = self._badge_use_ble()

        def work(link):
            badge_ble.delete_card(idx, link=link)

        def work_http():
            badge_api.delete_card(base, idx, timeout=3.0)

        def done(result, error):
            if error is not None:
                msg = str(error)
                self._badge_conn(f"设备删除失败：{msg}", RED)
                self._flash_hint(f"设备删除失败：{msg}（本地已删除，可点「同步本地到设备」）")
                self._log(f"工牌：设备删除失败: {msg}")
                self._badge_update_connect_button()
                return
            self._flash_hint("卡片已从设备删除")
            self._log(f"工牌：已从设备删除卡片 index={idx}")
            self._badge_update_connect_button()

        self._badge_conn("正在从设备删除…", ACCENT)
        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_select_card(self) -> None:
        if self.badge_is_new:
            self._flash_hint("请先保存这张卡片")
            return
        idx = self.badge_edit_index
        if not 0 <= idx < len(self.badge_state["cards"]):
            return
        self.badge_state["selected"] = idx
        self._badge_save_local()
        self._badge_refresh_list()
        self.badge_form_state.configure(text="显示中")
        if not self.badge_online:
            self._flash_hint("已在本地设为显示卡片；连接设备后点「同步本地到设备」生效")
            return
        base = self.var_badge_device_url.get()
        use_ble = self._badge_use_ble()

        def work(link):
            badge_ble.select_card(idx, link=link)

        def work_http():
            badge_api.select_card(base, idx, timeout=3.0)

        def done(result, error):
            if error is not None:
                msg = str(error)
                self._badge_conn(f"切换失败：{msg}", RED)
                self._flash_hint(f"设备切换失败：{msg}")
                self._badge_update_connect_button()
                return
            self._flash_hint(f"设备已切换到第 {idx + 1} 张卡片")
            self._log(f"工牌：设备切换当前卡片 index={idx}")
            self._badge_update_connect_button()

        self._badge_conn("正在切换设备显示…", ACCENT)
        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_read_device(self) -> None:
        if not messagebox.askyesno(
            "读取设备",
            "读取设备会用设备中的卡片与设置覆盖本地编辑（本地缓存也会被替换）。\n"
            "如果只想把本地刚填写的内容上传到设备，请点「同步本地到设备」。\n\n"
            "确定继续读取设备吗？",
            parent=self.root,
        ):
            return
        base = self.var_badge_device_url.get()
        use_ble = self._badge_use_ble()
        if use_ble:
            self._badge_conn("正在通过蓝牙读取设备…", ACCENT)
            self._flash_hint("正在搜索并连接设备蓝牙…")
        else:
            self._badge_conn("正在读取设备…", ACCENT)
            self._flash_hint("正在读取设备卡片…")

        def work(link):
            return badge_ble.fetch_state(sync_time=True, link=link)

        def work_http():
            # 先读取状态；校时失败不影响读取（也避免读取失败时白等）。
            state = badge_api.fetch_state(base, timeout=5.0)
            try:
                badge_api.sync_time(base, timeout=5.0)  # 读取设备时顺便校时
            except badge_api.BadgeApiError:
                pass
            return state

        def done(result, error):
            if error is not None:
                msg = str(error)
                self.badge_online = False
                self._badge_conn(f"读取失败：{msg}", RED)
                self._flash_hint(f"读取设备失败：{msg}")
                self._log(f"工牌：读取设备失败: {msg}")
                self._badge_update_connect_button()
                if use_ble:
                    self._badge_show_ble_help("读取设备失败", f"读取失败：{msg}")
                else:
                    self._badge_show_conn_help("读取设备失败", f"读取失败：{msg}")
                return
            self.badge_online = True
            self._badge_update_connect_button()
            self.badge_state = badge_api.normalize_state(result)
            self.badge_is_new = False
            self.badge_edit_index = min(
                self.badge_state["selected"], len(self.badge_state["cards"]) - 1)
            self._badge_save_local()
            self._badge_load_settings_form()
            self._badge_refresh_list()
            self._badge_load_form(self.badge_edit_index)
            count = len(self.badge_state["cards"])
            link_name = (f"蓝牙 {badge_ble.DEVICE_NAME}" if use_ble
                         else badge_api.normalize_base_url(base))
            self._badge_conn(f"已连接：{link_name}（{count} 张卡片）", GREEN)
            self._flash_hint(
                f"已读取设备：{count} 张卡片，当前显示第 {self.badge_state['selected'] + 1} 张"
                + ("（已同步电脑时间）" if use_ble else ""))
            self._log(f"工牌：已读取设备 {count} 张卡片（{'蓝牙' if use_ble else '热点'}）")

        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_sync_to_device(self) -> None:
        base = self.var_badge_device_url.get()
        use_ble = self._badge_use_ble()
        state = badge_api.normalize_state(self.badge_state)
        if use_ble:
            self._badge_conn("正在通过蓝牙同步本地卡片到设备…", ACCENT)
            self._flash_hint("正在搜索并连接设备蓝牙…")
        else:
            self._badge_conn("正在同步本地卡片到设备…", ACCENT)
            self._flash_hint("正在同步本地卡片与设置到设备…")

        def work(link):
            return badge_ble.sync_state_to_device(state, link=link)

        def work_http():
            return badge_api.sync_state_to_device(base, state, timeout=5.0)

        def done(result, error):
            if error is not None:
                msg = str(error)
                self.badge_online = False
                self._badge_conn(f"同步失败：{msg}", RED)
                self._flash_hint(f"同步到设备失败：{msg}")
                self._log(f"工牌：同步失败: {msg}")
                self._badge_update_connect_button()
                if use_ble:
                    self._badge_show_ble_help("同步失败", f"同步失败：{msg}")
                else:
                    self._badge_show_conn_help("同步失败", f"同步失败：{msg}")
                return
            self.badge_online = True
            self._badge_update_connect_button()
            self.badge_state = badge_api.normalize_state(result)
            self.badge_is_new = False
            self.badge_edit_index = min(
                self.badge_edit_index, len(self.badge_state["cards"]) - 1)
            self.badge_edit_index = max(0, self.badge_edit_index)
            self._badge_save_local()
            self._badge_load_settings_form()
            self._badge_refresh_list()
            self._badge_load_form(self.badge_edit_index)
            count = len(self.badge_state["cards"])
            link_name = (f"蓝牙 {badge_ble.DEVICE_NAME}" if use_ble
                         else badge_api.normalize_base_url(base))
            self._badge_conn(f"已同步并连接：{link_name}（{count} 张卡片）", GREEN)
            self._flash_hint(
                f"已同步 {count} 张卡片与设置到设备"
                + ("（蓝牙；已同步电脑时间，图片/大头照未上传）" if use_ble else ""))
            self._log(f"工牌：已同步 {count} 张卡片与设置到设备（{'蓝牙' if use_ble else '热点'}）")

        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_save_settings(self) -> None:
        timeout_s = self._badge_selected_timeout()
        brightness = self._badge_selected_brightness()
        show_date = bool(self.var_badge_show_date.get())
        show_lunar = bool(self.var_badge_show_lunar.get())
        time_mode = self._badge_selected_time_mode()
        self.badge_state["timeout"] = timeout_s
        self.badge_state["brightness"] = brightness
        self.badge_state["show_date"] = show_date
        self.badge_state["time_mode"] = time_mode
        self.badge_state["show_lunar"] = show_lunar
        self._badge_save_local()
        if not self.badge_online:
            self._flash_hint("设置已保存到本地；连接设备后可点「同步本地到设备」生效")
            return
        base = self.var_badge_device_url.get()
        use_ble = self._badge_use_ble()

        def work(link):
            badge_ble.apply_settings(
                timeout_s=timeout_s, brightness_pct=brightness,
                show_date=show_date, time_mode=time_mode, show_lunar=show_lunar,
                link=link)

        def work_http():
            badge_api.save_settings(
                base, timeout_s=timeout_s, brightness_pct=brightness,
                show_date=show_date, time_mode=time_mode, show_lunar=show_lunar,
                timeout=3.0)
            try:
                badge_api.sync_time(base, timeout=5.0)
            except badge_api.BadgeApiError:
                pass

        def done(result, error):
            if error is not None:
                msg = str(error)
                self._badge_conn(f"设置保存失败：{msg}", RED)
                self._flash_hint(f"设备设置保存失败：{msg}")
                self._badge_update_connect_button()
                return
            self._flash_hint("设备设置已保存并已校时" + ("（蓝牙）" if use_ble else ""))
            self._badge_update_connect_button()
            self._log(
                f"工牌：设备设置已保存{'（蓝牙）' if use_ble else ''} "
                f"timeout={timeout_s} brightness={brightness} "
                f"show_date={show_date} time_mode={time_mode} show_lunar={show_lunar}")

        self._badge_conn("正在保存设置到设备…", ACCENT)
        if use_ble:
            self._badge_run_ble(work, done)
        else:
            self._badge_run_async(work_http, done)

    def _badge_import_json(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="导入工牌卡片",
            filetypes=[("JSON 文件", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            state = badge_api.load_local_state(path)
        except ValueError as exc:
            messagebox.showwarning("导入失败", str(exc), parent=self.root)
            return
        if state is None:
            messagebox.showwarning("导入失败", "文件不存在", parent=self.root)
            return
        self.badge_state = state
        self.badge_is_new = False
        self.badge_edit_index = min(
            self.badge_state["selected"], len(self.badge_state["cards"]) - 1)
        self._badge_save_local()
        self._badge_load_settings_form()
        self._badge_refresh_list()
        self._badge_load_form(self.badge_edit_index)
        self._flash_hint(
            f"已导入 {len(self.badge_state['cards'])} 张卡片；连接设备后可点「同步本地到设备」")
        self._log(f"工牌：已从 {path} 导入卡片")

    def _badge_export_json(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root, title="导出工牌卡片", defaultextension=".json",
            initialfile="badge_cards.json",
            filetypes=[("JSON 文件", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            badge_api.save_local_state(path, self.badge_state)
        except OSError as exc:
            messagebox.showwarning("导出失败", str(exc), parent=self.root)
            return
        self._flash_hint(f"已导出到 {path}")
        self._log(f"工牌：已导出卡片到 {path}")

    def _badge_backup_to_file(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root, title="备份工牌信息（卡片、设置与图片）",
            defaultextension=".json", initialfile="badge_backup.json",
            filetypes=[("工牌备份 (*.json)", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        state = badge_api.normalize_state(self.badge_state)
        has_image_card = any(
            (card["type"] == badge_api.TYPE_IMAGE and badge_api.image_slot(card) >= 0) or
            (card["type"] == badge_api.TYPE_CARD and badge_api.avatar_slot(card) >= 0)
            for card in state["cards"])
        if not has_image_card:
            try:
                badge_api.save_backup_file(path, state, {})
            except OSError as exc:
                messagebox.showwarning("备份失败", str(exc), parent=self.root)
                return
            self._flash_hint(f"已备份卡片与设置到 {path}")
            self._log(f"工牌：已备份卡片与设置到 {path}")
            return
        if not self.badge_online or self._badge_use_ble():
            if self._badge_use_ble():
                title = "蓝牙模式无法下载图片"
                msg = ("当前通过蓝牙连接，无法从设备下载图片数据。\n"
                       "只备份卡片与设置吗？（如需包含图片，请改用 Wi-Fi 热点模式连接设备后备份）")
            else:
                title = "未连接设备"
                msg = ("当前未连接设备热点，无法从设备下载图片数据。\n"
                       "只备份卡片与设置吗？（建议连接设备热点后再备份，可包含图片）")
            if not messagebox.askyesno(title, msg, parent=self.root):
                return
            try:
                badge_api.save_backup_file(path, state, {})
            except OSError as exc:
                messagebox.showwarning("备份失败", str(exc), parent=self.root)
                return
            self._flash_hint(f"已备份卡片与设置（不含图片）到 {path}")
            return
        base = self.var_badge_device_url.get()
        self._badge_conn("正在备份设备图片与卡片…", ACCENT)
        self._flash_hint("正在从设备读取图片并备份…")

        def work():
            images = badge_api.collect_backup_images(base, state, timeout=5.0)
            badge_api.save_backup_file(path, state, images)
            return images

        def done(images, error):
            if error is not None:
                self._badge_conn(f"备份失败：{error}", RED)
                self._flash_hint(f"备份失败：{error}")
                messagebox.showwarning("备份失败", str(error), parent=self.root)
                return
            missing = sum(
                1 for card in state["cards"]
                if ((card["type"] == badge_api.TYPE_IMAGE
                     and badge_api.image_slot(card) >= 0
                     and badge_api.image_slot(card) not in images)
                    or (card["type"] == badge_api.TYPE_CARD
                        and badge_api.avatar_slot(card) >= 0
                        and badge_api.avatar_slot(card) not in images)))
            self._badge_conn(
                f"已备份：{len(state['cards'])} 张卡片、{len(images)} 张图片", GREEN)
            msg = (f"已备份到 {path}（卡片 {len(state['cards'])} 张，"
                   f"图片 {len(images)} 张）")
            if missing:
                msg += f"；有 {missing} 张图片未读取到（可能尚未上传）"
            self._flash_hint(msg)
            self._log(f"工牌：{msg}")

        self._badge_run_async(work, done)

    def _badge_restore_from_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="选择工牌备份文件",
            filetypes=[("工牌备份 (*.json)", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            backup = badge_api.load_backup_file(path)
        except ValueError as exc:
            messagebox.showwarning("恢复失败", str(exc), parent=self.root)
            return
        state = backup["state"]
        images = backup["images"]
        count = len(state["cards"])
        img_count = len(images)
        if self.badge_online:
            if self._badge_use_ble():
                if not messagebox.askyesno(
                    "通过蓝牙恢复备份",
                    f"将把备份的 {count} 张卡片与设置通过蓝牙写入设备（会覆盖设备现有卡片）。\n"
                    f"蓝牙不支持上传图片：备份中的 {img_count} 张图片不会上传，设备上已有图片槽位保持不变。\n"
                    "如需恢复图片，请改用 Wi-Fi 热点模式。\n\n确定继续吗？",
                    parent=self.root):
                    return
                state_norm = badge_api.normalize_state(state)
                self._badge_conn("正在通过蓝牙恢复备份…", ACCENT)
                self._flash_hint("正在通过蓝牙写入备份的卡片与设置…")

                def work(link):
                    return badge_ble.sync_state_to_device(state_norm, link=link)

                def done(result, error):
                    if error is not None:
                        self._badge_conn(f"恢复失败：{error}", RED)
                        self._flash_hint(f"恢复备份失败：{error}")
                        self._log(f"工牌：恢复备份到设备失败（蓝牙）: {error}")
                        self._badge_update_connect_button()
                        self._badge_show_ble_help("恢复失败", f"恢复失败：{error}")
                        return
                    self._badge_update_connect_button()
                    self.badge_state = badge_api.normalize_state(result)
                    self.badge_is_new = False
                    self.badge_edit_index = min(
                        self.badge_edit_index, len(self.badge_state["cards"]) - 1)
                    self.badge_edit_index = max(0, self.badge_edit_index)
                    self._badge_save_local()
                    self._badge_load_settings_form()
                    self._badge_refresh_list()
                    self._badge_load_form(self.badge_edit_index)
                    self._badge_conn(
                        f"已通过蓝牙恢复备份：{count} 张卡片（未上传图片）", GREEN)
                    self._flash_hint(
                        f"已通过蓝牙恢复 {count} 张卡片与设置（{img_count} 张图片未上传）")
                    self._log(f"工牌：已通过蓝牙恢复备份 {path}")

                self._badge_run_ble(work, done)
                return
            if not messagebox.askyesno(
                "恢复备份到设备",
                f"将把备份的 {count} 张卡片、{img_count} 张图片与设置写入设备"
                "（会覆盖设备现有卡片）。\n确定继续吗？",
                parent=self.root):
                return
            base = self.var_badge_device_url.get()
            self._badge_conn("正在恢复备份到设备…", ACCENT)
            self._flash_hint("正在恢复备份到设备…")

            def work():
                return badge_api.restore_backup_to_device(base, backup, timeout=10.0)

            def done(result, error):
                if error is not None:
                    self._badge_conn(f"恢复失败：{error}", RED)
                    self._flash_hint(f"恢复备份失败：{error}")
                    self._log(f"工牌：恢复备份到设备失败: {error}")
                    messagebox.showwarning("恢复失败", str(error), parent=self.root)
                    return
                self.badge_state = badge_api.normalize_state(result)
                self.badge_is_new = False
                self.badge_edit_index = min(
                    self.badge_edit_index, len(self.badge_state["cards"]) - 1)
                self.badge_edit_index = max(0, self.badge_edit_index)
                self._badge_save_local()
                self._badge_load_settings_form()
                self._badge_refresh_list()
                self._badge_load_form(self.badge_edit_index)
                self._badge_conn(
                    f"已恢复备份：{count} 张卡片、{img_count} 张图片", GREEN)
                self._flash_hint(f"已从备份恢复 {count} 张卡片、{img_count} 张图片到设备")
                self._log(f"工牌：已恢复备份 {path}")

            self._badge_run_async(work, done)
            return
        self.badge_state = state
        self.badge_is_new = False
        self.badge_edit_index = min(state["selected"], len(state["cards"]) - 1)
        self._badge_save_local()
        self._badge_load_settings_form()
        self._badge_refresh_list()
        self._badge_load_form(self.badge_edit_index)
        self._flash_hint(
            f"已加载备份 {count} 张卡片到本地；连接设备热点后点「同步本地到设备」生效"
            + ("（备份内图片需连接设备后才能上传）" if img_count else ""))
        self._log(f"工牌：已加载备份 {path}（本地）")

    def _build_main_tab(self, notebook: ttk.Notebook) -> None:
        outer = tk.Frame(notebook, bg=BG)
        notebook.add(outer, text="语音输入")
        tab = self._make_scroll_area(outer, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)

        # 状态卡
        card = self._make_card(tab)
        card.grid(row=0, column=0, sticky="ew")
        inner = tk.Frame(card, bg=CARD, padx=16, pady=14)
        inner.pack(fill="both", expand=True)
        inner.grid_columnconfigure(1, weight=1)

        self.dot_canvas = tk.Canvas(inner, width=16, height=16, bg=CARD, highlightthickness=0)
        self.dot_canvas.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.dot = self.dot_canvas.create_oval(2, 2, 14, 14, fill=MUTED, outline="")
        self.state_label = tk.Label(inner, text="未启动", font=self.f_state, bg=CARD, fg=TEXT)
        self.state_label.grid(row=0, column=1, sticky="w")
        self.timer_label = tk.Label(inner, text="", font=self.f_state, bg=CARD, fg=ACCENT)
        self.timer_label.grid(row=0, column=2, sticky="e")
        self.desc_label = tk.Label(inner, text="", font=self.f_body, bg=CARD, fg=MUTED,
                                   anchor="w", justify="left")
        self.desc_label.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))

        # 最新结果卡
        res_card = self._make_card(tab)
        res_card.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        res_inner = tk.Frame(res_card, bg=CARD, padx=16, pady=12)
        res_inner.pack(fill="both", expand=True)

        res_head = tk.Frame(res_inner, bg=CARD)
        res_head.pack(fill="x")
        tk.Label(res_head, text="最新识别结果", font=self.f_small, bg=CARD,
                 fg=MUTED).pack(side="left")
        self.retry_btn = ttk.Button(res_head, text="重新识别", command=self._retry_last)
        self.retry_btn.pack(side="right")
        self.copy_btn = ttk.Button(
            res_head, text="复制结果",
            command=lambda: self._copy_text(self.last_text, "识别结果"),
        )
        self.copy_btn.pack(side="right", padx=(0, 8))

        self.result_text = tk.Text(
            res_inner, height=4, wrap="word", font=self.f_result, bg="#f8fafc", fg=TEXT,
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=BORDER, padx=10, pady=8, state="disabled",
        )
        self.result_text.tag_configure("muted", foreground=MUTED)
        self.result_text.pack(fill="x", pady=(8, 0))
        self._set_result_text("")

        # 历史记录卡
        hist_card = self._make_card(tab)
        hist_card.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        hist_inner = tk.Frame(hist_card, bg=CARD, padx=16, pady=12)
        hist_inner.pack(fill="both", expand=True)

        hist_head = tk.Frame(hist_inner, bg=CARD)
        hist_head.pack(fill="x")
        tk.Label(hist_head, text="历史记录（双击一行即可复制）", font=self.f_small, bg=CARD,
                 fg=MUTED).pack(side="left")
        ttk.Button(hist_head, text="清空历史", command=self._clear_history).pack(side="right")
        ttk.Button(hist_head, text="复制选中",
                   command=self._copy_selected).pack(side="right", padx=(0, 8))

        tree_wrap = tk.Frame(hist_inner, bg=CARD)
        tree_wrap.pack(fill="both", expand=True, pady=(8, 0))
        self.tree = ttk.Treeview(
            tree_wrap, columns=("time", "text", "cost"), show="headings",
            height=7, selectmode="browse",
        )
        self.tree.heading("time", text="时间")
        self.tree.heading("text", text="识别文本")
        self.tree.heading("cost", text="耗时")
        self.tree.column("time", width=84, stretch=False, anchor="center")
        self.tree.column("text", width=520, stretch=True, anchor="w")
        self.tree.column("cost", width=76, stretch=False, anchor="center")
        ysb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _event: self._copy_selected())

    def _build_settings_tab(self, notebook: ttk.Notebook) -> None:
        outer = tk.Frame(notebook, bg=BG)
        notebook.add(outer, text="设置")
        tab = self._make_scroll_area(outer, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)

        # 变量
        self.var_device = tk.StringVar()
        self.var_engine = tk.StringVar(value="openai")
        self.var_base_url = tk.StringVar()
        self.var_api_key = tk.StringVar()
        self.var_show_key = tk.BooleanVar(value=False)
        self.var_model = tk.StringVar()
        self.var_language = tk.StringVar()
        self.var_timeout = tk.StringVar()
        self.var_command = tk.StringVar()
        self.var_server_enabled = tk.BooleanVar(value=True)
        self.var_server_idle = tk.StringVar(value="60")
        self.var_auto_paste = tk.BooleanVar(value=True)
        self.var_hotwords = tk.StringVar()
        self.var_polish_enabled = tk.BooleanVar(value=False)
        self.var_polish_base_url = tk.StringVar()
        self.var_polish_api_key = tk.StringVar()
        self.var_polish_show_key = tk.BooleanVar(value=False)
        self.var_polish_model = tk.StringVar()
        self.var_polish_timeout = tk.StringVar()
        self.var_polish_prompt = tk.StringVar()
        self.var_translate_enabled = tk.BooleanVar(value=False)
        self.var_translate_engine = tk.StringVar(value="ai")

        # 识别引擎卡
        card = self._make_card(tab)
        card.grid(row=0, column=0, sticky="ew")
        inner = tk.Frame(card, bg=CARD, padx=16, pady=14)
        inner.pack(fill="both", expand=True)
        inner.grid_columnconfigure(1, weight=1)

        tk.Label(inner, text="识别引擎", font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 6)
        )
        ttk.Radiobutton(
            inner, text="OpenAI 兼容接口（本地服务或云端 API）",
            variable=self.var_engine, value="openai", style="Card.TRadiobutton",
            command=self._on_engine_change,
        ).grid(row=1, column=0, columnspan=4, sticky="w")

        field_padx = (22, 10)
        row = 2
        tk.Label(inner, text="接口地址", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.base_url_entry = ttk.Entry(inner, textvariable=self.var_base_url)
        self.base_url_entry.grid(row=row, column=1, columnspan=3, sticky="ew", pady=4)
        row += 1

        tk.Label(inner, text="API Key", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.api_key_entry = ttk.Entry(inner, textvariable=self.var_api_key, show="•")
        self.api_key_entry.grid(row=row, column=1, sticky="ew", pady=4)
        self.show_key_check = ttk.Checkbutton(
            inner, text="显示", variable=self.var_show_key, style="Card.TCheckbutton",
            command=self._toggle_key_visible,
        )
        self.show_key_check.grid(row=row, column=2, sticky="w", padx=(10, 0))
        row += 1
        tk.Label(inner, text="留空则读取环境变量 VOICE_BRIDGE_API_KEY / OPENAI_API_KEY",
                 font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=row, column=1, columnspan=3, sticky="w"
        )
        row += 1

        model_row = tk.Frame(inner, bg=CARD)
        model_row.grid(row=row, column=0, columnspan=4, sticky="ew", pady=4)
        model_row.grid_columnconfigure(1, weight=1)
        model_row.grid_columnconfigure(3, weight=1)
        tk.Label(model_row, text="模型", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=0, sticky="w", padx=field_padx
        )
        self.model_entry = ttk.Entry(model_row, textvariable=self.var_model)
        self.model_entry.grid(row=0, column=1, sticky="ew")
        tk.Label(model_row, text="语言", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=2, sticky="w", padx=(16, 10)
        )
        self.language_entry = ttk.Entry(model_row, textvariable=self.var_language)
        self.language_entry.grid(row=0, column=3, sticky="ew")
        row += 1

        timeout_row = tk.Frame(inner, bg=CARD)
        timeout_row.grid(row=row, column=0, columnspan=4, sticky="ew", pady=4)
        tk.Label(timeout_row, text="超时（秒）", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=0, sticky="w", padx=field_padx
        )
        self.timeout_entry = ttk.Entry(timeout_row, textvariable=self.var_timeout, width=10)
        self.timeout_entry.grid(row=0, column=1, sticky="w")
        row += 1

        ttk.Radiobutton(
            inner, text="本地命令（whisper-cli 等，识别文本输出到标准输出）",
            variable=self.var_engine, value="command", style="Card.TRadiobutton",
            command=self._on_engine_change,
        ).grid(row=row, column=0, columnspan=4, sticky="w", pady=(12, 4))
        row += 1
        tk.Label(inner, text="识别命令", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.command_entry = ttk.Entry(inner, textvariable=self.var_command)
        self.command_entry.grid(row=row, column=1, columnspan=3, sticky="ew", pady=4)
        row += 1
        tk.Label(
            inner,
            text="提示：{wav} 会替换为录音临时文件路径，例如 whisper-cli -m ggml-small.bin -l zh -nt -f {wav}",
            font=self.f_small, bg=CARD, fg=MUTED,
        ).grid(row=row, column=1, columnspan=3, sticky="w")
        row += 1
        self.server_check = ttk.Checkbutton(
            inner,
            text="启用常驻识别服务（whisper-server：模型只加载一次，空闲后自动退出；启动失败自动回退命令行）",
            variable=self.var_server_enabled, style="Card.TCheckbutton",
            command=self._on_engine_change,
        )
        self.server_check.grid(row=row, column=0, columnspan=4, sticky="w", pady=(10, 0))
        row += 1
        idle_row = tk.Frame(inner, bg=CARD)
        idle_row.grid(row=row, column=0, columnspan=4, sticky="ew", pady=4)
        tk.Label(idle_row, text="空闲退出（秒）", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=0, sticky="w", padx=(22, 10)
        )
        self.server_idle_entry = ttk.Entry(idle_row, textvariable=self.var_server_idle, width=10)
        self.server_idle_entry.grid(row=0, column=1, sticky="w")
        row += 1
        tk.Label(
            inner,
            text="需与 whisper-cli.exe 同目录存在 whisper-server.exe；以上开关仅对「本地命令」引擎生效",
            font=self.f_small, bg=CARD, fg=MUTED,
        ).grid(row=row, column=0, columnspan=4, sticky="w", padx=(22, 0))
        row += 1
        tool_row = tk.Frame(inner, bg=CARD)
        tool_row.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(10, 4))
        self.auto_detect_btn = ttk.Button(
            tool_row, text="自动检测本地识别工具", command=self._auto_detect_asr
        )
        self.auto_detect_btn.pack(side="left")
        self.test_asr_btn = ttk.Button(tool_row, text="测试识别", command=self._test_asr)
        self.test_asr_btn.pack(side="left", padx=(8, 0))
        row += 1
        self.asr_tool_hint = tk.Label(
            inner, text="", font=self.f_small, bg=CARD, fg=MUTED,
            justify="left", anchor="w",
        )
        self.asr_tool_hint.grid(row=row, column=0, columnspan=4, sticky="w", padx=(22, 0))

        # 模型与加速组件卡（按需下载 / 复用本地已有模型）
        self._build_asr_assets_card(tab, row=1)

        # 设备与粘贴卡
        card2 = self._make_card(tab)
        card2.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        inner2 = tk.Frame(card2, bg=CARD, padx=16, pady=14)
        inner2.pack(fill="both", expand=True)
        inner2.grid_columnconfigure(1, weight=1)

        tk.Label(inner2, text="设备与粘贴", font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6)
        )
        tk.Label(inner2, text="设备名称", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=1, column=0, sticky="w", pady=4
        )
        self.device_combo = ttk.Combobox(
            inner2, textvariable=self.var_device,
            values=[voice_bridge.DEFAULT_CONFIG["device_name"]],
        )
        self.device_combo.grid(row=1, column=1, sticky="ew", pady=4)
        self.scan_btn = ttk.Button(inner2, text="扫描设备", command=self._scan_clicked)
        self.scan_btn.grid(row=1, column=2, sticky="w", padx=(8, 0))

        ttk.Checkbutton(
            inner2, text="识别后自动粘贴到当前窗口（关闭则只写入剪贴板）",
            variable=self.var_auto_paste, style="Card.TCheckbutton",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))

        # 文本润色卡
        card3 = self._make_card(tab)
        card3.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        inner3 = tk.Frame(card3, bg=CARD, padx=16, pady=14)
        inner3.pack(fill="both", expand=True)
        inner3.grid_columnconfigure(1, weight=1)

        tk.Label(inner3, text="文本润色（可选）", font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 6)
        )
        self.polish_check = ttk.Checkbutton(
            inner3,
            text="启用润色：识别后修正错别字、标点和口语冗余（DeepSeek / OpenAI 兼容接口）",
            variable=self.var_polish_enabled, style="Card.TCheckbutton",
            command=self._on_polish_change,
        )
        self.polish_check.grid(row=1, column=0, columnspan=4, sticky="w")

        p_row = 2
        tk.Label(inner3, text="接口地址", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=p_row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.polish_base_url_entry = ttk.Entry(inner3, textvariable=self.var_polish_base_url)
        self.polish_base_url_entry.grid(row=p_row, column=1, columnspan=3, sticky="ew", pady=4)
        p_row += 1

        tk.Label(inner3, text="API Key", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=p_row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.polish_api_key_entry = ttk.Entry(
            inner3, textvariable=self.var_polish_api_key, show="•"
        )
        self.polish_api_key_entry.grid(row=p_row, column=1, sticky="ew", pady=4)
        ttk.Checkbutton(
            inner3, text="显示", variable=self.var_polish_show_key,
            style="Card.TCheckbutton", command=self._toggle_polish_key_visible,
        ).grid(row=p_row, column=2, sticky="w", padx=(10, 0))
        p_row += 1
        tk.Label(
            inner3,
            text="留空则读取环境变量 DEEPSEEK_API_KEY / VOICE_BRIDGE_POLISH_API_KEY；润色失败会保留原始识别结果",
            font=self.f_small, bg=CARD, fg=MUTED,
        ).grid(row=p_row, column=1, columnspan=3, sticky="w")
        p_row += 1

        p_model_row = tk.Frame(inner3, bg=CARD)
        p_model_row.grid(row=p_row, column=0, columnspan=4, sticky="ew", pady=4)
        p_model_row.grid_columnconfigure(1, weight=1)
        tk.Label(p_model_row, text="模型", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=0, sticky="w", padx=field_padx
        )
        self.polish_model_entry = ttk.Entry(p_model_row, textvariable=self.var_polish_model)
        self.polish_model_entry.grid(row=0, column=1, sticky="ew")
        tk.Label(p_model_row, text="超时（秒）", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=0, column=2, sticky="w", padx=(16, 10)
        )
        self.polish_timeout_entry = ttk.Entry(
            p_model_row, textvariable=self.var_polish_timeout, width=8
        )
        self.polish_timeout_entry.grid(row=0, column=3, sticky="w")
        p_row += 1

        tk.Label(inner3, text="提示词（可选）", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=p_row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.polish_prompt_entry = ttk.Entry(inner3, textvariable=self.var_polish_prompt)
        self.polish_prompt_entry.grid(row=p_row, column=1, columnspan=3, sticky="ew", pady=4)
        p_row += 1

        tk.Label(inner3, text="专业词/热词", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=p_row, column=0, sticky="w", pady=4, padx=field_padx
        )
        self.hotwords_entry = ttk.Entry(inner3, textvariable=self.var_hotwords)
        self.hotwords_entry.grid(row=p_row, column=1, columnspan=3, sticky="ew", pady=4)
        p_row += 1
        tk.Label(
            inner3,
            text="可选，逗号分隔；润色时会把读音相近的错词纠正为这些专业名词（如：烧录, 固件, 蓝牙）",
            font=self.f_small, bg=CARD, fg=MUTED,
        ).grid(row=p_row, column=1, columnspan=3, sticky="w")

        # 翻译卡（仅输出译文）
        card4 = self._make_card(tab)
        card4.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        inner4 = tk.Frame(card4, bg=CARD, padx=16, pady=14)
        inner4.pack(fill="both", expand=True)
        tk.Label(inner4, text="翻译（仅输出译文）", font=self.f_small, bg=CARD, fg=MUTED).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 6)
        )
        self.translate_check = ttk.Checkbutton(
            inner4,
            text="启用翻译：中文语音→英文，英文语音→中文（仅输出译文，不输出识别原文）",
            variable=self.var_translate_enabled, style="Card.TCheckbutton",
            command=self._on_translate_change,
        )
        self.translate_check.grid(row=1, column=0, columnspan=4, sticky="w")
        tk.Label(inner4, text="翻译引擎", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=2, column=0, sticky="w", pady=(8, 2), padx=field_padx
        )
        self.translate_ai_radio = ttk.Radiobutton(
            inner4, text="AI 翻译（复用润色接口配置，中文⇄英文自动互译）",
            variable=self.var_translate_engine, value="ai",
            style="Card.TRadiobutton", command=self._on_translate_change,
        )
        self.translate_ai_radio.grid(row=3, column=0, columnspan=4, sticky="w", padx=(22, 0))
        self.translate_whisper_radio = ttk.Radiobutton(
            inner4,
            text="Whisper 离线翻译（仅译成英文；turbo 模型自动切换到 small/large-v3，找不到模型时回退 AI 翻译）",
            variable=self.var_translate_engine, value="whisper",
            style="Card.TRadiobutton", command=self._on_translate_change,
        )
        self.translate_whisper_radio.grid(row=4, column=0, columnspan=4, sticky="w", padx=(22, 0))
        tk.Label(
            inner4,
            text="设备端：语音界面双击「上键」切换翻译开/关；连接时客户端会把此开关同步给设备，设备切换即时生效（不改本配置）。",
            font=self.f_small, bg=CARD, fg=MUTED, justify="left", anchor="w",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(6, 0))

        # 保存行
        save_row = tk.Frame(tab, bg=BG)
        save_row.grid(row=5, column=0, sticky="w", pady=(12, 0))
        ttk.Button(save_row, text="保存设置", command=self._save_settings).pack(side="left")
        self.save_hint = tk.Label(save_row, text="", bg=BG, fg=GREEN, font=self.f_small)
        self.save_hint.pack(side="left", padx=(10, 0))

    def _build_asr_assets_card(self, tab: tk.Misc, row: int = 1) -> None:
        """识别模型的下载/复用与 CUDA 加速组件按需安装卡片。"""
        self.asr_asset_busy = False
        self.asr_cancel_event = None
        self.asr_model_rows: dict[str, dict] = {}
        card = self._make_card(tab)
        card.grid(row=row, column=0, sticky="ew", pady=(10, 0))
        inner = tk.Frame(card, bg=CARD, padx=16, pady=14)
        inner.pack(fill="both", expand=True)
        tk.Label(
            inner, text="模型与加速组件（按需下载；也可复用本机已有模型）",
            font=self.f_small, bg=CARD, fg=MUTED,
        ).pack(anchor="w")
        tk.Label(
            inner,
            text="安装器只带 CPU 识别工具。模型与 CUDA 加速组件可在此下载；"
                 "检测到本机已有同名模型（例如 D:\\whisper\\models）会直接复用，不重复下载。",
            font=self.f_small, bg=CARD, fg=MUTED, justify="left", anchor="w",
        ).pack(anchor="w", pady=(2, 8))
        for entry in asr_assets.MODELS:
            line = tk.Frame(inner, bg=CARD)
            line.pack(fill="x", pady=3)
            line.grid_columnconfigure(0, minsize=300)
            line.grid_columnconfigure(2, weight=1)
            tk.Label(
                line, text=entry["title"], font=self.f_body, bg=CARD, fg=TEXT, anchor="w",
            ).grid(row=0, column=0, sticky="w")
            tk.Label(
                line, text=asr_assets.format_size(entry["size"]), font=self.f_small,
                bg=CARD, fg=MUTED, width=10, anchor="e",
            ).grid(row=0, column=1, sticky="w", padx=(0, 12))
            status = tk.Label(
                line, text="检测中…", font=self.f_small, bg=CARD, fg=MUTED,
                anchor="w", justify="left",
            )
            status.grid(row=0, column=2, sticky="w")
            btns = tk.Frame(line, bg=CARD)
            btns.grid(row=0, column=3, sticky="e")
            btn_del = ttk.Button(
                btns, text="删除", width=6,
                command=lambda mid=entry["id"]: self._asr_delete_model(mid),
            )
            btn_del.pack(side="left", padx=(0, 4))
            btn_dl = ttk.Button(
                btns, text="下载", width=8,
                command=lambda mid=entry["id"]: self._asr_start_model_download(mid),
            )
            btn_dl.pack(side="left", padx=(0, 4))
            btn_active = ttk.Button(
                btns, text="设为当前", width=10,
                command=lambda mid=entry["id"]: self._asr_set_active_model(mid),
            )
            btn_active.pack(side="left")
            self.asr_model_rows[entry["id"]] = {
                "status": status, "download": btn_dl, "active": btn_active, "delete": btn_del,
            }
        cuda = asr_assets.CUDA_COMPONENT
        cuda_line = tk.Frame(inner, bg=CARD)
        cuda_line.pack(fill="x", pady=(8, 3))
        cuda_line.grid_columnconfigure(0, minsize=300)
        cuda_line.grid_columnconfigure(2, weight=1)
        tk.Label(
            cuda_line, text=cuda["title"], font=self.f_body, bg=CARD, fg=TEXT, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            cuda_line, text=asr_assets.format_size(cuda["size"]), font=self.f_small,
            bg=CARD, fg=MUTED, width=10, anchor="e",
        ).grid(row=0, column=1, sticky="w", padx=(0, 12))
        self.asr_cuda_status = tk.Label(
            cuda_line, text="检测中…", font=self.f_small, bg=CARD, fg=MUTED,
            anchor="w", justify="left",
        )
        self.asr_cuda_status.grid(row=0, column=2, sticky="w")
        cuda_btns = tk.Frame(cuda_line, bg=CARD)
        cuda_btns.grid(row=0, column=3, sticky="e")
        self.asr_cuda_btn = ttk.Button(
            cuda_btns, text="下载安装", width=10, command=self._asr_start_cuda_download,
        )
        self.asr_cuda_btn.pack(side="left", padx=(0, 4))
        self.asr_cuda_local_btn = ttk.Button(
            cuda_btns, text="本地 ZIP…", width=10, command=self._asr_install_cuda_local,
        )
        self.asr_cuda_local_btn.pack(side="left")

        tool_row = tk.Frame(inner, bg=CARD)
        tool_row.pack(fill="x", pady=(8, 0))
        ttk.Button(tool_row, text="刷新状态", command=self._asr_refresh_assets_ui).pack(side="left")
        ttk.Button(tool_row, text="导入本地模型…", command=self._asr_import_local_model).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(tool_row, text="打开模型目录", command=self._asr_open_models_dir).pack(
            side="left", padx=(8, 0)
        )
        self.asr_cancel_btn = ttk.Button(
            tool_row, text="取消下载", state="disabled", command=self._asr_cancel_download,
        )
        self.asr_cancel_btn.pack(side="right")

        prog_row = tk.Frame(inner, bg=CARD)
        prog_row.pack(fill="x", pady=(8, 0))
        self.asr_asset_progress = ttk.Progressbar(
            prog_row, mode="determinate", maximum=100, length=240,
        )
        self.asr_asset_progress.pack(side="left")
        self.asr_asset_hint = tk.Label(
            prog_row, text="", font=self.f_small, bg=CARD, fg=MUTED,
            anchor="w", justify="left",
        )
        self.asr_asset_hint.pack(side="left", fill="x", expand=True, padx=(10, 0))

    def _build_flash_tab(self, notebook: ttk.Notebook) -> None:
        outer = tk.Frame(notebook, bg=BG)
        notebook.add(outer, text="烧录固件")
        tab = self._make_scroll_area(outer, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)

        self.var_flash_port = tk.StringVar()
        self.var_flash_fw = tk.StringVar()
        self.var_flash_fw.trace_add("write", self._update_flash_info)

        card = self._make_card(tab)
        card.grid(row=0, column=0, sticky="ew")
        inner = tk.Frame(card, bg=CARD, padx=16, pady=14)
        inner.pack(fill="both", expand=True)
        inner.grid_columnconfigure(1, weight=1)

        tk.Label(inner, text="烧录固件（从 0x0 写入合并镜像）", font=self.f_small,
                 bg=CARD, fg=MUTED).grid(row=0, column=0, columnspan=4, sticky="w",
                                         pady=(0, 6))
        tk.Label(
            inner,
            text="烧录会覆盖设备现有 Flash 内容并重启设备；烧录前会自动停止蓝牙监听。\n"
                 "请选择设备串口与合并固件（如 build/pc_badge/FoloToy-AI-Passport-full.bin）。",
            font=self.f_small, bg=CARD, fg=MUTED, justify="left", anchor="w",
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 8))

        row = 2
        tk.Label(inner, text="串口", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=(0, 10))
        self.flash_port_combo = ttk.Combobox(
            inner, textvariable=self.var_flash_port, state="readonly")
        self.flash_port_combo.grid(row=row, column=1, sticky="ew", pady=4)
        self.flash_refresh_btn = ttk.Button(
            inner, text="刷新端口",
            command=lambda: self._flash_refresh_ports(prefer_esp=True))
        self.flash_refresh_btn.grid(row=row, column=2, sticky="w", padx=(8, 0))
        row += 1

        tk.Label(inner, text="固件文件", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=(0, 10))
        self.flash_fw_entry = ttk.Entry(inner, textvariable=self.var_flash_fw)
        self.flash_fw_entry.grid(row=row, column=1, sticky="ew", pady=4)
        fw_btns = tk.Frame(inner, bg=CARD)
        fw_btns.grid(row=row, column=2, sticky="w", padx=(8, 0))
        self.flash_choose_btn = ttk.Button(
            fw_btns, text="选择…", command=self._flash_choose_firmware)
        self.flash_choose_btn.pack(side="left")
        self.flash_default_btn = ttk.Button(
            fw_btns, text="默认镜像", command=self._flash_use_default_firmware)
        self.flash_default_btn.pack(side="left", padx=(6, 0))
        row += 1

        self.flash_info_label = tk.Label(
            inner, text="", font=self.f_small, bg=CARD, fg=MUTED,
            justify="left", anchor="w")
        self.flash_info_label.grid(row=row, column=1, columnspan=3, sticky="w")
        row += 1

        action_row = tk.Frame(inner, bg=CARD)
        action_row.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(14, 0))
        self.flash_btn = ttk.Button(action_row, text="开始烧录",
                                    style="Accent.TButton", command=self._start_flash)
        self.flash_btn.pack(side="left")
        self.flash_progress = ttk.Progressbar(
            action_row, mode="indeterminate", length=160)
        self.flash_status_label = tk.Label(
            action_row, text="等待烧录", font=self.f_body, bg=CARD, fg=TEXT)
        self.flash_status_label.pack(side="left", padx=(12, 0))
        self.flash_progress.pack(side="left", padx=(10, 0))

        tk.Label(
            tab,
            text="提示：烧录过程中请勿拔线；完成后设备会自动重启并重新广播 FoloPassport-Mic。",
            font=self.f_small, bg=BG, fg=MUTED, justify="left", anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(10, 0))

    def _init_flash_tab(self) -> None:
        self._flash_refresh_ports(prefer_esp=True)
        dep_msg = bridge_flash.dependencies_status()
        if dep_msg:
            self.flash_status_label.configure(text="烧录依赖未就绪", fg=AMBER)
            self._log(dep_msg)
        default = bridge_flash.default_firmware_path()
        if default.is_file():
            self.var_flash_fw.set(str(default))
        else:
            self._update_flash_info()

    def _on_tab_changed(self, _event=None) -> None:
        """切换到「烧录固件」页时重新枚举串口，自动选中 ESP32 USB 端口。"""
        if getattr(self, "_flashing", False) or not hasattr(self, "flash_port_combo"):
            return
        try:
            tab_id = self.notebook.select()
            if not tab_id:
                return
            title = self.notebook.tab(tab_id, "text")
        except tk.TclError:
            return
        if title == "烧录固件":
            self._flash_refresh_ports(prefer_esp=True)

    def _flash_refresh_ports(self, prefer_esp: bool = False) -> None:
        try:
            ports = bridge_flash.list_serial_ports()
        except Exception as exc:  # noqa: BLE001
            self._flash_ports = []
            self.flash_port_combo.configure(values=[])
            self.var_flash_port.set("")
            if not self._flashing:
                self.flash_status_label.configure(text=f"无法枚举串口: {exc}", fg=RED)
            return
        self._flash_ports = ports
        labels = [p["label"] for p in ports]
        self.flash_port_combo.configure(values=labels)
        if not labels:
            self.var_flash_port.set("")
            return
        cur = self.var_flash_port.get()
        esp_label = next((p["label"] for p in ports if p.get("is_esp")), "")
        if cur not in labels:
            # 当前选择已失效（如设备刚插入/拔出）：优先 ESP32 USB 端口
            self.var_flash_port.set(esp_label or labels[0])
        elif prefer_esp and esp_label and cur != esp_label:
            # 当前是普通系统串口且存在 ESP32 端口时，自动切到 ESP32 端口
            cur_entry = next((p for p in ports if p["label"] == cur), None)
            if cur_entry is None or not cur_entry.get("is_esp"):
                self.var_flash_port.set(esp_label)

    def _flash_selected_port(self) -> str:
        label = self.var_flash_port.get().strip()
        if not label:
            return ""
        for p in self._flash_ports:
            if p["label"] == label:
                return str(p["device"])
        return label.split()[0]

    def _flash_choose_firmware(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="选择合并固件",
            filetypes=[("合并固件 (*.bin)", "*.bin"), ("所有文件", "*.*")],
            initialdir=str(bridge_flash.default_firmware_path().parent),
        )
        if path:
            self.var_flash_fw.set(path)

    def _flash_use_default_firmware(self) -> None:
        default = bridge_flash.default_firmware_path()
        if default.is_file():
            self.var_flash_fw.set(str(default))
        else:
            messagebox.showwarning("未找到默认镜像",
                                   f"默认镜像不存在：\n{default}", parent=self.root)

    def _update_flash_info(self, *_args) -> None:
        if not hasattr(self, "flash_info_label"):
            return
        path = self.var_flash_fw.get().strip()
        if not path:
            self.flash_info_label.configure(text="未选择固件文件", fg=MUTED)
            return
        try:
            size, digest = bridge_flash.validate_firmware_file(path)
        except Exception as exc:  # noqa: BLE001
            self.flash_info_label.configure(text=f"✗ {exc}", fg=RED)
            return
        self.flash_info_label.configure(
            text=f"✓ {size:,} 字节 · SHA-256 {digest[:16]}…（可写入 0x0）", fg=GREEN)

    def _start_flash(self) -> None:
        if self._flashing:
            return
        dep_msg = bridge_flash.dependencies_status()
        if dep_msg:
            messagebox.showerror("缺少依赖", dep_msg, parent=self.root)
            return
        # 烧录前重新枚举端口：设备可能刚插入或重启，旧的 COM1 等端口选择会失效
        self._flash_refresh_ports(prefer_esp=True)
        port = self._flash_selected_port()
        if not port:
            messagebox.showerror(
                "未选择串口",
                "请选择设备所在串口，必要时先点「刷新端口」。", parent=self.root)
            return
        fw = self.var_flash_fw.get().strip()
        try:
            size, digest = bridge_flash.validate_firmware_file(fw)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("固件无效", str(exc), parent=self.root)
            return
        if not messagebox.askyesno(
            "确认烧录",
            f"将向 {port} 从 0x0 写入合并固件：\n{fw}\n\n"
            f"大小 {size:,} 字节\nSHA-256 {digest}\n\n"
            "烧录会覆盖设备现有 Flash 内容并重启设备，是否继续？",
            parent=self.root,
        ):
            return
        self._flashing = True
        self.flash_status_label.configure(text="正在烧录…", fg=ACCENT)
        for widget in (self.flash_btn, self.flash_refresh_btn, self.flash_choose_btn,
                       self.flash_default_btn, self.listen_btn, self.scan_btn):
            widget.configure(state="disabled")
        self.flash_progress.start(12)
        self._log(f"开始烧录: 端口 {port}，固件 {fw}（{size:,} 字节）")

        def worker() -> None:
            try:
                if self.runner.running:
                    self.runner.stop(timeout=4.0)
                rc = bridge_flash.flash_firmware(
                    port, fw,
                    on_log=lambda line: self.events.put(
                        {"type": "flash_log", "message": line}),
                )
                if rc == 0:
                    self.events.put({"type": "flash_done", "ok": True,
                                     "message": "烧录成功，设备已重启"})
                else:
                    self.events.put({"type": "flash_done", "ok": False,
                                     "message": f"烧录失败（esptool 退出码 {rc}）"})
            except Exception as exc:  # noqa: BLE001
                self.events.put({"type": "flash_done", "ok": False,
                                 "message": f"烧录失败: {exc}"})

        threading.Thread(target=worker, name="flash-worker", daemon=True).start()

    def _on_flash_done(self, ok: bool, message: str) -> None:
        self._flashing = False
        self.flash_progress.stop()
        for widget in (self.flash_btn, self.flash_refresh_btn, self.flash_choose_btn,
                       self.flash_default_btn, self.listen_btn):
            widget.configure(state="normal")
        self._update_controls()
        if not self.runner.running:
            self.listen_btn.configure(text="开始聆听")
        self.flash_status_label.configure(text=message, fg=GREEN if ok else RED)
        self._log(message)
        self._flash_refresh_ports(prefer_esp=True)
        if ok:
            messagebox.showinfo("烧录完成", message, parent=self.root)
        else:
            messagebox.showerror("烧录失败", message + "\n\n详情见「日志」页。",
                                 parent=self.root)

    def _build_log_tab(self, notebook: ttk.Notebook) -> None:
        tab = tk.Frame(notebook, bg=BG, padx=12, pady=12)
        tab.grid_rowconfigure(1, weight=1)
        tab.grid_columnconfigure(0, weight=1)
        notebook.add(tab, text="日志")

        top = tk.Frame(tab, bg=BG)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tk.Label(top, text="运行日志", font=self.f_small, bg=BG, fg=MUTED).pack(side="left")
        ttk.Button(top, text="清空日志", command=self._clear_log).pack(side="right")

        wrap = self._make_card(tab)
        wrap.grid(row=1, column=0, sticky="nsew")
        self.log_text = tk.Text(
            wrap, wrap="word", font=self.f_log, bg=CARD, fg=TEXT, relief="flat",
            state="disabled", padx=10, pady=8,
        )
        ysb = ttk.Scrollbar(wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=ysb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")

    # ---------- 表单 ----------
    def _load_form(self, cfg: dict) -> None:
        form = bridge_settings.cfg_to_form(cfg)
        self.var_device.set(form["device_name"])
        self.var_engine.set(form["engine"])
        self.var_base_url.set(form["base_url"])
        self.var_api_key.set(form["api_key"])
        self.var_model.set(form["model"])
        self.var_language.set(form["language"])
        self.var_timeout.set(form["timeout_s"])
        self.var_command.set(form["command"])
        self.var_server_enabled.set(form.get("server_enabled", True))
        self.var_server_idle.set(form.get("server_idle_timeout_s", "60"))
        self.var_auto_paste.set(form["auto_paste"])
        self.var_hotwords.set(form["hotwords"])
        self.var_polish_enabled.set(form["polish_enabled"])
        self.var_polish_base_url.set(form["polish_base_url"])
        self.var_polish_api_key.set(form["polish_api_key"])
        self.var_polish_model.set(form["polish_model"])
        self.var_polish_timeout.set(form["polish_timeout_s"])
        self.var_polish_prompt.set(form["polish_prompt"])
        self.var_translate_enabled.set(form.get("translate_enabled", False))
        self.var_translate_engine.set(form.get("translate_engine", "ai"))
        self._on_engine_change()
        self._on_polish_change()
        self._on_translate_change()
        if hasattr(self, "asr_model_rows"):
            self._asr_refresh_assets_ui()

    def _read_form(self) -> dict:
        return {
            "device_name": self.var_device.get(),
            "auto_paste": bool(self.var_auto_paste.get()),
            "hotwords": self.var_hotwords.get(),
            "engine": self.var_engine.get(),
            "base_url": self.var_base_url.get(),
            "api_key": self.var_api_key.get(),
            "model": self.var_model.get(),
            "language": self.var_language.get(),
            "timeout_s": self.var_timeout.get(),
            "command": self.var_command.get(),
            "server_enabled": bool(self.var_server_enabled.get()),
            "server_idle_timeout_s": self.var_server_idle.get(),
            "polish_enabled": bool(self.var_polish_enabled.get()),
            "polish_base_url": self.var_polish_base_url.get(),
            "polish_api_key": self.var_polish_api_key.get(),
            "polish_model": self.var_polish_model.get(),
            "polish_timeout_s": self.var_polish_timeout.get(),
            "polish_prompt": self.var_polish_prompt.get(),
            "translate_enabled": bool(self.var_translate_enabled.get()),
            "translate_engine": self.var_translate_engine.get(),
        }

    def _form_to_cfg(self) -> dict:
        return bridge_settings.form_to_cfg(self._read_form(), copy.deepcopy(self.cfg))

    def _on_engine_change(self) -> None:
        engine = self.var_engine.get()
        openai_state = "normal" if engine == "openai" else "disabled"
        for widget in (self.base_url_entry, self.api_key_entry, self.model_entry,
                       self.language_entry, self.timeout_entry):
            widget.configure(state=openai_state)
        cmd_state = "normal" if engine == "command" else "disabled"
        self.command_entry.configure(state=cmd_state)
        if hasattr(self, "server_check"):
            self.server_check.configure(state=cmd_state)
        if hasattr(self, "server_idle_entry"):
            server_state = (
                "normal" if engine == "command" and self.var_server_enabled.get() else "disabled"
            )
            self.server_idle_entry.configure(state=server_state)

    def _asr_search_roots(self) -> list:
        roots: list = [self.config_path.parent, HERE, Path.cwd()]
        cur = self.config_path.parent
        for _ in range(4):
            parent = cur.parent
            if parent == cur:
                break
            roots.append(parent)
            cur = parent
        return roots

    def _auto_detect_asr(self) -> None:
        """探测本机 whisper 工具并填写识别命令/常驻服务设置（保存后生效）。"""
        try:
            result = bridge_settings.detect_local_asr(search_roots=self._asr_search_roots())
        except Exception as exc:  # noqa: BLE001
            msg = f"自动检测失败：{exc}"
            self.asr_tool_hint.configure(text=msg, fg=RED)
            self._log(msg)
            return
        if not result.get("found"):
            msg = str(result.get("message") or "未找到本地识别工具")
            self.asr_tool_hint.configure(text=msg, fg=AMBER)
            self._log("自动检测识别工具：" + msg)
            return
        self.var_engine.set("command")
        self.var_command.set(str(result.get("command") or ""))
        self.var_server_enabled.set(bool(result.get("server_exe")))
        self._on_engine_change()
        msg = str(result.get("message") or "已检测到本地识别工具")
        self.asr_tool_hint.configure(text=msg + "（点击「保存设置」生效）", fg=GREEN)
        self._log("自动检测识别工具：" + msg)
        if hasattr(self, "asr_model_rows"):
            self._asr_refresh_assets_ui()

    def _test_asr(self) -> None:
        """用测试音频走一遍当前识别配置，验证工具/模型/服务是否可用。"""
        if self.runner.running or self._stopping:
            self._flash_hint("请先停止聆听再测试识别")
            return
        try:
            cfg = self._form_to_cfg()
        except Exception as exc:  # noqa: BLE001
            self.asr_tool_hint.configure(text=f"测试失败：{exc}", fg=RED)
            return
        asr_cfg = copy.deepcopy(cfg.get("asr") or {})
        test_path = bridge_settings.find_test_wav(self._asr_search_roots())
        try:
            wav = test_path.read_bytes() if test_path else bridge_settings.make_test_wav()
        except OSError:
            test_path = None
            wav = bridge_settings.make_test_wav()
        source = str(test_path) if test_path else "内置静音测试音频"
        if hasattr(self, "test_asr_btn"):
            self.test_asr_btn.configure(state="disabled")
        if hasattr(self, "asr_tool_hint"):
            self.asr_tool_hint.configure(text=f"正在测试识别（{source}）…", fg=ACCENT)
        self._log(
            f"开始测试识别：{source}（引擎 {asr_cfg.get('engine')}，"
            f"常驻服务 {bool((asr_cfg.get('server') or {}).get('enabled'))}）"
        )

        def worker() -> None:
            started = time.monotonic()
            try:
                text = asr.transcribe(wav, asr_cfg)
                self.events.put({
                    "type": "asr_test_done", "ok": True, "text": text,
                    "elapsed": time.monotonic() - started, "source": source,
                })
            except Exception as exc:  # noqa: BLE001
                self.events.put({
                    "type": "asr_test_done", "ok": False, "message": str(exc),
                    "elapsed": time.monotonic() - started, "source": source,
                })

        threading.Thread(target=worker, daemon=True, name="asr-test").start()

    def _on_asr_test_done(self, ev: dict) -> None:
        if hasattr(self, "test_asr_btn"):
            self.test_asr_btn.configure(state="normal")
        elapsed = float(ev.get("elapsed") or 0.0)
        if ev.get("ok"):
            text = str(ev.get("text") or "").strip()
            if text:
                msg = f"识别测试成功（{elapsed:.1f} 秒）：{text}"
            else:
                msg = f"识别测试成功（{elapsed:.1f} 秒），测试音频未识别出文字但识别链路可用"
            if hasattr(self, "asr_tool_hint"):
                self.asr_tool_hint.configure(text=msg, fg=GREEN)
            self._log("识别测试：" + msg)
            self._flash_hint(msg)
        else:
            msg = f"识别测试失败（{elapsed:.1f} 秒）：{ev.get('message') or '未知错误'}"
            if hasattr(self, "asr_tool_hint"):
                self.asr_tool_hint.configure(text=msg, fg=RED)
            self._log("识别测试：" + msg)
            self._flash_hint(msg)
            messagebox.showwarning("识别测试失败", msg, parent=self.root)

    # ---------- 识别模型与加速组件 ----------
    def _asr_whisper_dir(self) -> Path:
        command = self.var_command.get() if hasattr(self, "var_command") else ""
        try:
            return asr_manager.resolve_whisper_dir(
                search_roots=self._asr_search_roots(), command=command
            )
        except Exception:  # noqa: BLE001
            return asr_assets.default_install_dir()

    def _asr_refresh_assets_ui(self) -> None:
        if not getattr(self, "asr_model_rows", None):
            return
        busy = bool(self.asr_asset_busy)
        try:
            wd = self._asr_whisper_dir()
            active_path = asr_manager.active_model_path(
                self.var_command.get() if hasattr(self, "var_command") else ""
            )
            models = asr_manager.model_statuses(wd, active_model=active_path)
            cuda = asr_manager.cuda_status(wd)
            engine_ok = asr_manager.engine_installed(wd)
        except Exception as exc:  # noqa: BLE001
            if hasattr(self, "asr_asset_hint"):
                self.asr_asset_hint.configure(text=f"读取识别资产状态失败：{exc}", fg=RED)
            return
        for item in models:
            widgets = self.asr_model_rows.get(item["id"])
            if not widgets:
                continue
            if item["installed"]:
                if item["active"]:
                    text = "使用中：" + item["path"]
                    color = GREEN
                elif not item["size_ok"]:
                    text = (f"已存在但文件大小异常（{asr_assets.format_size(item['actual_size'])}）："
                            + item["path"])
                    color = AMBER
                elif not item["in_engine_dir"]:
                    text = "已复用本地：" + item["path"]
                    color = GREEN
                else:
                    text = "已安装：" + item["path"]
                    color = GREEN
            else:
                text = "未安装（" + item["note"] + "）"
                color = MUTED
            widgets["status"].configure(text=text, fg=color)
            widgets["download"].configure(state="disabled" if busy or item["installed"] else "normal")
            widgets["active"].configure(
                state="normal" if (item["installed"] and not busy) else "disabled",
                text="使用中" if item["active"] else "设为当前",
            )
            widgets["delete"].configure(
                state="normal" if (item["installed"] and item["in_engine_dir"] and not busy)
                else "disabled"
            )
        if cuda["installed"]:
            self.asr_cuda_status.configure(
                text=f"已安装（{cuda['version']}）：{cuda['dir']}", fg=GREEN
            )
        else:
            self.asr_cuda_status.configure(text="未安装：" + cuda["note"], fg=MUTED)
        self.asr_cuda_btn.configure(
            state="disabled" if (busy or cuda["installed"]) else "normal"
        )
        self.asr_cuda_local_btn.configure(state="disabled" if busy else "normal")
        self.asr_cancel_btn.configure(state="normal" if busy else "disabled")
        if not busy and hasattr(self, "asr_asset_hint"):
            tip = f"识别引擎目录：{wd}"
            if not engine_ok:
                tip += "（未找到 whisper-cli.exe，请先安装识别引擎）"
            self.asr_asset_hint.configure(text=tip, fg=MUTED)

    def _asr_run_asset_task(self, kind: str, payload: dict, worker_fn) -> None:
        if self.asr_asset_busy:
            self._flash_hint("已有下载/安装任务正在进行")
            return
        self.asr_asset_busy = True
        self.asr_cancel_event = threading.Event()
        cancel = self.asr_cancel_event
        self.asr_asset_progress.configure(value=0)
        self.asr_asset_hint.configure(text="准备中…", fg=ACCENT)
        self._asr_refresh_assets_ui()
        last_emit = {"t": 0.0}

        def progress(done: int, total: int, stage: str) -> None:
            now = time.monotonic()
            if total and done < total and now - last_emit["t"] < 0.08:
                return
            last_emit["t"] = now
            self.events.put({
                "type": "asr_asset_progress", "kind": kind,
                "done": int(done), "total": int(total or 0), "stage": stage,
            })

        def worker() -> None:
            try:
                result = worker_fn(progress, cancel)
                self.events.put({
                    "type": "asr_asset_done", "ok": True, "kind": kind,
                    "payload": payload, "result": result,
                })
            except asr_manager.DownloadCancelled:
                self.events.put({
                    "type": "asr_asset_done", "ok": False, "cancelled": True,
                    "kind": kind, "payload": payload, "message": "已取消",
                })
            except Exception as exc:  # noqa: BLE001
                self.events.put({
                    "type": "asr_asset_done", "ok": False, "kind": kind,
                    "payload": payload, "message": str(exc),
                })

        threading.Thread(target=worker, daemon=True, name=f"asr-asset-{kind}").start()

    def _on_asr_asset_progress(self, ev: dict) -> None:
        stage = str(ev.get("stage") or "download")
        labels = {"download": "下载中", "verify": "校验 SHA-256", "extract": "解压", "copy": "复制"}
        done = int(ev.get("done") or 0)
        total = int(ev.get("total") or 0)
        pct = (done * 100.0 / total) if total else 0.0
        self.asr_asset_progress.configure(value=max(0.0, min(100.0, pct)))
        text = labels.get(stage, stage)
        if total:
            text += f" {pct:.0f}%（{asr_assets.format_size(done)} / {asr_assets.format_size(total)}）"
        self.asr_asset_hint.configure(text=text, fg=ACCENT)

    def _on_asr_asset_done(self, ev: dict) -> None:
        self.asr_asset_busy = False
        self.asr_cancel_event = None
        kind = str(ev.get("kind") or "")
        payload = ev.get("payload") or {}
        if ev.get("ok"):
            self.asr_asset_progress.configure(value=100)
            if kind == "model":
                name = str(payload.get("model_id") or "")
                entry = asr_assets.model_entry(name)
                label = entry["title"] if entry else name
                active = asr_manager.active_model_path(self.var_command.get())
                active_ok = bool(active and Path(active).is_file())
                self._asr_refresh_assets_ui()
                if not active_ok:
                    self._asr_set_active_model(name, silent=True)
                msg = f"{label} 下载完成并已校验"
                self.asr_asset_hint.configure(text=msg, fg=GREEN)
                self._log("识别模型：" + msg)
            elif kind == "cuda":
                msg = "CUDA 加速组件已安装：" + str((ev.get("result") or {}).get("dir") or "")
                self._asr_refresh_assets_ui()
                active = asr_manager.active_model_path(self.var_command.get())
                if active and Path(active).is_file():
                    try:
                        if bridge_settings._gpu_available():
                            self._asr_apply_model_path(active, prefer_gpu=True, silent=True)
                    except Exception:  # noqa: BLE001
                        pass
                self.asr_asset_hint.configure(text=msg, fg=GREEN)
                self._log("识别组件：" + msg)
            elif kind == "import":
                count = int(payload.get("count") or 0)
                msg = f"已导入 {count} 个本地模型到识别引擎目录"
                self._asr_refresh_assets_ui()
                self.asr_asset_hint.configure(text=msg, fg=GREEN)
                self._log("识别模型：" + msg)
            else:
                self._asr_refresh_assets_ui()
            self._flash_hint("操作完成")
        else:
            detail = str(ev.get("message") or "未知错误")
            self._asr_refresh_assets_ui()
            if ev.get("cancelled"):
                msg = "已取消（已下载部分保留，下次下载会断点续传）"
                self.asr_asset_hint.configure(text=msg, fg=AMBER)
                self._log("识别资产：" + msg)
                self._flash_hint(msg)
            else:
                msg = "操作失败：" + detail
                self.asr_asset_hint.configure(text=msg, fg=RED)
                self._log("识别资产：" + msg)
                self._flash_hint(msg)
                messagebox.showwarning("识别资产管理失败", detail, parent=self.root)

    def _asr_cancel_download(self) -> None:
        if self.asr_cancel_event is not None:
            self.asr_cancel_event.set()
            self.asr_asset_hint.configure(text="正在取消…", fg=AMBER)
            self.asr_cancel_btn.configure(state="disabled")

    def _asr_start_model_download(self, model_id: str) -> None:
        entry = asr_assets.model_entry(model_id)
        if entry is None:
            return
        if not messagebox.askyesno(
            "下载识别模型",
            f"将下载 {entry['title']}（{asr_assets.format_size(entry['size'])}）。\n"
            "支持断点续传，下载完成后会自动校验 SHA-256。是否继续？",
            parent=self.root,
        ):
            return
        wd = self._asr_whisper_dir()

        def run(progress, cancel):
            return asr_manager.download_model(
                model_id, wd, progress=progress, cancel_event=cancel
            )

        self._log(f"开始下载模型：{entry['filename']} → {asr_manager.models_dir(wd)}")
        self._asr_run_asset_task("model", {"model_id": model_id}, run)

    def _asr_start_cuda_download(self) -> None:
        comp = asr_assets.CUDA_COMPONENT
        if not messagebox.askyesno(
            "下载 CUDA 加速组件",
            f"将下载 {comp['title']}（{asr_assets.format_size(comp['size'])}，解压约 1.3 GB）。\n"
            "支持断点续传并校验官方 SHA-256。是否继续？",
            parent=self.root,
        ):
            return
        wd = self._asr_whisper_dir()

        def run(progress, cancel):
            return asr_manager.install_cuda(wd, progress=progress, cancel_event=cancel)

        self._log(f"开始下载 CUDA 加速组件：{comp['filename']} → {wd / 'cuda' / 'Release'}")
        self._asr_run_asset_task("cuda", {}, run)

    def _asr_install_cuda_local(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 CUDA 组件 ZIP（whisper-bin-win-cuda-12.4.0-x64.zip）",
            filetypes=[("ZIP 文件", "*.zip"), ("所有文件", "*.*")],
        )
        if not path:
            return
        wd = self._asr_whisper_dir()

        def run(progress, cancel):
            return asr_manager.install_cuda(
                wd, progress=progress, cancel_event=cancel, local_zip=path
            )

        self._log(f"使用本地 ZIP 安装 CUDA 组件：{path}")
        self._asr_run_asset_task("cuda", {}, run)

    def _asr_import_local_model(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择本地 GGML 模型文件（可多选）",
            filetypes=[("GGML 模型", "ggml-*.bin"), ("BIN 文件", "*.bin"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        wd = self._asr_whisper_dir()
        items = [str(Path(p)) for p in paths]

        def run(progress, cancel):
            out = []
            for src in items:
                out.append(asr_manager.import_model(
                    src, wd, progress=progress, cancel_event=cancel
                ))
            return out

        names = ", ".join(Path(p).name for p in items)
        self._log(f"导入本地模型到 {asr_manager.models_dir(wd)}：{names}")
        self._asr_run_asset_task("import", {"count": len(items)}, run)

    def _asr_apply_model_path(self, model_path: str, prefer_gpu=None, silent: bool = False) -> bool:
        wd = self._asr_whisper_dir()
        try:
            result = asr_manager.select_command(wd, model_path, prefer_gpu=prefer_gpu)
        except Exception as exc:  # noqa: BLE001
            msg = f"无法切换模型：{exc}"
            self.asr_asset_hint.configure(text=msg, fg=RED)
            self._log(msg)
            if not silent:
                messagebox.showwarning("无法切换模型", msg, parent=self.root)
            return False
        self.var_engine.set("command")
        self.var_command.set(str(result["command"]))
        self.var_server_enabled.set(True)
        self._on_engine_change()
        self._save_settings()
        self._asr_refresh_assets_ui()
        label = "CUDA" if result["variant"] == "cuda" else "CPU"
        msg = f"当前模型：{Path(model_path).name}（{label}）"
        self.asr_asset_hint.configure(text=msg, fg=GREEN)
        self._log(msg)
        if not silent:
            self._flash_hint(msg)
        return True

    def _asr_set_active_model(self, model_id: str, silent: bool = False, prefer_gpu=None) -> None:
        wd = self._asr_whisper_dir()
        active_path = asr_manager.active_model_path(self.var_command.get())
        statuses = {m["id"]: m for m in asr_manager.model_statuses(wd, active_model=active_path)}
        item = statuses.get(model_id)
        if not item or not item.get("installed"):
            self.asr_asset_hint.configure(text="该模型尚未安装，请先下载或导入", fg=AMBER)
            return
        self._asr_apply_model_path(item["path"], prefer_gpu=prefer_gpu, silent=silent)

    def _asr_delete_model(self, model_id: str) -> None:
        entry = asr_assets.model_entry(model_id)
        wd = self._asr_whisper_dir()
        statuses = {m["id"]: m for m in asr_manager.model_statuses(wd, active_model="")}
        item = statuses.get(model_id)
        if not item or not item.get("installed"):
            return
        if not item.get("in_engine_dir"):
            messagebox.showinfo(
                "不删除共享模型",
                f"该模型位于其他目录（可能被 D:\\whisper 等其他程序共用）：\n{item['path']}\n\n"
                "为避免影响其他程序，请在文件管理器中手动管理。",
                parent=self.root,
            )
            return
        name = entry["title"] if entry else model_id
        if not messagebox.askyesno(
            "删除模型",
            f"确定删除已下载的模型文件吗？\n{name}\n{item['path']}",
            parent=self.root,
        ):
            return
        was_active = bool(item.get("active"))
        if not was_active:
            active = asr_manager.active_model_path(self.var_command.get())
            try:
                was_active = bool(active) and (
                    Path(active).resolve() == Path(item["path"]).resolve()
                )
            except OSError:
                was_active = False
        try:
            asr_manager.delete_model(wd, item["path"])
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("删除失败", str(exc), parent=self.root)
            return
        self._log(f"已删除模型：{item['path']}")
        self._asr_refresh_assets_ui()
        if was_active:
            self.asr_asset_hint.configure(
                text=f"已删除 {name}（原为当前模型，请重新下载/选择模型并设为当前）", fg=AMBER
            )
        else:
            self.asr_asset_hint.configure(text=f"已删除 {name}", fg=GREEN)

    def _asr_open_models_dir(self) -> None:
        wd = self._asr_whisper_dir()
        target = asr_manager.models_dir(wd)
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                messagebox.showinfo("模型目录", str(target), parent=self.root)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("无法打开目录", str(exc), parent=self.root)

    def _toggle_key_visible(self) -> None:
        self.api_key_entry.configure(show="" if self.var_show_key.get() else "•")

    def _on_polish_change(self) -> None:
        state = "normal" if self.var_polish_enabled.get() else "disabled"
        for widget in (self.polish_base_url_entry, self.polish_api_key_entry,
                       self.polish_model_entry, self.polish_timeout_entry,
                       self.polish_prompt_entry, self.hotwords_entry):
            widget.configure(state=state)

    def _on_translate_change(self) -> None:
        state = "normal" if self.var_translate_enabled.get() else "disabled"
        for widget in (self.translate_ai_radio, self.translate_whisper_radio):
            widget.configure(state=state)

    def _toggle_polish_key_visible(self) -> None:
        self.polish_api_key_entry.configure(
            show="" if self.var_polish_show_key.get() else "•"
        )

    # ---------- 行为 ----------
    def _toggle_listen(self) -> None:
        if self._stopping or self._flashing:
            return
        if self._listen_pending:
            self._flash_hint("正在释放工牌蓝牙连接，请稍候…")
            return
        if self.runner.running:
            self._stop_listen()
        else:
            self._start_listen()

    def _start_listen(self) -> None:
        if self.runner.running or self._listen_pending:
            return
        if self.badge_link.connected:
            # 设备只有一条 BLE 连接：先断开工牌持久连接，让设备重新广播给语音监听。
            self._listen_pending = True
            self._set_state("scanning", "正在释放工牌蓝牙连接…")
            self.listen_btn.configure(text="停止聆听", state="normal")
            self._update_controls()
            self._log("语音：自动断开工牌蓝牙连接，把设备蓝牙让给语音输入")
            self._flash_hint("已自动断开工牌蓝牙连接，正在启动语音监听…")

            def worker() -> None:
                self.badge_link.disconnect()

            def done(_result, error) -> None:
                self._listen_pending = False
                if error is not None:
                    self._log(f"语音：断开工牌蓝牙连接失败: {error}")
                    self._flash_hint(f"断开工牌蓝牙连接失败：{error}")
                if self._stopping or self.runner.running:
                    return
                self._do_start_listen()

            self._badge_run_async(worker, done)
            return
        self._do_start_listen()

    def _do_start_listen(self) -> None:
        if self.runner.running:
            return
        self.cfg = self._form_to_cfg()
        self._stopping = False
        self._pending_restart = False
        self.recording = False
        self.rec_start = None
        self.processing = False
        self._set_state("scanning", "正在启动蓝牙监听…")
        self.listen_btn.configure(text="停止聆听", state="normal")
        self._update_controls()
        self.runner.start(copy.deepcopy(self.cfg))

    def _stop_listen(self, hint: str = "正在停止…") -> None:
        if not self.runner.running:
            self._finish_stopped()
            return
        self._stopping = True
        self._set_state("stopping", hint)
        self.listen_btn.configure(state="disabled")

        def worker() -> None:
            self.runner.stop(timeout=4.0)

        threading.Thread(target=worker, daemon=True, name="bridge-stop").start()

    def _finish_stopped(self) -> None:
        self._stopping = False
        self.recording = False
        self.rec_start = None
        self.processing = False
        self.listen_btn.configure(
            text="开始聆听", state="disabled" if self._flashing else "normal")
        self.base_state = "stopped"
        self.detail = ""
        self._refresh_status()
        self._update_controls()
        self.timer_label.configure(text="")

    def _on_runner_finished(self) -> None:
        if self._stopping:
            return
        self._finish_stopped()

    def _update_controls(self) -> None:
        busy = self.runner.running or self._stopping or self._flashing
        self.scan_btn.configure(state="disabled" if busy else "normal")

    def _scan_clicked(self) -> None:
        if self.runner.running or self._stopping:
            self._flash_hint("请先停止聆听再扫描设备")
            return
        self.scan_btn.configure(state="disabled")
        cfg = self._form_to_cfg()
        self._log("正在扫描附近蓝牙设备（约 5 秒）…")
        self._flash_hint("正在扫描附近蓝牙设备…")

        def worker() -> None:
            try:
                items = self.runner.scan(cfg, timeout=5.0)
                out = []
                for dev, adv in items:
                    out.append({
                        "name": dev.name or "",
                        "address": str(getattr(dev, "address", "")),
                        "rssi": getattr(adv, "rssi", None),
                        "match": voice_bridge.match_device(dev, adv, cfg),
                    })
                self.events.put({"type": "devices", "items": out})
            except Exception as exc:  # noqa: BLE001
                self.events.put({"type": "device_scan_error", "message": str(exc)})

        threading.Thread(target=worker, daemon=True, name="ble-scan").start()

    def _restart_if_running(self) -> None:
        if self.runner.running or self._stopping:
            self._pending_restart = True
            self._stop_listen("设置已更新，正在重新连接…")

    def _save_settings(self) -> None:
        try:
            cfg = self._form_to_cfg()
            bridge_settings.save_config_file(cfg, self.config_path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", str(exc), parent=self.root)
            return
        self.cfg = cfg
        self.save_hint.configure(text="已保存 ✓")
        self.root.after(3000, lambda: self.save_hint.configure(text=""))
        self._log(f"设置已保存到 {self.config_path}")
        tcfg = cfg.get("translate") or {}
        if tcfg.get("enabled"):
            self._log(
                "翻译：已启用（"
                + ("Whisper 离线翻译" if tcfg.get("engine") == "whisper" else "AI 翻译")
                + "）"
            )
        else:
            self._log("翻译：未启用")
        pcfg = cfg.get("polish") or {}
        self._log("文本润色：" + ("已启用" if pcfg.get("enabled") else "未启用"))
        self._flash_hint("设置已保存")
        self._restart_if_running()
        self._update_controls()
        if hasattr(self, "asr_model_rows"):
            self._asr_refresh_assets_ui()

    def _retry_last(self) -> None:
        if not self.runner.retry_last():
            self._flash_hint("请先点击「开始聆听」连接设备后再重试")

    def _copy_text(self, text: str, what: str = "文本") -> None:
        if not text:
            self._flash_hint("没有可复制的内容")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self._flash_hint(f"已复制{what}到剪贴板")

    def _copy_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            self._flash_hint("请先选中一条历史记录")
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        if 0 <= idx < len(self.history):
            self._copy_text(self.history[idx]["text"], "历史记录")

    def _clear_history(self) -> None:
        self.history.clear()
        self._refresh_history()

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _flash_hint(self, text: str) -> None:
        self.hint_label.configure(text=text)

    # ---------- 状态与事件 ----------
    def _set_state(self, state: str, detail: str = "") -> None:
        self.base_state = state
        if detail:
            self.detail = detail
        self._refresh_status()

    def _refresh_status(self) -> None:
        if self.recording:
            label, color, desc = STATE_STYLE["recording"]
        elif self.processing:
            if self.processing_stage == "polish":
                label, color, desc = "正在润色…", ACCENT, "正在调用大模型润色识别结果…"
            else:
                label, color, desc = STATE_STYLE["processing"]
        else:
            label, color, state_desc = STATE_STYLE.get(
                self.base_state, STATE_STYLE["stopped"]
            )
            if self.base_state == "connected" and self.detail:
                desc = f"{self.detail}  ·  {state_desc}"
            else:
                desc = self.detail or state_desc
        self.state_label.configure(text=label)
        self.dot_canvas.itemconfig(self.dot, fill=color)
        self.desc_label.configure(text=desc)

    def _set_result_text(self, text: str) -> None:
        self.result_text.configure(state="normal")
        self.result_text.delete("1.0", "end")
        if text:
            self.result_text.insert("1.0", text)
        else:
            self.result_text.insert("1.0", "等待语音输入…", ("muted",))
        self.result_text.configure(state="disabled")

    def _refresh_history(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for i, item in enumerate(self.history[:100]):
            self.tree.insert(
                "", "end", iid=str(i),
                values=(item["time"], item["text"], f"{item['elapsed']:.1f}s"),
            )

    def _log(self, msg: str) -> None:
        line = time.strftime("[%H:%M:%S] ") + msg
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 800:
            self.log_text.delete("1.0", f"{lines - 800}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        try:
            log_path = HERE / "gui.log"
            if log_path.exists() and log_path.stat().st_size > 512 * 1024:
                log_path.write_text("", encoding="utf-8")
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def _on_result(self, ev: dict) -> None:
        text = str(ev.get("text") or "")
        elapsed = float(ev.get("elapsed") or 0.0)
        delivery = str(ev.get("delivery") or "")
        polished = bool(ev.get("polished"))
        if not text:
            self._flash_hint("未识别到文字，请靠近设备麦克风再说一次")
            return
        self.last_text = text
        self._set_result_text(text)
        self.history.insert(
            0,
            {"time": time.strftime("%H:%M:%S"), "text": text,
             "elapsed": elapsed, "delivery": delivery, "polished": polished},
        )
        self._refresh_history()
        tag = "已润色" if polished else "未润色"
        if delivery == "clipboard+paste":
            self._flash_hint(f"已识别并粘贴到当前窗口（{tag}，{elapsed:.1f} 秒）")
        elif delivery == "clipboard":
            self._flash_hint(f"已识别并复制到剪贴板（{tag}，{elapsed:.1f} 秒）")
        else:
            self._flash_hint(f"已识别（{tag}）：{text}")

    def _on_fatal(self, msg: str) -> None:
        self._set_state("error", msg)
        self.listen_btn.configure(text="开始聆听", state="normal")
        self._log(f"错误: {msg}")
        self._flash_hint(msg)
        messagebox.showwarning("无法启动监听", msg, parent=self.root)

    def _on_devices(self, items: list) -> None:
        self.scan_btn.configure(state="disabled" if self.runner.running else "normal")
        target = self.var_device.get().strip() or voice_bridge.DEFAULT_CONFIG["device_name"]
        names: list[str] = []
        matched: list[str] = []
        for item in sorted(items, key=lambda x: str(x.get("address", ""))):
            name = item.get("name") or "（未知设备）"
            if name not in names:
                names.append(name)
            tag = "  ★ 目标设备" if item.get("match") else ""
            self._log(f"[扫描] {name}  {item.get('address')}  RSSI={item.get('rssi')}{tag}")
            if item.get("match") and name not in matched:
                matched.append(name)
        if not items:
            self._flash_hint("未发现任何蓝牙设备，请确认电脑蓝牙已开启")
            return
        values = list(dict.fromkeys(matched + [target] + names))
        self.device_combo.configure(values=values)
        if matched:
            self.var_device.set(matched[0])
            self._flash_hint(f"已发现目标设备：{matched[0]}（保存设置后生效）")
        else:
            self._flash_hint(f"未发现「{target}」，请确认设备已开机；可在日志中查看扫描结果")

    def _handle_event(self, ev: dict) -> None:
        typ = ev.get("type")
        if typ == "log":
            self._log(str(ev.get("message") or ""))
        elif typ == "state":
            st = str(ev.get("state") or "")
            if st == "stopped":
                self._on_runner_finished()
            else:
                self._set_state(st, str(ev.get("detail") or ""))
                self._update_controls()
        elif typ == "recording":
            if ev.get("active"):
                self.recording = True
                self.rec_start = time.monotonic()
            else:
                self.recording = False
                self.rec_start = None
                if ev.get("aborted"):
                    self._flash_hint("设备取消了本次录音")
            self._refresh_status()
        elif typ == "processing":
            self.processing = bool(ev.get("active"))
            if self.processing:
                self.processing_stage = str(ev.get("stage") or "asr")
                if ev.get("retry"):
                    self._flash_hint("正在重新识别上次录音…")
                elif ev.get("seconds") is not None:
                    self._flash_hint(f"收到 {float(ev['seconds']):.1f} 秒录音，正在识别…")
                elif self.processing_stage == "polish":
                    self._flash_hint("正在润色识别结果…")
            else:
                self.processing_stage = ""
            self._refresh_status()
        elif typ == "result":
            self._on_result(ev)
        elif typ == "error":
            self._flash_hint(str(ev.get("message") or "发生错误"))
        elif typ == "fatal":
            self._on_fatal(str(ev.get("message") or ""))
        elif typ == "devices":
            self._on_devices(list(ev.get("items") or []))
        elif typ == "device_scan_error":
            self.scan_btn.configure(state="normal")
            msg = str(ev.get("message") or "")
            self._log(f"扫描失败: {msg}")
            self._flash_hint("蓝牙扫描失败：" + msg)
        elif typ == "asr_test_done":
            self._on_asr_test_done(ev)
        elif typ == "asr_asset_progress":
            self._on_asr_asset_progress(ev)
        elif typ == "asr_asset_done":
            self._on_asr_asset_done(ev)
        elif typ == "flash_log":
            line = str(ev.get("message") or "")
            if line:
                self._log(f"[烧录] {line}")
        elif typ == "flash_done":
            self._on_flash_done(bool(ev.get("ok")), str(ev.get("message") or ""))
        elif typ == "hint":
            self._flash_hint(str(ev.get("message") or ""))
        elif typ == "show_window":
            self._show_window()
        elif typ == "quit_app":
            self._quit_app()
        elif typ == "badge_done":
            callback = ev.get("on_done")
            if callable(callback):
                callback(ev.get("result"), ev.get("error"))
        elif typ == "badge_link_state":
            self._badge_link_state_ui(bool(ev.get("connected")),
                                      str(ev.get("detail") or ""))

    def _poll(self) -> None:
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_event(ev)
            except Exception as exc:  # noqa: BLE001
                self._log(f"界面事件处理异常: {exc}")
        if self._stopping and not self.runner.running:
            restart = self._pending_restart
            self._pending_restart = False
            self._finish_stopped()
            if restart:
                self._start_listen()
        self.root.after(60, self._poll)

    def _tick(self) -> None:
        if self.recording and self.rec_start is not None:
            elapsed = time.monotonic() - self.rec_start
            self.timer_label.configure(
                text=f"录音 {int(elapsed) // 60:02d}:{int(elapsed) % 60:02d}"
            )
            blink = int(elapsed * 2) % 2 == 0
            self.dot_canvas.itemconfig(self.dot, fill=RED if blink else RED_SOFT)
        elif self.processing:
            self.timer_label.configure(
                text="润色中…" if self.processing_stage == "polish" else "识别中…"
            )
        else:
            self.timer_label.configure(text="")
        self.root.after(100, self._tick)

    def _ensure_tray(self) -> bool:
        """创建系统托盘图标（首次隐藏窗口时按需创建）。"""
        if self._tray_icon is not None:
            return True
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as exc:  # noqa: BLE001
            self._log(f"无法加载托盘依赖: {exc}")
            return False
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((2, 2, 62, 62), fill=(37, 99, 235, 255))
        draw.rounded_rectangle((25, 12, 39, 40), radius=7, fill=(255, 255, 255, 255))
        draw.arc((19, 26, 45, 46), start=0, end=180, fill=(255, 255, 255, 255), width=4)
        draw.line((32, 45, 32, 54), fill=(255, 255, 255, 255), width=4)
        draw.line((23, 54, 41, 54), fill=(255, 255, 255, 255), width=4)
        menu = pystray.Menu(
            pystray.MenuItem(
                "显示主窗口",
                lambda *_: self.events.put({"type": "show_window"}),
                default=True,
            ),
            pystray.MenuItem(
                "退出",
                lambda *_: self.events.put({"type": "quit_app"}),
            ),
        )
        try:
            icon = pystray.Icon(
                "folo_badge_desktop", image, "FoloPassport 工牌与语音（后台运行）", menu)
            threading.Thread(target=icon.run, name="tray-icon", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            self._log(f"创建托盘图标失败: {exc}")
            return False
        self._tray_icon = icon
        return True

    def _hide_to_tray(self) -> None:
        """关闭窗口时隐藏到托盘，后台继续运行并保持蓝牙连接。"""
        if not self._ensure_tray():
            messagebox.showwarning(
                "无法隐藏到后台",
                "缺少托盘依赖 pystray / pillow，请执行:\n"
                "pip install -r tools/pc_badge/requirements.txt",
                parent=self.root,
            )
            return
        try:
            self.root.withdraw()
        except tk.TclError:
            return
        self._log("窗口已隐藏到托盘，程序继续在后台运行并保持连接；点击托盘图标可恢复窗口")
        try:
            self._tray_icon.notify(
                "语音输入已在后台运行，点击托盘图标可恢复窗口", "FoloPassport 工牌与语音")
        except Exception:  # noqa: BLE001
            pass

    def _show_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _quit_app(self) -> None:
        """真正退出程序：停止蓝牙监听并移除托盘图标。"""
        try:
            if self.runner.running:
                self.runner.stop(timeout=1.5)
        except Exception:  # noqa: BLE001
            pass
        try:
            asr.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.badge_link.close()
        except Exception:  # noqa: BLE001
            pass
        tray = getattr(self, "_tray_icon", None)
        if tray is not None:
            try:
                tray.stop()
            except Exception:  # noqa: BLE001
                pass
            self._tray_icon = None
        try:
            self.root.quit()
            self.root.destroy()
        except tk.TclError:
            pass

    def _on_close(self) -> None:
        if getattr(self, "_flashing", False):
            messagebox.showwarning(
                "正在烧录", "烧录进行中，请等待完成后再关闭窗口。", parent=self.root)
            return
        self._hide_to_tray()


INSTANCE_PORT = 47654


def _acquire_instance():
    """单实例保护：已有实例在后台运行时通知它显示窗口并返回 None。"""
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", INSTANCE_PORT))
        srv.listen(4)
        return srv
    except OSError:
        srv.close()
        try:
            with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=1.5) as conn:
                conn.sendall(b"SHOW\n")
        except OSError:
            pass
        return None


def _serve_instance(srv, app: App) -> None:
    while True:
        try:
            conn, _addr = srv.accept()
        except OSError:
            return
        try:
            data = conn.recv(16)
            if data.strip().upper() == b"SHOW":
                app.events.put({"type": "show_window"})
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


def _apply_window_icon(root: tk.Tk) -> None:
    try:
        if getattr(sys, "frozen", False):
            ico = Path(getattr(sys, "_MEIPASS", "")) / "badge_app.ico"
        else:
            ico = HERE / "assets" / "badge_app.ico"
        if ico.is_file():
            root.iconbitmap(default=str(ico))
    except tk.TclError:
        pass


def _run_selfcheck() -> int:
    """打包自检：验证冻结后的依赖模块、内置 esptool 助手与配置目录可写。"""
    lines: list[str] = []
    ok = True

    def check(name: str, fn) -> None:
        nonlocal ok
        try:
            detail = fn()
            lines.append(f"OK   {name}: {detail}".rstrip())
        except Exception as exc:  # noqa: BLE001
            ok = False
            lines.append(f"FAIL {name}: {exc}")

    check("badge_api", lambda: f"{len(badge_api.default_state()['cards'])} 张默认卡片")

    def check_bleak():
        import bleak
        from bleak.backends.winrt import adapter, client, scanner  # noqa: F401
        return getattr(bleak, "__version__", "")

    check("bleak", check_bleak)

    def check_serial():
        from serial.tools import list_ports
        return f"{len(list(list_ports.comports()))} 个串口"

    check("serial", check_serial)

    def check_opencc():
        import opencc
        return opencc.OpenCC("t2s").convert("測試")

    check("opencc", check_opencc)

    def check_pystray():
        import pystray
        import pystray._win32  # noqa: F401
        return str(getattr(pystray, "__file__", ""))

    check("pystray", check_pystray)

    def check_pil():
        from PIL import Image, ImageDraw  # noqa: F401
        return Image.__version__

    check("PIL", check_pil)

    def check_flash():
        status = bridge_flash.dependencies_status()
        if status:
            raise RuntimeError(status)
        return str(bridge_flash.esptool_helper_path() or "ok")

    check("flash", check_flash)

    def check_helper():
        import subprocess as sp
        helper = bridge_flash.esptool_helper_path()
        if helper is None:
            raise RuntimeError("未找到内置 esptool 助手")
        proc = sp.run([str(helper), "--selfcheck"], capture_output=True, text=True,
                      timeout=90)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:160]
            raise RuntimeError(f"rc={proc.returncode} {detail}")
        out = (proc.stdout or "").strip()
        return out or "可运行"

    check("esptool-helper", check_helper)

    def check_data_dir():
        probe = HERE / ".selfcheck.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return str(HERE)

    check("data-dir", check_data_dir)
    lines.append("RESULT: " + ("PASS" if ok else "FAIL"))
    try:
        (HERE / "selfcheck.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


def main(config_path: str | None = None) -> int:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if "--selfcheck" in sys.argv[1:]:
        return _run_selfcheck()
    enable_dpi_awareness()
    server = _acquire_instance()
    if server is None:
        return 0
    path = Path(config_path) if config_path else HERE / "config.json"
    root = tk.Tk()
    _apply_window_icon(root)
    root.title("FoloPassport 工牌与语音")
    try:
        dpi = root.winfo_fpixels("1i")
        scale = max(1.0, dpi / 96.0)
        root.tk.call("tk", "scaling", dpi / 72.0)
    except tk.TclError:
        scale = 1.0
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    want_w, want_h = int(1100 * scale), int(830 * scale)
    win_w = min(want_w, max(640, sw - 40))
    win_h = min(want_h, max(480, sh - 80))
    root.geometry(f"{win_w}x{win_h}")
    root.minsize(int(640 * scale), int(480 * scale))
    root.configure(bg=BG)
    app = App(root, path)
    app.ui_scale = scale
    threading.Thread(target=_serve_instance, args=(server, app), name="instance",
                     daemon=True).start()
    app.root.mainloop()
    try:
        server.close()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
