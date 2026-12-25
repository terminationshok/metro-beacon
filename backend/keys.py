"""Local development secrets. Deployments can inject environment variables instead."""

import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile


KEY_DIR = Path.home() / ".config" / "metro-beacon"
PROVIDERS = {"511": "SF511_API_KEY", "purpleair": "PURPLEAIR_API_KEY", "openai": "OPENAI_API_KEY"}


def validate(value):
    value = value.strip()
    if not value or not value.isascii() or not value.isprintable() or " " in value:
        raise ValueError("Expected a nonempty API key without whitespace.")
    return value


def save_key(provider, value):
    if provider not in PROVIDERS:
        raise ValueError("Unknown provider")
    value = validate(value)
    KEY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A new owner-only inode for every rotation, even if the old file was public.
    tmp = NamedTemporaryFile(mode="w", dir=KEY_DIR, delete=False)
    try:
        with tmp:
            tmp.write(value + "\n")
        os.replace(tmp.name, KEY_DIR / (provider + ".key"))
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def load_key(provider):
    variable = PROVIDERS[provider]
    if variable in os.environ:
        return validate(os.environ[variable]) if os.environ[variable] else None
    path = KEY_DIR / (provider + ".key")
    try:
        return validate(read_private(path))
    except FileNotFoundError:
        return None


def read_private(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"{path} must be a private, owner-only regular file (chmod 600).")
    return path.read_text(encoding="utf-8")
