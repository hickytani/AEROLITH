"""Project-scoped AI Engineering Conversation Engine.

Each conversation is bound to a project. Context is refreshed when the design
revision changes. Stale calculation results are not reused across revisions.

This module provides:
- Persistent, project-scoped conversation sessions (in-memory, revision-safe).
- Structured intent classification.
- Typed, allowlisted tool execution through tool_orchestration.
- Engineering explanations grounded in real calculation results.
- Modification approval workflow.
- Deterministic fallback when no model is available.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ─── Intent Classification ────────────────────────────────────────────────────

class IntentClassification(BaseModel):
    """Deterministic intent classification result."""
    model_config = ConfigDict(extra="forbid")
    intent: Literal[
        "design_request",
        "modification_request",
        "analysis_request",
        "export_request",
        "documentation_request",
        "material_request",
        "cost_request",
        "verification_request",
        "explanation_request",
        "conversation",
        "unknown",
    ]
    confidence: Literal["high", "medium", "low"]
    domain_hint: Literal["mechanical", "automotive", "general", "unknown"]
    entities: dict[str, Any]
    ambiguous: bool
    missing_required: list[str]
    raw_text: str


# ─── Conversation Turn ────────────────────────────────────────────────────────

class ConversationTurn(BaseModel):
    """One turn in the conversation (user or assistant)."""
    model_config = ConfigDict(extra="forbid")
    turn_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    role: Literal["user", "assistant"]
    content: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    intent: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    pending_action: dict[str, Any] | None = None
    requires_confirmation: bool = False
    revision_at_turn: int | None = None


class ConversationSession(BaseModel):
    """Project-scoped conversation session. Revision-aware context refresh."""
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    project_id: str
    family_id: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_active: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    revision_at_creation: int
    last_known_revision: int
    turns: list[ConversationTurn] = Field(default_factory=list)
    engineering_context: dict[str, Any] = Field(default_factory=dict)
    pending_action: dict[str, Any] | None = None

    def is_stale(self, current_revision: int) -> bool:
        """True when the design has advanced since this session's last refresh."""
        return current_revision != self.last_known_revision

    def refresh_context(self, design: Any, calculations: dict, verification: dict) -> None:
        """Refresh engineering context when the revision advances."""
        self.last_known_revision = design.revision
        self.last_active = datetime.now(timezone.utc).isoformat()
        self.family_id = design.family
        self.engineering_context = {
            "revision": design.revision,
            "family": design.family,
            "calculations": calculations,
            "verification_summary": {
                k: v.get("state", "UNKNOWN") if isinstance(v, dict) else str(v)
                for k, v in verification.items()
            },
            "refreshed_at": datetime.now(timezone.utc).isoformat(),
        }

    def add_turn(self, turn: ConversationTurn) -> None:
        self.turns.append(turn)
        self.last_active = datetime.now(timezone.utc).isoformat()
        # Keep last 50 turns only
        if len(self.turns) > 50:
            self.turns = self.turns[-50:]

    def recent_context_summary(self) -> str:
        """Return a compact summary of recent turns for context injection."""
        recent = self.turns[-6:]  # last 3 exchanges
        lines = []
        for t in recent:
            prefix = "User" if t.role == "user" else "Assistant"
            lines.append(f"{prefix}: {t.content[:200]}")
        return "\n".join(lines)


# ─── In-memory session store ──────────────────────────────────────────────────

_SESSION_STORE: dict[str, ConversationSession] = {}
_MAX_SESSIONS_PER_PROJECT = 5


def get_or_create_session(
    project_id: str,
    family_id: str,
    revision: int,
    session_id: str | None = None,
) -> ConversationSession:
    """Return existing session or create a new one."""
    if session_id and session_id in _SESSION_STORE:
        return _SESSION_STORE[session_id]

    # Prune old sessions for this project (keep most recent)
    project_sessions = [s for s in _SESSION_STORE.values() if s.project_id == project_id]
    project_sessions.sort(key=lambda s: s.last_active)
    while len(project_sessions) >= _MAX_SESSIONS_PER_PROJECT:
        oldest = project_sessions.pop(0)
        _SESSION_STORE.pop(oldest.session_id, None)

    session = ConversationSession(
        project_id=project_id,
        family_id=family_id,
        revision_at_creation=revision,
        last_known_revision=revision,
    )
    _SESSION_STORE[session.session_id] = session
    return session


def get_session(session_id: str) -> ConversationSession | None:
    return _SESSION_STORE.get(session_id)


def list_sessions(project_id: str) -> list[dict]:
    return [
        {
            "session_id": s.session_id,
            "family_id": s.family_id,
            "created_at": s.created_at,
            "last_active": s.last_active,
            "turn_count": len(s.turns),
            "last_known_revision": s.last_known_revision,
        }
        for s in _SESSION_STORE.values()
        if s.project_id == project_id
    ]


# ─── Intent Classifier ───────────────────────────────────────────────────────

import re

_DESIGN_PATTERNS = re.compile(
    r"\b(create|generate|build|make|produce|construct|setup)\b|\bdesign\s+(?:a|an|me|the\s+new)\b",
    re.IGNORECASE,
)
_MODIFY_PATTERNS = re.compile(
    r"\b(change|increase|decrease|modify|set|update|adjust|move|rotate|scale|resize|add|remove|replace|switch)\b",
    re.IGNORECASE,
)
_ANALYSIS_PATTERNS = re.compile(
    r"\b(calculat|stress|torqu|force|deflect|strain|load|analyz|compute|check|estimat|evaluat|simulat)\w*\b",
    re.IGNORECASE,
)
_EXPORT_PATTERNS = re.compile(
    r"\b(export|download|save|generate\s+file|step|stl|cad|output)\b",
    re.IGNORECASE,
)
_DOC_PATTERNS = re.compile(
    r"\b(report|bom|bill\s+of\s+material|drawing|document|pdf|spec|specification)\b",
    re.IGNORECASE,
)
_MATERIAL_PATTERNS = re.compile(
    r"\b(material|steel|alumini?um|titanium|brass|alloy|plastic|cast\s+iron|use\s+\w+\s+for)\b",
    re.IGNORECASE,
)
_COST_PATTERNS = re.compile(
    r"\b(cost|price|budget|quote|bom|cheap|expensive|manufacturing\s+cost)\b",
    re.IGNORECASE,
)
_VERIFY_PATTERNS = re.compile(
    r"\b(verify|verification|fail|pass|warning|error|why|constraint|limit|safe|unsafe)\b",
    re.IGNORECASE,
)
_EXPLAIN_PATTERNS = re.compile(
    r"\b(explain|summarize|summarise|assumptions|overview|what\s+is|how\s+does|why\s+is|describe|tell\s+me|show\s+me|understand|help)\b",
    re.IGNORECASE,
)
_DOMAIN_MECHANICAL = re.compile(
    r"\b(gear|shaft|bearing|coupling|key|keyway|mechanical|sprocket|belt|chain|transmission|bracket|fastener|bolt|housing)\b",
    re.IGNORECASE,
)
_DOMAIN_AUTOMOTIVE = re.compile(
    r"\b(vehicle|car|ev|electric\s+vehicle|chassis|motor|battery|suspension|wheel|brake|steering|drivetrain)\b",
    re.IGNORECASE,
)
_NUMBER_UNIT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(mm|cm|m|nm|rpm|kw|w|kg|n|mpa|gpa|degrees?|°|%|km|kph|mph|v|ah|kwh|s|ms)?\b",
    re.IGNORECASE,
)


def classify_intent(text: str) -> IntentClassification:
    """Deterministic multi-signal intent classifier."""
    lowered = text.lower()

    # Score each intent
    scores: dict[str, int] = {
        "design_request": 0,
        "modification_request": 0,
        "analysis_request": 0,
        "export_request": 0,
        "documentation_request": 0,
        "material_request": 0,
        "cost_request": 0,
        "verification_request": 0,
        "explanation_request": 0,
        "conversation": 0,
    }

    if _DESIGN_PATTERNS.search(text): scores["design_request"] += 3
    if _MODIFY_PATTERNS.search(text): scores["modification_request"] += 3
    if _ANALYSIS_PATTERNS.search(text): scores["analysis_request"] += 3
    if _EXPORT_PATTERNS.search(text): scores["export_request"] += 3
    if _DOC_PATTERNS.search(text): scores["documentation_request"] += 2
    if _MATERIAL_PATTERNS.search(text): scores["material_request"] += 2
    if _COST_PATTERNS.search(text): scores["cost_request"] += 2
    if _VERIFY_PATTERNS.search(text): scores["verification_request"] += 2
    if _EXPLAIN_PATTERNS.search(text): scores["explanation_request"] += 2

    # Boost signals
    if re.search(r"\bdesign\s+a\b", lowered): scores["design_request"] += 2
    if re.search(r"\bcreate\s+a\b", lowered): scores["design_request"] += 2
    if re.search(r"\bchange\s+the\b|\bset\s+the\b", lowered): scores["modification_request"] += 2
    if re.search(r"\bcalculate\b|\bcompute\b", lowered): scores["analysis_request"] += 2
    if re.search(r"\bexport\b|\bto\s+step\b|\bto\s+stl\b", lowered): scores["export_request"] += 2
    if re.search(r"\bgenerate.*report\b|\bpdf\b", lowered): scores["documentation_request"] += 2
    if re.search(r"\bcost\b|\bbom\b", lowered): scores["cost_request"] += 2
    if re.search(r"\bwhy.*fail\b|\bfail.*why\b|\bwhat.*wrong\b", lowered): scores["verification_request"] += 2
    if re.search(r"\bsummarize\b|\bassumptions\b|\bexplain\b", lowered): scores["explanation_request"] += 3
    if re.search(r"\bswitch\s+material\b|\bmaterial\s+to\b", lowered): scores["material_request"] += 3
    if re.search(r"\bhi\b|\bhello\b|\bthanks\b|\bthank\s+you\b", lowered): scores["conversation"] += 3

    # Conflict: "bom" is both doc and cost
    if re.search(r"\bbom\b", lowered):
        scores["documentation_request"] += 1
        scores["cost_request"] += 1

    best_intent = max(scores, key=lambda k: scores[k])
    best_score = scores[best_intent]

    if best_score == 0:
        intent = "unknown"
        confidence = "low"
    else:
        intent = best_intent
        # Confidence based on margin over second best
        sorted_scores = sorted(scores.values(), reverse=True)
        margin = sorted_scores[0] - sorted_scores[1] if len(sorted_scores) > 1 else sorted_scores[0]
        confidence = "high" if margin >= 3 else "medium" if margin >= 1 else "low"

    # Domain
    if _DOMAIN_MECHANICAL.search(text) and not _DOMAIN_AUTOMOTIVE.search(text):
        domain = "mechanical"
    elif _DOMAIN_AUTOMOTIVE.search(text):
        domain = "automotive"
    elif _DOMAIN_MECHANICAL.search(text) and _DOMAIN_AUTOMOTIVE.search(text):
        domain = "general"
    else:
        domain = "unknown"

    # Extract numeric entities
    entities: dict[str, Any] = {}
    for m in _NUMBER_UNIT.finditer(text):
        val = float(m.group(1))
        unit = (m.group(2) or "").lower()
        if unit in {"mm", "cm", "m"}:
            entities.setdefault("dimensions", []).append({"value": val, "unit": unit})
        elif unit in {"rpm"}:
            entities["speed_rpm"] = val
        elif unit in {"n·m", "nm", "n.m"}:
            entities["torque_nm"] = val
        elif unit in {"kw", "w"}:
            entities["power"] = {"value": val, "unit": unit}

    # Missing required: for design request, need dimension/specs
    missing = []
    if intent == "design_request" and not entities.get("dimensions") and not entities.get("torque_nm"):
        missing.append("key design parameters (dimensions, torque, speed, etc.)")

    # Ambiguity
    ambiguous = confidence == "low" or (best_score > 0 and sorted_scores[0] == sorted_scores[1])

    return IntentClassification(
        intent=intent,
        confidence=confidence,
        domain_hint=domain,
        entities=entities,
        ambiguous=ambiguous,
        missing_required=missing,
        raw_text=text,
    )
