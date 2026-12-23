import os
import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from file_index import CATEGORIES, PROGRAM_SUFFIXES, SCREENSHOTS, CategoryRule, is_blocked


class CategoryDialog:
    def __init__(self, root, rules, checked, excluded, save_rules, with_checked):
        self.rules = rules
        self.checked = tuple(checked)
        self.excluded = excluded
        self.save_rules = save_rules
        self.selected = None
        self.planned = None
        self.members = []
        self.dialog = tk.Toplevel(root)
        self.dialog.title("管理自定义分类")
        self.dialog.transient(root)
        self.dialog.grab_set()
        panel = ttk.Frame(self.dialog, padding=16)
        panel.pack(fill="both", expand=True)

        left = ttk.Frame(panel)
        left.pack(side="left", fill="y", padx=(0, 14))
        self.choices = ttk.Treeview(left, columns=("type",), show=("tree", "headings"), height=10, selectmode="browse")
        self.choices.heading("#0", text="分类名称", anchor="w")
        self.choices.heading("type", text="类型", anchor="w")
        self.choices.column("#0", width=130)
        self.choices.column("type", width=100, stretch=False)
        self.choices.pack(fill="y", expand=True)
        self.choices.bind("<<TreeviewSelect>>", self.select_category)
        ttk.Button(left, text="新建分类", command=self.new_category).pack(fill="x", pady=(8, 2))
        ttk.Button(left, text="删除选中的分类", command=self.remove_category).pack(fill="x")

        editor = ttk.Frame(panel)
        editor.pack(side="left", fill="both", expand=True)
        self.name = self.field(editor, "分类名称")
        self.tabs = ttk.Notebook(editor)
        self.tabs.pack(fill="both", expand=True, pady=(8, 0))
        self.collection_tab = ttk.Frame(self.tabs, padding=10)
        self.directory_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.collection_tab, text="文件集合")
        self.tabs.add(self.directory_tab, text="文件夹分类")
        self.build_collection()
        self.build_directory()
        ttk.Button(editor, text="保存分类", style="Accent.TButton", command=self.save).pack(anchor="e", pady=(10, 0))
        self.redraw()
        if with_checked:
            self.add_checked()

    def field(self, parent, label):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=label, width=14).pack(side="left")
        value = tk.StringVar()
        ttk.Entry(row, textvariable=value).pack(side="left", fill="x", expand=True)
        return value

    def build_collection(self):
        tab = self.collection_tab
        ttk.Label(tab, text="把不同目录中的文件收在一起，也可以按规则自动加入。").pack(anchor="w")
        self.member_list = tk.Listbox(tab, height=6, width=48, selectmode="extended", exportselection=False)
        self.member_list.pack(fill="both", expand=True, pady=(8, 4))
        scroll = ttk.Scrollbar(tab, orient="horizontal", command=self.member_list.xview)
        scroll.pack(fill="x")
        self.member_list.configure(xscrollcommand=scroll.set)
        buttons = ttk.Frame(tab)
        buttons.pack(fill="x")
        ttk.Button(buttons, text=f"加入当前勾选（{len(self.checked)}）", command=self.add_checked,
                   state="normal" if self.checked else "disabled").pack(side="left")
        ttk.Button(buttons, text="移除选中成员", command=self.remove_members).pack(side="left")
        self.extensions = self.field(tab, "扩展名")
        self.keyword = self.field(tab, "关键词")

    def build_directory(self):
        tab = self.directory_tab
        ttk.Label(tab, text="自动显示这个文件夹及其子文件夹里的文件。").pack(anchor="w")
        self.directory = tk.StringVar()
        ttk.Entry(tab, textvariable=self.directory, state="readonly").pack(fill="x", pady=(10, 6))
        actions = ttk.Frame(tab)
        actions.pack(fill="x")
        ttk.Button(actions, text="选择现有文件夹", command=self.choose_directory).pack(side="left")
        ttk.Button(actions, text="新建文件夹", command=self.plan_directory).pack(side="left")
        self.directory_note = ttk.Label(tab, wraplength=420)
        self.directory_note.pack(anchor="w", pady=6)

    def redraw(self):
        self.choices.delete(*self.choices.get_children())
        for index, rule in enumerate(self.rules):
            kind = "文件夹分类" if rule.directory else "文件集合"
            self.choices.insert("", "end", iid=str(index), text=rule.name, values=(kind,))

    def redraw_members(self):
        self.member_list.delete(0, "end")
        self.member_list.insert("end", *(str(path) for path in self.members))

    def add_checked(self):
        self.members = list(dict.fromkeys([*self.members, *self.checked]))
        self.redraw_members()

    def remove_members(self):
        for index in reversed(self.member_list.curselection()):
            self.members.pop(index)
        self.redraw_members()

    def select_category(self, _event):
        selection = self.choices.selection()
        if not selection:
            return
        self.selected = int(selection[0])
        self.populate(self.rules[self.selected])

    def new_category(self):
        self.choices.selection_remove(*self.choices.selection())
        self.selected = None
        self.populate(CategoryRule(""))

    def populate(self, rule):
        self.name.set(rule.name)
        self.members = sorted(rule.members)
        self.redraw_members()
        self.extensions.set(" ".join(rule.extensions))
        self.keyword.set(rule.keyword)
        self.directory.set(str(rule.directory) if rule.directory else "")
        self.planned = None
        self.directory_note.configure(text="")
        self.tabs.select(self.directory_tab if rule.directory else self.collection_tab)

    def valid_directory(self, path):
        if is_blocked(path) or any(path.is_relative_to(folder) for folder in self.excluded):
            messagebox.showinfo("请选择可扫描的文件夹", "这个位置属于系统目录或已设置为排除目录。", parent=self.dialog)
            return False
        return True

    def choose_directory(self):
        answer = filedialog.askdirectory(parent=self.dialog, mustexist=True)
        if answer:
            path = self.resolve_directory(answer)
            if path is not None:
                self.set_directory(path, create=False)

    def plan_directory(self):
        parent = filedialog.askdirectory(parent=self.dialog, mustexist=True, title="选择新文件夹的上级目录")
        if not parent:
            return
        name = simpledialog.askstring("新建文件夹", "输入文件夹名称", initialvalue=self.name.get(), parent=self.dialog)
        if name is None:
            return
        name = name.strip()
        if not name or os.path.isreserved(name) or any(char in name for char in "/\\"):
            messagebox.showinfo("检查文件夹名称", "请输入合法的单个文件夹名称。", parent=self.dialog)
            return
        path = self.resolve_directory(parent)
        if path is not None:
            self.set_directory(path / name, create=True)

    def resolve_directory(self, raw_path):
        try:
            return Path(raw_path).resolve(strict=True)
        except OSError as error:
            messagebox.showerror("无法访问文件夹", str(error), parent=self.dialog)
            return None

    def set_directory(self, path, create):
        if not self.valid_directory(path):
            return
        if create and path.exists():
            messagebox.showinfo("文件夹已存在", "可以用「选择现有文件夹」绑定这个目录。", parent=self.dialog)
            return
        self.planned = path if create else None
        self.directory.set(str(path))
        self.directory_note.configure(text="保存分类时创建这个文件夹。" if create else "")
        if not self.name.get().strip():
            self.name.set(path.name or path.drive)

    def save(self):
        name = self.name.get().strip()
        used = ["全部文件", *CATEGORIES, SCREENSHOTS,
                *(rule.name for index, rule in enumerate(self.rules) if index != self.selected)]
        if not name or name.casefold() in {label.casefold() for label in used}:
            messagebox.showinfo("检查分类名称", "请输入一个未使用的分类名称。", parent=self.dialog)
            return
        directory_mode = self.tabs.select() == str(self.directory_tab)
        if directory_mode:
            if not self.directory.get():
                messagebox.showinfo("选择分类目录", "请选择一个现有文件夹，或新建文件夹。", parent=self.dialog)
                return
            path = Path(self.directory.get())
            if not self.valid_directory(path):
                return
            if self.planned is None and not path.is_dir():
                messagebox.showinfo("文件夹不可用", "请选择一个可访问的文件夹。", parent=self.dialog)
                return
            rule = CategoryRule(name, directory=path)
        else:
            extensions = tuple(dict.fromkeys(
                "." + token.lstrip(".").casefold()
                for token in re.split(r"[\s,，;；]+", self.extensions.get().strip()) if token
            ))
            if any(not re.fullmatch(r"\.[a-z0-9]+", suffix) or suffix in PROGRAM_SUFFIXES for suffix in extensions):
                messagebox.showinfo("检查扩展名", "可以输入 pdf docx 等扩展名，用空格隔开。", parent=self.dialog)
                return
            rule = CategoryRule(name, extensions, self.keyword.get().strip().casefold(), frozenset(self.members))
        edited = self.rules.copy()
        if self.selected is None:
            edited.append(rule)
        else:
            edited[self.selected] = rule
        created = None
        try:
            if directory_mode and self.planned is not None:
                self.planned.mkdir()
                created = self.planned
            self.save_rules(edited, name)
        except OSError as error:
            if created:
                try:
                    created.rmdir()
                except OSError:
                    pass
            messagebox.showerror("无法保存分类", str(error), parent=self.dialog)
            return
        self.dialog.destroy()

    def remove_category(self):
        if self.selected is None:
            return
        if not messagebox.askyesno("删除分类", "删除这条分类设置？文件会留在原来的位置。", parent=self.dialog):
            return
        edited = self.rules.copy()
        edited.pop(self.selected)
        try:
            self.save_rules(edited, None)
        except OSError as error:
            messagebox.showerror("无法保存分类", str(error), parent=self.dialog)
            return
        self.dialog.destroy()
