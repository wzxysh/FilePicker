import stat
from pathlib import Path
from threading import Lock

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from file_index import EXTENSIONS, SKIP_ATTRIBUTES, file_entry, in_scope, is_blocked, scan


class FileChanges(FileSystemEventHandler):
    def __init__(self, folders, excluded, extensions, direct=()):
        self.folders = folders
        self.excluded = excluded
        self.extra_extensions = extensions
        self.extensions = set(EXTENSIONS) | extensions
        self.direct = frozenset(direct)
        self.lock = Lock()
        self.pending = {}
        self.observers = []
        self.failed = []
        watched = []
        for root in sorted(folders, key=lambda path: len(path.parts)):
            if not in_scope(root, folders, excluded) or any(root.is_relative_to(path) for path in watched):
                continue
            observer = Observer()
            observer.schedule(self, str(root), recursive=True)
            try:
                observer.start()
                watched.append(root)
                self.observers.append(observer)
            except OSError:
                observer.stop()
                self.failed.append(root)
        for parent in {path.parent for path in self.direct}:
            if any(parent.is_relative_to(path) for path in watched):
                continue
            observer = Observer()
            observer.schedule(self, str(parent), recursive=False)
            try:
                observer.start()
                self.observers.append(observer)
            except OSError:
                observer.stop()
                self.failed.append(parent)

    def on_any_event(self, event):
        kind = event.event_type
        if (kind == "modified" and event.is_directory) or kind not in {"modified", "created", "deleted", "moved"}:
            return
        paths = (event.src_path,)
        if kind == "moved":
            paths = (event.dest_path,) if Path(event.src_path) == Path(event.dest_path) else (*paths, event.dest_path)
        with self.lock:
            for value in paths:
                if not value:
                    continue
                path = Path(value)
                if path in self.direct:
                    self.pending.setdefault(path, False)
                    continue
                if path.name.startswith((".", "~$")) and path not in self.folders:
                    continue
                if is_blocked(path) or not in_scope(path, self.folders, self.excluded):
                    continue
                possible_folder = event.is_directory or kind in {"deleted", "moved"}
                if possible_folder or path.suffix.casefold() in self.extensions:
                    self.pending[path] = possible_folder or self.pending.get(path, False)

    def drain(self):
        with self.lock:
            pending = self.pending
            self.pending = {}
        return pending

    def request_directories(self, directories):
        with self.lock:
            self.pending.update(dict.fromkeys(directories, True))

    def request_files(self, files):
        with self.lock:
            for path in files:
                possible_folder = self.pending.pop(path, False)
                self.pending[path] = possible_folder

    def close(self):
        for observer in self.observers:
            observer.stop()


def reconcile(changes, indexed_dirs, folders, excluded, extensions, direct=()):
    files = {}
    rescanned = set()
    removed = set()
    directories = set()
    roots = set(folders)
    for path, possible_folder in sorted(changes.items(), key=lambda pair: len(pair[0].parts)):
        if path in direct:
            files[path] = file_entry(path, extensions, explicit=True)
            continue
        if not in_scope(path, folders, excluded) or any(path.is_relative_to(parent) for parent in rescanned | removed):
            continue
        if possible_folder and (path in indexed_dirs or path.parent in indexed_dirs or path in roots):
            try:
                details = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                if path in indexed_dirs:
                    removed.add(path)
            except OSError:
                continue
            else:
                if stat.S_ISDIR(details.st_mode):
                    if not details.st_file_attributes & (SKIP_ATTRIBUTES | stat.FILE_ATTRIBUTE_REPARSE_POINT):
                        entries, _ = scan([path], extensions, excluded=excluded,
                                          indexed_dirs=directories, explicit_roots=roots)
                        rescanned.add(path)
                        files.update((entry.path, entry) for entry in entries)
                    continue
        if path.parent in indexed_dirs:
            files[path] = file_entry(path, extensions)
    for path in direct:
        if path not in files and any(path.is_relative_to(folder) for folder in rescanned | removed):
            files[path] = file_entry(path, extensions, explicit=True)
    return files, rescanned | removed, directories
