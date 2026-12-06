"""Paper Evidence Windows 桌面端（现代浅色学术风 · 可拖分栏 + 论文/页码检索跳转 + 后台线程防卡死）。"""

from __future__ import annotations

import ctypes
import io
import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

# 避免导入 pymupdf 时自动加载重型 ONNX 版面模型导致低内存报错
sys.modules.setdefault("pymupdf.layout", None)

from openai import OpenAI
from PIL import Image, ImageTk

from pdf_highlight import get_pdf_page_sizes, render_highlighted_png_bytes
from pdf_store import save_json, scan_papers_folder
from qa_engine import answer_question
from retriever import build_bm25_stats


# ----------------------------------------------------------------------
# 设计 Token（对应《Tkinter UI 设计规范》v1.1）
# ----------------------------------------------------------------------
COLORS = {
    "bg.window": "#F4F5F7",
    "bg.card": "#FFFFFF",
    "bg.subtle": "#F8F9FB",
    "bg.hover": "#EEF1F5",
    "bg.pressed": "#E3E7ED",
    "bg.statusbar": "#EDEFF2",
    "border.default": "#E3E6EB",
    "border.strong": "#D0D5DD",
    "border.focus": "#2B5FD9",
    "text.primary": "#1F2328",
    "text.secondary": "#57606A",
    "text.tertiary": "#8B949E",
    "text.placeholder": "#A0A7B1",
    "text.onPrimary": "#FFFFFF",
    "selection.bg": "#CFE0FF",
    "primary": "#2B5FD9",
    "primary.hover": "#2350BF",
    "primary.pressed": "#1C409C",
    "primary.disabled": "#AFC2EE",
    "primary.soft": "#EEF3FD",
    "badge.ok.bg": "#E6F4EA",
    "badge.ok.fg": "#1A7F37",
    "badge.partial.bg": "#FFF4DE",
    "badge.partial.fg": "#9A6700",
    "badge.none.bg": "#FDECEC",
    "badge.none.fg": "#C62828",
    "block.conflict.bg": "#FFF8E6",
    "block.conflict.bar": "#E3A008",
    "block.conflict.title": "#8A5A00",
    "block.conflict.body": "#5C4A1E",
    "block.gap.bg": "#FCF0F0",
    "block.gap.bar": "#D9534F",
    "block.gap.title": "#A93226",
    "block.gap.body": "#5E2B28",
    "chip.bg": "#EEF3FD",
    "chip.fg": "#2B5FD9",
    "chip.hover.bg": "#DCE6FB",
    "chip.hover.fg": "#1C409C",
    "chip.active.bg": "#2B5FD9",
    "chip.active.fg": "#FFFFFF",
    "canvas.bg": "#E6E9EE",
    "page.border": "#D3D8DF",
    "page.shadow": "#CDD2DA",
    "banner.info.bg": "#EEF3FD",
    "banner.info.fg": "#2B4A8A",
    "banner.ok.bg": "#E6F4EA",
    "banner.ok.fg": "#1A7F37",
    "banner.warn.bg": "#FFF4DE",
    "banner.warn.fg": "#9A6700",
    "scroll.thumb.hover": "#B6BDC7",
}

FONT_FAMILY = "Microsoft YaHei UI"
FONTS = {
    "h1": (FONT_FAMILY, 13, "bold"),
    "h2": (FONT_FAMILY, 11, "bold"),
    "body": (FONT_FAMILY, 11),
    "body_bold": (FONT_FAMILY, 11, "bold"),
    "condition": (FONT_FAMILY, 10),
    "condition_bold": (FONT_FAMILY, 10, "bold"),
    "meta": (FONT_FAMILY, 9),
    "badge": (FONT_FAMILY, 10, "bold"),
    "chip": (FONT_FAMILY, 9),
    "chip_bold": (FONT_FAMILY, 9, "bold"),
    "ui": (FONT_FAMILY, 10),
    "ui_bold": (FONT_FAMILY, 10, "bold"),
    "status": (FONT_FAMILY, 9),
    "input": (FONT_FAMILY, 11),
    "spacer_chip": (FONT_FAMILY, 6),
}

QUESTION_PLACEHOLDER = "例如：GPT-4 在 FCI 测试上的得分是多少？不同论文的实验条件一致吗？"


def get_app_dir() -> Path:
    """兼容源码运行与后续 PyInstaller 打包路径的根目录定位。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = get_app_dir()
DATA_DIR = APP_DIR / "data"
SETTINGS_PATH = DATA_DIR / "ui_settings.json"
DEFAULT_EXCLUDE = {"A类论文.pdf"}


def _enable_windows_dpi_awareness() -> None:
    """在 Windows 高分屏下启用清晰缩放，非 Windows 或旧系统自动跳过。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _ellipsize_middle(text: str, max_len: int) -> str:
    """路径或文件名超长时做中间省略，保留首尾识别信息。"""
    if len(text) <= max_len or max_len < 10:
        return text
    keep = max_len - 1
    head = keep // 2
    tail = keep - head
    return f"{text[:head]}…{text[-tail:]}"


def _load_ui_settings(path: Path) -> dict:
    """读取非敏感界面配置（只存路径等偏好，绝不读取/保存 API Key）。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_ui_settings(path: Path, data: dict) -> None:
    """保存非敏感界面配置，严禁包含任何密钥字段。"""
    safe_data = {"last_papers_dir": str(data.get("last_papers_dir", ""))}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(safe_data, ensure_ascii=False, indent=2), encoding="utf-8")


class PaperEvidenceApp:
    """本地论文证据检索桌面应用主窗口。"""

    def __init__(self, root: tk.Tk, auto_load: bool = True) -> None:
        self.root = root
        self.root.title("Paper Evidence · 本地论文证据检索")
        self.root.geometry("1440x900")
        self.root.minsize(1080, 700)
        self.root.configure(bg=COLORS["bg.window"])

        self.papers_dir: Path | None = None
        self.chunks: list[dict] = []
        self.bm25_stats: dict | None = None
        self.loaded_papers: list[str] = []
        self.loaded_paper_count = 0
        self.total_page_count = 0
        self.session_api_key: str = ""

        self.viewer_state: dict = {
            "pdf_path": None,
            "page_no": 1,
            "total_pages": 0,
            "quote": "",
            "zoom": 1.35,
        }
        self.last_highlight: dict | None = None
        self._viewer_session_id = 0
        self._loaded_viewer_pdf: Path | None = None
        self._loaded_viewer_zoom: float = 0.0
        self._page_slots: list[dict] = []
        self._total_canvas_h = 0
        self._max_page_w = 0
        self._page_photos: dict[int, ImageTk.PhotoImage] = {}
        self._rendering_pages: set[int] = set()
        self._sync_after_id: str | None = None
        self._busy_task = False
        self.task_queue: queue.Queue = queue.Queue()

        self._placeholder_active = True
        self._citation_by_tag: dict[str, dict] = {}
        self._hovered_cite_tag: str | None = None
        self._active_cite_tag: str | None = None
        self._callout_widgets: list[tuple[tk.Frame, list[tk.Label]]] = []
        self._base_status_text = "就绪：请选择包含 PDF 的论文文件夹。"

        self._build_styles()
        self._build_ui()
        self._bind_shortcuts()
        self._refresh_key_badge()
        self._show_answer_empty_state()
        self._draw_canvas_empty_state()

        self.root.after(80, self._poll_queue)
        if auto_load:
            self.root.after(150, self._try_auto_load_startup_folder)

    # ------------------------------------------------------------------
    # ttk(clam) 扁平学术风样式
    # ------------------------------------------------------------------
    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", font=FONTS["ui"], background=COLORS["bg.window"], foreground=COLORS["text.primary"])
        style.configure("TFrame", background=COLORS["bg.window"])
        style.configure("Card.TFrame", background=COLORS["bg.card"])
        style.configure("TLabel", background=COLORS["bg.window"], foreground=COLORS["text.primary"], font=FONTS["ui"])
        style.configure("Card.TLabel", background=COLORS["bg.card"], foreground=COLORS["text.secondary"], font=FONTS["ui"])
        style.configure("Muted.TLabel", background=COLORS["bg.card"], foreground=COLORS["text.tertiary"], font=FONTS["meta"])
        style.configure("TSeparator", background=COLORS["border.default"])

        style.configure(
            "Primary.TButton",
            font=FONTS["ui_bold"],
            padding=(20, 7),
            background=COLORS["primary"],
            foreground=COLORS["text.onPrimary"],
            bordercolor=COLORS["primary"],
            lightcolor=COLORS["primary"],
            darkcolor=COLORS["primary"],
            focuscolor=COLORS["primary"],
            relief=tk.FLAT,
        )
        style.map(
            "Primary.TButton",
            background=[
                ("disabled", COLORS["primary.disabled"]),
                ("pressed", COLORS["primary.pressed"]),
                ("active", COLORS["primary.hover"]),
            ],
            bordercolor=[
                ("disabled", COLORS["primary.disabled"]),
                ("pressed", COLORS["primary.pressed"]),
                ("active", COLORS["primary.hover"]),
            ],
            lightcolor=[
                ("disabled", COLORS["primary.disabled"]),
                ("pressed", COLORS["primary.pressed"]),
                ("active", COLORS["primary.hover"]),
            ],
            darkcolor=[
                ("disabled", COLORS["primary.disabled"]),
                ("pressed", COLORS["primary.pressed"]),
                ("active", COLORS["primary.hover"]),
            ],
            foreground=[("disabled", COLORS["text.onPrimary"])],
        )

        style.configure(
            "TButton",
            font=FONTS["ui"],
            padding=(12, 5),
            background=COLORS["bg.card"],
            foreground=COLORS["text.primary"],
            bordercolor=COLORS["border.strong"],
            lightcolor=COLORS["bg.card"],
            darkcolor=COLORS["bg.card"],
            focuscolor=COLORS["border.default"],
            relief=tk.FLAT,
        )
        style.map(
            "TButton",
            background=[
                ("disabled", COLORS["bg.subtle"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            lightcolor=[
                ("disabled", COLORS["bg.subtle"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            darkcolor=[
                ("disabled", COLORS["bg.subtle"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            foreground=[("disabled", COLORS["text.placeholder"])],
        )

        style.configure(
            "Tool.TButton",
            font=FONTS["ui"],
            padding=(8, 4),
            background=COLORS["bg.card"],
            foreground=COLORS["text.primary"],
            bordercolor=COLORS["bg.card"],
            lightcolor=COLORS["bg.card"],
            darkcolor=COLORS["bg.card"],
            focuscolor=COLORS["bg.card"],
            relief=tk.FLAT,
        )
        style.map(
            "Tool.TButton",
            background=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            bordercolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            lightcolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            darkcolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["bg.pressed"]),
                ("active", COLORS["bg.hover"]),
            ],
            foreground=[("disabled", COLORS["text.placeholder"])],
        )

        style.configure(
            "ToolAccent.TButton",
            font=FONTS["ui"],
            padding=(8, 4),
            background=COLORS["bg.card"],
            foreground=COLORS["primary"],
            bordercolor=COLORS["bg.card"],
            lightcolor=COLORS["bg.card"],
            darkcolor=COLORS["bg.card"],
            focuscolor=COLORS["bg.card"],
            relief=tk.FLAT,
        )
        style.map(
            "ToolAccent.TButton",
            background=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["chip.hover.bg"]),
                ("active", COLORS["primary.soft"]),
            ],
            bordercolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["chip.hover.bg"]),
                ("active", COLORS["primary.soft"]),
            ],
            lightcolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["chip.hover.bg"]),
                ("active", COLORS["primary.soft"]),
            ],
            darkcolor=[
                ("disabled", COLORS["bg.card"]),
                ("pressed", COLORS["chip.hover.bg"]),
                ("active", COLORS["primary.soft"]),
            ],
            foreground=[("disabled", COLORS["text.placeholder"])],
        )

        style.configure(
            "TCombobox",
            font=FONTS["meta"],
            padding=(6, 3),
            fieldbackground=COLORS["bg.subtle"],
            background=COLORS["bg.card"],
            foreground=COLORS["text.primary"],
            bordercolor=COLORS["border.strong"],
            lightcolor=COLORS["bg.card"],
            darkcolor=COLORS["bg.card"],
            arrowcolor=COLORS["text.secondary"],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("focus", COLORS["bg.card"]), ("readonly", COLORS["bg.subtle"])],
            bordercolor=[("focus", COLORS["border.focus"])],
            background=[("active", COLORS["bg.hover"])],
        )

        style.configure(
            "Horizontal.TProgressbar",
            thickness=4,
            troughcolor=COLORS["border.default"],
            background=COLORS["primary"],
            bordercolor=COLORS["border.default"],
            lightcolor=COLORS["primary"],
            darkcolor=COLORS["primary"],
        )

        for orient in ("Vertical", "Horizontal"):
            style.configure(
                f"{orient}.TScrollbar",
                troughcolor=COLORS["bg.card"],
                background=COLORS["border.strong"],
                bordercolor=COLORS["bg.card"],
                lightcolor=COLORS["border.strong"],
                darkcolor=COLORS["border.strong"],
                arrowcolor=COLORS["text.tertiary"],
                arrowsize=12,
            )
            style.map(
                f"{orient}.TScrollbar",
                background=[("active", COLORS["scroll.thumb.hover"])],
                lightcolor=[("active", COLORS["scroll.thumb.hover"])],
                darkcolor=[("active", COLORS["scroll.thumb.hover"])],
            )

    # ------------------------------------------------------------------
    # 界面搭建
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # 1. 顶部工具栏
        top_outer = tk.Frame(self.root, bg=COLORS["bg.card"])
        top_outer.pack(side=tk.TOP, fill=tk.X)

        top = tk.Frame(top_outer, bg=COLORS["bg.card"], padx=16, pady=10)
        top.pack(fill=tk.X)

        self.btn_choose_dir = ttk.Button(top, text="选择论文文件夹", command=self._on_choose_folder)
        self.btn_choose_dir.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_reload = ttk.Button(top, text="重新导入", command=self._on_reload_folder)
        self.btn_reload.pack(side=tk.LEFT)

        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=14, pady=2)

        self.folder_var = tk.StringVar(value="当前库：未选择论文文件夹")
        ttk.Label(top, textvariable=self.folder_var, style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 12))

        self.btn_set_key = ttk.Button(top, text="设置 API Key", command=self._on_open_key_dialog)
        self.btn_set_key.pack(side=tk.RIGHT)

        self.key_badge = tk.Label(top, text="", font=FONTS["meta"], padx=8, pady=3)
        self.key_badge.pack(side=tk.RIGHT, padx=(8, 8))

        self.progress = ttk.Progressbar(top, mode="indeterminate", length=120, style="Horizontal.TProgressbar")
        self._progress_visible = False

        tk.Frame(top_outer, bg=COLORS["border.default"], height=1).pack(fill=tk.X)

        # 2. 底部状态栏
        status_outer = tk.Frame(self.root, bg=COLORS["bg.statusbar"])
        status_outer.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Frame(status_outer, bg=COLORS["border.default"], height=1).pack(fill=tk.X)

        status_inner = tk.Frame(status_outer, bg=COLORS["bg.statusbar"], padx=16, pady=4)
        status_inner.pack(fill=tk.X)

        self.status_var = tk.StringVar(value=self._base_status_text)
        tk.Label(
            status_inner,
            textvariable=self.status_var,
            bg=COLORS["bg.statusbar"],
            fg=COLORS["text.tertiary"],
            font=FONTS["status"],
            anchor=tk.W,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.status_right_var = tk.StringVar(value="")
        tk.Label(
            status_inner,
            textvariable=self.status_right_var,
            bg=COLORS["bg.statusbar"],
            fg=COLORS["text.tertiary"],
            font=FONTS["status"],
            anchor=tk.E,
        ).pack(side=tk.RIGHT)

        # 3. 主体左右分栏
        body = tk.Frame(self.root, bg=COLORS["bg.window"], padx=12, pady=10)
        body.pack(fill=tk.BOTH, expand=True)

        self.paned = tk.PanedWindow(
            body,
            orient=tk.HORIZONTAL,
            bg=COLORS["bg.window"],
            sashwidth=8,
            sashrelief=tk.FLAT,
            bd=0,
            opaqueresize=True,
            sashcursor="sb_h_double_arrow",
        )
        self.paned.pack(fill=tk.BOTH, expand=True)

        # 左栏：支持上下拖动缩放的垂直分栏（提问卡 ↔ 回答卡）
        self.left_paned = tk.PanedWindow(
            self.paned,
            orient=tk.VERTICAL,
            bg=COLORS["bg.window"],
            sashwidth=8,
            sashrelief=tk.FLAT,
            bd=0,
            opaqueresize=True,
            sashcursor="sb_v_double_arrow",
        )
        self.paned.add(self.left_paned, minsize=400, stretch="always")

        # 提问卡
        q_card = tk.Frame(
            self.left_paned,
            bg=COLORS["bg.card"],
            highlightthickness=1,
            highlightbackground=COLORS["border.default"],
            padx=16,
            pady=12,
        )
        self.left_paned.add(q_card, minsize=150, stretch="never")

        tk.Label(
            q_card,
            text="向本地论文提问",
            bg=COLORS["bg.card"],
            fg=COLORS["text.primary"],
            font=FONTS["h2"],
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 8))

        q_actions = tk.Frame(q_card, bg=COLORS["bg.card"])
        q_actions.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))

        tk.Label(
            q_actions,
            text="Enter 提问 · Shift+Enter 换行 · 可拖动下方分隔线调大小",
            bg=COLORS["bg.card"],
            fg=COLORS["text.tertiary"],
            font=FONTS["meta"],
        ).pack(side=tk.LEFT)

        self.btn_ask = ttk.Button(q_actions, text="提 问", style="Primary.TButton", command=self._on_ask)
        self.btn_ask.pack(side=tk.RIGHT)

        self.q_input_wrap = tk.Frame(
            q_card,
            bg=COLORS["bg.subtle"],
            highlightthickness=1,
            highlightbackground=COLORS["border.strong"],
            highlightcolor=COLORS["border.focus"],
        )
        self.q_input_wrap.pack(fill=tk.BOTH, expand=True)

        self.question_box = tk.Text(
            self.q_input_wrap,
            height=3,
            wrap=tk.CHAR,
            font=FONTS["input"],
            bg=COLORS["bg.subtle"],
            fg=COLORS["text.placeholder"],
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=8,
            insertbackground=COLORS["primary"],
            selectbackground=COLORS["selection.bg"],
        )
        q_scroll = ttk.Scrollbar(self.q_input_wrap, orient=tk.VERTICAL, command=self.question_box.yview)
        self.question_box.configure(yscrollcommand=q_scroll.set)
        q_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.question_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.question_box.insert("1.0", QUESTION_PLACEHOLDER)
        self.question_box.bind("<FocusIn>", self._on_question_focus_in)
        self.question_box.bind("<FocusOut>", self._on_question_focus_out)
        self.question_box.bind("<Return>", self._on_question_return)
        self.question_box.bind("<Shift-Return>", self._on_question_shift_return)
        self.question_box.bind("<Control-Return>", self._on_question_return)

        # 回答卡
        a_card = tk.Frame(
            self.left_paned,
            bg=COLORS["bg.card"],
            highlightthickness=1,
            highlightbackground=COLORS["border.default"],
        )
        self.left_paned.add(a_card, minsize=220, stretch="always")

        self.answer_text = tk.Text(
            a_card,
            wrap=tk.CHAR,
            bg=COLORS["bg.card"],
            fg=COLORS["text.primary"],
            font=FONTS["body"],
            relief=tk.FLAT,
            bd=0,
            padx=20,
            pady=16,
            cursor="arrow",
            selectbackground=COLORS["selection.bg"],
            inactiveselectbackground=COLORS["selection.bg"],
            state=tk.DISABLED,
        )
        a_scroll = ttk.Scrollbar(a_card, orient=tk.VERTICAL, command=self.answer_text.yview)
        self.answer_text.configure(yscrollcommand=a_scroll.set)
        a_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.answer_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.answer_text.bind("<Configure>", self._on_answer_configure)

        self._configure_answer_tags()

        # 右栏：阅读工具条卡（含论文检索下拉 + 页码跳转下拉/输入） + 提示条 + PDF 画布
        right_col = tk.Frame(self.paned, bg=COLORS["bg.window"])
        self.paned.add(right_col, minsize=480, stretch="always")

        toolbar_card = tk.Frame(
            right_col,
            bg=COLORS["bg.card"],
            highlightthickness=1,
            highlightbackground=COLORS["border.default"],
            padx=12,
            pady=7,
        )
        toolbar_card.pack(fill=tk.X)

        self.file_var = tk.StringVar(value="")
        self.file_combo = ttk.Combobox(
            toolbar_card,
            textvariable=self.file_var,
            width=26,
            postcommand=self._on_file_combo_post,
        )
        self.file_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.file_combo.bind("<<ComboboxSelected>>", self._on_file_selected)
        self.file_combo.bind("<KeyRelease>", self._on_file_filter)
        self.file_combo.bind("<Return>", self._on_file_enter)

        self.btn_back_hl = ttk.Button(
            toolbar_card,
            text="◎ 回到高亮页",
            style="ToolAccent.TButton",
            command=self._on_back_to_highlight,
            state=tk.DISABLED,
        )
        self.btn_back_hl.pack(side=tk.RIGHT)

        ttk.Separator(toolbar_card, orient=tk.VERTICAL).pack(side=tk.RIGHT, fill=tk.Y, padx=6, pady=2)

        self.btn_zoom_in = ttk.Button(
            toolbar_card, text="+", width=3, style="Tool.TButton", command=lambda: self._on_zoom(0.20)
        )
        self.btn_zoom_in.pack(side=tk.RIGHT)

        self.zoom_var = tk.StringVar(value="135%")
        tk.Label(
            toolbar_card,
            textvariable=self.zoom_var,
            bg=COLORS["bg.card"],
            fg=COLORS["text.secondary"],
            font=FONTS["meta"],
            width=5,
            anchor=tk.CENTER,
        ).pack(side=tk.RIGHT)

        self.btn_zoom_out = ttk.Button(
            toolbar_card, text="−", width=3, style="Tool.TButton", command=lambda: self._on_zoom(-0.20)
        )
        self.btn_zoom_out.pack(side=tk.RIGHT)

        ttk.Separator(toolbar_card, orient=tk.VERTICAL).pack(side=tk.RIGHT, fill=tk.Y, padx=6, pady=2)

        self.btn_next_page = ttk.Button(
            toolbar_card, text="›", width=3, style="Tool.TButton", command=lambda: self._on_step_page(1)
        )
        self.btn_next_page.pack(side=tk.RIGHT)

        self.total_pages_var = tk.StringVar(value="/ 0 页")
        tk.Label(
            toolbar_card,
            textvariable=self.total_pages_var,
            bg=COLORS["bg.card"],
            fg=COLORS["text.tertiary"],
            font=FONTS["meta"],
        ).pack(side=tk.RIGHT, padx=(4, 4))

        self.page_var = tk.StringVar(value="")
        self.page_combo = ttk.Combobox(
            toolbar_card,
            textvariable=self.page_var,
            width=4,
            justify=tk.CENTER,
        )
        self.page_combo.pack(side=tk.RIGHT)
        self.page_combo.bind("<<ComboboxSelected>>", self._on_page_jump)
        self.page_combo.bind("<Return>", self._on_page_jump)

        self.btn_prev_page = ttk.Button(
            toolbar_card, text="‹", width=3, style="Tool.TButton", command=lambda: self._on_step_page(-1)
        )
        self.btn_prev_page.pack(side=tk.RIGHT, padx=(0, 4))

        # 阅读提示条
        self.viewer_msg_var = tk.StringVar(value="点击左侧来源胶囊，或直接在上方选择/搜索论文与页码。")
        self.viewer_banner = tk.Label(
            right_col,
            textvariable=self.viewer_msg_var,
            bg=COLORS["banner.info.bg"],
            fg=COLORS["banner.info.fg"],
            font=FONTS["meta"],
            padx=12,
            pady=5,
            anchor=tk.W,
        )
        self.viewer_banner.pack(fill=tk.X, pady=(6, 6))

        # PDF 画布容器
        canvas_card = tk.Frame(
            right_col,
            bg=COLORS["canvas.bg"],
            highlightthickness=1,
            highlightbackground=COLORS["border.default"],
        )
        canvas_card.pack(fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(
            canvas_card,
            bg=COLORS["canvas.bg"],
            highlightthickness=0,
            yscrollincrement=24,
            xscrollincrement=24,
        )
        v_bar = ttk.Scrollbar(canvas_card, orient=tk.VERTICAL, command=self._on_vbar_scroll)
        h_bar = ttk.Scrollbar(canvas_card, orient=tk.HORIZONTAL, command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=v_bar.set, xscrollcommand=h_bar.set)

        self.canvas.grid(row=0, column=0, sticky="nsew")
        v_bar.grid(row=0, column=1, sticky="ns")
        h_bar.grid(row=1, column=0, sticky="ew")
        canvas_card.rowconfigure(0, weight=1)
        canvas_card.columnconfigure(0, weight=1)

        self.canvas.bind("<MouseWheel>", self._on_canvas_mousewheel)
        self.canvas.bind("<Shift-MouseWheel>", self._on_canvas_shift_mousewheel)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        self.root.after(40, self._set_initial_sashes)

    def _set_initial_sashes(self) -> None:
        try:
            total_w = self.paned.winfo_width()
            if total_w > 900:
                self.paned.sash_place(0, int(total_w * 0.40), 0)
            left_h = self.left_paned.winfo_height()
            if left_h > 420:
                self.left_paned.sash_place(0, 0, 190)
        except Exception:
            pass

    def _configure_answer_tags(self) -> None:
        t = self.answer_text
        t.tag_configure("h1_question", font=FONTS["h1"], foreground=COLORS["text.primary"], spacing1=0, spacing2=4, spacing3=6)
        t.tag_configure("badge_ok", font=FONTS["badge"], foreground=COLORS["badge.ok.fg"], background=COLORS["badge.ok.bg"])
        t.tag_configure("badge_partial", font=FONTS["badge"], foreground=COLORS["badge.partial.fg"], background=COLORS["badge.partial.bg"])
        t.tag_configure("badge_none", font=FONTS["badge"], foreground=COLORS["badge.none.fg"], background=COLORS["badge.none.bg"])
        t.tag_configure("badge_line", spacing1=4, spacing2=0, spacing3=14)
        t.tag_configure("meta", font=FONTS["meta"], foreground=COLORS["text.tertiary"])
        t.tag_configure("h2", font=FONTS["h2"], foreground=COLORS["text.primary"], spacing1=10, spacing2=0, spacing3=8)
        t.tag_configure("h2_muted", font=FONTS["h2"], foreground=COLORS["text.tertiary"], spacing1=14, spacing2=0, spacing3=8)
        t.tag_configure("num", font=FONTS["body_bold"], foreground=COLORS["primary"])
        t.tag_configure("conclusion", font=FONTS["body"], foreground=COLORS["text.primary"], spacing1=8, spacing2=5, spacing3=2, lmargin1=0, lmargin2=24)
        t.tag_configure("condition_label", font=FONTS["condition_bold"], foreground=COLORS["text.tertiary"])
        t.tag_configure("condition", font=FONTS["condition"], foreground=COLORS["text.secondary"], spacing1=2, spacing2=3, spacing3=2, lmargin1=24, lmargin2=36)
        t.tag_configure(
            "cite_line",
            lmargin1=24,
            lmargin2=24,
            lmargincolor=COLORS["bg.card"],
            spacing1=0,
            spacing2=4,
            spacing3=0,
        )
        t.tag_configure("spacer_chip", font=FONTS["spacer_chip"])

        t.tag_configure("cite", font=FONTS["chip"], foreground=COLORS["chip.fg"], background=COLORS["chip.bg"])
        t.tag_configure("cite_hover", font=FONTS["chip"], foreground=COLORS["chip.hover.fg"], background=COLORS["chip.hover.bg"], underline=True)
        t.tag_configure("cite_active", font=FONTS["chip_bold"], foreground=COLORS["chip.active.fg"], background=COLORS["chip.active.bg"], underline=False)
        t.tag_raise("cite_hover", "cite")
        t.tag_raise("cite_active", "cite_hover")

        t.tag_configure("empty_hint", font=FONTS["condition"], foreground=COLORS["text.tertiary"], justify=tk.CENTER, spacing1=70)

        t.tag_bind("cite", "<Motion>", self._on_cite_motion)
        t.tag_bind("cite", "<Leave>", self._on_cite_leave)
        t.tag_bind("cite", "<Button-1>", self._on_cite_click)

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-l>", self._focus_question_box)
        self.root.bind("<Control-L>", self._focus_question_box)
        self.root.bind("<Prior>", lambda _e: self._on_step_page_if_not_typing(-1))
        self.root.bind("<Next>", lambda _e: self._on_step_page_if_not_typing(1))
        self.root.bind("<Control-plus>", lambda _e: self._on_zoom(0.20))
        self.root.bind("<Control-equal>", lambda _e: self._on_zoom(0.20))
        self.root.bind("<Control-minus>", lambda _e: self._on_zoom(-0.20))
        self.root.bind("<Control-h>", lambda _e: self._on_back_to_highlight())
        self.root.bind("<Control-H>", lambda _e: self._on_back_to_highlight())

    def _focus_question_box(self, _event: tk.Event) -> str:
        self.question_box.focus_set()
        return "break"

    def _on_step_page_if_not_typing(self, delta: int) -> None:
        focused = self.root.focus_get()
        if focused not in {self.question_box, self.file_combo, self.page_combo}:
            self._on_step_page(delta)

    # ------------------------------------------------------------------
    # 提问输入框占位符与快捷键
    # ------------------------------------------------------------------
    def _get_question_text(self) -> str:
        if self._placeholder_active:
            return ""
        return self.question_box.get("1.0", "end-1c").strip()

    def _on_question_focus_in(self, _event: tk.Event) -> None:
        self.q_input_wrap.configure(bg=COLORS["bg.card"])
        self.question_box.configure(bg=COLORS["bg.card"])
        if self._placeholder_active:
            self.question_box.delete("1.0", tk.END)
            self.question_box.configure(fg=COLORS["text.primary"])
            self._placeholder_active = False

    def _on_question_focus_out(self, _event: tk.Event) -> None:
        self.q_input_wrap.configure(bg=COLORS["bg.subtle"])
        self.question_box.configure(bg=COLORS["bg.subtle"])
        if not self.question_box.get("1.0", "end-1c").strip():
            self._placeholder_active = True
            self.question_box.delete("1.0", tk.END)
            self.question_box.insert("1.0", QUESTION_PLACEHOLDER)
            self.question_box.configure(fg=COLORS["text.placeholder"])

    def _on_question_return(self, _event: tk.Event) -> str:
        self._on_ask()
        return "break"

    def _on_question_shift_return(self, _event: tk.Event) -> str:
        self.question_box.insert(tk.INSERT, "\n")
        return "break"

    # ------------------------------------------------------------------
    # 后台线程与队列轮询（微专题 5：绝不阻塞 UI 主线程）
    # ------------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self._base_status_text = text
        self.status_var.set(text)

    def _set_busy(self, busy: bool, status_text: str | None = None, ask_mode: bool = False) -> None:
        self._busy_task = busy
        state = tk.DISABLED if busy else tk.NORMAL
        self.btn_choose_dir.configure(state=state)
        self.btn_reload.configure(state=state)
        self.btn_ask.configure(state=state, text="检索中…" if (busy and ask_mode) else "提 问")
        self.question_box.configure(state=tk.DISABLED if busy else tk.NORMAL)

        if busy:
            if not self._progress_visible:
                self.progress.pack(side=tk.RIGHT, padx=(6, 8))
                self._progress_visible = True
            self.progress.start(12)
        else:
            self.progress.stop()
            if self._progress_visible:
                self.progress.pack_forget()
                self._progress_visible = False

        if status_text is not None:
            self._set_status(status_text)

    def _run_busy_task(
        self,
        status_text: str,
        fn: Callable[[], object],
        on_success: Callable[[object], None],
        on_error: Callable[[Exception], None],
        ask_mode: bool = False,
    ) -> None:
        if self._busy_task:
            messagebox.showinfo("正在处理", "后台任务正在运行中，请稍候片刻。")
            return
        self._set_busy(True, status_text, ask_mode=ask_mode)

        def _worker() -> None:
            try:
                res = fn()
                self.task_queue.put(("task_ok", res, on_success))
            except Exception as exc:
                self.task_queue.put(("task_err", exc, on_error))

        threading.Thread(target=_worker, daemon=True).start()

    def _poll_queue(self) -> None:
        while True:
            try:
                item = self.task_queue.get_nowait()
            except queue.Empty:
                break

            kind = item[0]
            if kind == "task_ok":
                _, res, on_success = item
                self._set_busy(False)
                on_success(res)
            elif kind == "task_err":
                _, exc, on_error = item
                self._set_busy(False)
                on_error(exc)
            elif kind == "page_ok":
                _, session_id, page_no, png_bytes, meta = item
                if session_id == self._viewer_session_id:
                    self._rendering_pages.discard(page_no)
                    self._apply_rendered_page(page_no, png_bytes, meta)
            elif kind == "page_err":
                _, session_id, page_no, exc = item
                if session_id == self._viewer_session_id:
                    self._rendering_pages.discard(page_no)
                    self._set_banner(f"第 {page_no} 页渲染失败：{exc}", "warn")

        self.root.after(80, self._poll_queue)

    # ------------------------------------------------------------------
    # API Key 管理（仅留内存，绝不写盘）
    # ------------------------------------------------------------------
    def _effective_api_key(self) -> str:
        if self.session_api_key.strip():
            return self.session_api_key.strip()
        return os.environ.get("DEEPSEEK_API_KEY", "").strip()

    def _refresh_key_badge(self) -> None:
        if self._effective_api_key():
            self.key_badge.configure(
                text="● Key 已配置",
                bg=COLORS["badge.ok.bg"],
                fg=COLORS["badge.ok.fg"],
            )
        else:
            self.key_badge.configure(
                text="● 未设置 Key",
                bg=COLORS["badge.partial.bg"],
                fg=COLORS["badge.partial.fg"],
            )

    def _on_open_key_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("配置 DeepSeek API Key")
        win.geometry("460x185")
        win.resizable(False, False)
        win.configure(bg=COLORS["bg.window"])
        win.transient(self.root)
        win.grab_set()

        frame = tk.Frame(win, bg=COLORS["bg.window"], padx=16, pady=14)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            frame,
            text="请输入 DeepSeek API Key（仅保存在本次运行内存中，绝不写入硬盘或日志）：",
            bg=COLORS["bg.window"],
            fg=COLORS["text.primary"],
            font=FONTS["ui"],
            wraplength=420,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 10))

        key_entry_var = tk.StringVar(value=self.session_api_key)
        entry = ttk.Entry(frame, textvariable=key_entry_var, show="*", width=52)
        entry.pack(fill=tk.X, pady=(0, 14))
        entry.focus_set()

        btn_row = tk.Frame(frame, bg=COLORS["bg.window"])
        btn_row.pack(fill=tk.X)

        def _save_key() -> None:
            self.session_api_key = key_entry_var.get().strip()
            self._refresh_key_badge()
            win.destroy()

        def _clear_session_key() -> None:
            self.session_api_key = ""
            self._refresh_key_badge()
            win.destroy()

        ttk.Button(btn_row, text="确认（仅内存）", style="Primary.TButton", command=_save_key).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_row, text="清空会话 Key", command=_clear_session_key).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_row, text="取消", command=win.destroy).pack(side=tk.RIGHT)

    # ------------------------------------------------------------------
    # 文件夹导入与索引构建
    # ------------------------------------------------------------------
    def _try_auto_load_startup_folder(self) -> None:
        settings = _load_ui_settings(SETTINGS_PATH)
        candidates = []
        if settings.get("last_papers_dir"):
            candidates.append(Path(settings["last_papers_dir"]))
        candidates.append(APP_DIR / "papers")

        for folder in candidates:
            if folder.exists() and any(folder.glob("*.pdf")):
                self._start_import_folder(folder, auto_start=True)
                return

    def _on_choose_folder(self) -> None:
        initial = str(self.papers_dir or (APP_DIR / "papers" if (APP_DIR / "papers").exists() else APP_DIR))
        selected = filedialog.askdirectory(title="选择本地论文 PDF 文件夹", initialdir=initial)
        if not selected:
            return
        self._start_import_folder(Path(selected), auto_start=False)

    def _on_reload_folder(self) -> None:
        if self.papers_dir is None:
            self._on_choose_folder()
            return
        self._start_import_folder(self.papers_dir, auto_start=False)

    def _start_import_folder(self, folder: Path, auto_start: bool) -> None:
        exclude = DEFAULT_EXCLUDE if (folder / "01_west2023_gpt4_fci_2303.17012.pdf").exists() else set()

        def _work() -> dict:
            scan = scan_papers_folder(folder, exclude=exclude)
            chunks = scan["chunks"]
            stats = build_bm25_stats(chunks) if chunks else None
            if chunks:
                save_json(chunks, DATA_DIR / "chunks.json")
            scan["bm25_stats"] = stats
            return scan

        def _ok(res: object) -> None:
            assert isinstance(res, dict)
            self.papers_dir = folder
            _save_ui_settings(SETTINGS_PATH, {"last_papers_dir": str(folder)})

            chunks = res["chunks"]
            self.chunks = chunks
            self.bm25_stats = res["bm25_stats"]
            self.loaded_papers = sorted(res["loaded_papers"])
            self.file_combo.configure(values=self.loaded_papers)

            n_papers = len(self.loaded_papers)
            n_chunks = len(chunks)
            n_pages = res["total_pages"]
            n_skip = res["skipped_pages"]
            failed = res["failed_files"]
            self.loaded_paper_count = n_papers
            self.total_page_count = n_pages

            short_dir = _ellipsize_middle(str(folder), 44)
            if res["pdf_count"] == 0:
                self.folder_var.set(f"当前库：0 篇 PDF · {short_dir}")
                self._set_status("该文件夹中没有找到 PDF 文件，请重新选择。")
                if not auto_start:
                    messagebox.showwarning("未找到 PDF", f"目录 {folder} 下没有可用 PDF 文件。")
                return

            if n_chunks == 0:
                self.folder_var.set(f"当前库：无可用正文 · {short_dir}")
                self._set_status("导入完成，但未提取到正文文字（可能是纯扫描件 PDF）。")
                if not auto_start:
                    messagebox.showwarning(
                        "无可用正文",
                        "所有 PDF 均未提取到可检索文字，请确认是否为纯扫描件或加密文件。",
                    )
                return

            self.folder_var.set(f"当前库：{n_papers} 篇 · {n_pages} 页 · {short_dir}")
            msg = f"已加载 {n_papers} 篇论文（{n_pages} 页，共 {n_chunks} 段）"
            if n_skip:
                msg += f"，跳过 {n_skip} 页无字/扫描页"
            if failed:
                msg += f"，{len(failed)} 个损坏文件已隔离"
            self._set_status(msg + "。")

            if self.viewer_state.get("pdf_path") is None and self.loaded_papers:
                self.file_var.set(self.loaded_papers[0])

            if failed and not auto_start:
                err_lines = "\n".join(f"- {name}: {err}" for name, err in failed)
                messagebox.showwarning("部分 PDF 读取失败", f"以下文件已跳过，其余论文正常可用：\n{err_lines}")

        def _err(exc: Exception) -> None:
            self._set_status(f"导入失败：{exc}")
            if not auto_start:
                messagebox.showerror("导入失败", str(exc))

        self._run_busy_task(f"正在导入并建立检索索引：{folder} …", _work, _ok, _err)

    # ------------------------------------------------------------------
    # 问答与富文本回答渲染
    # ------------------------------------------------------------------
    def _on_ask(self) -> None:
        question = self._get_question_text()
        if not question:
            messagebox.showwarning("问题为空", "请先输入你想检索的论文问题。")
            self.question_box.focus_set()
            return
        if not self.chunks or self.bm25_stats is None:
            messagebox.showwarning("尚未加载论文", "请先在左上角选择一个包含文字型 PDF 的论文文件夹。")
            return
        api_key = self._effective_api_key()
        if not api_key:
            messagebox.showwarning(
                "缺少 API Key",
                "请先配置 DEEPSEEK_API_KEY 环境变量，或点击右上角「设置 API Key」。",
            )
            return

        chunks_ref = self.chunks
        stats_ref = self.bm25_stats
        self._show_answer_loading_state(question)

        def _work() -> dict:
            client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
            return answer_question(
                client=client,
                chunks=chunks_ref,
                bm25_stats=stats_ref,
                question=question,
                top_k=5,
                use_neighbors=True,
                max_validation_retries=1,
                log_path=DATA_DIR / "qa_logs.jsonl",
            )

        def _ok(res: object) -> None:
            assert isinstance(res, dict)
            self._render_answer(res)
            sec = round(res["latency_ms"] / 1000.0, 1)
            n_hits = len(res.get("candidates", []))
            self.status_right_var.set(f"检索 {sec}s · 命中 {n_hits} 段")
            self._set_status("问答完成：点击结论下方的来源胶囊可在右侧查看原文高亮。")

        def _err(exc: Exception) -> None:
            self._show_answer_error_state(question, str(exc))
            self._set_status(f"问答失败：{exc}")
            messagebox.showerror("问答调用失败", str(exc))

        self._run_busy_task("正在检索本地证据并请求 DeepSeek 生成约束回答…", _work, _ok, _err, ask_mode=True)

    def _clear_answer_area(self) -> None:
        self._callout_widgets.clear()
        self.answer_text.delete("1.0", tk.END)

    def _show_answer_empty_state(self) -> None:
        t = self.answer_text
        t.configure(state=tk.NORMAL)
        self._clear_answer_area()
        t.insert("1.0", "提问后，这里会给出带编号的中文结论；\n点击结论下方的来源胶囊即可在右侧查看原文高亮。", ("empty_hint",))
        t.configure(state=tk.DISABLED)

    def _show_answer_loading_state(self, question: str) -> None:
        t = self.answer_text
        t.configure(state=tk.NORMAL)
        self._clear_answer_area()
        t.insert(tk.END, question + "\n", ("h1_question",))
        t.insert(tk.END, "正在检索本地论文并生成受证据约束的回答…\n", ("meta",))
        t.configure(state=tk.DISABLED)

    def _show_answer_error_state(self, question: str, err_msg: str) -> None:
        t = self.answer_text
        t.configure(state=tk.NORMAL)
        self._clear_answer_area()
        t.insert(tk.END, question + "\n", ("h1_question",))
        self._insert_callout_block(
            title="ⓘ 问答未能完成",
            body=f"{err_msg}\n请检查网络连接，或点击右上角「设置 API Key」确认密钥有效。",
            kind="gap",
        )
        t.configure(state=tk.DISABLED)

    def _insert_callout_block(self, title: str, body: str, kind: str) -> None:
        t = self.answer_text
        if kind == "conflict":
            bg = COLORS["block.conflict.bg"]
            bar_color = COLORS["block.conflict.bar"]
            title_fg = COLORS["block.conflict.title"]
            body_fg = COLORS["block.conflict.body"]
        else:
            bg = COLORS["block.gap.bg"]
            bar_color = COLORS["block.gap.bar"]
            title_fg = COLORS["block.gap.title"]
            body_fg = COLORS["block.gap.body"]

        box_w = max(240, t.winfo_width() - 48)
        wrap_w = max(200, box_w - 28)

        outer = tk.Frame(t, bg=bg)
        bar = tk.Frame(outer, bg=bar_color, width=3)
        bar.pack(side=tk.LEFT, fill=tk.Y)

        inner = tk.Frame(outer, bg=bg, padx=10, pady=8)
        inner.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        title_lbl = tk.Label(
            inner,
            text=title,
            bg=bg,
            fg=title_fg,
            font=FONTS["condition_bold"],
            justify=tk.LEFT,
            anchor=tk.W,
            wraplength=wrap_w,
        )
        title_lbl.pack(fill=tk.X, anchor=tk.W, pady=(0, 3))

        body_lbl = tk.Label(
            inner,
            text=body.strip(),
            bg=bg,
            fg=body_fg,
            font=FONTS["condition"],
            justify=tk.LEFT,
            anchor=tk.W,
            wraplength=wrap_w,
        )
        body_lbl.pack(fill=tk.X, anchor=tk.W)

        self._callout_widgets.append((outer, [title_lbl, body_lbl]))
        t.window_create(tk.END, window=outer, stretch=1)
        t.insert(tk.END, "\n\n", ("spacer_chip",))

    def _on_answer_configure(self, _event: tk.Event) -> None:
        self._resize_callout_blocks()

    def _resize_callout_blocks(self) -> None:
        if not self._callout_widgets:
            return
        text_w = self.answer_text.winfo_width()
        if text_w <= 60:
            return
        wrap_w = max(200, text_w - 72)
        for _outer, labels in self._callout_widgets:
            for lbl in labels:
                lbl.configure(wraplength=wrap_w)

    def _insert_citation_chips(self, citations: list[dict], prefix: str = "cite") -> list[str]:
        t = self.answer_text
        inserted_tags: list[str] = []
        line_start = t.index(tk.INSERT)
        for idx, cit in enumerate(citations):
            if idx > 0:
                t.insert(tk.END, "  ")
            tag_id = f"{prefix}_{len(self._citation_by_tag)}"
            self._citation_by_tag[tag_id] = cit
            short_paper = _ellipsize_middle(cit["paper"], 26)
            label = f"\u2009{cit['eid']}\u00A0{short_paper}\u00A0第{cit['page_no']}页\u2009"
            t.insert(tk.END, label, ("cite", tag_id))
            inserted_tags.append(tag_id)
        t.insert(tk.END, "\n")
        t.tag_add("cite_line", line_start, t.index(tk.INSERT))
        t.insert(tk.END, "\n", ("spacer_chip",))
        return inserted_tags

    def _render_answer(self, result: dict) -> None:
        self._citation_by_tag.clear()
        self._hovered_cite_tag = None
        self._active_cite_tag = None

        t = self.answer_text
        t.configure(state=tk.NORMAL)
        self._clear_answer_area()

        question = result.get("question", "").strip()
        if question:
            t.insert(tk.END, question + "\n", ("h1_question",))

        badge_cfg = {
            "answered": ("\u2002● 明确可答\u2002", "badge_ok"),
            "partial": ("\u2002◐ 仅部分可答\u2002", "badge_partial"),
            "insufficient": ("\u2002○ 证据不足\u2002", "badge_none"),
        }
        badge_text, badge_tag = badge_cfg.get(result.get("status", ""), ("\u2002状态\u2002", "badge_partial"))

        badge_line_start = t.index(tk.INSERT)
        t.insert(tk.END, badge_text, (badge_tag,))

        kw_text = " · ".join(result.get("keywords", [])) or "无"
        sec = round(result.get("latency_ms", 0) / 1000.0, 1)
        papers_cnt = self.loaded_paper_count or len({c["paper"] for c in result.get("candidates", [])})
        meta_str = f"\u2003关键词：{kw_text}   ⏱ {sec}s" + (f" · {papers_cnt} 篇" if papers_cnt else "")
        t.insert(tk.END, meta_str + "\n", ("meta",))
        t.tag_add("badge_line", badge_line_start, t.index(tk.INSERT))

        first_chip_tag: str | None = None

        claims = result.get("claims") or []
        if claims:
            t.insert(tk.END, "结论\n", ("h2",))
            for idx, claim in enumerate(claims, start=1):
                c_start = t.index(tk.INSERT)
                t.insert(tk.END, f"{idx}.\u2002", ("num",))
                t.insert(tk.END, claim["text"] + "\n", ("conclusion",))
                t.tag_add("conclusion", c_start, t.index(tk.INSERT))

                if claim.get("condition"):
                    cond_start = t.index(tk.INSERT)
                    t.insert(tk.END, "条件 · ", ("condition_label",))
                    t.insert(tk.END, claim["condition"] + "\n", ("condition",))
                    t.tag_add("condition", cond_start, t.index(tk.INSERT))

                cits = claim.get("citations") or []
                if cits:
                    tags = self._insert_citation_chips(cits)
                    if first_chip_tag is None and tags:
                        first_chip_tag = tags[0]

        if result.get("conflict_note"):
            self._insert_callout_block(
                title="⚠ 条件差异 / 结论冲突",
                body=result["conflict_note"],
                kind="conflict",
            )

        if result.get("missing_evidence"):
            gap_title = "ⓘ 无法基于本地证据作答" if result.get("status") == "insufficient" else "ⓘ 证据缺口"
            self._insert_callout_block(
                title=gap_title,
                body=result["missing_evidence"],
                kind="gap",
            )

        if not claims and result.get("candidates"):
            t.insert(tk.END, "最接近的片段（仅供参考，不构成结论）\n", ("h2_muted",))
            fallback_cits = [
                {
                    "eid": f"R{i}",
                    "chunk_id": h["chunk_id"],
                    "paper": h["paper"],
                    "page_no": h["page_no"],
                    "quote": h["text"],
                }
                for i, h in enumerate(result["candidates"][:3], start=1)
            ]
            tags = self._insert_citation_chips(fallback_cits)
            if first_chip_tag is None and tags:
                first_chip_tag = tags[0]

        t.configure(state=tk.DISABLED)
        t.yview_moveto(0)
        self._resize_callout_blocks()

        if first_chip_tag is not None:
            self._activate_citation_tag(first_chip_tag)

    # ------------------------------------------------------------------
    # 行内引用胶囊交互（默认 / 悬停 / 激活）
    # ------------------------------------------------------------------
    def _find_cite_tag_at(self, event: tk.Event) -> str | None:
        index = self.answer_text.index(f"@{event.x},{event.y}")
        for tag in self.answer_text.tag_names(index):
            if tag in self._citation_by_tag:
                return tag
        return None

    def _on_cite_motion(self, event: tk.Event) -> None:
        tag = self._find_cite_tag_at(event)
        if tag == self._hovered_cite_tag:
            return
        self.answer_text.tag_remove("cite_hover", "1.0", tk.END)
        self._hovered_cite_tag = tag
        if tag is not None:
            ranges = self.answer_text.tag_ranges(tag)
            if ranges:
                self.answer_text.tag_add("cite_hover", ranges[0], ranges[1])
            self.answer_text.configure(cursor="hand2")
            cit = self._citation_by_tag[tag]
            self.status_var.set(f"点击跳转原文：{cit['paper']} · 第 {cit['page_no']} 页")
        else:
            self.answer_text.configure(cursor="arrow")
            self.status_var.set(self._base_status_text)

    def _on_cite_leave(self, _event: tk.Event) -> None:
        self.answer_text.tag_remove("cite_hover", "1.0", tk.END)
        self._hovered_cite_tag = None
        self.answer_text.configure(cursor="arrow")
        self.status_var.set(self._base_status_text)

    def _on_cite_click(self, event: tk.Event) -> str:
        tag = self._find_cite_tag_at(event)
        if tag is not None:
            self._activate_citation_tag(tag)
        return "break"

    def _activate_citation_tag(self, tag: str) -> None:
        cit = self._citation_by_tag.get(tag)
        if cit is None:
            return
        self.answer_text.tag_remove("cite_active", "1.0", tk.END)
        ranges = self.answer_text.tag_ranges(tag)
        if ranges:
            self.answer_text.tag_add("cite_active", ranges[0], ranges[1])
        self.answer_text.tag_raise("cite_active")
        self._active_cite_tag = tag
        self._open_citation_obj(cit)

    # ------------------------------------------------------------------
    # 右栏 PDF 文件选择/搜索、页码跳转与高亮浏览控制
    # ------------------------------------------------------------------
    def _set_banner(self, text: str, tone: str = "info") -> None:
        tone_map = {
            "info": (COLORS["banner.info.bg"], COLORS["banner.info.fg"]),
            "ok": (COLORS["banner.ok.bg"], COLORS["banner.ok.fg"]),
            "warn": (COLORS["banner.warn.bg"], COLORS["banner.warn.fg"]),
        }
        bg, fg = tone_map.get(tone, tone_map["info"])
        self.viewer_banner.configure(bg=bg, fg=fg)
        self.viewer_msg_var.set(text)

    def _on_file_combo_post(self) -> None:
        query = self.file_var.get().strip().lower()
        cur_pdf = self.viewer_state.get("pdf_path")
        cur_name = cur_pdf.name.lower() if cur_pdf else ""
        if not query or query == cur_name:
            self.file_combo.configure(values=self.loaded_papers)
        else:
            matched = [p for p in self.loaded_papers if query in p.lower()]
            self.file_combo.configure(values=matched or self.loaded_papers)

    def _on_file_filter(self, event: tk.Event) -> None:
        if event.keysym in {"Up", "Down", "Left", "Right", "Return", "Escape", "Tab"}:
            return
        query = self.file_var.get().strip().lower()
        if not query:
            self.file_combo.configure(values=self.loaded_papers)
            return
        matched = [p for p in self.loaded_papers if query in p.lower()]
        self.file_combo.configure(values=matched)

    def _on_file_selected(self, _event: tk.Event) -> None:
        name = self.file_var.get().strip()
        if name in self.loaded_papers:
            self._open_paper_for_browse(name, page_no=1)

    def _on_file_enter(self, _event: tk.Event) -> str:
        if not self.loaded_papers:
            self._set_banner("尚未加载本地论文文件夹，请先在左上角导入。", "warn")
            return "break"
        query = self.file_var.get().strip()
        if not query:
            self.file_combo.configure(values=self.loaded_papers)
            return "break"
        if query in self.loaded_papers:
            self._open_paper_for_browse(query, page_no=1)
            return "break"
        matched = [p for p in self.loaded_papers if query.lower() in p.lower()]
        if matched:
            self._open_paper_for_browse(matched[0], page_no=1)
        else:
            self._set_banner(f"未找到包含「{query}」的论文文件。", "warn")
        return "break"

    def _open_paper_for_browse(self, paper_name: str, page_no: int = 1) -> None:
        if self.papers_dir is None:
            return
        pdf_path = self.papers_dir / paper_name
        if not pdf_path.exists():
            messagebox.showerror("找不到原文件", f"本地目录中找不到论文：{pdf_path}")
            return
        self._open_pdf_document(pdf_path, target_page=page_no)

    def _matching_highlight_quote(self, pdf_path: Path, page_no: int) -> str:
        if self.last_highlight is None:
            return ""
        if self.last_highlight["pdf_path"] == pdf_path and self.last_highlight["page_no"] == page_no:
            return self.last_highlight["quote"]
        return ""

    def _on_page_jump(self, _event: tk.Event | None = None) -> str:
        pdf_path = self.viewer_state.get("pdf_path")
        total = self.viewer_state.get("total_pages", 0)
        if pdf_path is None or total <= 0:
            return "break"
        raw = self.page_var.get().strip()
        try:
            target = int(raw)
        except ValueError:
            self.page_var.set(str(self.viewer_state["page_no"]))
            self._set_banner(f"请输入 1 到 {total} 之间的数字页码。", "warn")
            return "break"
        if target < 1 or target > total:
            self.page_var.set(str(self.viewer_state["page_no"]))
            self._set_banner(f"页码超出范围：该论文共有 {total} 页。", "warn")
            return "break"
        self._open_pdf_document(pdf_path, target_page=target)
        return "break"

    def _open_citation_obj(self, cit: dict) -> None:
        if self.papers_dir is None:
            return
        pdf_path = self.papers_dir / cit["paper"]
        if not pdf_path.exists():
            messagebox.showerror("找不到原文件", f"本地目录中找不到论文：{pdf_path}")
            return

        page_no = int(cit["page_no"])
        quote = cit["quote"]
        old_hl = self.last_highlight
        self.last_highlight = {"pdf_path": pdf_path, "page_no": page_no, "quote": quote}

        invalidate_pages: set[int] = set()
        if self._loaded_viewer_pdf == pdf_path:
            invalidate_pages.add(page_no)
            if old_hl and old_hl["pdf_path"] == pdf_path:
                invalidate_pages.add(old_hl["page_no"])

        self._open_pdf_document(pdf_path, target_page=page_no, invalidate_pages=invalidate_pages)

    def _on_step_page(self, delta: int) -> None:
        pdf_path = self.viewer_state.get("pdf_path")
        total = self.viewer_state.get("total_pages", 0)
        if pdf_path is None or total <= 0:
            return
        new_page = max(1, min(total, self.viewer_state["page_no"] + delta))
        if new_page == self.viewer_state["page_no"]:
            return
        self._open_pdf_document(pdf_path, target_page=new_page)

    def _on_zoom(self, delta: float) -> None:
        pdf_path = self.viewer_state.get("pdf_path")
        if pdf_path is None:
            return
        new_zoom = round(max(0.75, min(2.75, self.viewer_state["zoom"] + delta)), 2)
        if new_zoom == self.viewer_state["zoom"]:
            return
        self.viewer_state["zoom"] = new_zoom
        self.zoom_var.set(f"{int(round(new_zoom * 100))}%")
        self._open_pdf_document(pdf_path, target_page=self.viewer_state["page_no"], force_rebuild=True)

    def _on_back_to_highlight(self) -> None:
        if self.last_highlight is None:
            return
        pdf_path = self.last_highlight["pdf_path"]
        hl_page = self.last_highlight["page_no"]
        self._open_pdf_document(pdf_path, target_page=hl_page)

    def _invalidate_cached_page(self, page_no: int) -> None:
        self._page_photos.pop(page_no, None)
        idx = page_no - 1
        if 0 <= idx < len(self._page_slots):
            slot = self._page_slots[idx]
            if slot["img_id"] is not None:
                self.canvas.delete(slot["img_id"])
                slot["img_id"] = None
            self.canvas.itemconfigure(slot["label_id"], state=tk.NORMAL)

    def _open_pdf_document(
        self,
        pdf_path: Path,
        target_page: int = 1,
        force_rebuild: bool = False,
        invalidate_pages: set[int] | None = None,
    ) -> None:
        zoom = self.viewer_state["zoom"]
        if (
            not force_rebuild
            and self._loaded_viewer_pdf == pdf_path
            and self._loaded_viewer_zoom == zoom
            and self._page_slots
        ):
            if invalidate_pages:
                for p in invalidate_pages:
                    self._invalidate_cached_page(p)
            total = len(self._page_slots)
            target_page = max(1, min(total, target_page))
            self.viewer_state["page_no"] = target_page
            self._scroll_to_page(target_page)
            self._update_toolbar_for_page(target_page)
            self._sync_visible_pages(priority_page=target_page)
            return

        try:
            page_sizes = get_pdf_page_sizes(pdf_path, zoom=zoom)
        except Exception as exc:
            self._set_banner(f"打开 PDF 失败：{exc}", "warn")
            messagebox.showerror("打开 PDF 失败", str(exc))
            return

        total = len(page_sizes)
        if total == 0:
            self._set_banner("该 PDF 文件没有任何页面。", "warn")
            return

        self._viewer_session_id += 1
        self._loaded_viewer_pdf = pdf_path
        self._loaded_viewer_zoom = zoom
        self._page_photos.clear()
        self._rendering_pages.clear()
        self._page_slots.clear()
        self.canvas.delete("all")

        target_page = max(1, min(total, target_page))
        self.viewer_state["pdf_path"] = pdf_path
        self.viewer_state["total_pages"] = total
        self.viewer_state["page_no"] = target_page

        canvas_w = max(self.canvas.winfo_width(), 520)
        y_cursor = 24
        gap = 20
        max_w = 0

        for idx, (pw, ph) in enumerate(page_sizes, start=1):
            x0 = max(24, (canvas_w - pw) // 2)
            shadow_id = self.canvas.create_rectangle(
                x0 + 3, y_cursor + 3, x0 + pw + 3, y_cursor + ph + 3, fill=COLORS["page.shadow"], outline=""
            )
            bg_id = self.canvas.create_rectangle(
                x0, y_cursor, x0 + pw, y_cursor + ph, fill=COLORS["bg.card"], outline=""
            )
            label_id = self.canvas.create_text(
                x0 + pw // 2,
                y_cursor + ph // 2,
                text=f"第 {idx} 页",
                fill=COLORS["text.tertiary"],
                font=FONTS["condition"],
            )
            border_id = self.canvas.create_rectangle(
                x0 - 1, y_cursor - 1, x0 + pw, y_cursor + ph, outline=COLORS["page.border"]
            )
            self._page_slots.append({
                "page_no": idx,
                "w": pw,
                "h": ph,
                "y0": y_cursor,
                "shadow_id": shadow_id,
                "bg_id": bg_id,
                "label_id": label_id,
                "border_id": border_id,
                "img_id": None,
            })
            y_cursor += ph + gap
            max_w = max(max_w, pw)

        self._total_canvas_h = max(1, y_cursor - gap + 24)
        self._max_page_w = max_w
        self.canvas.configure(scrollregion=(0, 0, max(canvas_w, max_w + 48), self._total_canvas_h))

        self.file_var.set(pdf_path.name)
        self.page_combo.configure(values=[str(i) for i in range(1, total + 1)])
        self.total_pages_var.set(f"/ {total} 页")
        self.zoom_var.set(f"{int(round(zoom * 100))}%")

        self._scroll_to_page(target_page)
        self._update_toolbar_for_page(target_page)
        self._sync_visible_pages(priority_page=target_page)

    def _scroll_to_page(self, page_no: int) -> None:
        if not self._page_slots or self._total_canvas_h <= 0:
            return
        idx = max(0, min(len(self._page_slots) - 1, page_no - 1))
        y0 = self._page_slots[idx]["y0"]
        frac = max(0.0, min(1.0, (y0 - 16) / self._total_canvas_h))
        self.canvas.yview_moveto(frac)

    def _update_toolbar_for_page(self, page_no: int) -> None:
        self.viewer_state["page_no"] = page_no
        self.page_var.set(str(page_no))
        cur_pdf = self.viewer_state.get("pdf_path")
        on_hl = (
            self.last_highlight is not None
            and cur_pdf == self.last_highlight["pdf_path"]
            and page_no == self.last_highlight["page_no"]
        )
        self.btn_back_hl.configure(state=tk.DISABLED if (self.last_highlight is None or on_hl) else tk.NORMAL)

    def _schedule_visible_sync(self) -> None:
        if self._sync_after_id is not None:
            try:
                self.root.after_cancel(self._sync_after_id)
            except Exception:
                pass
        self._sync_after_id = self.root.after(35, self._sync_visible_pages)

    def _sync_visible_pages(self, priority_page: int | None = None) -> None:
        self._sync_after_id = None
        pdf_path = self._loaded_viewer_pdf
        if pdf_path is None or not self._page_slots:
            return

        top_y = self.canvas.canvasy(0)
        view_h = max(self.canvas.winfo_height(), 600)
        bot_y = top_y + view_h

        # 根据视口靠上 1/4 处判定当前所在页码并实时同步顶部页码框
        probe_y = top_y + min(140, view_h * 0.25)
        current_page = self.viewer_state["page_no"]
        best_dist = float("inf")
        for slot in self._page_slots:
            y0, y1 = slot["y0"], slot["y0"] + slot["h"]
            if y0 <= probe_y <= y1:
                current_page = slot["page_no"]
                break
            dist = min(abs(probe_y - y0), abs(probe_y - y1))
            if dist < best_dist:
                best_dist = dist
                current_page = slot["page_no"]
        if priority_page is not None:
            current_page = priority_page
        self._update_toolbar_for_page(current_page)

        # 仅渲染当前可见页 + 上下各约 350px 缓冲页
        preload_top = top_y - 350
        preload_bot = bot_y + 350
        needed = [
            slot["page_no"]
            for slot in self._page_slots
            if (slot["y0"] + slot["h"]) >= preload_top and slot["y0"] <= preload_bot
        ]
        if priority_page is not None and priority_page in needed:
            needed.remove(priority_page)
            needed.insert(0, priority_page)

        session_id = self._viewer_session_id
        zoom = self._loaded_viewer_zoom
        for pno in needed:
            if pno in self._page_photos or pno in self._rendering_pages:
                continue
            self._rendering_pages.add(pno)
            quote = self._matching_highlight_quote(pdf_path, pno)
            if pno == current_page and quote:
                self._set_banner(f"正在定位并高亮 {pdf_path.name} 第 {pno} 页…", "info")

            def _worker(page_num: int = pno, q_text: str = quote) -> None:
                try:
                    png_bytes, meta = render_highlighted_png_bytes(
                        pdf_path, page_no=page_num, quote=q_text, zoom=zoom
                    )
                    self.task_queue.put(("page_ok", session_id, page_num, png_bytes, meta))
                except Exception as exc:
                    self.task_queue.put(("page_err", session_id, page_num, exc))

            threading.Thread(target=_worker, daemon=True).start()

    def _apply_rendered_page(self, page_no: int, png_bytes: bytes, meta: dict) -> None:
        idx = page_no - 1
        if idx < 0 or idx >= len(self._page_slots):
            return
        slot = self._page_slots[idx]
        image = Image.open(io.BytesIO(png_bytes))
        photo = ImageTk.PhotoImage(image)
        self._page_photos[page_no] = photo  # 保留引用，防止被垃圾回收

        canvas_w = max(self.canvas.winfo_width(), 520)
        x0 = max(24, (canvas_w - slot["w"]) // 2)

        if slot["img_id"] is not None:
            self.canvas.delete(slot["img_id"])
        slot["img_id"] = self.canvas.create_image(x0, slot["y0"], anchor=tk.NW, image=photo)
        self.canvas.itemconfigure(slot["label_id"], state=tk.HIDDEN)
        self.canvas.tag_raise(slot["border_id"])

        # 最多缓存 12 页图像，超出时淘汰离当前页最远的页面，防止大论文占内存
        if len(self._page_photos) > 12:
            cur = self.viewer_state["page_no"]
            victims = sorted(self._page_photos.keys(), key=lambda p: abs(p - cur), reverse=True)
            for v in victims[: len(self._page_photos) - 12]:
                if v != page_no:
                    self._invalidate_cached_page(v)

        mode = meta.get("match_mode", "browse")
        if mode in {"sentence", "short_phrases"}:
            self._set_banner(meta["message"], "ok")
        elif mode == "page_only":
            self._set_banner(meta["message"], "warn")
        elif page_no == self.viewer_state["page_no"]:
            self._set_banner(f"连续浏览中：第 {page_no} / {meta['total_pages']} 页（鼠标滚轮可上下翻页）", "info")

    def _draw_canvas_empty_state(self) -> None:
        self.canvas.delete("all")
        w = max(self.canvas.winfo_width(), 420)
        h = max(self.canvas.winfo_height(), 360)
        self.canvas.create_text(
            w // 2,
            h // 2,
            text="点击左侧来源胶囊，或直接在上方选择论文与页码",
            fill=COLORS["text.tertiary"],
            font=FONTS["condition"],
        )

    def _on_canvas_configure(self, _event: tk.Event) -> None:
        if not self._page_slots:
            self._draw_canvas_empty_state()
        else:
            self._layout_canvas_pages()
            self._schedule_visible_sync()

    def _layout_canvas_pages(self) -> None:
        if not self._page_slots:
            return
        canvas_w = max(self.canvas.winfo_width(), 100)
        for slot in self._page_slots:
            pw, ph, y0 = slot["w"], slot["h"], slot["y0"]
            x0 = max(24, (canvas_w - pw) // 2)
            self.canvas.coords(slot["shadow_id"], x0 + 3, y0 + 3, x0 + pw + 3, y0 + ph + 3)
            self.canvas.coords(slot["bg_id"], x0, y0, x0 + pw, y0 + ph)
            self.canvas.coords(slot["label_id"], x0 + pw // 2, y0 + ph // 2)
            self.canvas.coords(slot["border_id"], x0 - 1, y0 - 1, x0 + pw, y0 + ph)
            if slot["img_id"] is not None:
                self.canvas.coords(slot["img_id"], x0, y0)
        self.canvas.configure(scrollregion=(0, 0, max(canvas_w, self._max_page_w + 48), self._total_canvas_h))

    def _on_vbar_scroll(self, *args: object) -> None:
        self.canvas.yview(*args)
        self._schedule_visible_sync()

    def _on_canvas_mousewheel(self, event: tk.Event) -> None:
        steps = int(-1 * (event.delta / 120)) * 3
        self.canvas.yview_scroll(steps, "units")
        self._schedule_visible_sync()

    def _on_canvas_shift_mousewheel(self, event: tk.Event) -> None:
        steps = int(-1 * (event.delta / 120)) * 3
        self.canvas.xview_scroll(steps, "units")


def main() -> None:
    if "--self-test" in sys.argv:
        import certifi

        ca_path = Path(certifi.where())
        assert ca_path.exists(), f"缺少 HTTPS 证书：{ca_path}"
        root = tk.Tk()
        root.withdraw()
        PaperEvidenceApp(root, auto_load=False)
        root.update_idletasks()
        root.destroy()
        print("SELF_TEST_OK")
        return

    _enable_windows_dpi_awareness()
    root = tk.Tk()
    PaperEvidenceApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
