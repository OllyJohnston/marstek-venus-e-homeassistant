"""Fails if a file looks like it holds private details. Run before every commit."""
import pathlib
import re
import sys

ROOT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent.parent
PATTERNS = {
    "private IP address": r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b",
    "email address": r"[\w.+-]+@[\w-]+\.[a-z]{2,}",
    "coordinate": r"(?:latitude|longitude)=(?!51\.50\b|-0\.10\b)-?\d+\.\d+",
    "phone notify target": r"mobile_app_\w+",
    "device or config id": r"\b[0-9a-f]{32}\b|\b01[0-9A-HJKMNP-TV-Z]{24}\b",
    "device serial in entity id": r"sonoff_[0-9a-f]{6,}",
    "access token": r"eyJ[\w-]{20,}",
    "local path": r"[A-Z]:\\+(?:Users|Builds)",
}
hits = []
for path in ROOT.rglob("*"):
    if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts or path.name == pathlib.Path(__file__).name:
        continue
    text = path.read_text(encoding="utf-8", errors="ignore")
    for label, pattern in PATTERNS.items():
        for match in re.finditer(pattern, text):
            hits.append(f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, match.start()) + 1}: {label}")
print("\n".join(hits[:40]) or "no private details found")
print(f"{len(hits)} hit(s)")
sys.exit(1 if hits else 0)
