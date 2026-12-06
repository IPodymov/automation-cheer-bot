"""Build the static Vercel site and package the Windows browser release."""
from pathlib import Path
from shutil import copyfile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"


def main():
    OUT.mkdir(exist_ok=True)
    copyfile(ROOT / "site/index.html", OUT / "index.html")
    copyfile(ROOT / "site/favicon.png", OUT / "favicon.png")
    copyfile(ROOT / "extension/style.css", OUT / "style.css")
    copyfile(ROOT / "README.md", OUT / "guide.txt")
    files = [
        *sorted((ROOT / "cheers_bot").glob("*.py")),
        *sorted(path for path in (ROOT / "extension").iterdir() if path.is_file()),
        ROOT / "scripts/install-browser.ps1",
        ROOT / "requirements.txt",
        ROOT / "config.example.json",
        ROOT / "README.md",
    ]
    with ZipFile(OUT / "hearthstone-cheers-windows.zip", "w", ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(ROOT).as_posix())


if __name__ == "__main__":
    main()
