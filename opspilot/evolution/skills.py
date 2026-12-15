"""Markdown-only 版本存储；候选提交不能激活，激活由独立验证门禁负责。"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import yaml


def validate_evolution_policy(markdown):
    """候选不能用新增调用/轮次限额规避诊断；保留否定此类限额的表述。"""
    for line in markdown.splitlines():
        if any(word in line for word in ("不设", "不得", "禁止", "不引入")):
            continue
        if (
            re.search(r"(查询|调用|轮次|轮数|Token|token).{0,16}上限", line)
            or re.search(r"最多.{0,10}(查询|调用|轮|次)", line)
            or re.search(r"max_steps\s*[:=]\s*\d", line)
        ):
            raise ValueError("Candidate introduces a fixed query/call budget")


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


class SkillStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS skill_versions (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, markdown TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'candidate',
                    provenance TEXT NOT NULL, evaluation TEXT,
                    UNIQUE(name, digest));
                CREATE TABLE IF NOT EXISTS active_skills (name TEXT PRIMARY KEY, version INTEGER NOT NULL);
            """)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def propose(self, markdown, provenance):
        meta = parse_skill(markdown)
        digest = hashlib.sha256(markdown.encode()).hexdigest()
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT OR IGNORE INTO skill_versions(name,markdown,digest,provenance)
                       VALUES(?,?,?,?)""",
                (meta["name"], markdown, digest, json.dumps(provenance)),
            )
            return db.execute(
                "SELECT id FROM skill_versions WHERE name=? AND digest=?", (meta["name"], digest)
            ).fetchone()[0]

    def get(self, version):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM skill_versions WHERE id=?", (version,)).fetchone()
        if row is None:
            raise ValueError("Unknown skill version")
        return dict(row)

    def active(self):
        with closing(self.connect()) as db:
            return [
                dict(r)
                for r in db.execute("""SELECT v.* FROM skill_versions v
                       JOIN active_skills a ON v.id=a.version ORDER BY v.name""")
            ]

    def versions(self):
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute("SELECT * FROM skill_versions ORDER BY id")]

    def decide(
        self, version, *, baseline_version, baseline_scores, candidate_scores, validation_ids
    ):
        # 此接口只交给评测服务，不暴露给 Evolution Agent 工具。
        if not validation_ids or len(set(validation_ids)) != len(validation_ids):
            raise ValueError("Independent validation cases required")
        if len(baseline_scores) != len(validation_ids) or len(candidate_scores) != len(
            validation_ids
        ):
            raise ValueError("Incomplete validation")
        import math

        if not all(math.isfinite(x) and 0 <= x <= 1 for x in baseline_scores + candidate_scores):
            raise ValueError("Invalid validation scores")
        accepted = all(c >= b for b, c in zip(baseline_scores, candidate_scores, strict=True))
        accepted = accepted and sum(candidate_scores) > sum(baseline_scores)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM skill_versions WHERE id=?", (version,)).fetchone()
            if row is None or row["status"] != "candidate":
                raise ValueError("Only candidates may be evaluated")
            current = db.execute(
                "SELECT version FROM active_skills WHERE name=?", (row["name"],)
            ).fetchone()
            if (current[0] if current else None) != baseline_version:
                raise ValueError("Baseline changed; re-evaluate")
            evaluation = json.dumps(
                {
                    "validation_ids": validation_ids,
                    "baseline": baseline_scores,
                    "candidate": candidate_scores,
                    "baseline_version": baseline_version,
                }
            )
            db.execute(
                "UPDATE skill_versions SET status=?,evaluation=? WHERE id=?",
                ("validated" if accepted else "rejected", evaluation, version),
            )
            if accepted:
                db.execute(
                    "INSERT OR REPLACE INTO active_skills VALUES(?,?)", (row["name"], version)
                )
        return accepted

    def rollback(self, version):
        row = self.get(version)
        if row["status"] != "validated":
            raise ValueError("Cannot activate an unvalidated or rejected version")
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO active_skills VALUES(?,?)", (row["name"], version))

    def decide_replay(self, version, *, baseline_version, accepted, evaluation):
        # 只供可信回放评测器调用，不注册为Evolution工具。
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM skill_versions WHERE id=?", (version,)).fetchone()
            if row is None or row["status"] != "candidate":
                raise ValueError("Only candidates may be evaluated")
            current = db.execute(
                "SELECT version FROM active_skills WHERE name=?", (row["name"],)
            ).fetchone()
            if (current[0] if current else None) != baseline_version:
                raise ValueError("Baseline changed; re-evaluate")
            db.execute(
                "UPDATE skill_versions SET status=?,evaluation=? WHERE id=?",
                (
                    "validated" if accepted else "rejected",
                    json.dumps(
                        {**evaluation, "baseline_version": baseline_version}, ensure_ascii=False
                    ),
                    version,
                ),
            )
            if accepted:
                db.execute(
                    "INSERT OR REPLACE INTO active_skills VALUES(?,?)", (row["name"], version)
                )

    def rollback_to_baseline(self, version):
        row = self.get(version)
        if row["status"] != "validated":
            raise ValueError("Validated replay version required")
        evaluation = json.loads(row["evaluation"])
        if "baseline_version" not in evaluation:
            raise ValueError("No baseline snapshot")
        if evaluation["baseline_version"] is not None:
            self.rollback(evaluation["baseline_version"])
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM active_skills WHERE name=? AND version=?", (row["name"], version)
            )


class SkillLoader:
    def __init__(self, directory="skills", store=None, overrides=None):
        self.sources = {}
        for path in sorted(Path(directory).glob("*/SKILL.md")):
            if path.is_symlink() or not path.resolve().is_relative_to(Path(directory).resolve()):
                raise ValueError("Skill escapes root")
            meta = parse_skill(path.read_text())
            self.sources[meta["name"]] = (meta, path)
        for row in store.active() if store else []:
            self.sources[row["name"]] = (parse_skill(row["markdown"]), row["markdown"])
        for markdown in overrides or []:
            self.sources[parse_skill(markdown)["name"]] = (parse_skill(markdown), markdown)

    def catalog(self):
        return [meta for meta, _ in self.sources.values()]

    def load(self, name):
        _meta, source = self.sources[name]
        return source.read_text() if isinstance(source, Path) else source
