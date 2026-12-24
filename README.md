# 文件拾取器

文件拾取器是一款 Windows 桌面工具，可把多个磁盘和文件夹里的常用文件汇总到同一个列表，方便搜索、预览、归类和批量处理。

## 下载

在 [GitHub Releases](https://github.com/wzxysh/FilePicker/releases) 下载 `FilePicker-v10.exe`，在 64 位 Windows 上双击运行。

## 功能

- 设置扫描目录和排除目录。应用建立索引后会监听文件变化并更新列表。
- 「屏幕截图」自动扫描 Windows 当前的系统截图文件夹，排除目录设置照常生效。
- 按名称、扩展名或路径搜索，按时间、名称、大小或所在文件夹排序。
- 预览图片、PDF 首页、文本、Office 文档文字摘录及 ZIP、RAR 文件清单。
- 为不同目录里的文件建立文件集合，或把实体文件夹绑定为自定义分类。
- 将文件拖入分类，按需复制或移动，也可以把勾选的文件拖出或打包成 ZIP。
- 在文件右键菜单里选择打开方式、进入 Windows 默认应用设置，或按 `F2` 重命名。

## 从源码运行

在 Windows 上安装 Python 3.13，并保留安装程序中的 Tcl/Tk 组件。在项目目录打开 PowerShell，运行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe file_picker.py
```

## 打包 Windows 可执行文件

在上述环境中安装 PyInstaller，再运行打包脚本。可执行文件和第三方许可声明会生成在 `dist` 目录。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller==6.22.3
.\.venv\Scripts\python.exe build_release.py
```

发布版使用 PDFium 渲染 PDF 首页。PDFium 及其他组件的许可声明随 Windows 可执行文件提供。[pypdfium2 许可说明](https://pypdfium2-team.github.io/pypdfium2/readme.html#license)
