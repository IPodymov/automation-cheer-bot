"""Build the static Vercel site and package the browser extension."""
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
    extension = ROOT / "extension"
    with ZipFile(OUT / "hearthstone-cheers-extension.zip", "w", ZIP_DEFLATED) as archive:
        for path in sorted(extension.rglob("*")):
            if path.is_file() and not any(part.startswith(".") for part in path.relative_to(extension).parts):
                archive.write(path, path.relative_to(ROOT).as_posix())


if __name__ == "__main__":
    main()
