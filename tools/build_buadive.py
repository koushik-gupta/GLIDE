"""Build GLIDE's checked-in Rust helper on Windows x64."""
import argparse
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "native" / "buadive"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--install-voice", choices=("moonshine", "cohere"))
    options.add_argument("--offline", action="store_true",
                         help="Use only cached Cargo dependencies and skip model downloads.")
    args = parser.parse_args()
    command = ["cargo", "build", "--release", "--locked", "--target-dir", str(ROOT / "target")]
    if args.offline:
        command.append("--offline")
    subprocess.run(command, cwd=ROOT, check=True)
    if args.install_voice:
        subprocess.run([str(ROOT / "target/release/glide-buadive.exe"), "install", args.install_voice],
                       check=True)


if __name__ == "__main__":
    main()
