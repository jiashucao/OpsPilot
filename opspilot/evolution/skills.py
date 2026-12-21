"""静态 Markdown Skill 发现与渐进加载；不读取历史演化版本。"""

import re
from pathlib import Path

import yaml


def parse_skill(markdown):
    if len(markdown.encode()) > 128 * 1024:
        raise ValueError("Skill too large")
    parts = markdown.split("---", 2)
    if len(parts) != 3 or parts[0].strip():
        raise ValueError("Expected YAML frontmatter")
    meta = yaml.safe_load(parts[1])
    if not isinstance(meta, dict) or not re.fullmatch(
        r"[a-z0-9][a-z0-9-]{0,63}", str(meta.get("name", ""))
    ):
        raise ValueError("Invalid skill name")
    if meta.get("kind") not in {"diagnostic", "collaboration"}:
        raise ValueError("Invalid skill kind")
    if not str(meta.get("description", "")).strip() or not parts[2].strip():
        raise ValueError("Description and body required")
    return {"name": meta["name"], "description": str(meta["description"]), "kind": meta["kind"]}


class SkillLoader:
    def __init__(self, directory="skills"):
        self.sources = {}
        for path in sorted(Path(directory).glob("*/SKILL.md")):
            if path.is_symlink() or not path.resolve().is_relative_to(Path(directory).resolve()):
                raise ValueError("Skill escapes root")
            meta = parse_skill(path.read_text())
            self.sources[meta["name"]] = (meta, path)

    def catalog(self):
        return [meta for meta, _ in self.sources.values()]

    def load(self, name):
        _meta, source = self.sources[name]
        return source.read_text()
