# The project's own .env file. The launcher reads it once at the start; it is never written, and nothing from it enters the process environment.
from __future__ import annotations
import io
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field

FILE_NAME = ".env"
PREFIXES = ("DASHBOARD_", "ODOO_")          # everything else in the file is not a setting of this application and stays unread
MAX_BYTES = 64 * 1024

class EnvFileError(Exception):              # fixed text with names and line numbers only, never a value
    pass

@dataclass(frozen=True)
class EnvFile:
    found: bool = False
    values: Mapping[str, str] = field(default_factory=dict, repr=False)
    notes: tuple[str, ...] = ()

def _text(path: str) -> tuple[str, int] | None:
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EnvFileError(f"The settings file {FILE_NAME} could not be read ({type(exc).__name__}).") from None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode):
            raise EnvFileError(f"{FILE_NAME} is not a regular file.")
        data = bytearray()
        while len(data) <= MAX_BYTES and (part := os.read(handle, MAX_BYTES + 1 - len(data))):
            data += part
        if len(data) > MAX_BYTES:
            raise EnvFileError(f"{FILE_NAME} is too large to be a settings file.")
        return bytes(data).decode("utf-8-sig"), info.st_mode
    except (OSError, UnicodeDecodeError) as exc:
        raise EnvFileError(f"The settings file {FILE_NAME} could not be read ({type(exc).__name__}).") from None
    finally:
        os.close(handle)

def read(project: str) -> EnvFile:
    # The settings in PROJECT/.env. PROJECT is an absolute folder, so it does not matter where the command was started.
    from dotenv.parser import parse_stream

    text = _text(os.path.join(project, FILE_NAME))
    if text is None:
        return EnvFile()
    content, mode = text
    values, twice, bad = {}, [], []
    for binding in parse_stream(io.StringIO(content)):
        if binding.error:
            bad.append(str(binding.original.line))
            continue
        name, value = binding.key, binding.value
        if name is None or value is None or not name.upper().startswith(PREFIXES):      # wrongly written capitals are kept: the settings refuse them by name
            continue
        if values.get(name, value) != value:
            twice.append(name)
        values[name] = value
    if bad:
        raise EnvFileError(f"{FILE_NAME} has a mistake in line {', '.join(bad[:5])}. Every line must look like NAME=value.")
    notes = [f"{name} stands more than once in {FILE_NAME}; the last line is used." for name in dict.fromkeys(twice)]
    if os.name == "posix" and mode & 0o077:
        notes.append(f"WARNING: other users of this computer can read {FILE_NAME}. Run: chmod 600 {FILE_NAME}")
    return EnvFile(True, values, tuple(notes))

def combine(file: EnvFile, environ: Mapping[str, str]) -> tuple[dict[str, str], tuple[str, ...]]:
    # The settings of the terminal win over the file, and it is said which ones, so that an old export cannot go unnoticed.
    other = sorted(name for name, value in file.values.items() if name in environ and environ[name] != value)
    notes = (f"Used from this terminal instead of {FILE_NAME}: {', '.join(other)}.",) if other else ()
    return {**file.values, **environ}, file.notes + notes
