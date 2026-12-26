"""Create the Windows x64 portable ZIP. Run from a clean Python 3.13 environment."""

from __future__ import annotations

from hashlib import file_digest
from importlib.metadata import distribution, version
import os
from pathlib import Path
import shutil
import sqlite3
import ssl
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
NAME = "科大云盘下载工具"
FOLDER = "USTC-Pan-Downloader"
ARCHIVE = "ustc-pan-downloader-windows-x64.zip"
DOCS = ("README.md", "PRIVACY.md", "SECURITY.md", "LICENSE", "THIRD_PARTY.md")
QT_LICENSES = ("GPL-3.0-only.txt", "LGPL-3.0-only.txt")
WHEELS = ("requests", "urllib3", "idna", "charset-normalizer", "certifi", "pyinstaller")


def check_inputs() -> None:
    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13)
            or sysconfig.get_platform() != "win-amd64"):
        raise SystemExit("Use CPython 3.13 for Windows x64.")
    for package, expected in (("PySide6-Essentials", "6.12.1"), ("shiboken6", "6.12.1"),
                              ("pyinstaller", "6.22.3")):
        if version(package) != expected:
            raise SystemExit(f"Install {package}=={expected} from requirements.txt.")
    for path in (*DOCS, "app.py", "app.ico", "version.txt",
                 *(f"licenses/{name}" for name in QT_LICENSES)):
        if not (ROOT / path).is_file():
            raise SystemExit(f"Required build input missing: {path}")


def copy_licenses(bundle: Path) -> None:
    destination = bundle / "licenses"
    destination.mkdir()
    for name in QT_LICENSES:
        shutil.copyfile(ROOT / "licenses" / name, destination / name)
    # python.org's official Windows distribution and Conda use different names.
    for name in ("LICENSE.txt", "LICENSE_PYTHON.txt", "LICENSE"):
        path = Path(sys.base_prefix) / name
        if path.is_file() and b"Python Software Foundation" in path.read_bytes():
            shutil.copyfile(path, destination / "CPython.txt")
            break
    else:
        raise SystemExit("CPython license not found. Use the standard python.org installer.")

    record = [
        f"CPython {sys.version.split()[0]}",
        f"SQLite {sqlite3.sqlite_version}",
        ssl.OPENSSL_VERSION,
        f"PySide6-Essentials {version('PySide6-Essentials')}",
        f"shiboken6 {version('shiboken6')}",
    ]
    for package in WHEELS:
        dist = distribution(package)
        subdir = destination / package
        subdir.mkdir()
        record.append(f"{package} {dist.version}  https://pypi.org/project/{package}/{dist.version}/")
        # Only use the wheel's own distribution metadata, never its installation tree.
        for item in dist.files or ():
            if not item.parts[0].endswith(".dist-info"):
                continue
            if not item.name.upper().startswith(("LICENSE", "COPYING", "NOTICE", "COPYRIGHT")):
                continue
            src = Path(dist.locate_file(item))
            if src.is_file():
                shutil.copyfile(src, subdir / item.name)
        if not any(subdir.iterdir()):
            raise SystemExit(f"Missing license for {package}. Install the official wheel.")
    (destination / "versions.txt").write_text("\n".join(record) + "\n", encoding="utf-8")


def package(stage: Path) -> None:
    env = os.environ.copy()
    # Prefer the selected interpreter's DLLs to programs elsewhere on PATH.
    base = Path(sys.base_prefix)
    dll_dirs = (base, base / "DLLs", base / "Library" / "bin")
    env["PATH"] = os.pathsep.join([*(str(p) for p in dll_dirs if p.is_dir()), env.get("PATH", "")])
    env["PYTHONNOUSERSITE"] = "1"
    env["PYINSTALLER_CONFIG_DIR"] = str(stage / "cache")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--windowed", "--onedir", "--noupx",
        "--name", NAME, "--icon", str(ROOT / "app.ico"),
        "--version-file", str(ROOT / "version.txt"),
        "--specpath", str(stage), "--workpath", str(stage / "work"),
        "--distpath", str(stage / "app"), str(ROOT / "app.py"),
    ], cwd=ROOT, env=env, check=True)

    bundle = stage / "app" / NAME
    internal = bundle / "_internal"
    if not (bundle / f"{NAME}.exe").is_file() or not internal.is_dir():
        raise SystemExit("Expected a PyInstaller onedir application.")
    for name in ("python313.dll", "Qt6Core.dll", "qwindows.dll"):
        if not any(internal.rglob(name)):
            raise SystemExit(f"Required runtime missing from the build: {name}")
    for name in DOCS:
        shutil.copyfile(ROOT / name, bundle / name)
    copy_licenses(bundle)

    # The bundle is newly generated. Never archive a pre-existing dist folder,
    # the build environment, local settings, logs, source caches or account data.
    archive = stage / ARCHIVE
    with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=6) as out:
        for path in sorted(bundle.rglob("*")):
            if not path.is_file():
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(bundle.resolve()):
                raise SystemExit(f"Unexpected link in application bundle: {path.name}")
            relative = path.relative_to(bundle)
            if ("__pycache__" in relative.parts
                    or path.suffix.lower() in {".log", ".sqlite3", ".db", ".spec"}):
                raise SystemExit(f"Unexpected file in application bundle: {path.name}")
            out.write(path, f"{FOLDER}/{relative.as_posix()}")
    with ZipFile(archive) as check:
        if (bad := check.testzip()) is not None:
            raise SystemExit(f"ZIP verification failed for {bad}")
    with archive.open("rb") as data:
        digest = file_digest(data, "sha256").hexdigest()
    checksum = stage / "SHA256SUMS.txt"
    checksum.write_text(f"{digest}  {ARCHIVE}\n", encoding="ascii", newline="\n")
    archive.replace(DIST / ARCHIVE)
    checksum.replace(DIST / checksum.name)
    print(f"Created dist/{ARCHIVE} and dist/SHA256SUMS.txt")


def main() -> None:
    check_inputs()
    DIST.mkdir(exist_ok=True)
    if DIST.resolve().parent != ROOT:
        raise SystemExit("Build output must remain inside the checkout.")
    with TemporaryDirectory(prefix="stage-", dir=DIST) as tmp:
        stage = Path(tmp).resolve()
        if stage.parent != DIST.resolve():
            raise SystemExit("Unexpected staging directory.")
        package(stage)


if __name__ == "__main__":
    main()
