"""Read and edit local SKILL.md files, and freeze assigned instructions for a run."""
import hashlib
import os
import re
import tempfile
import threading
from pathlib import Path


STARTERS = Path(__file__).resolve().parents[1] / "skills"
DEFAULTS = {"manager": "mission-coordination", "research": "research-synthesis",
            "code": "software-development", "review": "quality-review", "custom": "task-delivery"}
LIMIT = 64 * 1024


class SkillConflict(ValueError):
    pass


def valid_id(value):
    return (isinstance(value, str) and bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value))
            and len(value) <= 80 and not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", value))


def describe(key, markdown):
    # Common SKILL.md files have YAML front matter. Preserve the original Markdown;
    # the first heading and simple scalar fields are enough for a catalog entry.
    lines = markdown.splitlines()
    fields = {}
    if lines and lines[0].strip() == "---" and "---" in lines[1:]:
        end = lines.index("---", 1)
        for line in lines[1:end]:
            name, _, value = line.partition(":")
            if name in ("name", "description"):
                fields[name] = value.strip().strip("\"'")
        lines = lines[end + 1:]
    title = next((line[2:].strip() for line in lines if line.startswith("# ")), "")
    description = fields.get("description", "")
    if not description or description in ("|", ">"):
        description = next((line.strip() for line in lines if line.strip() and not line.startswith("#")), "")
    return {"id": key, "name": (title or fields.get("name") or key)[:120],
            "description": description[:240], "revision": hashlib.sha256(markdown.encode()).hexdigest()}


class SkillLibrary:
    def __init__(self, root):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        for source in sorted(STARTERS.glob("*/SKILL.md")):
            key = source.parent.name
            if not self.path(key).exists():
                self.save(key, source.read_text(encoding="utf-8"), create=True)

    def path(self, key):
        if not valid_id(key):
            raise ValueError("Use a skill ID of lowercase letters, digits and hyphens.")
        path = self.root / key / "SKILL.md"
        if path.resolve() != path:
            raise ValueError("Choose a skill file inside this workspace's skills folder.")
        return path

    def read(self, key):
        path = self.path(key)
        try:
            with path.open("rb") as f:
                raw = f.read(LIMIT + 1)
        except FileNotFoundError as exc:
            raise LookupError(f"Skill '{key}' is missing.") from exc
        if len(raw) > LIMIT:
            raise ValueError(f"Skill '{key}' exceeds 64 KiB.")
        text = raw.decode("utf-8-sig")
        if not text.strip() or "\0" in text:
            raise ValueError(f"Skill '{key}' needs UTF-8 Markdown instructions.")
        return {**describe(key, text), "markdown": text}

    def catalog(self):
        items = []
        for folder in sorted(self.root.iterdir()):
            if valid_id(folder.name) and (folder / "SKILL.md").is_file():
                try:
                    doc = self.read(folder.name)
                    del doc["markdown"]
                except (ValueError, OSError, LookupError) as exc:
                    doc = {"id": folder.name, "name": folder.name, "description": str(exc), "unavailable": True}
                items.append(doc)
        return items

    def save(self, key, markdown, *, create=False, revision=None):
        path = self.path(key)
        if not isinstance(markdown, str) or not markdown.strip() or "\0" in markdown or len(markdown.encode()) > LIMIT:
            raise ValueError("Enter nonempty UTF-8 Markdown up to 64 KiB.")
        with self.lock:
            if create:
                if path.exists():
                    raise SkillConflict("A skill with that ID already exists.")
            else:
                current = self.read(key)
                if revision is not None and revision != current["revision"]:
                    raise SkillConflict("This skill changed since you opened it. Reopen it before saving.")
            path.parent.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
            try:
                tmp.write_bytes(markdown.encode())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        return describe(key, markdown)

    def snapshot(self, ids):
        if not isinstance(ids, list) or not all(valid_id(key) for key in ids):
            raise ValueError("Choose skill IDs from the local skill library.")
        with self.lock:
            try:
                return [self.read(key) for key in dict.fromkeys(ids)]
            except LookupError as exc:
                raise ValueError(f"{exc.args[0]} Update the assigned skills and try again.") from exc
