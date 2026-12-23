import json
import os
import stat
import tempfile
import winreg
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


CATEGORIES = {
    "Word": ".doc .docx .docm .wps .rtf .odt",
    "TXT": ".txt .md .log",
    "PDF": ".pdf",
    "Excel": ".xls .xlsx .xlsm .csv .et .ods",
    "PPT": ".ppt .pptx .pptm .dps .odp",
    "ZIP": ".zip",
    "RAR": ".rar",
    "其他压缩包": ".7z .tar .gz .bz2 .xz",
    "图片": ".png .jpg .jpeg .webp .gif .bmp .tif .tiff .heic .svg",
    "音频与视频": ".mp3 .wav .m4a .flac .aac .ogg .mp4 .mov .avi .mkv .wmv .webm",
}
EXTENSIONS = {
    extension: category
    for category, extensions in CATEGORIES.items()
    for extension in extensions.split()
}
SCREENSHOTS = "屏幕截图"
BLOCKED_DIRS = {
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information",
}
SKIP_ATTRIBUTES = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
SOFTWARE_DIRS = {
    "node_modules", "site-packages", "dist-packages", "__pycache__", "venv",
    "steamapps", "epic games", "windowsapps", "wps office", "microsoft office",
    "microsoft visual studio", "jetbrains", "adobe", "nvidia corporation",
    "$windows.~bt", "$winreagent", "recovery", "msocache", "package cache",
}
PROGRAM_SUFFIXES = {".exe", ".dll", ".sys", ".ocx", ".pyd", ".msi", ".lnk", ".com"}
RUNTIME_DIRS = {"bin", "lib", "libs", "runtime", "runtimes", "plugins", "resources"}


@dataclass(frozen=True)
class FileEntry:
    path: Path
    category: str
    modified: float
    size: int | None = None
    search_text: str = field(init=False, repr=False)
    suffix: str = field(init=False, repr=False)
    sort_key: tuple = field(init=False, repr=False)
    screenshot: bool = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "search_text", str(self.path).casefold())
        object.__setattr__(self, "suffix", self.path.suffix.casefold())
        object.__setattr__(self, "sort_key", (-self.modified, self.path.name.casefold(), str(self.path)))
        object.__setattr__(self, "screenshot", self.category == "图片" and is_screenshot(self.path))


@dataclass(frozen=True)
class CategoryRule:
    name: str
    extensions: tuple = ()
    keyword: str = ""
    members: frozenset = field(default_factory=frozenset)
    directory: Path | None = None

    def matches(self, entry):
        if self.directory is not None:
            return entry.path.is_relative_to(self.directory)
        if entry.path in self.members:
            return True
        return bool(self.extensions or self.keyword) and (
            not self.extensions or entry.suffix in self.extensions
        ) and self.keyword in entry.search_text

    @classmethod
    def from_settings(cls, item):
        directory = item.get("directory")
        return cls(item["name"], tuple(item.get("extensions", ())), item.get("keyword", ""),
                   frozenset(Path(member) for member in item.get("members", ())),
                   Path(directory) if directory else None)

    def to_settings(self):
        return {
            "name": self.name,
            "extensions": self.extensions,
            "keyword": self.keyword,
            "members": [str(path) for path in sorted(self.members)],
            "directory": str(self.directory) if self.directory else None,
        }


SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


@lru_cache(maxsize=1)
def screenshot_folder():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHELL_FOLDERS) as key:
            value, _ = winreg.QueryValueEx(key, "{B7BEDE81-DF94-4682-A7D8-57A52620B86F}")
        return Path(os.path.expandvars(value))
    except OSError:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHELL_FOLDERS) as key:
                value, _ = winreg.QueryValueEx(key, "My Pictures")
            return Path(os.path.expandvars(value)) / "Screenshots"
        except OSError:
            return Path.home() / "Pictures" / "Screenshots"


def is_screenshot(path):
    name = path.stem.casefold()
    return (
        name.startswith(("screenshot", "screen shot", "screen capture", "snipaste_", "屏幕截图", "截图", "微信截图", "qq截图"))
        or any(part.casefold() in {"screenshots", "screen shots", "屏幕截图", "截图"} for part in path.parts[:-1])
        or path.is_relative_to(screenshot_folder())
    )


def default_folders():
    folders = []
    for folder, value in [
        ("Desktop", "Desktop"),
        ("Documents", "Personal"),
        ("Downloads", "{374DE290-123F-4565-9164-39C4925E467B}"),
    ]:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHELL_FOLDERS) as key:
                value, _ = winreg.QueryValueEx(key, value)
            path = Path(os.path.expandvars(value))
        except OSError:
            path = Path.home() / folder
        if path.is_dir() and path not in folders:
            folders.append(path)
    pictures = screenshot_folder()
    if not pictures.is_dir():
        pictures = pictures.parent
    if pictures.is_dir() and not any(pictures.is_relative_to(folder) for folder in folders):
        folders.append(pictures)
    return folders


def is_blocked(path):
    return any(part.casefold() in BLOCKED_DIRS for part in path.parts)


def is_software_folder(children):
    names = {child.name.casefold() for child in children}
    if any(name.startswith(("unins", "uninst")) and name.endswith(".exe") for name in names):
        return True
    if "python.exe" in names and {"dlls", "lib"} <= names:
        return True
    has_executable = any(name.endswith(".exe") for name in names)
    has_runtime = bool(names & RUNTIME_DIRS) or sum(name.endswith(".dll") for name in names) >= 2
    return has_executable and has_runtime


def entry_sort_key(entry):
    return entry.sort_key


def in_scope(path, folders, excluded):
    return any(path.is_relative_to(folder) for folder in folders) and not any(
        path.is_relative_to(folder) for folder in excluded
    )


def file_entry(path, extra_extensions, explicit=False):
    category = EXTENSIONS.get(path.suffix.casefold())
    if not category and (explicit or path.suffix.casefold() in extra_extensions):
        category = "其他文件"
    if not category or (not explicit and path.name.startswith((".", "~$"))):
        return None
    try:
        details = path.stat(follow_symlinks=False)
        if stat.S_ISREG(details.st_mode) and not details.st_file_attributes & SKIP_ATTRIBUTES:
            return FileEntry(path, category, details.st_mtime, details.st_size)
    except OSError:
        pass
    return None


def scan(folders, extra_extensions=(), on_progress=None, cancelled=lambda: False, *,
         excluded=(), indexed_dirs=None, explicit_roots=None):
    entries = []
    seen_dirs = set()
    pending = sorted(folders, key=lambda path: len(path.parts))
    roots = set(folders if explicit_roots is None else explicit_roots)
    excluded = set(excluded)
    extensions = dict.fromkeys(set(extra_extensions) - PROGRAM_SUFFIXES, "其他文件") | EXTENSIONS
    skipped = 0
    while pending:
        if cancelled():
            return [], skipped
        folder = pending.pop()
        if folder in seen_dirs or is_blocked(folder) or any(folder.is_relative_to(path) for path in excluded):
            continue
        if folder not in roots and folder.name.casefold() in SOFTWARE_DIRS:
            continue
        seen_dirs.add(folder)
        try:
            with os.scandir(folder) as iterator:
                children = list(iterator)
            if folder not in roots and is_software_folder(children):
                continue
            if indexed_dirs is not None:
                indexed_dirs.add(folder)
            for child in children:
                try:
                    if child.name.startswith((".", "~$")):
                        continue
                    if child.is_dir(follow_symlinks=False):
                        if child.name.casefold() in BLOCKED_DIRS | SOFTWARE_DIRS:
                            continue
                        details = child.stat(follow_symlinks=False)
                        if not details.st_file_attributes & (SKIP_ATTRIBUTES | stat.FILE_ATTRIBUTE_REPARSE_POINT):
                            pending.append(Path(child.path))
                        continue
                    category = extensions.get(os.path.splitext(child.name)[1].casefold())
                    if not category or child.is_symlink():
                        continue
                    details = child.stat(follow_symlinks=False)
                    attributes = details.st_file_attributes
                    if not attributes & SKIP_ATTRIBUTES and stat.S_ISREG(details.st_mode):
                        entries.append(FileEntry(Path(child.path), category, details.st_mtime, details.st_size))
                except OSError:
                    skipped += 1
        except OSError:
            skipped += 1
        if on_progress is not None and len(seen_dirs) % 250 == 0:
            on_progress(len(seen_dirs), entries)
    entries.sort(key=entry_sort_key)
    return entries, skipped


def read_index(cache, folders, extra_extensions, excluded=()):
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if (data["version"] == 1 and data["folders"] == list(map(str, folders))
                and data["extra"] == sorted(extra_extensions) and data.get("excluded", []) == list(map(str, excluded))):
            return [FileEntry(Path(path), *metadata) for path, *metadata in data["entries"]]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return []


def save_index(cache, folders, extra_extensions, entries, excluded=()):
    cache.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "folders": list(map(str, folders)),
        "extra": sorted(extra_extensions),
        "excluded": list(map(str, excluded)),
        "entries": [(str(entry.path), entry.category, entry.modified, entry.size) for entry in entries],
    }
    with tempfile.NamedTemporaryFile(dir=cache.parent, mode="w", encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        try:
            with output:
                json.dump(data, output, ensure_ascii=False, separators=(",", ":"))
            os.replace(temporary, cache)
        finally:
            temporary.unlink(missing_ok=True)


def make_zip(paths, destination):
    paths = [path.resolve(strict=True) for path in paths]
    destination = destination.resolve()
    if destination in paths or (
        destination.exists() and any(destination.samefile(path) for path in paths)
    ):
        raise ValueError("ZIP 的保存位置和勾选文件冲突，请换一个文件名。")

    original_names = {path.name.casefold() for path in paths}
    used_names = set()
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
            for path in paths:
                name = path.name
                counter = 2
                while name.casefold() in used_names or (
                    name != path.name and name.casefold() in original_names
                ):
                    name = f"{path.stem} ({counter}){path.suffix}"
                    counter += 1
                archive.write(path, name)
                used_names.add(name.casefold())
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
