"""Register just one unpacked extension for the current Windows user."""
import argparse
import json
from pathlib import Path
import re


def register(browser, identity, binary, remove=False):
    import winreg
    vendor = {"edge": r"Microsoft\Edge", "chrome": r"Google\Chrome"}[browser]
    key = rf"Software\{vendor}\NativeMessagingHosts\org.glide.local"
    if remove:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        return
    if not re.fullmatch("[a-p]{32}", identity) or not binary.is_file():
        raise ValueError("Check the extension ID and build glide_browser first.")
    path = binary.resolve().with_name(f"glide-{browser}.json")
    path.write_text(json.dumps(dict(name="org.glide.local", description="GLIDE browser relay",
        path=str(binary.resolve()), type="stdio",
        allowed_origins=[f"chrome-extension://{identity}/"])), encoding="utf8")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
        winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, str(path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("browser", choices=["edge", "chrome"])
    parser.add_argument("identity", nargs="?", default="")
    parser.add_argument("--binary", type=Path, default=Path("build-windows/bin/Release/glide_browser.exe"))
    parser.add_argument("--remove", action="store_true")
    register(**vars(parser.parse_args()))
