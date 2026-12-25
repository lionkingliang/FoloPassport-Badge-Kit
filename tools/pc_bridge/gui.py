#!/usr/bin/env python3
"""FoloPassport 语音输入 —— 电脑端图形界面（tkinter，纯标准库）。

用法：
  python tools/pc_bridge/gui.py
  python tools/pc_bridge/voice_bridge.py --gui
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

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import flash as bridge_flash  # noqa: E402
import settings as bridge_settings  # noqa: E402
import voice_bridge  # noqa: E402

# 配色
BG = "#f3f5f8"
CARD = "#ffffff"
BORDER = "#dfe3e8"
TEXT = "#1f2937"
MUTED = "#6b7280"
ACCENT = "#2563eb"
ACCENT_ACTIVE = "#1d4ed8"
ACCENT_DISABLED = "#a5bdf0"
GREEN = "#15803d"
AMBER = "#b45309"
RED = "#b91c1c"
RED_SOFT = "#f5a3a3"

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
        self._flashing = False
        self._flash_ports: list[dict] = []
        self._tray_icon = None
        self.history: list[dict] = []
        self.last_text = ""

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
            msg = "未检测到 bleak 依赖，需先执行: pip install -r tools/pc_bridge/requirements.txt"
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

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=BG)
        container.pack(fill="both", expand=True, padx=14, pady=12)
        container.grid_rowconfigure(1, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._build_header(container)

        self.notebook = ttk.Notebook(container)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self._build_main_tab(self.notebook)
        self._build_settings_tab(self.notebook)
        self._build_flash_tab(self.notebook)
        self._build_log_tab(self.notebook)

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
        tk.Label(title_box, text="FoloPassport 语音输入", font=self.f_title, bg=BG,
                 fg=TEXT).pack(anchor="w")
        tk.Label(title_box, text="按住设备 OK 键说话，松开后自动识别并粘贴；上键发送、长按断开；下键清屏、长按撤销",
                 font=self.f_small, bg=BG, fg=MUTED).pack(anchor="w", pady=(2, 0))

        self.listen_btn = ttk.Button(header, text="开始聆听", style="Accent.TButton",
                                     command=self._toggle_listen)
        self.listen_btn.grid(row=0, column=1, sticky="e")

    def _build_main_tab(self, notebook: ttk.Notebook) -> None:
        tab = tk.Frame(notebook, bg=BG, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)
        notebook.add(tab, text="语音输入")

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
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        tab = tk.Frame(canvas, bg=BG, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)
        win = canvas.create_window((0, 0), window=tab, anchor="nw")
        tab.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))

        def _on_wheel(event):
            try:
                if (canvas.winfo_ismapped()
                        and canvas.winfo_rootx() <= event.x_root <= canvas.winfo_rootx() + canvas.winfo_width()
                        and canvas.winfo_rooty() <= event.y_root <= canvas.winfo_rooty() + canvas.winfo_height()):
                    canvas.yview_scroll(int(-event.delta / 120), "units")
            except tk.TclError:
                pass

        notebook.bind_all("<MouseWheel>", _on_wheel)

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
        self.var_auto_paste = tk.BooleanVar(value=True)
        self.var_hotwords = tk.StringVar()
        self.var_polish_enabled = tk.BooleanVar(value=False)
        self.var_polish_base_url = tk.StringVar()
        self.var_polish_api_key = tk.StringVar()
        self.var_polish_show_key = tk.BooleanVar(value=False)
        self.var_polish_model = tk.StringVar()
        self.var_polish_timeout = tk.StringVar()
        self.var_polish_prompt = tk.StringVar()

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

        # 设备与粘贴卡
        card2 = self._make_card(tab)
        card2.grid(row=1, column=0, sticky="ew", pady=(10, 0))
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
        card3.grid(row=2, column=0, sticky="ew", pady=(10, 0))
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

        # 保存行
        save_row = tk.Frame(tab, bg=BG)
        save_row.grid(row=3, column=0, sticky="w", pady=(12, 0))
        ttk.Button(save_row, text="保存设置", command=self._save_settings).pack(side="left")
        self.save_hint = tk.Label(save_row, text="", bg=BG, fg=GREEN, font=self.f_small)
        self.save_hint.pack(side="left", padx=(10, 0))

    def _build_flash_tab(self, notebook: ttk.Notebook) -> None:
        tab = tk.Frame(notebook, bg=BG, padx=12, pady=12)
        tab.grid_columnconfigure(0, weight=1)
        notebook.add(tab, text="烧录固件")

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
                 "请选择设备串口与合并固件（如 build/FoloToy-AI-Passport-full.bin）。",
            font=self.f_small, bg=CARD, fg=MUTED, justify="left", anchor="w",
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 8))

        row = 2
        tk.Label(inner, text="串口", font=self.f_body, bg=CARD, fg=TEXT).grid(
            row=row, column=0, sticky="w", pady=4, padx=(0, 10))
        self.flash_port_combo = ttk.Combobox(
            inner, textvariable=self.var_flash_port, state="readonly")
        self.flash_port_combo.grid(row=row, column=1, sticky="ew", pady=4)
        self.flash_refresh_btn = ttk.Button(
            inner, text="刷新端口", command=self._flash_refresh_ports)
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
        self._flash_refresh_ports()
        dep_msg = bridge_flash.dependencies_status()
        if dep_msg:
            self.flash_status_label.configure(text="烧录依赖未就绪", fg=AMBER)
            self._log(dep_msg)
        default = bridge_flash.default_firmware_path()
        if default.is_file():
            self.var_flash_fw.set(str(default))
        else:
            self._update_flash_info()

    def _flash_refresh_ports(self) -> None:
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
        if labels:
            cur = self.var_flash_port.get()
            self.var_flash_port.set(cur if cur in labels else labels[0])
        else:
            self.var_flash_port.set("")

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
        self._flash_refresh_ports()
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
        self.var_auto_paste.set(form["auto_paste"])
        self.var_hotwords.set(form["hotwords"])
        self.var_polish_enabled.set(form["polish_enabled"])
        self.var_polish_base_url.set(form["polish_base_url"])
        self.var_polish_api_key.set(form["polish_api_key"])
        self.var_polish_model.set(form["polish_model"])
        self.var_polish_timeout.set(form["polish_timeout_s"])
        self.var_polish_prompt.set(form["polish_prompt"])
        self._on_engine_change()
        self._on_polish_change()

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
            "polish_enabled": bool(self.var_polish_enabled.get()),
            "polish_base_url": self.var_polish_base_url.get(),
            "polish_api_key": self.var_polish_api_key.get(),
            "polish_model": self.var_polish_model.get(),
            "polish_timeout_s": self.var_polish_timeout.get(),
            "polish_prompt": self.var_polish_prompt.get(),
        }

    def _form_to_cfg(self) -> dict:
        return bridge_settings.form_to_cfg(self._read_form(), copy.deepcopy(self.cfg))

    def _on_engine_change(self) -> None:
        engine = self.var_engine.get()
        openai_state = "normal" if engine == "openai" else "disabled"
        for widget in (self.base_url_entry, self.api_key_entry, self.model_entry,
                       self.language_entry, self.timeout_entry):
            widget.configure(state=openai_state)
        self.command_entry.configure(
            state="normal" if engine == "command" else "disabled"
        )

    def _toggle_key_visible(self) -> None:
        self.api_key_entry.configure(show="" if self.var_show_key.get() else "•")

    def _on_polish_change(self) -> None:
        state = "normal" if self.var_polish_enabled.get() else "disabled"
        for widget in (self.polish_base_url_entry, self.polish_api_key_entry,
                       self.polish_model_entry, self.polish_timeout_entry,
                       self.polish_prompt_entry, self.hotwords_entry):
            widget.configure(state=state)

    def _toggle_polish_key_visible(self) -> None:
        self.polish_api_key_entry.configure(
            show="" if self.var_polish_show_key.get() else "•"
        )

    # ---------- 行为 ----------
    def _toggle_listen(self) -> None:
        if self._stopping or self._flashing:
            return
        if self.runner.running:
            self._stop_listen()
        else:
            self._start_listen()

    def _start_listen(self) -> None:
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
        pcfg = cfg.get("polish") or {}
        self._log("文本润色：" + ("已启用" if pcfg.get("enabled") else "未启用"))
        self._flash_hint("设置已保存")
        self._restart_if_running()
        self._update_controls()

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
            log_path = voice_bridge.app_dir() / "gui.log"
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
                "folo_voice_input", image, "FoloPassport 语音输入（后台运行）", menu)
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
                "pip install -r tools/pc_bridge/requirements.txt",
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
                "语音输入已在后台运行，点击托盘图标可恢复窗口", "FoloPassport 语音输入")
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


INSTANCE_PORT = 47653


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


def _run_selftest() -> int:
    """打包自检（--selftest）：验证依赖、数据文件与路径，不启动界面。"""
    import json

    result: dict = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_dir": str(voice_bridge.app_dir()),
        "config_path": str(voice_bridge.default_config_path()),
        "config_exists": voice_bridge.default_config_path().is_file(),
        "firmware_path": str(bridge_flash.default_firmware_path()),
        "firmware_exists": bridge_flash.default_firmware_path().is_file(),
    }
    ok = True
    for name in ("bleak", "opencc", "esptool", "serial", "pystray", "PIL", "tkinter"):
        try:
            __import__(name)
            result[name] = "ok"
        except Exception as exc:  # noqa: BLE001
            result[name] = f"FAIL: {exc}"
            ok = False
    try:
        from asr import to_simplified

        converted = to_simplified("這是一個測試")
        result["opencc_t2s"] = converted
        if converted != "这是一个测试":
            ok = False
    except Exception as exc:  # noqa: BLE001
        result["opencc_t2s"] = f"FAIL: {exc}"
        ok = False
    try:
        import esptool

        stub = (Path(esptool.__file__).resolve().parent / "targets"
                / "stub_flasher" / "2" / "esp32c3.json")
        result["esptool_stub"] = stub.is_file()
        if not stub.is_file():
            ok = False
    except Exception as exc:  # noqa: BLE001
        result["esptool_stub"] = f"FAIL: {exc}"
        ok = False
    try:
        result["serial_ports"] = len(bridge_flash.list_serial_ports())
    except Exception as exc:  # noqa: BLE001
        result["serial_ports"] = f"FAIL: {exc}"
        ok = False
    try:
        fw = bridge_flash.default_firmware_path()
        existing = {p["device"].upper() for p in bridge_flash.list_serial_ports()}
        if fw.is_file() and "COM99" not in existing:
            lines: list[str] = []
            rc = bridge_flash._flash_inprocess("COM99", fw, on_log=lines.append)  # noqa: SLF001
            flash_check = {"rc": rc, "has_error": any("COM99" in line for line in lines)}
            result["flash_inprocess_bad_port"] = flash_check
            if rc == 0 or not flash_check["has_error"]:
                ok = False
        else:
            result["flash_inprocess_bad_port"] = "skipped"
    except Exception as exc:  # noqa: BLE001
        result["flash_inprocess_bad_port"] = f"FAIL: {exc}"
        ok = False
    result["ok"] = ok
    out = voice_bridge.app_dir() / "selftest.json"
    try:
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


def main(config_path: str | None = None) -> int:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if "--selftest" in sys.argv:
        return _run_selftest()
    enable_dpi_awareness()
    server = _acquire_instance()
    if server is None:
        return 0
    path = Path(config_path) if config_path else voice_bridge.default_config_path()
    root = tk.Tk()
    root.title("FoloPassport 语音输入")
    try:
        dpi = root.winfo_fpixels("1i")
        scale = max(1.0, dpi / 96.0)
        root.tk.call("tk", "scaling", dpi / 72.0)
    except tk.TclError:
        scale = 1.0
    root.geometry(f"{int(860 * scale)}x{int(720 * scale)}")
    root.minsize(int(720 * scale), int(600 * scale))
    root.configure(bg=BG)
    app = App(root, path)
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
