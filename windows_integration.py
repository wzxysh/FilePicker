import ctypes as ct
from ctypes import wintypes as win
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from struct import pack
from uuid import UUID


HRESULT = ct.c_long
PVOID = ct.c_void_p
GUID = ct.c_ubyte * 16
IID_IUNKNOWN = UUID("00000000-0000-0000-c000-000000000046").bytes_le
IID_IDROPSOURCE = UUID("00000121-0000-0000-c000-000000000046").bytes_le
IID_IDROPTARGET = UUID("00000122-0000-0000-c000-000000000046").bytes_le
IID_IDATAOBJECT = GUID.from_buffer_copy(UUID("0000010e-0000-0000-c000-000000000046").bytes_le)

S_OK = 0
E_NOINTERFACE = -2147467262
DRAGDROP_S_DROP = 0x00040100
DRAGDROP_S_CANCEL = 0x00040101
DRAGDROP_S_USEDEFAULTCURSORS = 0x00040102
DROPEFFECT_COPY = 1
MK_LBUTTON = 1
WM_LBUTTONUP = 0x0202
CF_HDROP = 15
DVASPECT_CONTENT = 1
TYMED_HGLOBAL = 1
GMEM_MOVEABLE = 2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
SPI_GETWORKAREA = 0x0030
KF_FLAG_DONT_VERIFY = 0x4000
LCMAP_SORTKEY = 0x400
NORM_IGNORECASE = 1
OAIF_EXEC = 4
OPEN_WITH_CANCELED = {0x800704C7, 0x80004004}

ole = ct.windll.ole32
shell = ct.windll.shell32
user = ct.windll.user32
kernel = ct.windll.kernel32
kernel.LCMapStringEx.argtypes = [
    win.LPCWSTR, win.DWORD, win.LPCWSTR, ct.c_int, PVOID, ct.c_int, PVOID, PVOID, win.LPARAM,
]
kernel.LCMapStringEx.restype = ct.c_int

ole.OleInitialize.argtypes = [PVOID]
ole.OleInitialize.restype = HRESULT
ole.OleUninitialize.argtypes = []
ole.OleUninitialize.restype = None
ole.CoTaskMemFree.argtypes = [PVOID]
ole.CoTaskMemFree.restype = None
ole.DoDragDrop.argtypes = [PVOID, PVOID, win.DWORD, ct.POINTER(win.DWORD)]
ole.DoDragDrop.restype = HRESULT
ole.RegisterDragDrop.argtypes = [win.HWND, PVOID]
ole.RegisterDragDrop.restype = HRESULT
ole.RevokeDragDrop.argtypes = [win.HWND]
ole.RevokeDragDrop.restype = HRESULT
shell.DragQueryFileW.argtypes = [PVOID, win.UINT, win.LPWSTR, win.UINT]
shell.DragQueryFileW.restype = win.UINT
shell.SHGetKnownFolderPath.argtypes = [ct.POINTER(GUID), win.DWORD, win.HANDLE, ct.POINTER(PVOID)]
shell.SHGetKnownFolderPath.restype = HRESULT
user.ReleaseCapture.argtypes = []
user.ReleaseCapture.restype = win.BOOL
shell.SHCreateDataObject.argtypes = [PVOID, win.UINT, ct.POINTER(PVOID), PVOID, ct.POINTER(GUID), ct.POINTER(PVOID)]
shell.SHCreateDataObject.restype = HRESULT
kernel.GlobalAlloc.argtypes = [win.UINT, ct.c_size_t]
kernel.GlobalAlloc.restype = PVOID
kernel.GlobalLock.argtypes = [PVOID]
kernel.GlobalLock.restype = PVOID
kernel.GlobalUnlock.argtypes = [PVOID]
kernel.GlobalUnlock.restype = win.BOOL
kernel.GlobalFree.argtypes = [PVOID]
kernel.GlobalFree.restype = PVOID


class FormatEtc(ct.Structure):
    _fields_ = [
        ("format", win.WORD),
        ("target", PVOID),
        ("aspect", win.DWORD),
        ("index", win.LONG),
        ("medium", win.DWORD),
    ]


class StorageMedium(ct.Structure):
    _fields_ = [("type", win.DWORD), ("handle", PVOID), ("owner", PVOID)]


class OpenAsInfo(ct.Structure):
    _fields_ = [("file", win.LPCWSTR), ("file_type", win.LPCWSTR), ("flags", win.DWORD)]


ole.ReleaseStgMedium.argtypes = [ct.POINTER(StorageMedium)]
ole.ReleaseStgMedium.restype = None
shell.SHOpenWithDialog.argtypes = [win.HWND, ct.POINTER(OpenAsInfo)]
shell.SHOpenWithDialog.restype = HRESULT


def enable_sharp_scaling():
    set_context = getattr(user, "SetProcessDpiAwarenessContext", None)
    if set_context:
        set_context.argtypes = [PVOID]
        set_context.restype = win.BOOL
        if set_context(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    user.SetProcessDPIAware()


def primary_work_area():
    user.SystemParametersInfoW.argtypes = [win.UINT, win.UINT, ct.POINTER(win.RECT), win.UINT]
    user.SystemParametersInfoW.restype = win.BOOL
    bounds = win.RECT()
    if user.SystemParametersInfoW(SPI_GETWORKAREA, 0, ct.byref(bounds), 0):
        return bounds.left, bounds.top, bounds.right - bounds.left, bounds.bottom - bounds.top
    return None


def known_folder_path(folder_id):
    identifier = GUID.from_buffer_copy(UUID(folder_id).bytes_le)
    address = PVOID()
    try:
        result = shell.SHGetKnownFolderPath(ct.byref(identifier), KF_FLAG_DONT_VERIFY, None, ct.byref(address))
        if result >= 0 and address:
            return Path(ct.wstring_at(address.value))
        return None
    finally:
        if address:
            ole.CoTaskMemFree(address)


@lru_cache(maxsize=262144)
def filename_sort_key(name):
    # The default zh-CN collation orders Chinese characters by pinyin.
    flags = LCMAP_SORTKEY | NORM_IGNORECASE
    buffer = ct.create_string_buffer(max(64, 12 * len(name)))
    length = kernel.LCMapStringEx("zh-CN", flags, name, -1, buffer, len(buffer), None, None, 0)
    return buffer.raw[:length] if length else name.casefold().encode("utf-8")


def release_widget_capture(window, x, y):
    # OLE consumes the real release, so end Tk's implicit widget grab before the handoff.
    user.SendMessageW.argtypes = [win.HWND, win.UINT, win.WPARAM, win.LPARAM]
    user.SendMessageW.restype = ct.c_ssize_t
    coordinates = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
    user.SendMessageW(window, WM_LBUTTONUP, 0, coordinates)


def release_pointer_capture():
    user.ReleaseCapture()


def check_result(result, operation):
    if result < 0:
        raise OSError(f"{operation}（Windows 错误 0x{result & 0xFFFFFFFF:08X}）")


def open_with_dialog(window, path):
    check_result(ole.OleInitialize(None), "无法启动打开方式")
    try:
        info = OpenAsInfo(str(path), None, OAIF_EXEC)
        result = shell.SHOpenWithDialog(window, ct.byref(info))
        if (result & 0xFFFFFFFF) not in OPEN_WITH_CANCELED:
            check_result(result, "无法选择打开方式")
    finally:
        ole.OleUninitialize()


def com_method(pointer, slot, return_type, *arguments):
    vtable = ct.cast(pointer, ct.POINTER(ct.POINTER(PVOID))).contents
    return ct.WINFUNCTYPE(return_type, PVOID, *arguments)(vtable[slot])


@contextmanager
def file_data_object(paths):
    check_result(ole.OleInitialize(None), "无法启动文件拖放")
    data = PVOID()
    memory = None
    try:
        for path in paths:
            if not path.is_file():
                raise FileNotFoundError(f"找不到文件：{path.name}")
        check_result(shell.SHCreateDataObject(None, 0, None, None, ct.byref(IID_IDATAOBJECT),
                                             ct.byref(data)), "无法创建文件拖放数据")
        # CF_HDROP is a DROPFILES header followed by a double-null-terminated UTF-16 path list.
        header = pack("<IiiII", 20, 0, 0, 0, 1)
        payload = header + ("\0".join(str(path) for path in paths) + "\0\0").encode("utf-16-le")
        memory = kernel.GlobalAlloc(GMEM_MOVEABLE, len(payload))
        if not memory:
            raise OSError("无法分配拖放数据。")
        address = kernel.GlobalLock(memory)
        if not address:
            raise OSError("无法写入拖放数据。")
        try:
            ct.memmove(address, payload, len(payload))
        finally:
            kernel.GlobalUnlock(memory)
        format_etc = FormatEtc(CF_HDROP, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
        medium = StorageMedium(TYMED_HGLOBAL, memory, None)
        set_data = com_method(data, 7, HRESULT, ct.POINTER(FormatEtc), ct.POINTER(StorageMedium), win.BOOL)
        check_result(set_data(data, ct.byref(format_etc), ct.byref(medium), True), "无法写入文件路径")
        memory = None  # IDataObject owns the memory after SetData succeeds.
        yield data
    finally:
        if memory:
            kernel.GlobalFree(memory)
        if data:
            com_method(data, 2, win.ULONG)(data)
        ole.OleUninitialize()


class DragInterface:
    def __init__(self, iid, methods):
        self.iid = iid
        self.references = 1
        self.callbacks = (
            ct.WINFUNCTYPE(HRESULT, PVOID, PVOID, ct.POINTER(PVOID))(self.query_interface),
            ct.WINFUNCTYPE(win.ULONG, PVOID)(self.add_ref),
            ct.WINFUNCTYPE(win.ULONG, PVOID)(self.release),
            *methods,
        )
        self.vtable = (PVOID * len(self.callbacks))(*(ct.cast(callback, PVOID) for callback in self.callbacks))
        self.interface = ct.pointer(ct.cast(self.vtable, PVOID))

    def query_interface(self, this, iid, output):
        if ct.string_at(iid, 16) in (IID_IUNKNOWN, self.iid):
            output[0] = this
            self.add_ref(this)
            return S_OK
        output[0] = None
        return E_NOINTERFACE

    def add_ref(self, _this):
        self.references += 1
        return self.references

    def release(self, _this):
        self.references -= 1
        return self.references


class DropSource(DragInterface):
    def __init__(self):
        super().__init__(IID_IDROPSOURCE, (
            ct.WINFUNCTYPE(HRESULT, PVOID, win.BOOL, win.DWORD)(self.continue_drag),
            ct.WINFUNCTYPE(HRESULT, PVOID, win.DWORD)(self.feedback),
        ))

    def continue_drag(self, _this, escaped, keys):
        if escaped:
            return DRAGDROP_S_CANCEL
        return S_OK if keys & MK_LBUTTON else DRAGDROP_S_DROP

    def feedback(self, _this, _effect):
        return DRAGDROP_S_USEDEFAULTCURSORS


class DropTarget(DragInterface):
    def __init__(self, window, receive):
        self.window = window
        self.receive = receive
        self.accepts = False
        self.format_etc = FormatEtc(CF_HDROP, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
        effect = ct.POINTER(win.DWORD)
        super().__init__(IID_IDROPTARGET, (
            ct.WINFUNCTYPE(HRESULT, PVOID, PVOID, win.DWORD, win.POINT, effect)(self.enter),
            ct.WINFUNCTYPE(HRESULT, PVOID, win.DWORD, win.POINT, effect)(self.over),
            ct.WINFUNCTYPE(HRESULT, PVOID)(self.leave),
            ct.WINFUNCTYPE(HRESULT, PVOID, PVOID, win.DWORD, win.POINT, effect)(self.drop),
        ))
        check_result(ole.OleInitialize(None), "无法启动文件拖入")
        try:
            check_result(ole.RegisterDragDrop(window, self.interface), "无法注册文件拖入")
        except OSError:
            ole.OleUninitialize()
            raise

    def close(self):
        if self.window is not None:
            ole.RevokeDragDrop(self.window)
            self.window = None
            ole.OleUninitialize()

    def enter(self, _this, data, _keys, _point, effect):
        query = com_method(data, 5, HRESULT, ct.POINTER(FormatEtc))
        self.accepts = query(data, ct.byref(self.format_etc)) == S_OK
        return self.over(_this, _keys, _point, effect)

    def over(self, _this, _keys, _point, effect):
        effect[0] = effect[0] & DROPEFFECT_COPY if self.accepts else 0
        return S_OK

    def leave(self, _this):
        self.accepts = False
        return S_OK

    def drop(self, _this, data, _keys, _point, effect):
        offered = effect[0] & DROPEFFECT_COPY
        effect[0] = 0
        self.accepts = False
        if not offered:
            return S_OK
        medium = StorageMedium()
        get_data = com_method(data, 3, HRESULT, ct.POINTER(FormatEtc), ct.POINTER(StorageMedium))
        if get_data(data, ct.byref(self.format_etc), ct.byref(medium)) != S_OK:
            return S_OK
        try:
            paths = []
            for index in range(shell.DragQueryFileW(medium.handle, 0xFFFFFFFF, None, 0)):
                length = shell.DragQueryFileW(medium.handle, index, None, 0)
                value = ct.create_unicode_buffer(length + 1)
                if length and shell.DragQueryFileW(medium.handle, index, value, length + 1):
                    paths.append(Path(value.value))
            if paths and self.receive(paths):
                effect[0] = DROPEFFECT_COPY
        finally:
            ole.ReleaseStgMedium(ct.byref(medium))
        return S_OK


def drag_files(paths):
    if not paths:
        return False
    with file_data_object(paths) as data:
        source = DropSource()
        effect = win.DWORD()
        result = ole.DoDragDrop(data, source.interface, DROPEFFECT_COPY, ct.byref(effect))
        check_result(result, "无法拖出文件")
        return result == DRAGDROP_S_DROP and bool(effect.value & DROPEFFECT_COPY)
