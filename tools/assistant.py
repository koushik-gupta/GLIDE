"""Optional spoken GLIDE chat and first-run setup. No third-party packages required."""
from pathlib import Path
from threading import Event
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai/src"))
from desktop_audio import speak
from glide_assistant import AssistantError, ask, settings


def main():
    path = ROOT / ".env"
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write("GROQ_API_KEY=\n")
    except FileExistsError:
        pass
    try:
        settings()
    except AssistantError as exc:
        print(exc, path)
        return
    print("GLIDE | Each question goes to Groq separately. Empty line exits.")
    while True:
        try:
            text = input("You > ").strip()
            if not text:
                break
            reply = ask(text)
            print("GLIDE >", reply)
            if sys.platform == "win32" and "--no-speech" not in sys.argv:
                speak(reply, Event())
        except AssistantError as exc:
            print(exc)
        except (KeyboardInterrupt, EOFError):
            break


if __name__ == "__main__":
    main()
