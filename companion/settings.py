"""The settings files: ``<data>/settings.yml`` and ``<data>/secrets.yml``.

``settings.yml`` holds every option that is not secret, with its help text, and can be edited
by hand. ``secrets.yml`` (mode 0600) holds the Mealie token, NOTIFY_URL and the AI key.
This module only reads and writes them; checking the values is ``config.py``'s job.

Every value is read as plain text (no YAML guessing), so ``18:30`` stays a time and ``off``
stays the word off, and file and Docker values go through exactly the same checks.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Mapping

from .options import BY_KEY, GROUPS, OPTIONS, PLAIN_KEYS, SECRET_KEYS, ConfigError, as_yaml
from .store import file_lock, write_text

SETTINGS_FILE = "settings.yml"
SECRETS_FILE = "secrets.yml"

Version = tuple  # what the two files look like on disk, to notice a change


def settings_path(data_dir: Path) -> Path:
    return Path(data_dir) / SETTINGS_FILE


def secrets_path(data_dir: Path) -> Path:
    return Path(data_dir) / SECRETS_FILE


def exists(data_dir: Path) -> bool:
    """True once the settings live in the data folder (Docker values are ignored then)."""
    return settings_path(data_dir).exists()


def lock(data_dir: Path, *, create: bool = True):
    """Held while the two files are read or written, so nobody sees one new and one old."""
    return file_lock(settings_path(data_dir), create=create)


def version(data_dir: Path) -> Version:
    """Changes whenever one of the files is changed, replaced, removed or made readable."""
    out = []
    for path in (settings_path(data_dir), secrets_path(data_dir)):
        try:
            st = path.stat()
        except OSError:
            out.append(None)
        else:
            out.append((st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
    return tuple(out)


NO_FILES: Version = (None, None)


def age(data_dir: Path) -> float:
    """Seconds since one of the files was last changed (never negative)."""
    times = [v[1] for v in version(data_dir) if v]
    return max(0.0, time.time() - max(times) / 1e9) if times else float("inf")


def read(data_dir: Path) -> dict[str, str]:
    """Every value in the two files, as text. Raises ConfigError (no secret in the message)."""
    # No lock file yet = nobody has saved yet. It is not made here: a command reads the
    # settings as root, before it becomes PUID:PGID, and the service must be able to open it.
    with lock(data_dir, create=False):
        problems: list[str] = []
        values = _read_file(settings_path(data_dir), PLAIN_KEYS, problems)
        values.update(_read_file(secrets_path(data_dir), SECRET_KEYS, problems))
    if problems:
        raise ConfigError(problems, str(data_dir))
    return values


def read_secrets(data_dir: Path) -> dict[str, str]:
    problems: list[str] = []
    values = _read_file(secrets_path(data_dir), SECRET_KEYS, problems)
    if problems:
        raise ConfigError(problems, str(data_dir))
    return values


def _read_file(path: Path, allowed: tuple[str, ...], problems: list[str]) -> dict[str, str]:
    import yaml  # PyYAML; only needed when a file is read

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        problems.append(f"{path.name} is missing")
        return {}
    except PermissionError:
        problems.append(f"{path.name} cannot be read (check owner and permissions)")
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{path.name} cannot be read ({type(exc).__name__})")
        return {}
    try:
        # The plain node tree: values stay text, and a name that is there twice is noticed.
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)  # the error itself could quote a secret
        where = f" near line {mark.line + 1}" if mark is not None else ""
        problems.append(f"{path.name} is not valid YAML{where} (check quotes and colons)")
        return {}
    if node is None:
        return {}  # empty, or only comments
    if not isinstance(node, yaml.MappingNode):
        problems.append(f"{path.name} must be a list of settings (NAME: value)")
        return {}
    out: dict[str, str] = {}
    for name_node, value_node in node.value:
        name = str(name_node.value).strip()
        key = name.upper()
        if key not in allowed:
            if key in BY_KEY:
                other = SECRETS_FILE if BY_KEY[key].secret else SETTINGS_FILE
                problems.append(f"{key} belongs in {other}, not in {path.name}")
            elif allowed is SECRET_KEYS:  # not quoted: it could be a secret on the wrong side
                problems.append(f"unknown setting on line {name_node.start_mark.line + 1} of {path.name}")
            else:
                problems.append(f"unknown setting {name!r} in {path.name}")
        elif key in out:
            problems.append(f"{key} is in {path.name} twice")
        elif not isinstance(value_node, yaml.ScalarNode):
            problems.append(f"{key} in {path.name} must be one value, not a list")
        else:
            out[key] = value_node.value
    return out


def write(data_dir: Path, values: Mapping[str, object]) -> None:
    """Write both files from checked values (key -> value). Secrets first: settings.yml is the
    sign that the settings live here, so it must never exist without them."""
    with lock(data_dir):
        write_text(secrets_path(data_dir), render_secrets(values), mode=0o600)
        write_text(settings_path(data_dir), render(values))


def render(values: Mapping[str, object]) -> str:
    lines = [
        "# Mealie Companion: settings.",
        "# Edit with any text editor. Changes are used at the next check, no restart needed.",
        "# A value that is not valid is refused: the log says why and the old settings stay.",
        f"# The Mealie token, NOTIFY_URL and AI_API_KEY are in {SECRETS_FILE}. The tag list is in tags.yml.",
    ]
    for group in GROUPS:
        lines += ["", f"# --- {group} " + "-" * max(3, 70 - len(group))]
        for o in OPTIONS:
            if o.group == group and not o.secret:
                shown = as_yaml(o, o.default) if o.default != "" else "empty"
                lines += ["", f"# {o.label}: {o.help}", f"# Default: {shown}"]
                if o.choices:
                    lines[-1] += f"   Choices: {', '.join(o.choices)}"
                lines.append(f"{o.key}: {as_yaml(o, values[o.key])}")
    return "\n".join(lines) + "\n"


def render_secrets(values: Mapping[str, object]) -> str:
    lines = ["# Mealie Companion: secrets. Never share this file or paste it anywhere.",
             "# Changes are used at the next check, no restart needed."]
    for key in SECRET_KEYS:
        o = BY_KEY[key]
        lines += ["", f"# {o.label}: {o.help}", f"{key}: {as_yaml(o, values[key])}"]
    return "\n".join(lines) + "\n"


def tighten(data_dir: Path) -> None:
    """Some editors save a new file that others can read: make secrets.yml private again."""
    path = secrets_path(data_dir)
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o600)
    except OSError:
        pass
