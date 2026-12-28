"""Build the pinned BUADive integration. Run with Python 3.10+ on Windows x64."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import tarfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1] / "native" / "buadive"
REV = "29e81129943d42b6c1fea3a8dadc5460db982168"
HASH = "5d6b1a86fa7c8633ff5bfc25d6d1baf000b9e779e060a7926a49d5f8fbaab8f4"
URL = "https://codeload.github.com/AliSharjeell/BUADive/tar.gz/" + REV


def prepare(folder, archive):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != HASH:
        raise ValueError("Unexpected BUADive source archive. No code was built.")
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            parts = member.name.split("/")
            if parts[0] != "BUADive-" + REV or any(
                    p in ("", ".", "..") or ":" in p or "\\" in p for p in parts):
                raise ValueError("Unexpected source path")
            dest = folder.joinpath(*parts[1:])
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--install-voice", choices=("moonshine", "cohere"))
    p.add_argument("--archive", type=Path, help="Local copy of the pinned source archive")
    args = p.parse_args()
    # Keep upstream outside the checkout during normal builds. Never execute
    # code from an unverified pre-existing source folder.
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        archive = args.archive
        if archive is None:
            archive = work / "source.tar.gz"
            with urlopen(URL, timeout=90) as source, archive.open("wb") as out:
                shutil.copyfileobj(source, out)
        prepare(work / "upstream", archive)
        for name in ("Cargo.toml", "Cargo.lock"):
            shutil.copy2(ROOT / name, work / name)
        shutil.copytree(ROOT / "src", work / "src")
        subprocess.run(["cargo", "build", "--release", "--locked", "--target-dir", str(ROOT / "target")],
                       cwd=work, check=True)
    if args.install_voice:
        subprocess.run([str(ROOT / "target/release/glide-buadive.exe"), "install", args.install_voice], check=True)


if __name__ == "__main__":
    main()
