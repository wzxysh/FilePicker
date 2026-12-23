import errno
import os
import shutil
import tempfile
import tkinter as tk
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from tkinter import ttk


@dataclass
class TransferResult:
    files: list = field(default_factory=list)
    moved: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    already_there: int = 0


def available_names(source, directory):
    yield directory / source.name
    for number in count(2):
        yield directory / f"{source.stem} ({number}){source.suffix}"


def copy_without_overwriting(source, directory):
    with tempfile.NamedTemporaryFile(dir=directory, prefix="~$FilePicker-", suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        try:
            with output, source.open("rb") as original:
                shutil.copyfileobj(original, output)
            shutil.copystat(source, temporary)
            for target in available_names(source, directory):
                if os.path.lexists(target):
                    continue
                try:
                    temporary.rename(target)
                    return target
                except FileExistsError:
                    continue
                except PermissionError:
                    if not os.path.lexists(target):
                        raise
        finally:
            temporary.unlink(missing_ok=True)


def transfer_files(paths, directory, move):
    result = TransferResult()
    for source in paths:
        try:
            if not source.is_file():
                raise FileNotFoundError("文件已移动、删除或不可访问")
            if move and source.parent == directory:
                result.already_there += 1
                result.files.append(source)
                continue
            if move:
                for target in available_names(source, directory):
                    if os.path.lexists(target):
                        continue
                    try:
                        source.rename(target)
                        result.files.append(target)
                        result.moved[source] = target
                        break
                    except FileExistsError:
                        continue
                    except PermissionError:
                        if os.path.lexists(target):
                            continue
                        raise
                    except OSError as error:
                        if error.errno != errno.EXDEV:
                            raise
                        before = source.stat()
                        target = copy_without_overwriting(source, directory)
                        result.files.append(target)
                        try:
                            after = source.stat()
                            if not os.path.samestat(before, after) or (
                                before.st_size, before.st_mtime_ns
                            ) != (after.st_size, after.st_mtime_ns):
                                raise OSError("源文件在复制期间发生了变化")
                            source.unlink()
                            result.moved[source] = target
                        except OSError as remove_error:
                            result.issues.append(f"{source.name}：已复制，原文件仍保留（{remove_error}）")
                        break
            else:
                result.files.append(copy_without_overwriting(source, directory))
        except OSError as error:
            result.issues.append(f"{source.name}：{error}")
    return result


class DropImportDialog:
    def __init__(self, root, files, rules, current, apply, create):
        self.files = files
        self.rules = rules
        self.apply = apply
        self.dialog = tk.Toplevel(root)
        self.dialog.title("将拖入文件添加到分类")
        self.dialog.transient(root)
        self.dialog.grab_set()
        panel = ttk.Frame(self.dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=f"已拖入 {len(files):,} 个文件").pack(anchor="w")
        names = tk.Listbox(panel, width=56, height=min(6, len(files)), exportselection=False)
        names.insert("end", *(path.name for path in files))
        names.pack(fill="x", pady=(7, 12))
        targets = [f"{rule.name}  ·  {'文件夹分类' if rule.directory else '文件集合'}" for rule in rules]
        self.target = ttk.Combobox(panel, state="readonly", values=targets)
        self.target.pack(fill="x")
        self.target.bind("<<ComboboxSelected>>", self.update_target)
        ttk.Button(panel, text="新建分类…", command=lambda: self.create(create)).pack(anchor="w", pady=(4, 2))
        self.detail = ttk.Label(panel, wraplength=470)
        self.detail.pack(anchor="w", pady=(5, 8))
        actions = ttk.Frame(panel)
        actions.pack(fill="x")
        ttk.Button(actions, text="取消", command=self.dialog.destroy).pack(side="left")
        self.move = ttk.Button(actions, text="移动到文件夹", command=lambda: self.finish(True))
        self.move.pack(side="right")
        self.commit = ttk.Button(actions, style="Accent.TButton", command=lambda: self.finish(False))
        self.commit.pack(side="right", padx=6)
        index = next((index for index, rule in enumerate(rules) if rule.name == current), -1)
        if index >= 0:
            self.target.current(index)
        self.update_target()

    def update_target(self, _event=None):
        index = self.target.current()
        if index < 0:
            self.detail.configure(text="请选择分类。" if self.rules else "请先新建一个分类。")
            self.commit.configure(text="添加文件", state="disabled")
            self.move.configure(state="disabled")
            return
        rule = self.rules[index]
        if rule.directory:
            self.detail.configure(text=f"目标文件夹：{rule.directory}")
            self.commit.configure(text="复制到文件夹", state="normal")
            self.move.configure(state="normal")
        else:
            self.detail.configure(text="文件留在原来的位置。")
            self.commit.configure(text="加入文件集合", state="normal")
            self.move.configure(state="disabled")

    def create(self, callback):
        self.dialog.destroy()
        callback()

    def finish(self, move):
        index = self.target.current()
        if index >= 0 and self.apply(self.files, self.rules[index], move, self.dialog):
            self.dialog.destroy()
