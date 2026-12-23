"""Filesystem-based Agent Skills loader. Skills are plain SKILL.md directories: the user's, the hub's, and those of plugins."""
from dataclasses import dataclass
from pathlib import Path
import re

@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    content: str
    plugin: str = ""


def _description(content: str) -> str:
    """The ``description:`` line, also when it is written as a YAML block (``>`` or ``|``)."""
    m = re.search(r"(?im)^description:[ \t]*(.*)$", content)
    if not m:
        return ""
    text = m.group(1).strip()
    if re.fullmatch(r"[>|][+-]?", text):
        block = re.match(r"(?:\r?\n[ \t]+\S.*)+", content[m.end():])
        text = " ".join(block.group(0).split()) if block else ""
    return text.strip("\"'")


def read_skill(file: Path, plugin: str = "") -> Skill | None:
    try:
        content = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    first = (content.splitlines() or [""])[0]
    return Skill(file.parent.name, _description(content) or first[:160], file, content, plugin)


class SkillRegistry:
    def __init__(self, roots=None):
        from ..memory.store import data_dir
        defaults = dict.fromkeys([Path.cwd() / "skills", Path.home() / ".agent-hub" / "skills", data_dir() / "skills"])
        self.roots, self.own = [Path(p).expanduser() for p in (roots or defaults)], roots is None

    def load_all(self, everything: bool = False) -> list[Skill]:
        """``everything``: also what the user switched off (the settings page)."""
        found = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for file in root.glob("*/SKILL.md"):
                if skill := read_skill(file):
                    found[skill.name] = skill
        if self.own:
            from .. import plugins
            for folder in plugins.active_folders():
                for file in plugins.skill_files(folder):
                    if skill := read_skill(file, folder.name):
                        found.setdefault(skill.name, skill)              # the user's own skill of that name wins
            off = set() if everything else plugins.off_skills()
            found = {name: skill for name, skill in found.items() if name not in off}
        return sorted(found.values(), key=lambda s: s.name)

    def select(self, query: str, limit: int = 3) -> list[Skill]:
        terms = set(re.findall(r"[\w-]{3,}", query.lower()))
        scored = []
        for skill in self.load_all():
            # A plugin may bring dozens: they only join a prompt when their description is about the question.
            haystack = f"{skill.name} {skill.description} {'' if skill.plugin else skill.content[:2500]}".lower()
            score = sum(1 for term in terms if term in haystack)
            if score > (1 if skill.plugin else 0):
                scored.append((score, skill))
        return [s for _, s in sorted(scored, key=lambda x: (-x[0], x[1].name))[:limit]]
