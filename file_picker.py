import json
import os
import queue
import tempfile
import threading
import tkinter as tk
from bisect import bisect_left, insort
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from time import monotonic
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.font import Font

from PIL import ImageTk

from category_dialog import CategoryDialog
from drop_import import DropImportDialog, transfer_files
from file_icons import PickerIcons
from file_index import (
    CATEGORIES, EXTENSIONS, PROGRAM_SUFFIXES, SCREENSHOTS, CategoryRule, default_folders, entry_sort_key, file_entry,
    in_scope, is_blocked, make_zip, read_index, save_index, scan, screenshot_folder,
)
from file_preview import load_preview
from file_watch import FileChanges, reconcile
from windows_integration import (
    DropTarget, drag_files, enable_sharp_scaling, filename_sort_key, open_with_dialog, primary_work_area, release_pointer_capture,
    release_widget_capture,
)


BACKGROUND = "#ffffff"
SURFACE = "#ffffff"
SIDEBAR = "#f4f7fb"
BORDER = "#e0e6ef"
INK = "#212a36"
MUTED = "#5e6a7a"
ACCENT = "#1768b6"
SELECTED = "#e3f0ff"
FONT = "Microsoft YaHei UI"
ALL = "全部文件"
SETTINGS = Path(os.environ["LOCALAPPDATA"]) / "FilePicker" / "folders.json"
PAGE_SIZE = 250
SORT_OPTIONS = {
    "修改时间 · 最新优先": ("modified", True), "修改时间 · 最早优先": ("modified", False),
    "文件名 · A–Z": ("#0", False), "文件名 · Z–A": ("#0", True),
    "大小 · 从大到小": ("size", True), "大小 · 从小到大": ("size", False),
    "所在文件夹 · A–Z": ("folder", False), "所在文件夹 · Z–A": ("folder", True),
}
COLUMN_TITLES = {"#0": "勾选      文件名", "modified": "修改时间", "size": "大小", "folder": "所在文件夹"}


def format_size(size):
    if size is None:
        return "—"
    units = ("B", "KB", "MB", "GB", "TB")
    if size < 1024:
        return f"{size:,} B"
    value = size
    for unit in units[1:]:
        value /= 1024
        if value < 1024 or unit == units[-1]:
            return f"{value:,.1f} {unit}"


class RenameDialog(simpledialog.Dialog):
    def __init__(self, parent, path, rename):
        self.path = path
        self.rename = rename
        super().__init__(parent, title="重命名文件")

    def body(self, master):
        ttk.Label(master, text="文件名").pack(anchor="w")
        self.filename = ttk.Entry(master, width=46)
        self.filename.pack(fill="x", pady=(6, 0))
        self.filename.insert(0, self.path.name)
        self.filename.selection_range(0, len(self.path.stem))
        return self.filename

    def validate(self):
        try:
            self.rename(self.path, self.filename.get())
        except (OSError, ValueError) as error:
            messagebox.showerror("无法重命名", str(error), parent=self)
            return False
        return True


class FilePicker:
    def __init__(self, root):
        self.root = root
        self.folders, self.excluded = self.load_folders()
        self.entries = []
        self.by_path = {}
        self.indexed_dirs = set()
        self.live_busy = False
        self.live_batch = {}
        self.scan_generation = 0
        self.entry_by_id = {}
        self.checked = {}
        self.filtered_ids = []
        self.results = []
        self.page = 0
        self.sort_column = "modified"
        self.sort_descending = True
        self.rules = self.load_rules()
        self.search_timer = None
        self.preview_timer = None
        self.folder_labels_timer = None
        self.preview_path = None
        self.preview_busy = False
        self.preview_image = None
        self.preview_source_image = None
        self.drag_start = None
        self.category = ALL
        self.anchor = None
        self.scanning = False
        self.zipping = False
        self.import_busy = False
        self.incoming_files = queue.SimpleQueue()
        self.drop_target = None
        self.last_zip = None
        self.build_window()
        root.after_idle(self.enable_file_drop)
        self.restart_watches()
        self.refresh(use_cache=True)
        root.after(250, self.poll_changes)
        if screenshot_folder() not in self.watch.folders:
            root.after(2000, self.watch_for_screenshot_folder)
        root.bind("<Destroy>", self.stop_watches, add="+")

    def load_folders(self):
        try:
            stored = json.loads(SETTINGS.with_name("scan-settings.json").read_text(encoding="utf-8"))
            return [Path(folder) for folder in stored["include"]], [Path(folder) for folder in stored["exclude"]]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            stored = json.loads(SETTINGS.read_text(encoding="utf-8"))
            if isinstance(stored, list):
                return [Path(folder) for folder in stored if isinstance(folder, str)], []
        except (OSError, ValueError):
            pass
        return default_folders(), []

    def load_rules(self):
        try:
            data = json.loads(SETTINGS.with_name("categories.json").read_text(encoding="utf-8"))
            return [CategoryRule.from_settings(item) for item in data]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return []

    @property
    def categories(self):
        categories = [ALL, *CATEGORIES]
        categories.insert(categories.index("图片") + 1, SCREENSHOTS)
        return list(dict.fromkeys([*categories, *(rule.name for rule in self.rules)]))

    @property
    def extra_extensions(self):
        return {extension for rule in self.rules for extension in rule.extensions if extension not in EXTENSIONS}

    @property
    def scope_folders(self):
        folders = [*self.folders, *(rule.directory for rule in self.rules if rule.directory is not None)]
        screenshots = screenshot_folder()
        if self.allowed_direct(screenshots) and screenshots.is_dir():
            folders.append(screenshots)
        return list(dict.fromkeys(folders))

    @property
    def direct_files(self):
        return frozenset(path for rule in self.rules for path in rule.members if
                         (rule.directory is None or path.is_relative_to(rule.directory)) and self.allowed_direct(path))

    def allowed_direct(self, path):
        return path.is_absolute() and not is_blocked(path) and not any(
            path.is_relative_to(folder) for folder in self.excluded
        )

    def category_icon(self, category):
        if category == SCREENSHOTS:
            return self.icons.control("camera")
        if category in CATEGORIES:
            return self.icons.category(category, CATEGORIES[category].split()[0])
        if any(rule.name == category and rule.directory is None for rule in self.rules):
            return self.icons.control("check")
        return self.icons.control("folder")

    def build_window(self):
        root = self.root
        root.title("文件拾取器")
        left, top, available_width, available_height = primary_work_area() or (
            0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 48,
        )
        min_width = min(990, available_width - 24)
        min_height = min(570, available_height - 56)
        width = max(min_width, round(available_width * 0.88))
        height = max(min_height, round(available_height * 0.84))
        x = left + (available_width - width) // 2
        y = top + (available_height - height) // 2
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(min_width, min_height)
        root.configure(bg=BACKGROUND)
        root.option_add("*Font", (FONT, 10))

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            ".", background=BACKGROUND, foreground=INK, font=(FONT, 10),
            bordercolor=BORDER, lightcolor=BACKGROUND, darkcolor=BACKGROUND, focuscolor=ACCENT,
        )
        style.configure("TButton", padding=(10, 7), borderwidth=0, relief="flat", anchor="center")
        style.map("TButton", background=[("active", SELECTED)], foreground=[("disabled", "#7b8594")])
        style.configure("Header.TButton", background=SURFACE)
        style.configure("Side.TButton", background=SIDEBAR)
        style.configure("Page.TButton", padding=(8, 6), width=0)
        style.configure("TEntry", padding=(10, 7), fieldbackground=SURFACE, borderwidth=1)
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.configure("Accent.TButton", padding=(12, 10), background=ACCENT, foreground=SURFACE,
                        lightcolor=ACCENT, darkcolor=ACCENT)
        style.map(
            "Accent.TButton",
            background=[("disabled", "#eef1f5"), ("active", "#264e85")],
            foreground=[("disabled", MUTED)],
        )
        style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, rowheight=36, borderwidth=0)
        style.configure("Treeview.Heading", background="#f6f8fb", foreground=MUTED, padding=(9, 9),
                        borderwidth=0, relief="flat", lightcolor="#f6f8fb", darkcolor="#f6f8fb")
        style.map("Treeview.Heading", background=[("active", SELECTED)])
        style.map("Treeview", background=[("selected", SELECTED)], foreground=[("selected", INK)])
        style.configure("Side.Treeview", background=SIDEBAR, fieldbackground=SIDEBAR, rowheight=34, font=(FONT, 9))
        style.configure("TCombobox", padding=(7, 5))
        style.map("TCombobox", fieldbackground=[("readonly", "#f6f8fb")], selectbackground=[("readonly", "#f6f8fb")],
                  selectforeground=[("readonly", INK)])
        style.configure("Vertical.TScrollbar", background="#d1d9e4", troughcolor=BACKGROUND,
                        borderwidth=0, arrowsize=11)
        style.layout("Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": True, "sticky": "nswe"}),
            ]}),
        ])
        self.icons = PickerIcons(ACCENT)

        header = tk.Frame(root, bg=SURFACE)
        header.pack(fill="x")
        tk.Label(
            header, text="文件拾取器", bg=SURFACE, fg=INK, image=self.icons.control("folder"), compound="left",
            font=(FONT, 14, "bold"), padx=17, pady=11,
        ).pack(side="left")
        ttk.Button(header, text="刷新", image=self.icons.control("refresh"), compound="left",
                   style="Header.TButton", command=self.refresh).pack(side="right", padx=(0, 14))
        ttk.Button(header, text="管理扫描目录", image=self.icons.control("folder"), compound="left",
                   style="Header.TButton", command=self.manage_folders).pack(side="right", padx=4)
        ttk.Label(header, text="排序", foreground=MUTED).pack(side="left", padx=(10, 6))
        self.sort_choice = ttk.Combobox(header, values=list(SORT_OPTIONS), width=19, state="readonly")
        self.sort_choice.current(0)
        self.sort_choice.pack(side="left")
        self.sort_choice.bind("<<ComboboxSelected>>", self.choose_sort)
        tk.Frame(root, bg=BORDER, height=1).pack(fill="x")

        main = tk.PanedWindow(root, orient="horizontal", sashwidth=6, bg=BORDER, bd=0,
                              sashcursor="sb_h_double_arrow", sashrelief="flat")
        main.pack(fill="both", expand=True)

        sidebar = tk.Frame(main, width=240, bg=SIDEBAR)
        main.add(sidebar, minsize=156, stretch="never")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="文件分类", bg=SIDEBAR, fg=MUTED, font=(FONT, 10, "bold")).pack(
            anchor="w", padx=15, pady=(18, 8),
        )
        nav_items = tk.Frame(sidebar, bg=SIDEBAR)
        nav_items.pack(fill="both", expand=True, padx=(10, 3))
        self.nav = ttk.Treeview(nav_items, show="tree", columns=("count",), style="Side.Treeview", selectmode="browse")
        self.nav.column("#0", width=110, minwidth=86, stretch=True)
        count_width = max(52, Font(root=root, family=FONT, size=9).measure("999,999") + 7)
        self.nav.column("count", width=count_width, minwidth=count_width, anchor="e", stretch=False)
        self.nav.pack(side="left", fill="both", expand=True)
        nav_scroll = ttk.Scrollbar(nav_items, orient="vertical", command=self.nav.yview)
        nav_scroll.pack(side="right", fill="y")
        self.nav.configure(yscrollcommand=nav_scroll.set)
        self.nav.bind("<<TreeviewSelect>>", self.change_category)
        ttk.Button(sidebar, text="管理自定义分类", style="Side.TButton", command=self.manage_categories).pack(
            fill="x", padx=10, pady=(8, 13),
        )

        center = ttk.Frame(main, padding=(18, 14, 16, 8))
        main.add(center, minsize=380, stretch="always")
        search_row = ttk.Frame(center)
        search_row.pack(fill="x", pady=(0, 10))
        ttk.Label(search_row, text="搜索全部目录", image=self.icons.control("search"), compound="left",
                  foreground=MUTED).pack(side="left", padx=(0, 10))
        self.query = tk.StringVar()
        self.search_input = ttk.Entry(search_row, textvariable=self.query)
        self.search_input.pack(side="left", fill="x", expand=True)
        self.query.trace_add("write", self.schedule_search)
        ttk.Button(search_row, text="清除", command=lambda: self.query.set("")).pack(side="right", padx=(6, 0))
        root.bind("<Control-f>", self.focus_search)
        toolbar = ttk.Frame(center)
        toolbar.pack(fill="x", pady=(0, 8))
        self.heading = ttk.Label(toolbar, font=(FONT, 13, "bold"))
        self.heading.pack(side="left")
        self.unselect_button = ttk.Button(toolbar, text="取消勾选", command=lambda: self.select_visible(False))
        self.unselect_button.pack(side="right")
        self.select_button = ttk.Button(toolbar, text="全选结果", command=lambda: self.select_visible(True))
        self.select_button.pack(side="right", padx=4)

        table = ttk.Frame(center)
        table.pack(fill="both", expand=True)
        table_body = tk.Frame(table, bg=BORDER, padx=1, pady=1)
        table_body.pack(fill="both", expand=True)
        table_body.columnconfigure(0, weight=1)
        table_body.rowconfigure(0, weight=1)
        self.files = ttk.Treeview(
            table_body, columns=("modified", "size", "folder"),
            show=("tree", "headings"), selectmode="browse",
        )
        for column in COLUMN_TITLES:
            self.files.heading(column, anchor="w", command=lambda column=column: self.sort_heading(column))
        self.update_sort_headers()
        self.files.column("#0", width=300, minwidth=115)
        self.row_font = Font(root=root, family=FONT, size=10)
        time_width = max(144, self.row_font.measure("2026-12-21 18:27") + 16)
        self.files.column("modified", width=time_width, minwidth=time_width, stretch=False)
        self.files.column("size", width=95, minwidth=75, anchor="e", stretch=False)
        self.files.column("folder", width=180, minwidth=75)
        self.files.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table_body, orient="vertical", command=self.files.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(table_body, orient="horizontal", command=self.files.xview)

        def show_horizontal(start, end):
            horizontal.set(start, end)
            if float(start) > 0 or float(end) < 1:
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()

        self.files.configure(yscrollcommand=scrollbar.set)
        self.files.configure(xscrollcommand=show_horizontal)
        self.files.tag_configure("stripe", background="#fcfdff")
        self.files.tag_configure("checked", background="#eef6ff")
        self.files.tag_configure("folder_start", background="#f0f5fc")
        self.empty_files = tk.Label(table_body, bg=SURFACE, fg=MUTED, padx=12, pady=5)
        self.files.bind("<Button-1>", self.click_file)
        self.files.bind("<Double-1>", self.open_file)
        self.files.bind("<Button-3>", self.file_open_menu)
        self.files.bind("<Shift-F10>", self.file_open_menu)
        self.files.bind("<Return>", self.open_focused_file)
        self.files.bind("<F2>", self.rename_focused_file)
        self.files.bind("<B1-Motion>", self.drag_motion)
        self.files.bind("<ButtonRelease-1>", self.clear_drag)
        self.files.bind("<ButtonRelease-1>", self.schedule_folder_labels, add="+")
        self.files.bind("<Configure>", self.schedule_folder_labels, add="+")
        self.files.bind("<space>", self.toggle_focused_file)
        self.files.bind("<Control-a>", self.select_all_shortcut)
        self.files.bind("<<TreeviewSelect>>", self.select_preview)
        pages = ttk.Frame(center)
        pages.pack(side="bottom", fill="x", pady=(6, 0), before=table)
        self.next_button = ttk.Button(pages, text="下一页", style="Page.TButton", command=lambda: self.turn_page(1))
        self.next_button.pack(side="right")
        self.jump_button = ttk.Button(pages, text="跳转", style="Page.TButton", command=self.jump_page)
        self.jump_button.pack(side="right")
        self.page_label = ttk.Label(pages, foreground=MUTED)
        self.page_label.pack(side="right", padx=(4, 2))
        self.page_input = ttk.Entry(pages, width=5, justify="center")
        self.page_input.pack(side="right", padx=(5, 0))
        self.page_input.bind("<Return>", self.jump_page)
        self.prev_button = ttk.Button(pages, text="上一页", style="Page.TButton", command=lambda: self.turn_page(-1))
        self.prev_button.pack(side="right")
        ttk.Label(pages, text="可拖入文件添加到分类", foreground=MUTED, font=(FONT, 9)).pack(
            side="left",
        )

        right = tk.PanedWindow(main, orient="vertical", width=282, sashwidth=6, bg=BORDER, bd=0,
                               sashcursor="sb_v_double_arrow", sashrelief="flat")
        main.add(right, minsize=212, stretch="never")
        tray = ttk.Frame(right, padding=(15, 16, 15, 8))
        right.add(tray, minsize=130, stretch="never")
        ttk.Label(tray, text="文件预览", image=self.icons.control("panel"), compound="left",
                  font=(FONT, 12, "bold")).pack(anchor="w", pady=(0, 8))
        self.preview_title = ttk.Label(tray, foreground=MUTED, wraplength=242, font=(FONT, 9))
        self.preview_title.pack(anchor="w", pady=(0, 8))
        self.preview_card = tk.Frame(tray, bg=SURFACE, width=250, height=210, highlightbackground=BORDER, highlightthickness=1)
        self.preview_card.pack(fill="both", expand=True)
        self.preview_card.pack_propagate(False)
        self.preview_card.bind("<Configure>", self.resize_preview)
        self.preview_visual = tk.Label(self.preview_card, bg=SURFACE)
        self.preview_text = tk.Text(
            self.preview_card, relief="flat", bg=SURFACE, fg=INK, wrap="word", padx=12, pady=10,
            font=(FONT, 10), borderwidth=0, highlightthickness=0, spacing3=3,
        )
        self.preview_text.configure(state="disabled")
        self.preview_hint = tk.Label(self.preview_card, text="单击文件名查看预览", bg=SURFACE, fg=MUTED, font=(FONT, 9))
        self.preview_hint.pack(fill="both", expand=True)
        tray = ttk.Frame(right, padding=(15, 9, 15, 8))
        right.add(tray, minsize=170, stretch="always")
        self.tray_title = ttk.Label(tray, image=self.icons.control("check"), compound="left", font=(FONT, 12, "bold"))
        self.tray_title.pack(anchor="w", pady=(0, 8))
        ttk.Label(tray, text="拖动清单可一起拖出", foreground=MUTED, font=(FONT, 9)).pack(
            anchor="w", pady=(0, 6),
        )
        self.zip_button = ttk.Button(tray, text="打包为 ZIP", style="Accent.TButton", command=self.save_zip)
        self.zip_button.pack(side="bottom", fill="x", pady=(8, 0))
        actions = ttk.Frame(tray)
        actions.pack(side="bottom", fill="x", pady=(3, 0))
        self.remove_button = ttk.Button(actions, text="移除", style="Page.TButton", command=self.remove_from_tray)
        self.remove_button.pack(side="left")
        self.clear_button = ttk.Button(actions, text="清空", style="Page.TButton", command=self.clear_checks)
        self.clear_button.pack(side="right")
        self.category_button = ttk.Button(actions, text="加入分类", style="Page.TButton",
                                          command=lambda: self.manage_categories(with_checked=True))
        self.category_button.pack(side="right")
        tray_list = tk.Frame(tray, bg=BORDER, padx=1, pady=1)
        tray_list.pack(fill="both", expand=True)
        self.tray = tk.Listbox(
            tray_list, width=16, bg=SURFACE, fg=INK, borderwidth=0, highlightthickness=0,
            exportselection=False, selectbackground=SELECTED, selectforeground=INK,
        )
        self.tray.pack(side="left", fill="both", expand=True)
        tray_scroll = ttk.Scrollbar(tray_list, orient="vertical", command=self.tray.yview)
        tray_scroll.pack(side="right", fill="y")
        self.tray.configure(yscrollcommand=tray_scroll.set)
        self.tray.bind("<Delete>", self.remove_from_tray)
        self.tray.bind("<Double-1>", self.remove_from_tray)
        self.tray.bind("<Button-1>", self.prepare_tray_drag)
        self.tray.bind("<B1-Motion>", self.drag_motion)
        self.tray.bind("<ButtonRelease-1>", self.clear_drag)
        self.tray.bind("<<ListboxSelect>>", self.update_remove_button)
        self.tray_hint = tk.Label(tray_list, text="勾选的文件会显示在这里", bg=SURFACE, fg=MUTED, font=(FONT, 9))
        self.status = ttk.Label(root, padding=(14, 5), foreground=MUTED, font=(FONT, 9))
        self.status.pack(side="bottom", fill="x", before=main)
        tk.Frame(root, bg=BORDER, height=1).pack(side="bottom", fill="x", before=main)
        self.empty_files.configure(text="正在读取文件索引…")
        self.empty_files.place(relx=0.5, rely=0.43, anchor="center")
        self.update_tray()

    def manage_folders(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("管理扫描目录")
        dialog.transient(self.root)
        dialog.grab_set()
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=f"系统截图目录（自动扫描）：{screenshot_folder()}", foreground=MUTED,
                  wraplength=520).pack(anchor="w")
        ttk.Label(panel, text="排除目录同时适用于系统截图目录和文件夹分类。", foreground=MUTED).pack(anchor="w")

        def add(paths):
            choice = filedialog.askdirectory(parent=dialog)
            if not choice:
                return
            try:
                path = Path(choice).resolve(strict=True)
            except OSError as error:
                messagebox.showerror("无法添加目录", str(error), parent=dialog)
                return
            if is_blocked(path):
                messagebox.showinfo("请选择个人文件目录", "系统和应用程序目录会被跳过。", parent=dialog)
            elif path not in map(Path, paths.get(0, "end")):
                paths.insert("end", str(path))

        def remove(paths):
            for index in reversed(paths.curselection()):
                paths.delete(index)

        def directory_list(title, values, add_label):
            ttk.Label(panel, text=title, font=(FONT, 10, "bold")).pack(anchor="w", pady=(12, 3))
            paths = tk.Listbox(panel, width=65, height=5, selectmode="extended", exportselection=False)
            paths.pack(fill="both", expand=True, pady=3)
            paths.insert("end", *map(str, values))
            buttons = ttk.Frame(panel)
            buttons.pack(fill="x")
            ttk.Button(buttons, text=add_label, command=lambda: add(paths)).pack(side="left")
            ttk.Button(buttons, text="移除选中项", command=lambda: remove(paths)).pack(side="left", padx=6)
            return paths

        include = directory_list("扫描目录", self.folders, "添加扫描目录")
        exclude = directory_list("排除目录", self.excluded, "添加排除目录")

        def apply():
            folders = list(include.get(0, "end"))
            excluded = list(exclude.get(0, "end"))
            try:
                SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                SETTINGS.with_name("scan-settings.json").write_text(
                    json.dumps({"include": folders, "exclude": excluded}, ensure_ascii=False, indent=2), encoding="utf-8",
                )
            except OSError as error:
                messagebox.showerror("无法保存目录", str(error), parent=dialog)
                return
            self.folders = list(map(Path, folders))
            self.excluded = list(map(Path, excluded))
            self.restart_watches()
            dialog.destroy()
            self.refresh(reset=True)

        ttk.Button(panel, text="保存目录设置", style="Accent.TButton", command=apply).pack(anchor="e", pady=(12, 0))

    def manage_categories(self, with_checked=False):
        CategoryDialog(self.root, self.rules, self.checked, self.excluded, self.save_rules, with_checked)

    def enable_file_drop(self):
        try:
            self.drop_target = DropTarget(self.root.winfo_id(), self.receive_files)
        except OSError as error:
            self.status.configure(text=str(error))

    def receive_files(self, paths):
        if self.import_busy:
            return False
        # COM callbacks can run inside Tk's Windows message dispatch.
        self.incoming_files.put(paths)
        return True

    def show_import(self, paths, selected=None):
        files = tuple(dict.fromkeys(path for path in paths if path.is_absolute() and path.is_file()))
        if not files:
            messagebox.showinfo("没有可添加的文件", "请拖入可以访问的文件。", parent=self.root)
            return
        if len(files) != len(paths):
            self.status.configure(text=f"已收到 {len(files):,} 个文件 · 已跳过目录或无法访问的项目")

        def create():
            def saved(rules, name):
                self.save_rules(rules, name)
                if name:
                    self.root.after(0, lambda: self.show_import(files, name))

            CategoryDialog(self.root, self.rules, (), self.excluded, saved, False)

        DropImportDialog(self.root, files, self.rules, selected or self.category, self.import_files, create)

    def import_files(self, paths, rule, move, parent):
        if rule.directory is None:
            allowed = frozenset(path for path in paths if self.allowed_direct(path))
            if not allowed:
                messagebox.showinfo("这些文件无法加入分类", "文件所在位置已被排除。", parent=parent)
                return False
            updated = replace(rule, members=rule.members | allowed)
            try:
                self.save_rules([updated if item == rule else item for item in self.rules], rule.name)
            except OSError as error:
                messagebox.showerror("无法保存分类", str(error), parent=parent)
                return False
            skipped = len(paths) - len(allowed)
            text = f"已加入「{rule.name}」 · {len(allowed):,} 个文件"
            if skipped:
                text += f" · 跳过 {skipped:,} 个排除位置的文件"
            self.status.configure(text=text)
            return True
        directory = rule.directory
        if not self.allowed_direct(directory) or not directory.is_dir():
            messagebox.showinfo("目标文件夹不可用", "请选择另一个文件夹分类。", parent=parent)
            return False
        self.import_busy = True
        action = "移动" if move else "复制"
        self.status.configure(text=f"正在{action} {len(paths):,} 个文件…")

        def done(result, error):
            self.import_busy = False
            if error is not None:
                messagebox.showerror(f"{action}失败", str(error), parent=self.root)
                return
            if result.files:
                explicit = frozenset(path for path in result.files if path.suffix.casefold() not in EXTENSIONS)
                rules = []
                for item in self.rules:
                    members = item.members
                    if item.name == rule.name:
                        members |= explicit
                    if item.directory is None and result.moved:
                        members = frozenset(result.moved.get(path, path) for path in members)
                    rules.append(replace(item, members=members))
                try:
                    if rules != self.rules:
                        self.save_rules(rules, rule.name)
                    else:
                        self.category = rule.name
                        self.query.set("")
                        self.results_changed()
                    self.watch.request_files([*result.files, *result.moved])
                except OSError as save_error:
                    result.issues.append(f"文件操作已完成，分类设置保存失败：{save_error}")
            count = len(result.moved) if move else len(result.files)
            status = f"已{action} {count:,} 个文件到「{rule.name}」"
            if result.already_there:
                status += f" · {result.already_there:,} 个文件已在目标位置"
            self.status.configure(text=status)
            if result.issues:
                summary = "\n".join(result.issues[:8])
                if len(result.issues) > 8:
                    summary += f"\n另有 {len(result.issues) - 8:,} 项"
                messagebox.showwarning("有项目需要处理", summary, parent=self.root)

        self.run_in_background(lambda: transfer_files(paths, directory, move), done)
        return True

    def save_rules(self, rules, selection):
        old_scope = self.scope_folders
        old_extensions = self.extra_extensions
        old_direct = self.direct_files
        path = SETTINGS.with_name("categories.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                with stream:
                    json.dump([rule.to_settings() for rule in rules], stream, ensure_ascii=False, indent=2)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

        self.rules = rules
        if selection is not None:
            self.category = selection
            self.query.set("")
        allowed = set(EXTENSIONS) | self.extra_extensions
        new_scope = self.scope_folders
        direct = self.direct_files
        released = old_direct - direct
        self.entries = [
            entry for entry in self.entries if entry.path in direct or (
                entry.suffix in allowed and (
                    entry.path not in released or in_scope(entry.path, new_scope, self.excluded)
                )
            )
        ]
        if old_scope != new_scope or old_extensions != self.extra_extensions or (self.scanning and released):
            self.restart_watches()
            if not self.scanning and old_extensions == self.extra_extensions and set(old_scope) < set(new_scope):
                self.results_changed()
                self.watch.request_directories(set(new_scope) - set(old_scope))
            else:
                self.refresh(reset=True)
        else:
            if old_direct != direct:
                self.restart_watches()
            self.results_changed()
        if direct - old_direct:
            self.watch.request_files(direct - old_direct)

    def run_in_background(self, function, done):
        result = queue.Queue(maxsize=1)

        def work():
            try:
                result.put((function(), None))
            except Exception as error:
                result.put((None, error))

        def poll():
            try:
                value, error = result.get_nowait()
            except queue.Empty:
                self.root.after(60, poll)
                return
            done(value, error)

        threading.Thread(target=work, daemon=True).start()
        self.root.after(60, poll)

    def restart_watches(self):
        previous = getattr(self, "watch", None)
        pending = previous.drain() if previous else {}
        for path, folder in self.live_batch.items():
            pending[path] = folder or pending.get(path, False)
        if previous:
            previous.close()
        self.watch = FileChanges(self.scope_folders, self.excluded.copy(), self.extra_extensions, self.direct_files)
        with self.watch.lock:
            for path, folder in pending.items():
                if path in self.watch.direct or in_scope(path, self.watch.folders, self.watch.excluded):
                    self.watch.pending[path] = folder or self.watch.pending.get(path, False)

    def stop_watches(self, event):
        if event.widget is self.root:
            if self.drop_target is not None:
                self.drop_target.close()
            self.watch.close()

    def watch_for_screenshot_folder(self):
        screenshots = screenshot_folder()
        if screenshots in self.watch.folders:
            return
        if screenshots not in self.scope_folders:
            self.root.after(2000, self.watch_for_screenshot_folder)
            return
        self.restart_watches()
        self.watch.request_directories([screenshots])

    def poll_changes(self):
        if not self.import_busy and not self.root.grab_current() and not self.incoming_files.empty():
            self.show_import(self.incoming_files.get_nowait())
        if not self.scanning and not self.live_busy:
            watch = self.watch
            changes = watch.drain()
            if changes:
                self.live_busy = True
                self.live_batch = changes
                directories = self.indexed_dirs
                generation = self.scan_generation

                def done(result, error):
                    self.live_busy = False
                    self.live_batch = {}
                    if watch is not self.watch:
                        return
                    if generation == self.scan_generation and error is None:
                        self.apply_changes(*result)
                    elif generation != self.scan_generation:
                        with watch.lock:
                            for path, folder in changes.items():
                                watch.pending[path] = folder or watch.pending.get(path, False)

                self.run_in_background(
                    lambda: reconcile(changes, directories, watch.folders, watch.excluded, watch.extra_extensions, watch.direct),
                    done,
                )
        self.root.after(220, self.poll_changes)

    def apply_changes(self, files, replaced_dirs, directories):
        if replaced_dirs:
            for path in self.by_path:
                if any(path.is_relative_to(folder) for folder in replaced_dirs):
                    files.setdefault(path, None)
            self.indexed_dirs = {
                path for path in self.indexed_dirs
                if not any(path.is_relative_to(folder) for folder in replaced_dirs)
            } | directories
        changes = [(path, self.by_path.get(path), entry) for path, entry in files.items()
                   if self.by_path.get(path) != entry]
        if not changes:
            return
        for path, before, after in changes:
            if before:
                self.count_categories(before, -1)
                self.by_path.pop(path, None)
                if len(changes) <= 64:
                    index = bisect_left(self.entries, before.sort_key, key=entry_sort_key)
                    self.entries.pop(index)
            if after:
                self.count_categories(after, 1)
                self.by_path[path] = after
                if len(changes) <= 64:
                    insort(self.entries, after, key=entry_sort_key)
        if len(changes) > 64:
            self.entries = sorted(self.by_path.values(), key=entry_sort_key)
        self.counts[ALL] = len(self.entries)
        for category, count in self.counts.items():
            self.nav.item(category, values=(f"{count:,}",))
        self.apply_search(reset_page=False)
        self.status.configure(text=f"已自动更新 · {len(self.entries):,} 个文件已索引")

    def refresh(self, use_cache=False, reset=False):
        folders = self.scope_folders
        direct = self.direct_files
        if reset:
            self.entries = [entry for entry in self.entries
                            if entry.path in direct or in_scope(entry.path, folders, self.excluded)]
            self.checked = {path: value for path, value in self.checked.items()
                            if path in direct or in_scope(path, folders, self.excluded)}
            self.results_changed()
            self.update_tray()
        if self.scanning:
            self.rescan = True
            self.scan_cancel.set()
            return
        self.scanning = True
        self.scan_generation += 1
        self.rescan = False
        excluded = self.excluded.copy()
        extra = self.extra_extensions
        cache = SETTINGS.with_name("index.json")
        notice = queue.SimpleQueue()
        cancel = self.scan_cancel = threading.Event()
        use_partial = not self.entries
        started = monotonic()
        self.status.configure(text=f"正在扫描 {len(folders)} 个位置，可以搜索已索引的文件…")

        def work():
            show_partial = use_partial
            explicit = {}
            for candidate in direct:
                entry = file_entry(candidate, extra, explicit=True)
                if entry is not None:
                    explicit[candidate] = entry

            def with_explicit(entries):
                if not explicit:
                    return entries
                return sorted([*(entry for entry in entries if entry.path not in explicit), *explicit.values()],
                              key=entry_sort_key)

            if use_cache:
                cached = read_index(cache, folders, extra, excluded)
                if cached:
                    notice.put(("index", with_explicit(cached)))
                    show_partial = False

            def progress(dirs, entries):
                nonlocal show_partial
                if show_partial and entries and monotonic() - started > 0.8:
                    notice.put(("index", with_explicit(sorted(entries, key=entry_sort_key))))
                    show_partial = False
                notice.put(("progress", (dirs, len(entries))))

            directories = set()
            entries, skipped = scan(folders, extra, progress, cancel.is_set, excluded=excluded, indexed_dirs=directories)
            if not cancel.is_set():
                try:
                    save_index(cache, folders, extra, entries, excluded)
                except OSError:
                    pass
            return with_explicit(entries), skipped, directories

        def poll_progress():
            self.progress_timer = None
            if not self.scanning or self.rescan:
                return
            latest = None
            while not notice.empty():
                kind, value = notice.get_nowait()
                if kind == "index":
                    self.entries = value
                    self.results_changed()
                else:
                    latest = value
            if latest:
                dirs, count = latest
                self.status.configure(text=f"已扫描 {dirs:,} 个目录 · 找到 {count:,} 个文件 · 扫描完成后会更新搜索结果")
            self.progress_timer = self.root.after(150, poll_progress)

        def finished(result, error):
            if self.progress_timer:
                self.root.after_cancel(self.progress_timer)
                self.progress_timer = None
            self.scan_finished(result, error)

        self.progress_timer = self.root.after(150, poll_progress)
        self.run_in_background(work, finished)

    def scan_finished(self, result, error):
        self.scanning = False
        if self.rescan:
            self.refresh()
            return
        if error is not None:
            self.status.configure(text=f"扫描失败 · {error}")
            return
        self.entries, skipped, self.indexed_dirs = result
        self.results_changed()
        status = f"{len(self.scope_folders)} 个扫描位置 · {len(self.entries):,} 个文件已索引"
        if skipped:
            status += f" · {skipped:,} 项无法读取"
        if self.watch.failed:
            status += f" · {len(self.watch.failed)} 个位置无法自动监测"
        self.status.configure(text=status)

    def results_changed(self):
        self.by_path = {entry.path: entry for entry in self.entries}
        self.counts = dict.fromkeys(self.categories, 0)
        self.counts[ALL] = len(self.entries)
        for entry in self.entries:
            self.count_categories(entry, 1)
        self.nav.delete(*self.nav.get_children())
        for category in self.categories:
            self.nav.insert("", "end", iid=category, text=f" {category}", image=self.category_icon(category),
                            values=(f"{self.counts[category]:,}",))
        if self.category not in self.categories:
            self.category = ALL
        self.nav.selection_set(self.category)
        self.nav.focus(self.category)
        self.apply_search()

    def count_categories(self, entry, delta):
        if entry.category in self.counts:
            self.counts[entry.category] += delta
        if entry.screenshot:
            self.counts[SCREENSHOTS] += delta
        for rule in self.rules:
            if rule.name != SCREENSHOTS and rule.matches(entry):
                self.counts[rule.name] += delta

    def change_category(self, _event):
        selected = self.nav.selection()
        if selected and selected[0] != self.category:
            self.category = selected[0]
            if self.query.get():
                self.query.set("")
            self.apply_search()

    def focus_search(self, _event):
        self.search_input.focus_set()
        self.search_input.selection_range(0, "end")
        return "break"

    def schedule_search(self, *_args):
        if self.search_timer:
            self.root.after_cancel(self.search_timer)
        self.search_timer = self.root.after(125, self.apply_search)

    def apply_search(self, reset_page=True):
        if self.search_timer:
            self.root.after_cancel(self.search_timer)
            self.search_timer = None
        terms = self.query.get().casefold().replace("/", "\\").split()
        category = self.category
        rule = next((rule for rule in self.rules if rule.name == category), None)
        if terms:
            self.results = [entry for entry in self.entries if all(term in entry.search_text for term in terms)]
        elif category == SCREENSHOTS:
            self.results = [entry for entry in self.entries if entry.screenshot]
        elif rule:
            self.results = [entry for entry in self.entries if rule.matches(entry)]
        elif category == ALL:
            self.results = self.entries
        else:
            self.results = [entry for entry in self.entries if entry.category == category]
        if self.sort_column == "#0":
            self.results = sorted(self.results, key=lambda entry: filename_sort_key(entry.path.name),
                                  reverse=self.sort_descending)
        elif self.sort_column == "size":
            direction = -1 if self.sort_descending else 1
            self.results = sorted(self.results, key=lambda entry: (entry.size is None, direction * (entry.size or 0)))
        elif self.sort_column == "folder":
            self.results = sorted(self.results, key=lambda entry: entry.search_text.rpartition("\\")[0],
                                  reverse=self.sort_descending)
        elif not self.sort_descending:
            self.results = sorted(self.results, key=lambda entry: entry.modified)
        self.page = 0 if reset_page else min(self.page, max(0, (len(self.results) - 1) // PAGE_SIZE))
        self.render_files(preserve=not reset_page)

    def choose_sort(self, _event):
        self.sort_column, self.sort_descending = SORT_OPTIONS[self.sort_choice.get()]
        self.update_sort_headers()
        self.apply_search()

    def sort_heading(self, column):
        descending = not self.sort_descending if column == self.sort_column else column in {"modified", "size"}
        for label, option in SORT_OPTIONS.items():
            if option == (column, descending):
                self.sort_choice.set(label)
                self.choose_sort(None)
                break

    def update_sort_headers(self):
        for column, title in COLUMN_TITLES.items():
            if column == self.sort_column:
                title += " ↓" if self.sort_descending else " ↑"
            self.files.heading(column, text=title)

    def total_pages(self):
        return max(1, (len(self.results) + PAGE_SIZE - 1) // PAGE_SIZE)

    def jump_page(self, _event=None):
        maximum = self.total_pages()
        try:
            target = int(self.page_input.get().strip())
        except ValueError:
            target = 0
        if not 1 <= target <= maximum:
            self.status.configure(text=f"请输入 1 到 {maximum:,} 之间的页码")
            self.page_input.focus_set()
            self.page_input.selection_range(0, "end")
            return "break"
        if self.status.cget("text").startswith("请输入"):
            self.status.configure(text=f"{len(self.entries):,} 个文件已索引")
        self.turn_page(target - 1 - self.page)
        return "break"

    def turn_page(self, step):
        self.page = max(0, min(self.total_pages() - 1, self.page + step))
        self.render_files()

    def render_files(self, preserve=False):
        selected = self.preview_path if preserve else None
        fraction = self.files.yview()[0] if preserve else 0
        self.files.delete(*self.files.get_children())
        self.anchor = None
        self.entry_by_id = {}
        first = self.page * PAGE_SIZE
        for index, entry in enumerate(self.results[first:first + PAGE_SIZE]):
            checked = entry.path in self.checked
            try:
                modified = datetime.fromtimestamp(entry.modified).strftime("%Y-%m-%d %H:%M")
            except (OSError, ValueError, OverflowError):
                modified = "—"
            item = self.files.insert(
                "", "end", text=entry.path.name, image=self.icons.row(entry.suffix, entry.category, checked),
                values=(modified, format_size(entry.size), ""),
                tags=self.row_tags(index, checked),
            )
            self.entry_by_id[item] = entry
            if entry.path == selected:
                self.files.focus(item)
                self.files.selection_set(item)
        self.filtered_ids = list(self.entry_by_id)
        self.refresh_folder_labels()
        count = len(self.results)
        heading = "搜索结果" if self.query.get().strip() else self.category
        self.heading.configure(text=f"{heading} · {count:,}")
        if count:
            self.empty_files.place_forget()
        else:
            message = "正在读取文件索引…" if self.scanning else "没有找到符合条件的文件"
            self.empty_files.configure(text=message)
            self.empty_files.place(relx=0.5, rely=0.43, anchor="center")
        total_pages = self.total_pages()
        self.page_label.configure(text=f"/ {total_pages}")
        if not preserve or self.root.focus_get() is not self.page_input:
            self.page_input.delete(0, "end")
            self.page_input.insert(0, str(self.page + 1))
        self.prev_button.configure(state="normal" if self.page else "disabled")
        self.next_button.configure(state="normal" if self.page + 1 < total_pages else "disabled")
        if preserve:
            self.files.yview_moveto(fraction)
        for button in (self.select_button, self.unselect_button):
            button.configure(state="normal" if count else "disabled")
        self.select_preview()

    def schedule_folder_labels(self, _event):
        if self.folder_labels_timer:
            self.root.after_cancel(self.folder_labels_timer)
        self.folder_labels_timer = self.root.after(85, self.refresh_folder_labels)

    def refresh_folder_labels(self):
        if self.folder_labels_timer:
            self.root.after_cancel(self.folder_labels_timer)
            self.folder_labels_timer = None
        width = max(1, self.files.column("folder", "width") - 9)
        labels = {}
        for item, entry in self.entry_by_id.items():
            folder = str(entry.path.parent)
            if folder not in labels:
                if self.row_font.measure(folder) <= width:
                    labels[folder] = folder
                else:
                    prefix = f"{entry.path.drive} …"
                    low, high = 0, len(folder)
                    while low < high:
                        attempt = (low + high + 1) // 2
                        if self.row_font.measure(prefix + folder[-attempt:]) <= width:
                            low = attempt
                        else:
                            high = attempt - 1
                    labels[folder] = prefix + (folder[-low:] if low else "")
            self.files.set(item, "folder", labels[folder])

    def click_file(self, event):
        self.clear_drag()
        item = self.files.identify_row(event.y)
        if item and self.in_checkbox(event.x, item):
            self.files.focus_set()
            self.files.focus(item)
            self.files.selection_set(item)
            self.toggle_item(item, extend=bool(event.state & 0x0001))
            return "break"
        if item and self.files.identify_column(event.x) == "#0":
            self.drag_start = (event.widget, event.x_root, event.y_root, self.entry_by_id[item].path)

    def prepare_tray_drag(self, event):
        self.clear_drag()
        bounds = self.tray.bbox(self.tray.nearest(event.y))
        if bounds and bounds[1] <= event.y < bounds[1] + bounds[3]:
            self.drag_start = (event.widget, event.x_root, event.y_root, None)

    def clear_drag(self, _event=None):
        self.drag_start = None

    def drag_motion(self, event):
        if self.drag_start is None:
            return
        widget, x, y, path = self.drag_start
        if widget != event.widget or max(abs(event.x_root - x), abs(event.y_root - y)) < 8:
            return
        self.clear_drag()
        paths = [path] if path is not None else list(self.checked)
        release_widget_capture(widget.winfo_id(), event.x, event.y)
        try:
            if drag_files(paths):
                self.status.configure(text=f"已拖出 {len(paths):,} 个文件")
        except OSError as error:
            messagebox.showerror("无法拖出文件", str(error), parent=self.root)
        finally:
            widget.event_generate("<ButtonRelease-1>", x=event.x, y=event.y)
            release_pointer_capture()
        return "break"

    def in_checkbox(self, x, item):
        bounds = self.files.bbox(item, "#0")
        return bool(bounds) and self.files.identify_column(x) == "#0" and x < bounds[0] + 27

    def select_preview(self, _event=None):
        picked = self.files.selection()
        entry = self.entry_by_id.get(picked[0]) if picked else None
        path = entry.path if entry else None
        if path == self.preview_path:
            return
        self.preview_path = path
        if self.preview_timer:
            self.root.after_cancel(self.preview_timer)
            self.preview_timer = None
        self.show_preview(f"{path.name} · 正在读取…" if path else "")
        if path and not self.preview_busy:
            self.preview_timer = self.root.after(150, self.start_preview)

    def start_preview(self):
        self.preview_timer = None
        path = self.preview_path
        if path is None:
            return
        self.preview_busy = True

        def done(preview, error):
            self.preview_busy = False
            if path != self.preview_path:
                if self.preview_path:
                    self.start_preview()
                return
            if error is None:
                self.show_preview(f"{path.name}\n{preview.description}", preview.text, preview.image)
            else:
                details = "文件可能已移动或删除。" if isinstance(error, FileNotFoundError) else "双击可尝试在默认程序中打开。"
                self.show_preview(f"{path.name}\n无法读取预览", details)

        self.run_in_background(lambda: load_preview(path), done)

    def show_preview(self, title, text="", image=None):
        self.preview_title.configure(text=title)
        self.preview_text.pack_forget()
        self.preview_visual.pack_forget()
        self.preview_hint.pack_forget()
        self.preview_visual.configure(image="")
        self.preview_image = None
        self.preview_source_image = image
        if image is not None:
            self.resize_preview(None)
            self.preview_visual.pack(fill="both", expand=True)
        elif text:
            self.preview_text.configure(state="normal")
            self.preview_text.delete("1.0", "end")
            self.preview_text.insert("1.0", text)
            self.preview_text.configure(state="disabled")
            self.preview_text.pack(fill="both", expand=True)
        else:
            self.preview_hint.configure(text="正在读取…" if title else "单击文件名查看预览")
            self.preview_hint.pack(fill="both", expand=True)

    def resize_preview(self, _event):
        if self.preview_source_image is not None:
            image = self.preview_source_image.copy()
            image.thumbnail((max(1, self.preview_card.winfo_width() - 8), max(1, self.preview_card.winfo_height() - 8)))
            self.preview_image = ImageTk.PhotoImage(image)
            self.preview_visual.configure(image=self.preview_image)

    def toggle_focused_file(self, event):
        item = self.files.focus()
        if item in self.entry_by_id:
            self.toggle_item(item, extend=bool(event.state & 0x0001))
        return "break"

    def toggle_item(self, item, extend):
        checked = self.entry_by_id[item].path not in self.checked
        if extend and self.anchor is not None:
            start, end = sorted((self.filtered_ids.index(self.anchor), self.filtered_ids.index(item)))
            items = self.filtered_ids[start:end + 1]
            checked = self.entry_by_id[self.anchor].path in self.checked
        else:
            items = [item]
            self.anchor = item
        self.set_checks(items, checked)

    def open_file(self, event):
        self.clear_drag()
        item = self.files.identify_row(event.y)
        if item and self.in_checkbox(event.x, item):
            return self.click_file(event)
        if item:
            self.open_default(self.entry_by_id[item].path)
        return "break"

    def open_focused_file(self, _event):
        entry = self.entry_by_id.get(self.files.focus())
        if entry:
            self.open_default(entry.path)
        return "break"

    def file_open_menu(self, event):
        if event.keysym == "F10":
            item = self.files.focus()
            if item not in self.entry_by_id:
                return "break"
            self.files.see(item)
            bounds = self.files.bbox(item)
            if not bounds:
                return "break"
            x = self.files.winfo_rootx() + bounds[0] + 28
            y = self.files.winfo_rooty() + bounds[1] + bounds[3]
        else:
            item = self.files.identify_row(event.y)
            x, y = event.x_root, event.y_root
        entry = self.entry_by_id.get(item)
        if entry is None:
            return "break"
        self.files.focus_set()
        self.files.focus(item)
        self.files.selection_set(item)
        path = entry.path
        menu = tk.Menu(self.files, tearoff=False)
        menu.add_command(label="打开", command=lambda: self.open_default(path))
        menu.add_command(label="打开方式…", command=lambda: self.choose_open_with(path))
        suffix = path.suffix.lower()
        menu.add_command(
            label=f"设置默认打开方式（{suffix}）" if suffix else "设置默认打开方式",
            command=lambda: self.open_default_app_settings(suffix),
            state="normal" if suffix else "disabled",
        )
        menu.add_separator()
        menu.add_command(label="重命名…", accelerator="F2", command=lambda: self.show_rename(path))
        previous = getattr(self, "open_menu", None)
        if previous is not None:
            previous.destroy()
        self.open_menu = menu
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return "break"

    def open_default(self, path):
        try:
            os.startfile(path)
        except OSError as error:
            if getattr(error, "winerror", None) == 1155:
                self.choose_open_with(path)
            else:
                messagebox.showerror("无法打开文件", str(error), parent=self.root)

    def rename_focused_file(self, _event):
        entry = self.entry_by_id.get(self.files.focus())
        if entry:
            self.show_rename(entry.path)
        return "break"

    def show_rename(self, path):
        if self.zipping or self.import_busy:
            self.status.configure(text="文件操作完成后即可重命名。")
            return
        RenameDialog(self.root, path, self.rename_file)

    def rename_file(self, path, name):
        if not name.strip() or name in {".", ".."} or os.path.isreserved(name) or any(char in name for char in "/\\"):
            raise ValueError("请输入有效的文件名。")
        if name == path.name:
            return
        destination = path.with_name(name)
        if not path.is_file():
            raise FileNotFoundError("文件已移动、删除或不可访问。")
        if path != destination and os.path.lexists(destination):
            raise FileExistsError("这个文件名已存在，请换一个名称。")
        try:
            path.rename(destination)
        except FileExistsError:
            raise FileExistsError("这个文件名已存在，请换一个名称。") from None

        if any(path in rule.members for rule in self.rules):
            rules = [
                replace(rule, members=(rule.members - {path}) | {destination}) if path in rule.members else rule
                for rule in self.rules
            ]
            try:
                self.save_rules(rules, None)
            except OSError as error:
                try:
                    destination.rename(path)
                except OSError as recovery_error:
                    self.watch.request_files([path, destination])
                    raise OSError(f"文件已改名为 {destination.name}，集合更新和恢复原名均失败：{recovery_error}") from error
                raise OSError(f"文件已恢复原名，因为无法保存文件集合：{error}") from error

        direct = destination in self.direct_files
        renamed = file_entry(destination, self.extra_extensions, explicit=direct)
        changes = {destination: renamed}
        if path != destination:
            changes[path] = None
        if path in self.checked:
            self.checked = {
                destination if checked_path == path else checked_path: value
                for checked_path, value in self.checked.items()
                if checked_path != path or renamed is not None
            }
            self.update_tray()
        self.apply_changes(changes, set(), set())
        self.watch.request_files(changes)
        for item, entry in self.entry_by_id.items():
            if entry.path == destination:
                self.files.focus(item)
                self.files.selection_set(item)
                self.files.see(item)
                break
        self.status.configure(text=f"已重命名为 {destination.name}")

    def choose_open_with(self, path):
        try:
            if not path.is_file():
                raise FileNotFoundError("文件已移动、删除或不可访问。")
            open_with_dialog(self.root.winfo_id(), path)
        except OSError as error:
            messagebox.showerror("无法打开文件", str(error), parent=self.root)

    def open_default_app_settings(self, suffix):
        try:
            os.startfile("ms-settings:defaultapps")
        except OSError as error:
            messagebox.showerror("无法打开 Windows 默认应用设置", str(error), parent=self.root)
            return
        self.status.configure(text=f"在 Windows 的「默认应用」中搜索 {suffix}，然后选择默认应用。")

    def select_all_shortcut(self, _event):
        self.select_visible(True)
        return "break"

    def select_visible(self, checked):
        for entry in self.results:
            self.check_path(entry.path, checked)
        for item in self.filtered_ids:
            self.paint_check(item, checked)
        self.update_tray()

    def set_checks(self, items, checked):
        for item in items:
            path = self.entry_by_id[item].path
            self.check_path(path, checked)
            self.paint_check(item, checked)
        self.update_tray()

    def check_path(self, path, checked):
        if checked:
            self.checked[path] = None
        else:
            self.checked.pop(path, None)

    def paint_check(self, item, checked):
        entry = self.entry_by_id[item]
        self.files.item(item, image=self.icons.row(entry.suffix, entry.category, checked),
                        tags=self.row_tags(self.files.index(item), checked))

    def row_tags(self, index, checked):
        if checked:
            return ("checked",)
        if self.sort_column == "folder":
            position = self.page * PAGE_SIZE + index
            if not index or self.results[position].path.parent != self.results[position - 1].path.parent:
                return ("folder_start",)
        return ("stripe",) if index % 2 else ()

    def update_tray(self):
        self.tray.delete(0, "end")
        self.tray.insert("end", *(path.name for path in self.checked))
        self.tray_title.configure(text=f"已勾选 · {len(self.checked):,}")
        self.clear_button.configure(state="normal" if self.checked else "disabled")
        self.category_button.configure(state="normal" if self.checked else "disabled")
        self.update_remove_button()
        if self.checked:
            self.tray_hint.place_forget()
        else:
            self.tray_hint.place(relx=0.5, rely=0.4, anchor="center")
        self.zip_button.configure(state="normal" if self.checked and not self.zipping else "disabled")

    def update_remove_button(self, _event=None):
        self.remove_button.configure(state="normal" if self.tray.curselection() else "disabled")

    def remove_from_tray(self, _event=None):
        selection = self.tray.curselection()
        if selection:
            path = list(self.checked)[selection[0]]
            self.checked.pop(path)
            for item, entry in self.entry_by_id.items():
                if entry.path == path:
                    self.paint_check(item, False)
                    break
            self.update_tray()
        return "break"

    def clear_checks(self):
        self.checked.clear()
        for item in self.filtered_ids:
            self.paint_check(item, False)
        self.update_tray()

    def save_zip(self):
        if not self.checked or self.zipping:
            return
        choice = filedialog.asksaveasfilename(
            parent=self.root, title="保存 ZIP", filetypes=[("ZIP 压缩包", "*.zip")],
            defaultextension=".zip", initialfile=f"文件打包-{datetime.now():%Y%m%d-%H%M%S}.zip",
            confirmoverwrite=True,
        )
        if not choice:
            return
        if Path(choice).suffix.lower() != ".zip":
            messagebox.showerror("请使用 .zip 扩展名", "请重新选择 ZIP 文件的保存位置。", parent=self.root)
            return
        paths = list(self.checked)
        destination = Path(choice)
        self.zipping = True
        self.update_tray()
        self.status.configure(text=f"正在打包 {len(paths)} 个文件…")

        def done(_result, error):
            self.zipping = False
            self.update_tray()
            if error is not None:
                self.status.configure(text="打包失败")
                messagebox.showerror("打包失败", str(error), parent=self.root)
                return
            self.last_zip = destination
            self.status.configure(text=f"已打包 {len(paths)} 个文件 · {destination}")

        self.run_in_background(lambda: make_zip(paths, destination), done)


if __name__ == "__main__":
    enable_sharp_scaling()
    root = tk.Tk()
    picker = FilePicker(root)

    def close_window():
        if picker.zipping:
            messagebox.showinfo("正在打包", "请等待 ZIP 保存完成后再关闭。", parent=root)
        elif picker.import_busy:
            messagebox.showinfo("正在处理文件", "请等待文件复制或移动完成后再关闭。", parent=root)
        else:
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close_window)
    root.mainloop()
