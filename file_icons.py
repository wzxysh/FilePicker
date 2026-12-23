import ctypes as ct
from ctypes import wintypes as win
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, ImageTk


class ShellFileInfo(ct.Structure):
    _fields_ = [
        ("icon", win.HICON), ("index", ct.c_int), ("attributes", win.DWORD),
        ("name", win.WCHAR * 260), ("type_name", win.WCHAR * 80),
    ]


class BitmapHeader(ct.Structure):
    _fields_ = [
        ("size", win.DWORD), ("width", win.LONG), ("height", win.LONG),
        ("planes", win.WORD), ("bits", win.WORD), ("compression", win.DWORD),
        ("image_size", win.DWORD), ("x_resolution", win.LONG), ("y_resolution", win.LONG),
        ("colors_used", win.DWORD), ("colors_important", win.DWORD),
    ]


shell = ct.windll.shell32
user = ct.windll.user32
gdi = ct.windll.gdi32
shell.SHGetFileInfoW.argtypes = [win.LPCWSTR, win.DWORD, ct.POINTER(ShellFileInfo), win.UINT, win.UINT]
shell.SHGetFileInfoW.restype = ct.c_size_t
user.DrawIconEx.argtypes = [win.HDC, ct.c_int, ct.c_int, win.HICON, ct.c_int, ct.c_int, win.UINT, win.HBRUSH, win.UINT]
user.DestroyIcon.argtypes = [win.HICON]
gdi.CreateCompatibleDC.argtypes = [win.HDC]
gdi.CreateCompatibleDC.restype = win.HDC
gdi.CreateDIBSection.argtypes = [win.HDC, ct.POINTER(BitmapHeader), win.UINT,
                                ct.POINTER(ct.c_void_p), win.HANDLE, win.DWORD]
gdi.CreateDIBSection.restype = win.HBITMAP
gdi.SelectObject.argtypes = [win.HDC, win.HANDLE]
gdi.SelectObject.restype = win.HANDLE
gdi.DeleteObject.argtypes = [win.HANDLE]
gdi.DeleteDC.argtypes = [win.HDC]


@lru_cache(maxsize=160)
def shell_icon(extension="", folder=False):
    info = ShellFileInfo()
    flags = 0x100 | 0x10 | 0x1  # Icon, use attributes, small image.
    if not shell.SHGetFileInfoW("folder" if folder else f"file{extension}", 0x10 if folder else 0x80,
                                ct.byref(info), ct.sizeof(info), flags) or not info.icon:
        return None
    dc = gdi.CreateCompatibleDC(None)
    bitmap = previous = None
    try:
        if not dc:
            return None
        size = 24
        buffer = ct.c_void_p()
        header = BitmapHeader(ct.sizeof(BitmapHeader), size, -size, 1, 32)
        bitmap = gdi.CreateDIBSection(dc, ct.byref(header), 0, ct.byref(buffer), None, 0)
        if not bitmap:
            return None
        previous = gdi.SelectObject(dc, bitmap)
        ct.memset(buffer, 0, size * size * 4)
        if user.DrawIconEx(dc, 0, 0, info.icon, size, size, 0, None, 3):
            image = Image.frombytes("RGBA", (size, size), ct.string_at(buffer, size * size * 4), "raw", "BGRA")
            if image.getbbox():
                return image
        return None
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if dc:
            gdi.DeleteDC(dc)
        user.DestroyIcon(info.icon)


TYPE_ICONS = {
    "Word": ("W", "#2672c4"), "TXT": ("T", "#63768a"), "PDF": ("P", "#c4414a"),
    "Excel": ("X", "#238355"), "PPT": ("P", "#c25b35"), "ZIP": ("Z", "#9b6a29"),
    "RAR": ("R", "#8451a1"), "其他压缩包": ("A", "#8451a1"), "图片": ("I", "#168891"),
    "音频与视频": ("M", "#5664bd"), "其他文件": ("F", "#64748b"),
}


class PickerIcons:
    def __init__(self, blue):
        self.blue = blue
        self.font = ImageFont.load_default(size=11)
        self.rows = {}
        self.ui = {}

    def file(self, suffix, category):
        native = shell_icon(suffix)
        generic = shell_icon(".filepicker-unassociated")
        if native is not None and (generic is None or native.tobytes() != generic.tobytes()):
            return native
        letter, color = TYPE_ICONS.get(category, TYPE_ICONS["其他文件"])
        image = Image.new("RGBA", (24, 24))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((3, 1, 20, 22), radius=2, fill=color)
        draw.polygon([(14, 1), (20, 1), (20, 7)], fill="#ffffff90")
        draw.text((11, 13), letter, font=self.font, anchor="mm", fill="white")
        return image

    def row(self, suffix, category, checked):
        key = suffix, category, checked
        if key not in self.rows:
            image = Image.new("RGBA", (57, 26))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((3, 6, 17, 20), radius=3, outline=self.blue if checked else "#8998a9",
                                   fill=self.blue if checked else None)
            if checked:
                draw.line([(6, 13), (9, 16), (14, 9)], fill="white", width=2)
            image.alpha_composite(self.file(suffix, category), (27, 1))
            self.rows[key] = ImageTk.PhotoImage(image)
        return self.rows[key]

    def control(self, name):
        if name not in self.ui:
            image = Image.new("RGBA", (24, 24))
            draw = ImageDraw.Draw(image)
            color = self.blue
            if name == "folder":
                image = shell_icon(folder=True)
                if image is None:
                    image = Image.new("RGBA", (24, 24))
                    ImageDraw.Draw(image).rounded_rectangle((2, 5, 22, 20), radius=2, fill="#e9b14f")
            elif name == "search":
                draw.ellipse((4, 4, 15, 15), outline=color, width=2)
                draw.line([(14, 14), (20, 20)], fill=color, width=2)
            elif name == "refresh":
                draw.arc((4, 4, 20, 20), 35, 325, fill=color, width=2)
                draw.polygon([(14, 7), (21, 7), (21, 1)], fill=color)
            elif name == "camera":
                draw.rounded_rectangle((2, 6, 22, 20), radius=3, fill="#288194")
                draw.rounded_rectangle((7, 3, 16, 8), radius=2, fill="#288194")
                draw.ellipse((8, 9, 16, 17), outline="white", width=2)
            elif name == "check":
                draw.rounded_rectangle((4, 4, 20, 20), radius=4, outline=color, width=2)
                draw.line([(7, 12), (10, 15), (17, 8)], fill=color, width=2)
            elif name == "panel":
                draw.rounded_rectangle((3, 4, 21, 20), radius=2, outline=color, width=2)
                draw.line([(14, 5), (14, 19)], fill=color, width=2)
            self.ui[name] = ImageTk.PhotoImage(image)
        return self.ui[name]

    def category(self, category, suffix):
        if category not in self.ui:
            self.ui[category] = ImageTk.PhotoImage(self.file(suffix, category))
        return self.ui[category]
