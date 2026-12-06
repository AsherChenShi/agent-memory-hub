#!/usr/bin/env python3
"""Build the WeChat-ready Windows online installer ZIP."""
from argparse import ArgumentParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SCRIPTS = Path(__file__).resolve().parent


def build(destination):
    destination.mkdir(parents=True, exist_ok=True)
    package = destination / "Install-Agent-Memory-Hub-Windows.zip"
    with ZipFile(package, "w") as archive:
        for name, source, encoding in (
            ("Install-Agent-Memory-Hub.bat", "Install-Agent-Memory-Hub.bat", "ascii"),
            ("install-windows.ps1", "install-windows.ps1", "utf-8-sig"),
            ("Windows双击安装说明.txt", "windows-install-readme.txt", "utf-8-sig"),
        ):
            text = (SCRIPTS / source).read_text(encoding=encoding)
            entry = ZipInfo(name)
            entry.create_system = 0
            archive.writestr(entry, text.replace("\n", "\r\n").encode(encoding), compress_type=ZIP_DEFLATED)
    return package


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, nargs="?", default=SCRIPTS.parent / "dist")
    print(build(parser.parse_args().destination))
