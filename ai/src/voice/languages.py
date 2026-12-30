"""Whole-phrase local aliases and answer-only multilingual routing."""
import re
import unicodedata

NAME = re.compile(r"^(?:(?:hey|ok|okay|हे|হে)[, .!?:;-]+)?(?:glide|ग्लाइड|গ্লাইড)(?:[, ]+|$)", re.I)
SCRIPT = re.compile(r"[\u0900-\u09ff]")
QUESTION = re.compile(
    r"(?:क्या|कैसे|क्यों|समझाओ|बताओ|क्या है|কী|কি|কেন|কিভাবে|কীভাবে|বোঝাও|বুঝিয়ে দাও|"
    r"samjhao|batao|kya hai|kaise|kyun|kya hota hai|explain karo)(?:[ ,?।]|$)", re.I)
PRIVATE = re.compile(
    r"मेरा|मेरी|मेरे|हमारा|पासवर्ड|बैंक|खाता|फोन|नंबर|पता|गुप्त|ओटीपी|पिन|"
    r"আমার|আমাদের|ব্যাংক|পাসওয়ার্ড|ফোন|নম্বর|ঠিকানা|গোপন|ওটিপি|পিন|"
    r"\b(?:mera|meri|mere|hamara|paisa|paise|khata|amar|amader|gopon)\b", re.I)
APPS = {
    "calculator": "calculator", "कैलकुलेटर": "calculator", "ক্যালকুলেটর": "calculator",
    "notepad": "notepad", "नोटपैड": "notepad", "নোটপ্যাড": "notepad",
    "chrome": "chrome", "क्रोम": "chrome", "ক্রোম": "chrome",
    "youtube": "youtube", "यूट्यूब": "youtube", "ইউটিউব": "youtube",
    "vs code": "vs code", "वी एस कोड": "vs code", "ভিএস কোড": "vs code",
}
ALIASES = {
    "वीडियो रोको": "pause video", "ভিডিও থামাও": "pause video", "video roko": "pause video",
    "वीडियो चलाओ": "play video", "ভিডিও চালাও": "play video", "video chalao": "play video",
    "उदाहरण दो": "give me an example", "একটা উদাহরণ দাও": "give me an example",
    "रुको उदाहरण दो": "wait explain it with an example",
    "জারি রাখো": "continue explaining", "continue karo": "continue explaining",
    "जारी रखो": "continue explaining", "চালিয়ে যাও": "continue explaining",
    "রুকো": "stop", "থামো": "stop", "रुको": "stop", "ruko": "stop",
    "বাংলায় বলো": "explain that in Bengali", "हिंदी में बताओ": "explain that in Hindi",
    "hindi mein batao": "explain that in Hindi", "hinglish mein batao": "explain that in Hinglish",
}
GREET = {"नमस्ते": "नमस्ते! मैं आपकी कैसे मदद कर सकता हूँ?",
         "নমস্কার": "নমস্কার! আমি কীভাবে সাহায্য করতে পারি?"}


def canonical(raw):
    text = " ".join(unicodedata.normalize("NFC", raw).split()).rstrip("!.?।")
    prefix = NAME.match(text)
    body = text[prefix.end():] if prefix else text
    if not body:
        return text
    key = body.casefold()
    match = re.fullmatch(r"(.+) (?:खोलो|खोल दो|খোলো|খুলে দাও|kholo|khol do|open karo)", key)
    if match and match[1] in APPS:
        body = "open " + APPS[match[1]]
    else:
        body = ALIASES.get(key, body)
    return ("Glide " if prefix else "") + body


def multilingual(text):
    return bool(SCRIPT.search(text) or QUESTION.search(text))


def conversational(text):
    return bool(multilingual(text) and QUESTION.search(text) and not PRIVATE.search(text))


def options(parser):
    parser.add_argument("--voice-backend", choices=("python", "rust"), default="python")
    parser.add_argument("--portaudio", action="store_true", help="Use PortAudio instead of the Rust default mic")
    parser.add_argument("--rust-model", choices=("cohere", "moonshine"), default="cohere")
    parser.add_argument("--rust-vulkan", action="store_true", help="Request Vulkan for native recognition")
    parser.add_argument("--language", choices=("auto", "en", "hi", "bn"), default="en",
                        help="Use auto for mixed speech. Selects multilingual base unless --model is given.")
    parser.add_argument("--owner-only", action="store_true", help="Require an enrolled local voice match")
    parser.add_argument("--addressed-only", action="store_true", help="Require Glide before every hands-free utterance")
    parser.add_argument("--echo-cancel", action="store_true", help="Use a local WASAPI output reference")


def configure(args, parser, live):
    if args.voice_backend == "rust":
        from glide_native import EXE, voice_installed
        if not live or args.language in ("hi", "bn") or args.model is not None:
            parser.error("Rust requires live voice. Use --rust-model. For forced Hindi/Bengali use Python.")
        if not EXE.is_file() or not voice_installed(args.rust_model):
            parser.error("Build with python tools/build_native.py --install-voice " + args.rust_model)
    elif args.rust_vulkan:
        parser.error("--rust-vulkan requires --voice-backend rust")
    if not live and (args.owner_only or args.echo_cancel or args.addressed_only or args.language != "en"):
        parser.error("Voice filters and multilingual recognition require live hands-free mode.")
    if args.model is None:
        args.model = "tiny.en" if args.language == "en" else "base"
    if args.language != "en" and args.model.endswith(".en"):
        parser.error("Choose multilingual Whisper, e.g. --model base")
    if args.owner_only:
        from .owner import Owner
        try:
            args.owner = Owner()
        except Exception:
            parser.error("Voice profile unavailable. Install ai/requirements-live-voice.txt and run tools/voice_preview.py --enroll-voice.")
    if args.echo_cancel:
        try:
            import pyaudiowpatch
        except ImportError:
            parser.error("Install ai/requirements-live-voice.txt on Windows to enable echo cancellation.")
