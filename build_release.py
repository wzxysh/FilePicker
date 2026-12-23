import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path


def write_notices(path):
    sections = [("CPython and bundled libraries", Path(sys.base_prefix, "LICENSE.txt"))]
    for package in ("Pillow", "pypdfium2", "rarfile", "watchdog", "PyInstaller"):
        metadata = distribution(package)
        license_files = [entry for entry in metadata.files or ()
                         if len(entry.parts) > 2 and entry.parts[1] == "licenses"]
        if not license_files:
            raise RuntimeError(f"Missing license files for {package} {metadata.version}")
        sections.extend(
            (f"{package} {metadata.version} — {'/'.join(entry.parts[2:])}", metadata.locate_file(entry))
            for entry in sorted(license_files)
        )
    with path.open("w", encoding="utf-8") as stream:
        stream.write("FilePicker v10 — Third-party notices\n")
        for title, license_file in sections:
            stream.write(f"\n{'=' * 72}\n{title}\n{'=' * 72}\n\n")
            stream.write(license_file.read_text(encoding="utf-8-sig", errors="replace"))
            stream.write("\n")


if __name__ == "__main__":
    project = Path(__file__).resolve().parent
    output = project / "dist"
    output.mkdir(exist_ok=True)
    notices = output / "THIRD-PARTY-NOTICES.txt"
    write_notices(notices)
    subprocess.run([
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onefile", "--windowed", "--name", "FilePicker-v10",
        "--distpath", str(output), "--specpath", str(project / "build"),
        "--hidden-import", "watchdog.observers.read_directory_changes",
        "--collect-all", "pypdfium2_raw",
        "--collect-data", "pypdfium2",
        "--add-data", f"{notices}:.",
        "file_picker.py",
    ], cwd=project, check=True)
