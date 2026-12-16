"""Read only a literal key assignment for the local launcher."""
from pathlib import Path
import re

def read_key():
    pattern = r"""[ \t]*(?:export[ \t]+)?DEEPSEEK_API_KEY=(['"]?)(sk-[a-zA-Z0-9_-]+)\1[ \t]*(?:#.*)?"""
    for filename in (".zshrc",".bashrc"):
        try:
            config=(Path.home()/filename).read_text(encoding="utf-8")
        except (OSError,UnicodeError):
            continue
        for line in reversed(config.splitlines()):
            if match := re.fullmatch(pattern,line):
                return match[2]
    return ""
