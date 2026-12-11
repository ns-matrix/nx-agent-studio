"""Typed interfaces shared between NX Agent Studio components (Pydantic v2)."""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

def timestamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')

def new_id() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------- #
# Form understanding
# --------------------------------------------------------------------------- #
FieldType = Literal[
    'short_text', 'paragraph', 'email', 'number', 'radio', 'checkbox', 'dropdown',
    'linear_scale', 'rating', 'grid_choice', 'grid_checkbox', 'date', 'time',
    'other', 'unsupported',
]

#: Field types the local engine can fill and validate end to end.
SUPPORTED_FIELD_TYPES: frozenset[str] = frozenset({
    'short_text', 'paragraph', 'email', 'number', 'radio', 'checkbox', 'dropdown',
    'linear_scale', 'rating', 'grid_choice', 'grid_checkbox', 'date', 'time', 'other',
})


class FormField(BaseModel):
    """One extracted question with locator metadata and validation constraints."""
    id: str
    section_id: str = 'section_1'
    text: str = ''
    type: FieldType = 'short_text'
    required: bool = False
    options: list[str] = Field(default_factory=list)
    row_options: list[str] = Field(default_factory=list)   # grid rows
    constraints: dict[str, Any] = Field(default_factory=dict)
    supported: bool = True
    locator: dict[str, Any] = Field(default_factory=dict)
    conditional: dict[str, Any] | None = None              # {"field":..,"op":..,"value":..}

    @field_validator('type', mode='after')
    @classmethod
    def _supported_flag(cls, v, info):
        return v


class FormSection(BaseModel):
    id: str
    title: str = ''
    index: int = 0


class FormSchema(BaseModel):
    """Reusable structured schema for inspected or authored forms."""
    title: str = ''
    url: str = ''
    sections: list[FormSection] = Field(default_factory=list)
    fields: list[FormField] = Field(default_factory=list)
    mode: Literal['inspection'] = 'inspection'
    scope: str = 'Read-only inspection; no answers or submissions'
    exported_at: str = Field(default_factory=timestamp)

    def field_ids(self) -> list[str]:
        return [f.id for f in self.fields]

    def unsupported_fields(self) -> list[FormField]:
        return [f for f in self.fields if not f.supported or f.type == 'unsupported']


class ValidationIssue(BaseModel):
    field_id: str
    code: str
    message: str


class ValidationReport(BaseModel):
    valid: bool = True
    errors: list[ValidationIssue] = Field(default_factory=list)
    required_missing: list[str] = Field(default_factory=list)
    answered: int = 0
    total: int = 0
    required_total: int = 0
    required_answered: int = 0
    unsupported: list[str] = Field(default_factory=list)

    @property
    def coverage(self) -> float:
        return round(self.answered / self.total, 3) if self.total else 0.0

    @property
    def required_coverage(self) -> float:
        return round(self.required_answered / self.required_total, 3) if self.required_total else 1.0


# --------------------------------------------------------------------------- #
# Planning / actions
# --------------------------------------------------------------------------- #
ActionName = Literal[
    'open_url', 'read_page', 'extract_fields', 'locate_field', 'click', 'type_text',
    'select_option', 'check', 'scroll', 'next_section', 'screenshot', 'validate_field',
    'observe_state', 'verify_completion', 'submit_form',
]

ALLOWED_ACTIONS: frozenset[str] = frozenset(ActionName.__args__)  # type: ignore[attr-defined]


class ActionSpec(BaseModel):
    """A single permission-checked action requested by the planning loop."""
    action: ActionName
    target: str | None = None
    value: Any = None
    section: str | None = None
    reason: str = ''  # concise observable decision summary (never private reasoning)

    @field_validator('reason', mode='after')
    @classmethod
    def _trim(cls, v: str) -> str:
        return (v or '')[:400]


class ActionResult(BaseModel):
    action: str
    status: Literal['completed', 'failed', 'skipped'] = 'completed'
    detail: str = ''
    duration_ms: int = 0
    screenshot: str | None = None
    error_class: str | None = None


# --------------------------------------------------------------------------- #
# Execution events
# --------------------------------------------------------------------------- #
ExecutionMode = Literal['inspection', 'benchmark', 'genuine_assist', 'task', 'skill_qa']


class ExecutionEvent(BaseModel):
    id: int | None = None
    run_id: str
    agent_id: str = ''
    task_id: str | None = None
    ts: str = Field(default_factory=timestamp)
    mode: ExecutionMode = 'task'
    action: str
    target: str | None = None
    status: str = 'completed'
    duration_ms: int = 0
    retry: int = 0
    error_class: str | None = None
    screenshot: str | None = None
    summary: str = ''

    def cmd_line(self) -> str:
        """Readable CMD-style log line, e.g. ``AGENT | STARTED | agent=QA-01``."""
        parts = [self.action.upper(), self.status.upper()]
        if self.agent_id:
            parts.append(f'agent={self.agent_id}')
        if self.target:
            parts.append(f'{self.target[:48]}')
        if self.error_class:
            parts.append(f'error={self.error_class}')
        if self.duration_ms:
            parts.append(f'{self.duration_ms}ms')
        return ' | '.join(parts)


# --------------------------------------------------------------------------- #
# Agent passport
# --------------------------------------------------------------------------- #
class AgentPassport(BaseModel):
    id: str = ''
    name: str = Field(min_length=1, max_length=100)
    role: str = Field(min_length=1, max_length=100)
    age: int | None = Field(default=None, ge=0, le=120)
    occupation: str = ''
    hobbies: str = ''          # interests
    description: str = ''
    knowledge: str = ''
    system_instructions: str = ''
    llm_provider: str = ''
    llm_model: str = ''
    status: Literal['active', 'archived'] = 'active'
    created_at: str = ''
    updated_at: str = ''


# --------------------------------------------------------------------------- #
# Benchmarks
# --------------------------------------------------------------------------- #
class BenchmarkSpec(BaseModel):
    """A configurable questionnaire definition used by the isolated benchmark."""
    name: str = Field(min_length=1, max_length=200)
    description: str = ''
    instructions: str = ''
    sections: list[FormSection] = Field(default_factory=list)
    fields: list[FormField] = Field(default_factory=list)
    builtin: bool = False
    created_at: str = Field(default_factory=timestamp)

    def to_schema(self) -> FormSchema:
        return FormSchema(title=self.name, sections=self.sections, fields=self.fields,
                          scope='Isolated agent benchmark fixture')


class AnswerSet(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)
    source: Literal['llm_synthetic', 'respondent'] = 'llm_synthetic'


class ComparisonRow(BaseModel):
    agent_id: str
    name: str
    completed: bool = False
    verified: bool = False
    valid_answer_pct: float = 0.0
    required_coverage: float = 0.0
    sections_completed: int = 0
    sections_total: int = 0
    actions: int = 0
    failed_actions: int = 0
    recoveries: int = 0
    duration_ms: int = 0
    llm_ms: int = 0
    tokens: int | None = None
    error: str | None = None


# --------------------------------------------------------------------------- #
# LLM provider settings
# --------------------------------------------------------------------------- #
class ProviderSettings(BaseModel):
    endpoint: str = 'http://127.0.0.1:31415/v1'
    model: str = 'auto'
    timeout: float = Field(default=90.0, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=6)
    temperature: float = Field(default=0.4, ge=0, le=2)
    has_key: bool = False


class RuntimeSettings(BaseModel):
    """Execution settings for browsers, workers and limits."""
    browser_engine: Literal['auto', 'playwright', 'selenium'] = 'auto'
    headless: bool = True
    workers: int = Field(default=5, ge=1, le=10)
    execution_timeout_s: int = Field(default=300, ge=10, le=3600)
    max_actions: int = Field(default=60, ge=1, le=500)
    max_retries: int = Field(default=2, ge=0, le=5)
    log_level: Literal['debug', 'info', 'warning', 'error'] = 'info'
    log_sensitive: bool = False
