"""仿EvoAgent：只增删带标记的经验块，模型不能重写整个Skill。"""

import difflib
import hashlib
import re
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from opspilot.evolution.skills import parse_skill, validate_evolution_policy

RULE_ID = r"[A-Z][A-Z0-9_-]{1,79}"


class LearnedChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["add", "remove"]
    rule_id: str = Field(pattern="^" + RULE_ID + "$")
    source_sessions: list[str] = Field(min_length=1, max_length=6)
    feedback_id: str | None = None
    evidence: str = Field(default="", max_length=240)
    condition: str = Field(default="", max_length=240)
    instruction: str = Field(default="", max_length=400)
    verification: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def validate_fields(self):
        if len(set(self.source_sessions)) != len(self.source_sessions):
            raise ValueError("Duplicate source sessions")
        if self.action == "add":
            if not self.feedback_id:
                raise ValueError("An addition requires confirmed missed-issue feedback")
            if not all(
                value.strip()
                for value in (self.evidence, self.condition, self.instruction, self.verification)
            ):
                raise ValueError(
                    "An addition needs evidence, condition, instruction and verification"
                )
            if "\n" in self.evidence or "\r" in self.evidence:
                raise ValueError("Evidence must be a short single-line quote")
        elif any((self.condition, self.instruction, self.verification)):
            raise ValueError("Removal cannot supply replacement instructions")
        if any(
            "<!--" in value
            for value in (self.evidence, self.condition, self.instruction, self.verification)
        ):
            raise ValueError("Nested learned-block markers forbidden")
        return self


class LocalCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_name: str
    base_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    kind: Literal["diagnostic", "collaboration"] | None = None
    description: str | None = Field(default=None, min_length=1, max_length=500)
    changes: list[LearnedChange] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def validate_operation(self):
        if self.base_digest is None:
            if (
                not self.kind
                or not self.description
                or any(c.action != "add" for c in self.changes)
            ):
                raise ValueError("New Skill requires metadata and evidence-backed additions")
        elif self.kind is not None or self.description is not None:
            raise ValueError("Existing Skill metadata cannot be rewritten")
        return self


def digest(markdown):
    return hashlib.sha256(markdown.encode()).hexdigest()


def block_pattern(rule_id):
    return re.compile(
        r"\n<!-- opspilot:learned:"
        + re.escape(rule_id)
        + r":start -->\n.*?\n<!-- opspilot:learned:"
        + re.escape(rule_id)
        + r":end -->\n",
        re.DOTALL,
    )


def learned_ids(markdown):
    return re.findall(r"<!-- opspilot:learned:(" + RULE_ID + r"):start -->", markdown)


def apply_local_changes(
    base, proposal, evidence_by_session, false_positives=None, missed_issues=None
):
    """返回完整候选供版本化；修改权限只限尾部经验块，不碰原正文/元数据。"""
    original = base
    if base is None:
        if proposal.base_digest is not None:
            raise ValueError("Skill baseline mismatch")
        base = (
            "---\n"
            + yaml.safe_dump(
                {
                    "name": proposal.skill_name,
                    "kind": proposal.kind,
                    "description": proposal.description,
                },
                allow_unicode=True,
                sort_keys=False,
            )
            + "---\n"
        )
        # 正文由通过来源校验的经验块构成；不能提交任意整篇Markdown。
        meta = parse_skill(base + "经验\n")
    else:
        meta = parse_skill(base)
    if proposal.skill_name != meta["name"] or proposal.base_digest != (
        digest(original) if original is not None else None
    ):
        raise ValueError("Skill baseline mismatch")
    false_positives = false_positives or {}
    content, applied, skipped = base, [], []
    seen = set()
    for change in proposal.changes:
        key = (change.action, change.rule_id)
        if key in seen:
            raise ValueError("Duplicate change")
        seen.add(key)
        sources = set(change.source_sessions)
        if not sources <= evidence_by_session.keys():
            raise ValueError("Source is outside this accumulation batch")
        pattern = block_pattern(change.rule_id)
        existing = pattern.search(content)
        if change.action == "remove":
            if not sources.intersection(false_positives.get(change.rule_id, set())):
                raise ValueError("Removal requires explicit false_positive feedback for this rule")
            if existing is None:
                raise ValueError("Can only remove an existing learned block")
            content = content[: existing.start()] + content[existing.end() :]
        else:
            if existing:
                skipped.append(change.rule_id)
                continue
            signal = (missed_issues or {}).get(change.feedback_id)
            if (
                signal is None
                or signal["source_session_id"] not in sources
                or signal["observation_session_id"] not in sources
            ):
                raise ValueError(
                    "Addition must address a confirmed missed issue in the referenced sessions"
                )
            if signal["evidence"] != change.evidence:
                raise ValueError("Addition evidence must match its confirmed missed-issue record")
            if not any(
                change.evidence in text for sid in sources for text in evidence_by_session[sid]
            ):
                raise ValueError("Evidence quote not found in referenced diagnostic observations")
            block = (
                f"\n<!-- opspilot:learned:{change.rule_id}:start -->\n"
                f"### {change.rule_id}\n\n"
                f"- 适用条件：{change.condition}\n"
                f"- 补漏检查：{change.instruction}\n"
                f"- 判定依据：{change.verification}\n"
                f"<!-- opspilot:learned:{change.rule_id}:end -->\n"
            )
            validate_evolution_policy(block)
            content += block
        applied.append(change.model_dump())
    if content == base:
        raise ValueError("No supported local change")
    if parse_skill(content) != meta:
        raise ValueError("Local updates cannot modify skill metadata")
    if original is None:
        validate_evolution_policy(content)
    return {
        "markdown": content,
        "changes": applied,
        "skipped_rule_ids": skipped,
        "base_markdown": original,
        "diff": "".join(
            difflib.unified_diff(
                (original or "").splitlines(keepends=True),
                content.splitlines(keepends=True),
                fromfile="baseline/SKILL.md",
                tofile="candidate/SKILL.md",
            )
        ),
        "base_digest": digest(original) if original is not None else None,
        "candidate_digest": digest(content),
    }


def require_current_base(provenance, markdown):
    if provenance.get("update_mode") in {"local_patch_v1", "missed_issue_patch_v2"} and provenance[
        "base_digest"
    ] != (digest(markdown) if isinstance(markdown, str) else None):
        raise ValueError("Skill baseline changed since candidate generation")
