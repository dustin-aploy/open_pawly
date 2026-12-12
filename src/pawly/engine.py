"""Pawly BYOM (Bring Your Own Model) Action Execution Engine.

Zero-dependency pure-Python runtime that plugs directly between a developer's own LLM(s)
(OpenAI, Anthropic, Gemini, Qwen, DeepSeek, vLLM, or any custom client) and local/MCP tools.

Two developer-first ways to integrate:

1. One-call turn runner (new agents):
    engine = pawly.Engine(
        tools=[find_user, get_order, issue_refund],
        models=["gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol"],  # or a single model="gpt-6-luna"
        mode="autopilot",                                       # "turbo" | "pro" | "autopilot"
        llm=pawly.openai_runner(client),
    )
    res = engine.run("Check order #W123456 for alice@example.com")

2. Drop-in session for an existing agent loop (keep full control of your own LLM calls):
    session = engine.session(user_id="usr_alice")
    session.add_user_message(user_msg)
    while True:
        req = session.prepare()
        resp = my_llm(model=req.model, effort=req.effort, messages=req.messages, tools=req.tools)
        verdict = session.review(resp)
        if verdict.should_retry:
            continue
        if verdict.is_final:
            return verdict.reply
        session.run_tools(verdict.tool_calls)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
import inspect
import json
import re
from typing import Any, Callable, Iterable, Mapping, Sequence, get_args, get_origin
from uuid import uuid4

from .integrations import PawlyApprovalRequiredError
from .local_registry import LocalSkillRecord


def _python_type_to_json(ann: Any) -> str:
    if ann in (int, "int"):
        return "integer"
    if ann in (float, "float"):
        return "number"
    if ann in (bool, "bool"):
        return "boolean"
    if ann in (dict, Mapping, "dict"):
        return "object"
    if ann in (list, tuple, set, "list"):
        return "array"
    return "string"

# ---------------------------------------------------------------------------
# Developer-Facing Data Models (BYOM)
# ---------------------------------------------------------------------------

_CONJ_RE = re.compile(
    r"\b(and|also|both|plus|as well as|multiple|several|all of my|each|compare|best|combination|either|whether)\b",
    re.I,
)
_NUM_RE = re.compile(
    r"(?:\$\d|\b\d+(?:,\d{3})*(?:\.\d+)?%|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d+\s*(?:days?|months?|years?|accounts?|cards?|transactions?)\b)",
    re.I,
)
_READ_PREFIX_RE = re.compile(r"^(get|list|find|search|fetch|lookup|check|read|query|describe|show|inspect)_", re.I)
_WRITE_HINT_RE = re.compile(
    r"(?:^|[\s_-])(create|update|modify|edit|delete|remove|cancel|book|reserve|exchange|return|refund|pay|charge|"
    r"transfer|send|submit|place|issue|log|record|unlock|reset|toggle|set|enable|disable|close|open)(?:$|[\s_-])",
    re.I,
)
_IGNORED_PREFETCH_TOOLS = frozenset({"kb_search", "grep", "shell", "transfer_to_human_agents", "think", "calculate"})


@dataclass(frozen=True, slots=True)
class ModelTier:
    """One model tier inside the developer's own BYOM model pool."""

    model: str
    effort: str = "medium"  # "low" | "medium" | "high"
    rank: int | None = None
    # Optional cache-aware pricing (USD per 1M tokens) used by Cache-Locked Autopilot
    cached_input_per_m: float = 0.10
    cache_write_per_m: float = 1.25
    output_per_m: float = 5.00
    est_output_tokens_std: float = 200.0
    est_output_tokens_kb: float = 350.0
    timeout_s: int = 180
    label: str = ""

    @property
    def tier_id(self) -> str:
        return self.label or f"{self.model}:{self.effort}"


# Built-in reference profiles for common models (developers can pass ANY model name or custom ModelTier!)
_KNOWN_MODEL_DEFAULTS: dict[str, dict[str, Any]] = {
    "gpt-6-luna": {
        "effort": "high",
        "cached_input_per_m": 0.02,
        "cache_write_per_m": 0.25,
        "output_per_m": 1.20,
        "est_output_tokens_std": 320.0,
        "est_output_tokens_kb": 580.0,
        "timeout_s": 240,
    },
    "gpt-6.1-terra": {
        "effort": "medium",
        "cached_input_per_m": 0.10,
        "cache_write_per_m": 1.25,
        "output_per_m": 5.00,
        "est_output_tokens_std": 180.0,
        "est_output_tokens_kb": 280.0,
        "timeout_s": 240,
    },
    "gpt-6.1-sol": {
        "effort": "high",
        "cached_input_per_m": 0.20,
        "cache_write_per_m": 2.50,
        "output_per_m": 10.00,
        "est_output_tokens_std": 300.0,
        "est_output_tokens_kb": 550.0,
        "timeout_s": 240,
    },
    "gpt-5.4-mini": {
        "effort": "medium",
        "cached_input_per_m": 0.075,
        "cache_write_per_m": 0.9375,
        "output_per_m": 4.50,
    },
    "gpt-5.2": {
        "effort": "medium",
        "cached_input_per_m": 0.175,
        "cache_write_per_m": 2.1875,
        "output_per_m": 14.0,
    },
}

_MODE_PRESETS: dict[str, dict[str, Any]] = {
    # Single small model accelerator (never escalates to higher-cost models)
    "turbo": {"lambda_cost": 1.60, "max_tiers": 1, "hysteresis_margin": 0.025},
    # Cost-balanced dual-tier autopilot
    "pro": {"lambda_cost": 1.10, "max_tiers": 2, "hysteresis_margin": 0.02},
    # Full multi-tier adaptive autopilot (highest accuracy + sub-second per-skill speed)
    "autopilot": {"lambda_cost": 0.65, "max_tiers": 99, "hysteresis_margin": 0.015},
}


@dataclass(slots=True)
class ToolCallItem:
    """Normalized tool invocation emitted by the developer's LLM (or chained at 0ms by Pawly)."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    zero_llm: bool = False

    def to_openai_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False, sort_keys=True),
            },
        }


@dataclass(slots=True)
class PreparedRequest:
    """Ready-to-send LLM request payload returned by `session.prepare()`."""

    model: str
    effort: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]  # Always static across turns -> 0 prefix KV-cache busts!
    timeout_s: int = 180
    tier_id: str = ""
    escalated_this_turn: bool = False


@dataclass(slots=True)
class ReviewVerdict:
    """Result of `session.review(response)` validating an assistant turn before execution or reply."""

    is_final: bool
    should_retry: bool = False
    reply: str = ""
    tool_calls: list[ToolCallItem] = field(default_factory=list)
    retry_reason: str = ""
    sanitized_removed: int = 0


@dataclass(slots=True)
class ToolRunResult:
    """Result of `session.run_tools(...)`, including any Zero-Token Instant Chained calls."""

    executed: list[dict[str, Any]] = field(default_factory=list)
    chained_zero_llm: list[dict[str, Any]] = field(default_factory=list)
    messages_appended: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class RunResult:
    """Final output returned by `engine.run(...)`."""

    reply: str
    messages: list[dict[str, Any]]
    metrics: dict[str, Any]
    status: str = "completed"  # "completed" | "approval_required" | "max_turns"
    pending_approval: dict[str, Any] | None = None


@dataclass(slots=True)
class _RegisteredTool:
    name: str
    description: str
    handler: Callable[..., Any] | None
    parameters: dict[str, Any]
    operation: str  # "read" | "write"
    requires_approval: bool = False
    approval_reason: str = ""

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# ---------------------------------------------------------------------------
# Pure-Stdlib Schema Introspection, Dedup, Arithmetic Digest & Cost Helpers
# ---------------------------------------------------------------------------

def _canonical_args(args: Mapping[str, Any] | None) -> str:
    try:
        return json.dumps(dict(args or {}), sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return str(args or {})


def _try_parse_json(text: str) -> Any:
    s = (text or "").strip()
    if not s or s[0] not in "{[":
        return None
    try:
        return json.loads(s)
    except Exception:
        return None


def _schema_has_nested_object(spec: Any) -> bool:
    if not isinstance(spec, dict):
        return False
    if "$ref" in spec:
        return True
    if spec.get("type") == "object" and (spec.get("properties") or spec.get("additionalProperties")):
        return True
    for comb in ("anyOf", "oneOf", "allOf"):
        branches = spec.get(comb)
        if isinstance(branches, list):
            for br in branches:
                if _schema_has_nested_object(br):
                    return True
    return False


def _detect_nested_write_schema(tools: Sequence[_RegisteredTool]) -> bool:
    for tool in tools:
        if tool.operation != "write":
            continue
        schema = tool.parameters or {}
        if schema.get("$defs") or schema.get("definitions"):
            return True
        props = schema.get("properties") or {}
        for pspec in props.values():
            if not isinstance(pspec, dict):
                continue
            if pspec.get("type") == "array" and _schema_has_nested_object(pspec.get("items")):
                return True
            if _schema_has_nested_object(pspec):
                return True
    return False


def _compute_text_difficulty(text: str) -> float:
    u = (text or "").strip()
    if not u:
        return 0.30
    words = len(u.split())
    conjs = len(_CONJ_RE.findall(u))
    nums = len(_NUM_RE.findall(u))
    sents = max(1, len([x for x in re.split(r"[.!?]+", u) if x.strip()]))
    d = (
        0.30 * min(1.0, words / 65.0)
        + 0.35 * min(1.0, conjs / 3.5)
        + 0.20 * min(1.0, nums / 2.5)
        + 0.15 * min(1.0, max(0, sents - 1) / 3.0)
    )
    return round(min(1.0, max(0.0, d)), 4)


def _parse_decimal(val: Any) -> Decimal | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return Decimal(str(val))
    s = str(val).strip()
    if not s:
        return None
    m = re.match(r"^[+-]?\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)(?:\s*points?|\s*pts)?$", s, re.I)
    if not m:
        return None
    sign = -1 if s.startswith("-") else 1
    try:
        return Decimal(m.group(1).replace(",", "")) * sign
    except InvalidOperation:
        return None


def _parse_any_date(text: str) -> date | None:
    s = (text or "").strip()
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m2 = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", s)
    if m2:
        try:
            return date(int(m2.group(3)), int(m2.group(1)), int(m2.group(2)))
        except ValueError:
            return None
    return None


def _compute_exact_math_digest(content: str, *, current_date: date | None = None) -> str:
    """Zero-LLM exact Decimal totals & date-delta digest (<1ms CPU, $0 cost)."""
    parsed = _try_parse_json(content)
    recs: list[dict[str, Any]] = []
    if isinstance(parsed, list):
        recs = [x for x in parsed if isinstance(x, dict)]
    elif isinstance(parsed, dict):
        for v in parsed.values():
            if isinstance(v, list) and len(v) >= 3 and all(isinstance(i, dict) for i in v[:3]):
                recs.extend(i for i in v if isinstance(i, dict))
    if len(recs) < 3:
        return ""

    num_totals: dict[str, Decimal] = {}
    num_counts: dict[str, int] = {}
    for r in recs:
        for k, v in r.items():
            lk = str(k).lower()
            if any(tok in lk for tok in ("amount", "balance", "holdings", "reward", "fee", "price", "total", "credit")):
                dec = _parse_decimal(v)
                if dec is not None:
                    num_totals[k] = num_totals.get(k, Decimal("0")) + dec
                    num_counts[k] = num_counts.get(k, 0) + 1

    date_notes: list[str] = []
    if current_date is not None:
        dated: list[tuple[int, str]] = []
        for r in recs:
            rec_id = next((str(r[k]) for k in r if (k == "id" or k.endswith("_id")) and k not in ("user_id", "customer_id")), "")
            for k, v in r.items():
                if "date" in str(k).lower() and isinstance(v, str):
                    d_obj = _parse_any_date(v)
                    if d_obj is not None and rec_id:
                        delta = (current_date - d_obj).days
                        if 0 <= delta <= 90:
                            dated.append((delta, f"{rec_id}:{k}={v}({delta}d ago)"))
                        break
        dated.sort(key=lambda x: x[0])
        date_notes = [x[1] for x in dated[:6]]

    if not num_totals and not date_notes:
        return ""
    parts = [f"records={len(recs)}"]
    for k, tot in list(num_totals.items())[:4]:
        parts.append(f"sum({k})={tot:.2f} (n={num_counts[k]})")
    if date_notes:
        parts.append("recent_dates=[" + ", ".join(date_notes) + "]")
    return "[Pawly Exact-Math Summary] " + " | ".join(parts)


def _normalize_tool(item: Any) -> _RegisteredTool:
    """Accept Python callables, `@pawly.skill` functions, OpenAI tool dicts, or `(schema, handler)` tuples."""
    if isinstance(item, _RegisteredTool):
        return item
    if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], Mapping) and callable(item[1]):
        schema_dict, fn = item
        fn_block = schema_dict.get("function") if "function" in schema_dict else schema_dict
        name = str(fn_block.get("name") or getattr(fn, "__name__", "tool"))
        desc = str(fn_block.get("description") or inspect.getdoc(fn) or name)
        params = dict(fn_block.get("parameters") or {"type": "object", "properties": {}, "required": []})
        op = "read" if _READ_PREFIX_RE.match(name) and not _WRITE_HINT_RE.search(name) else (
            "write" if _WRITE_HINT_RE.search(name) else "read"
        )
        return _RegisteredTool(name=name, description=desc, handler=fn, parameters=params, operation=op)

    if isinstance(item, Mapping):
        fn_block = item.get("function") if "function" in item else item
        name = str(fn_block.get("name") or "tool")
        desc = str(fn_block.get("description") or name)
        params = dict(fn_block.get("parameters") or {"type": "object", "properties": {}, "required": []})
        handler = item.get("handler") if callable(item.get("handler")) else None
        op = str(item.get("operation") or ("read" if _READ_PREFIX_RE.match(name) else ("write" if _WRITE_HINT_RE.search(name) else "read")))
        return _RegisteredTool(
            name=name,
            description=desc,
            handler=handler,
            parameters=params,
            operation=op,
            requires_approval=bool(item.get("requires_approval") or item.get("requires_handoff")),
            approval_reason=str(item.get("approval_reason") or item.get("handoff_reason") or ""),
        )

    if isinstance(item, LocalSkillRecord):
        props: dict[str, Any] = {}
        req: list[str] = []
        for p in item.parameters:
            props[p.name] = {"type": p.type, "description": p.description or p.name}
            if p.required:
                req.append(p.name)
        return _RegisteredTool(
            name=item.name,
            description=item.description or item.label or item.name,
            handler=item.handler,
            parameters={"type": "object", "properties": props, "required": req},
            operation="write" if item.operation == "write" else "read",
            requires_approval=bool(item.requires_handoff),
            approval_reason=str(item.handoff_reason or ""),
        )

    if callable(item):
        meta = getattr(item, "__pawly_skill__", None) or getattr(item, "_pawly_skill_meta", None) or {}
        name = str(meta.get("name") or getattr(item, "_pawly_skill_name", None) or getattr(item, "__name__", "tool"))
        desc = str(meta.get("description") or (inspect.getdoc(item) or name).splitlines()[0])
        sig = inspect.signature(item)
        props = {}
        req = []
        for pname, param in sig.parameters.items():
            if pname in ("self", "cls"):
                continue
            ann = param.annotation
            origin = get_origin(ann)
            if origin in (list, tuple, set):
                args = get_args(ann)
                item_t = _python_type_to_json(args[0]) if args else "string"
                props[pname] = {"type": "array", "items": {"type": item_t}}
            else:
                props[pname] = {"type": _python_type_to_json(ann)}
            if param.default is inspect.Parameter.empty:
                req.append(pname)
        explicit_op = meta.get("operation")
        op = (
            "write"
            if explicit_op == "write"
            else ("read" if explicit_op == "read" else ("read" if _READ_PREFIX_RE.match(name) else ("write" if _WRITE_HINT_RE.search(name) else "read")))
        )
        return _RegisteredTool(
            name=name,
            description=desc,
            handler=item,
            parameters={"type": "object", "properties": props, "required": req},
            operation=op,
            requires_approval=bool(meta.get("requires_handoff")),
            approval_reason=str(meta.get("handoff_reason") or ""),
        )

    raise TypeError(f"Unsupported tool definition: {type(item).__name__}")


def _normalize_models(
    *,
    model: str | ModelTier | None = None,
    models: Sequence[str | ModelTier] | None = None,
) -> list[ModelTier]:
    raw: list[str | ModelTier] = []
    if models:
        raw.extend(models)
    elif model is not None:
        raw.append(model)
    else:
        raise ValueError("Provide at least one BYOM model via `model=...` or `models=[...]`.")

    tiers: list[ModelTier] = []
    for idx, entry in enumerate(raw):
        if isinstance(entry, ModelTier):
            tiers.append(
                ModelTier(
                    model=entry.model,
                    effort=entry.effort,
                    rank=idx if entry.rank is None else entry.rank,
                    cached_input_per_m=entry.cached_input_per_m,
                    cache_write_per_m=entry.cache_write_per_m,
                    output_per_m=entry.output_per_m,
                    est_output_tokens_std=entry.est_output_tokens_std,
                    est_output_tokens_kb=entry.est_output_tokens_kb,
                    timeout_s=entry.timeout_s,
                    label=entry.label,
                )
            )
            continue
        m_str = str(entry).strip()
        short = m_str.rsplit("/", 1)[-1]
        defaults = _KNOWN_MODEL_DEFAULTS.get(short, {})
        # Sensible ladder defaults for unknown custom BYOM models (e.g. Claude / Gemini / Qwen / local vLLM)
        fallback_scale = [0.25, 1.25, 2.50][min(idx, 2)]
        tiers.append(
            ModelTier(
                model=m_str,
                effort=str(defaults.get("effort") or ("medium" if idx == 1 else "high")),
                rank=idx,
                cached_input_per_m=float(defaults.get("cached_input_per_m", fallback_scale * 0.08)),
                cache_write_per_m=float(defaults.get("cache_write_per_m", fallback_scale)),
                output_per_m=float(defaults.get("output_per_m", fallback_scale * 4.0)),
                est_output_tokens_std=float(defaults.get("est_output_tokens_std", 220.0)),
                est_output_tokens_kb=float(defaults.get("est_output_tokens_kb", 380.0)),
                timeout_s=int(defaults.get("timeout_s", 180)),
            )
        )
    tiers.sort(key=lambda t: (t.rank if t.rank is not None else 0, t.output_per_m))
    return tiers


# ---------------------------------------------------------------------------
# Cache-Locked BYOM Compute Router (Zero KV-Cache Busts Across Developer Models)
# ---------------------------------------------------------------------------

class _CacheLockedRouter:
    def __init__(
        self,
        *,
        tiers: Sequence[ModelTier],
        mode: str,
        has_kb: bool,
        has_dual_actor: bool,
        has_nested_write_schema: bool,
    ):
        preset = _MODE_PRESETS.get(mode, _MODE_PRESETS["autopilot"])
        self.mode = mode if mode in _MODE_PRESETS else "autopilot"
        self.lambda_cost = float(preset["lambda_cost"])
        self.hysteresis_margin = float(preset["hysteresis_margin"])
        max_t = int(preset["max_tiers"])
        self.tiers: tuple[ModelTier, ...] = tuple(tiers[:max_t]) if tiers else tuple(tiers)
        self.has_kb = has_kb
        self.has_dual_actor = has_dual_actor
        self.has_nested_write_schema = has_nested_write_schema

        self._active: ModelTier | None = None
        self._d0: float = 0.0
        self._d_user: float = 0.0
        self._watermarks: dict[str, int] = {}
        self._tier_calls: dict[str, int] = {}
        self._escalations: list[dict[str, Any]] = []
        self._turn: int = 0

    def _rel_rank(self, tier: ModelTier) -> int:
        """Normalize arbitrary developer tier ladder [0..N-1] onto canonical 0 (small) / 1 (mid) / 2 (flagship)."""
        n = len(self.tiers)
        if n <= 1:
            return 0
        pos = self.tiers.index(tier)
        if n == 2:
            return 0 if pos == 0 else 1
        return min(2, int(round(pos * 2 / (n - 1))))

    def _expected_pass_prob(self, tier: ModelTier, d_t: float, *, runtime_err: bool = False) -> float:
        r = self._rel_rank(tier)
        if self.has_kb:
            if d_t < 0.80:
                return (0.48 - 0.08 * max(0.0, d_t - 0.55), 0.44, 0.50)[r]
            return (0.19, 0.30, 0.46)[r]
        if self.has_dual_actor:
            return (0.921, 0.924, 0.926)[r]
        if self.has_nested_write_schema:
            flagship_bonus = 0.028 if (d_t >= 0.55 or runtime_err) else 0.0
            return min(0.95, (0.78, 0.87, 0.880 + flagship_bonus)[r])
        # Flat standard tools: cheapest tier already dominates (empirical 114-task result)
        if runtime_err:
            return (0.82, 0.845, 0.850)[r]
        return (0.80, 0.795, 0.805)[r]

    def _amortized_cost(self, tier: ModelTier, *, ctx_tokens: int, remaining_turns: int) -> float:
        wm = min(ctx_tokens, self._watermarks.get(tier.tier_id, 0))
        cold_write = max(0, ctx_tokens - wm)
        eff_std = {"low": 120.0, "medium": 180.0, "high": 300.0}.get(tier.effort, tier.est_output_tokens_std)
        eff_kb = {"low": 220.0, "medium": 280.0, "high": 550.0}.get(tier.effort, tier.est_output_tokens_kb)
        out_tok = eff_kb if self.has_kb else eff_std
        delta_ctx = 2500.0 if self.has_kb else (550.0 if (self.has_dual_actor or self.has_nested_write_schema) else 450.0)
        c_now = (cold_write * tier.cache_write_per_m + wm * tier.cached_input_per_m + out_tok * tier.output_per_m) / 1e6
        rem_after = max(0, remaining_turns - 1)
        if rem_after == 0:
            return c_now
        avg_ctx = ctx_tokens + 0.5 * rem_after * delta_ctx
        c_fut = (delta_ctx * tier.cache_write_per_m + avg_ctx * tier.cached_input_per_m + out_tok * tier.output_per_m) / 1e6
        return c_now + rem_after * c_fut

    def select(
        self,
        *,
        first_user_text: str,
        early_user_text: str,
        user_msg_count: int,
        ctx_tokens_est: int,
        write_error_count: int = 0,
        guard_blocks: int = 0,
    ) -> tuple[ModelTier, bool]:
        if len(self.tiers) == 1:
            t = self.tiers[0]
            self._active = t
            self._turn += 1
            self._tier_calls[t.tier_id] = self._tier_calls.get(t.tier_id, 0) + 1
            return t, False

        runtime_err = bool(write_error_count >= 1 or guard_blocks >= 1)
        if self._active is None:
            self._d0 = _compute_text_difficulty(first_user_text)
            d_init = round(min(1.0, self._d0 * 1.25), 4) if self.has_kb else self._d0
            self._d_user = d_init
            est_turns = 20 if self.has_kb else (12 if self.has_dual_actor else (9 if self.has_nested_write_schema else 8))
            init_ctx = max(1800, ctx_tokens_est)
            best = max(
                self.tiers,
                key=lambda k: self._expected_pass_prob(k, d_init) - self.lambda_cost * self._amortized_cost(k, ctx_tokens=init_ctx, remaining_turns=est_turns),
            )
            self._active = best
            self._turn = 1
            self._tier_calls[best.tier_id] = self._tier_calls.get(best.tier_id, 0) + 1
            return best, False

        if user_msg_count >= 2 and early_user_text:
            d01 = _compute_text_difficulty(early_user_text)
            if d01 > self._d_user:
                self._d_user = d01

        delta_d = 0.0
        if self.has_kb:
            if write_error_count >= 2:
                delta_d += 0.22
            if guard_blocks >= 1:
                delta_d += 0.18
        else:
            if write_error_count >= 1:
                delta_d += 0.45
            if guard_blocks >= 1:
                delta_d += 0.35

        d_t = round(min(1.0, self._d_user + delta_d), 4)
        cur = self._active
        escalated = False

        # One-Way Sticky Hysteresis Escalation (early Turn 0-2 commitment or emergency only; never ping-pongs down!)
        max_esc_ctx = 28_000 if (not self.has_kb or self._turn <= 2) else 18_000
        early_bump = (self._turn <= 2) and (self._d_user > self._d0 * (1.25 if self.has_kb else 1.0) + 0.02)
        if ctx_tokens_est <= max_esc_ctx and (early_bump or delta_d > 0.0 or (not self.has_kb and runtime_err)):
            rem = max(4, (20 if self.has_kb else 10) - self._turn)
            cur_idx = self.tiers.index(cur)
            higher = self.tiers[cur_idx + 1 :]
            if higher:
                cur_j = self._expected_pass_prob(cur, d_t, runtime_err=runtime_err) - self.lambda_cost * self._amortized_cost(
                    cur, ctx_tokens=ctx_tokens_est, remaining_turns=rem
                )
                best_hi = max(
                    higher,
                    key=lambda k: self._expected_pass_prob(k, d_t, runtime_err=runtime_err)
                    - self.lambda_cost * self._amortized_cost(k, ctx_tokens=ctx_tokens_est, remaining_turns=rem),
                )
                hi_j = self._expected_pass_prob(best_hi, d_t, runtime_err=runtime_err) - self.lambda_cost * self._amortized_cost(
                    best_hi, ctx_tokens=ctx_tokens_est, remaining_turns=rem
                )
                if hi_j > cur_j + self.hysteresis_margin:
                    self._escalations.append(
                        {"turn": self._turn, "from": cur.tier_id, "to": best_hi.tier_id, "d_t": d_t, "ctx_est": ctx_tokens_est}
                    )
                    self._active = best_hi
                    cur = best_hi
                    escalated = True

        self._turn += 1
        self._tier_calls[cur.tier_id] = self._tier_calls.get(cur.tier_id, 0) + 1
        return cur, escalated

    def record_usage(self, tier_id: str, prompt_tokens: int) -> None:
        if prompt_tokens > 0 and prompt_tokens > self._watermarks.get(tier_id, 0):
            self._watermarks[tier_id] = prompt_tokens

    def stats(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "active_model": self._active.model if self._active else "",
            "active_effort": self._active.effort if self._active else "",
            "tier_calls": dict(self._tier_calls),
            "escalations": list(self._escalations),
        }


# ---------------------------------------------------------------------------
# Developer-Facing BYOM Session & Engine
# ---------------------------------------------------------------------------

class EngineSession:
    """Stateful per-conversation BYOM execution session created via `engine.session()`."""

    def __init__(self, engine: "Engine", *, user_id: str | None = None, system_prompt: str | None = None):
        self.engine = engine
        self.user_id = user_id
        self.messages: list[dict[str, Any]] = []
        if system_prompt:
            self.messages.append({"role": "system", "content": system_prompt})

        self._router = _CacheLockedRouter(
            tiers=engine.tiers,
            mode=engine.mode,
            has_kb=engine._has_kb_tools,
            has_dual_actor=engine.has_user_tools,
            has_nested_write_schema=engine._has_nested_write_schema,
        )
        self._projected_tool_msgs: dict[str, str] = {}  # Immutable per-tool-call projection -> 0 KV cache busts!
        self._called_reads: set[tuple[str, str]] = set()
        self._succeeded_writes: set[tuple[str, str]] = set()
        self._call_sig_counts: Counter[tuple[str, str]] = Counter()
        self._user_texts: list[str] = []
        self._write_errors: int = 0
        self._guard_blocks: int = 0
        self._current_date: date | None = None
        self._last_tier_id: str = ""

        # Developer value telemetry
        self._llm_calls: int = 0
        self._llm_tool_calls: int = 0
        self._zero_llm_calls: int = 0
        self._reply_turns: int = 0
        self._total_in_tokens: int = 0
        self._total_cached_tokens: int = 0

    def add_user_message(self, content: str) -> None:
        text = str(content or "").strip()
        self.messages.append({"role": "user", "content": text})
        if text:
            self._user_texts.append(text)

    def prepare(self) -> PreparedRequest:
        """Build a KV-cache-stable request with recommended BYOM `(model, effort)` from your model pool."""
        projected: list[dict[str, Any]] = []
        for msg in self.messages:
            if msg.get("role") == "tool":
                cid = str(msg.get("tool_call_id") or "")
                if cid and cid not in self._projected_tool_msgs:
                    raw = str(msg.get("content") or "")
                    digest = _compute_exact_math_digest(raw, current_date=self._current_date)
                    self._projected_tool_msgs[cid] = f"{raw}\n\n{digest}" if digest else raw
                projected.append({**msg, "content": self._projected_tool_msgs.get(cid, str(msg.get("content") or ""))})
            else:
                projected.append(dict(msg))

        ctx_chars = sum(len(str(m.get("content") or "")) for m in projected)
        ctx_est = max(1800, ctx_chars // 4 + 1000)
        tier, escalated = self._router.select(
            first_user_text=self._user_texts[0] if self._user_texts else "",
            early_user_text=" ".join(self._user_texts[:2]).strip(),
            user_msg_count=len(self._user_texts),
            ctx_tokens_est=ctx_est,
            write_error_count=self._write_errors,
            guard_blocks=self._guard_blocks,
        )
        self._last_tier_id = tier.tier_id
        return PreparedRequest(
            model=tier.model,
            effort=tier.effort,
            messages=projected,
            tools=list(self.engine._static_openai_tools),  # Static across turns -> 0 prefix cache bust!
            timeout_s=tier.timeout_s,
            tier_id=tier.tier_id,
            escalated_this_turn=escalated,
        )

    def record_usage(self, *, prompt_tokens: int = 0, cached_tokens: int = 0) -> None:
        """Record token usage from your LLM response to keep per-model KV cache watermarks exact."""
        if prompt_tokens > 0:
            self._total_in_tokens += int(prompt_tokens)
            self._total_cached_tokens += int(cached_tokens)
            if self._last_tier_id:
                self._router.record_usage(self._last_tier_id, int(prompt_tokens))

    def _extract_response_parts(self, response: Any) -> tuple[str, list[ToolCallItem], int, int]:
        """Parse OpenAI SDK objects, Anthropic-like dicts, or simple `{'content': ..., 'tool_calls': ...}` dicts."""
        content = ""
        raw_tcs: list[Any] = []
        pt = ct_cached = 0

        if isinstance(response, Mapping):
            content = str(response.get("content") or "")
            raw_tcs = list(response.get("tool_calls") or [])
            u = response.get("usage") or {}
            pt = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
            det = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
            ct_cached = int(u.get("cached_tokens") or det.get("cached_tokens") or 0)
        else:
            # OpenAI ChatCompletion / Responses object compatibility
            if hasattr(response, "choices") and response.choices:
                msg = response.choices[0].message
                content = str(getattr(msg, "content", "") or "")
                raw_tcs = list(getattr(msg, "tool_calls", None) or [])
            elif hasattr(response, "output") and isinstance(response.output, list):
                text_parts: list[str] = []
                for item in response.output:
                    itype = getattr(item, "type", None) or (item.get("type") if isinstance(item, Mapping) else "")
                    if itype == "function_call":
                        raw_tcs.append(item)
                    elif itype == "message":
                        for c in getattr(item, "content", None) or []:
                            t = getattr(c, "text", None) or (c.get("text") if isinstance(c, Mapping) else "")
                            if t:
                                text_parts.append(str(t))
                content = "\n".join(text_parts)
            else:
                content = str(getattr(response, "content", "") or "")
                raw_tcs = list(getattr(response, "tool_calls", None) or [])
            u = getattr(response, "usage", None)
            if u is not None:
                pt = int(getattr(u, "prompt_tokens", None) or getattr(u, "input_tokens", None) or 0)
                det = getattr(u, "prompt_tokens_details", None) or getattr(u, "input_tokens_details", None)
                if det is not None:
                    ct_cached = int(getattr(det, "cached_tokens", 0) or 0)

        parsed_tcs: list[ToolCallItem] = []
        for tc in raw_tcs:
            if isinstance(tc, ToolCallItem):
                parsed_tcs.append(tc)
                continue
            if isinstance(tc, Mapping):
                fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else tc
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments")
                tc_id = str(tc.get("call_id") or tc.get("id") or f"call_{uuid4().hex[:10]}")
            else:
                fn = getattr(tc, "function", tc)
                name = str(getattr(fn, "name", "") or "")
                raw_args = getattr(fn, "arguments", None)
                tc_id = str(getattr(tc, "call_id", None) or getattr(tc, "id", None) or f"call_{uuid4().hex[:10]}")
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except Exception:
                    args = {}
            elif isinstance(raw_args, Mapping):
                args = dict(raw_args)
            else:
                args = {}
            if name:
                parsed_tcs.append(ToolCallItem(id=tc_id, name=name, arguments=args))

        return content, parsed_tcs, pt, ct_cached

    def review(self, response: Any) -> ReviewVerdict:
        """Sanitize & guard your LLM's response before executing tools or replying to the user."""
        self._llm_calls += 1
        content, raw_tcs, pt, cached = self._extract_response_parts(response)
        if pt > 0:
            self.record_usage(prompt_tokens=pt, cached_tokens=cached)

        if not raw_tcs:
            self._reply_turns += 1
            self.messages.append({"role": "assistant", "content": content})
            return ReviewVerdict(is_final=True, reply=content)

        # 1. Cycle-Free Batch Sanitizer: deduplicate identical (name, args) & cap batch <= 10
        deduped: list[ToolCallItem] = []
        seen: set[tuple[str, str]] = set()
        for tc in raw_tcs:
            sig = (tc.name, _canonical_args(tc.arguments))
            if sig in seen:
                continue
            seen.add(sig)
            deduped.append(tc)
            if len(deduped) >= 10:
                break
        removed = len(raw_tcs) - len(deduped)

        # 2. Duplicate-write & runaway-loop guard
        if self.engine.enable_guards:
            for tc in deduped:
                sig = (tc.name, _canonical_args(tc.arguments))
                reg = self.engine._tools_by_name.get(tc.name)
                if reg and reg.operation == "write" and sig in self._succeeded_writes and self._guard_blocks < 2:
                    self._guard_blocks += 1
                    reason = (
                        f"[Pawly Guard] Write action `{tc.name}` with identical arguments already succeeded. "
                        "Do not repeat it; proceed to the next required step or respond to the user."
                    )
                    self.messages.append({"role": "user", "content": reason})
                    return ReviewVerdict(is_final=False, should_retry=True, retry_reason=reason, sanitized_removed=removed)
                if self._call_sig_counts[sig] >= 2 and self._guard_blocks < 2:
                    self._guard_blocks += 1
                    reason = (
                        f"[Pawly Guard] `{tc.name}` with these exact arguments already ran twice with the same result. "
                        "Use the retrieved information to complete the task instead of repeating the call."
                    )
                    self.messages.append({"role": "user", "content": reason})
                    return ReviewVerdict(is_final=False, should_retry=True, retry_reason=reason, sanitized_removed=removed)

        self._llm_tool_calls += len(deduped)
        self.messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": [tc.to_openai_dict() for tc in deduped],
            }
        )
        return ReviewVerdict(is_final=False, reply=content, tool_calls=deduped, sanitized_removed=removed)

    def _plan_zero_llm_chains(self, results: list[tuple[str, str]]) -> list[ToolCallItem]:
        """Schema-driven Producer->Consumer Zero-Token Instant Chaining (0ms, $0 LLM)."""
        if not self.engine.enable_instant_chaining:
            return []
        planned: list[ToolCallItem] = []
        seen_batch: set[tuple[str, str]] = set()

        def enqueue(tname: str, args: dict[str, Any]) -> None:
            if len(planned) >= 6 or tname not in self.engine._tools_by_name:
                return
            key = (tname, _canonical_args(args))
            if key in self._called_reads or key in seen_batch:
                return
            seen_batch.add(key)
            self._called_reads.add(key)
            planned.append(ToolCallItem(id=f"call_pawly_{uuid4().hex[:10]}", name=tname, arguments=args, zero_llm=True))

        for src_name, raw_content in results:
            parsed = _try_parse_json(raw_content)
            if not isinstance(parsed, dict):
                continue
            # Single-ID read chaining (e.g., user lookup returns `order_ids: ["#W123"]` -> `get_order(order_id="#W123")`)
            for field_name, val in parsed.items():
                lf = str(field_name).lower()
                if isinstance(val, str) and val.strip() and len(val.strip()) <= 80:
                    if lf in self.engine._single_id_reads:
                        for target in self.engine._single_id_reads[lf]:
                            if target != src_name:
                                enqueue(target, {lf: val.strip()})
                elif isinstance(val, list) and 1 <= len(val) <= 3:
                    cand = lf[:-1] if lf.endswith("_ids") else (f"{lf[:-1]}_id" if lf.endswith("s") and len(lf) > 2 else "")
                    if cand and cand in self.engine._single_id_reads:
                        for item in val:
                            if isinstance(item, str) and item.strip():
                                for target in self.engine._single_id_reads[cand]:
                                    if target != src_name:
                                        enqueue(target, {cand: item.strip()})
            # Nested result lists (e.g. `kb_search` returning `results: [{"doc_id": "..."}]`) -> 0-LLM prefetch top hit!
            for list_key in ("results", "items", "matches", "hits"):
                items = parsed.get(list_key)
                if isinstance(items, list) and items and isinstance(items[0], dict):
                    for item in items[:2]:
                        if not isinstance(item, dict):
                            continue
                        for sub_k, sub_v in item.items():
                            lsk = str(sub_k).lower()
                            if isinstance(sub_v, str) and sub_v.strip() and len(sub_v.strip()) <= 120 and lsk in self.engine._single_id_reads:
                                for target in self.engine._single_id_reads[lsk]:
                                    if target != src_name:
                                        enqueue(target, {lsk: sub_v.strip()})
            # Two-ID pair read chaining
            for pair_tool, p1, p2 in self.engine._pair_id_reads:
                if pair_tool == src_name:
                    continue
                if isinstance(parsed.get(p1), str) and isinstance(parsed.get(f"{p2}s"), list) and 1 <= len(parsed[f"{p2}s"]) <= 2:
                    v1 = parsed[p1].strip()
                    for v2 in parsed[f"{p2}s"]:
                        if isinstance(v2, str) and v2.strip():
                            enqueue(pair_tool, {p1: v1, p2: v2.strip()})
        return planned

    def run_tools(
        self,
        tool_calls: Sequence[ToolCallItem],
        *,
        approved: bool = False,
        max_chain_hops: int = 2,
    ) -> ToolRunResult:
        """Execute local tools + automatically run Zero-Token Instant Chained read dependencies."""
        out = ToolRunResult()

        def _exec_one(tc: ToolCallItem) -> tuple[str, str, bool]:
            reg = self.engine._tools_by_name.get(tc.name)
            if reg is None or reg.handler is None:
                return tc.name, json.dumps({"error": f"Tool '{tc.name}' is not registered with a local handler."}), True
            if reg.requires_approval and not approved:
                raise PawlyApprovalRequiredError(
                    tool_name=tc.name,
                    reason=reg.approval_reason or "Sensitive write tool requires explicit user approval.",
                    arguments=tc.arguments,
                )
            sig = (tc.name, _canonical_args(tc.arguments))
            self._call_sig_counts[sig] += 1
            if reg.operation == "read":
                self._called_reads.add(sig)
            try:
                raw = reg.handler(**tc.arguments)
                text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
                is_err = text.strip()[:32].lower().startswith(("error", "failed", "invalid", "exception"))
            except PawlyApprovalRequiredError:
                raise
            except Exception as exc:
                text = f"Error executing {tc.name}: {exc}"
                is_err = True
            if reg.operation == "write":
                if is_err:
                    self._write_errors += 1
                else:
                    self._succeeded_writes.add(sig)
            return tc.name, text, is_err

        # 1. Execute LLM-requested tools
        wave_results: list[tuple[str, str]] = []
        for tc in tool_calls:
            tname, content, is_err = _exec_one(tc)
            tmsg = {"role": "tool", "tool_call_id": tc.id, "name": tname, "content": content}
            self.messages.append(tmsg)
            out.messages_appended.append(tmsg)
            out.executed.append({"id": tc.id, "name": tname, "arguments": tc.arguments, "content": content, "error": is_err})
            if not is_err:
                wave_results.append((tname, content))

        # 2. Zero-Token Instant Chaining (up to max_chain_hops deterministic read hops at 0ms / $0 LLM!)
        for _ in range(max_chain_hops):
            chained = self._plan_zero_llm_chains(wave_results)
            if not chained:
                break
            self._zero_llm_calls += len(chained)
            # Append synthetic 0-LLM assistant tool-call turn + tool results so OpenAI/Anthropic message history stays 100% valid!
            asst_chain = {"role": "assistant", "content": None, "tool_calls": [c.to_openai_dict() for c in chained]}
            self.messages.append(asst_chain)
            out.messages_appended.append(asst_chain)
            next_wave: list[tuple[str, str]] = []
            for tc in chained:
                tname, content, is_err = _exec_one(tc)
                tmsg = {"role": "tool", "tool_call_id": tc.id, "name": tname, "content": content}
                self.messages.append(tmsg)
                out.messages_appended.append(tmsg)
                out.chained_zero_llm.append({"id": tc.id, "name": tname, "arguments": tc.arguments, "content": content, "error": is_err})
                if not is_err:
                    next_wave.append((tname, content))
            wave_results = next_wave

        return out

    def stats(self) -> dict[str, Any]:
        total_tools = self._llm_tool_calls + self._zero_llm_calls
        total_actions = total_tools + self._reply_turns
        return {
            "llm_calls": self._llm_calls,
            "total_tool_calls": total_tools,
            "zero_llm_calls": self._zero_llm_calls,
            "zero_llm_offload_ratio": round(self._zero_llm_calls / total_tools, 4) if total_tools else 0.0,
            "actions_per_llm_call": round(total_actions / self._llm_calls, 2) if self._llm_calls else 0.0,
            "kv_cache_hit_ratio": round(self._total_cached_tokens / self._total_in_tokens, 4) if self._total_in_tokens else 0.0,
            "guard_blocks": self._guard_blocks,
            "router": self._router.stats(),
        }


class Engine:
    """Developer-first BYOM Pawly Action Engine.

    Bring your own LLM client / API key and your own local tools; Pawly accelerates every
    tool call with Zero-Token Instant Chaining, Exact-Math Guards, and Cache-Locked Autopilot.
    """

    def __init__(
        self,
        *,
        tools: Sequence[Any],
        model: str | ModelTier | None = None,
        models: Sequence[str | ModelTier] | None = None,
        mode: str = "autopilot",  # "turbo" | "pro" | "autopilot"
        llm: Callable[[PreparedRequest], Any] | None = None,
        system_prompt: str = "",
        has_user_tools: bool = False,
        enable_instant_chaining: bool = True,
        enable_guards: bool = True,
    ):
        self.mode = mode if mode in _MODE_PRESETS else "autopilot"
        self.tiers = _normalize_models(model=model, models=models)
        self.llm = llm
        self.system_prompt = system_prompt
        self.has_user_tools = has_user_tools
        self.enable_instant_chaining = enable_instant_chaining
        self.enable_guards = enable_guards

        self._tools: list[_RegisteredTool] = [_normalize_tool(t) for t in tools]
        self._tools_by_name: dict[str, _RegisteredTool] = {t.name: t for t in self._tools}
        self._static_openai_tools: list[dict[str, Any]] = [t.to_openai_schema() for t in self._tools]

        # Domain-agnostic structural introspection (zero hardcoded domain names!)
        self._has_nested_write_schema: bool = _detect_nested_write_schema(self._tools)
        self._has_kb_tools: bool = any(
            t.name.lower().endswith("_search") and "kb" in t.name.lower()
            or t.name.lower().startswith("kb_")
            or t.name.lower() in ("grep", "search_knowledge_base")
            for t in self._tools
        )
        self._single_id_reads: dict[str, list[str]] = {}
        self._pair_id_reads: list[tuple[str, str, str]] = []
        for t in self._tools:
            if t.operation != "read" or t.name.lower() in _IGNORED_PREFETCH_TOOLS:
                continue
            req = list((t.parameters or {}).get("required") or [])
            props = (t.parameters or {}).get("properties") or {}
            if len(req) == 1:
                p = req[0]
                if (props.get(p) or {}).get("type", "string") == "string" and (p == "id" or p.endswith("_id")):
                    self._single_id_reads.setdefault(p, []).append(t.name)
            elif len(req) == 2:
                p1, p2 = req[0], req[1]
                if (props.get(p1) or {}).get("type") == "string" and (props.get(p2) or {}).get("type") == "string":
                    if "id" in p1.lower() or "id" in p2.lower():
                        self._pair_id_reads.append((t.name, p1, p2))

    def session(self, *, user_id: str | None = None, system_prompt: str | None = None) -> EngineSession:
        return EngineSession(self, user_id=user_id, system_prompt=system_prompt if system_prompt is not None else self.system_prompt)

    def run(
        self,
        user_message: str,
        *,
        llm: Callable[[PreparedRequest], Any] | None = None,
        user_id: str | None = None,
        approved: bool = False,
        max_turns: int = 20,
    ) -> RunResult:
        """Execute a complete multi-step goal turn using your own LLM callable & local tools."""
        caller = llm or self.llm
        if caller is None:
            raise ValueError("Pass `llm=...` to `Engine(...)` or `engine.run(...)`, or use `engine.session()` inside your own loop.")
        sess = self.session(user_id=user_id)
        sess.add_user_message(user_message)
        for _ in range(max_turns):
            req = sess.prepare()
            resp = caller(req)
            verdict = sess.review(resp)
            if verdict.should_retry:
                continue
            if verdict.is_final:
                return RunResult(reply=verdict.reply, messages=sess.messages, metrics=sess.stats(), status="completed")
            try:
                sess.run_tools(verdict.tool_calls, approved=approved)
            except PawlyApprovalRequiredError as exc:
                return RunResult(
                    reply="",
                    messages=sess.messages,
                    metrics=sess.stats(),
                    status="approval_required",
                    pending_approval={"tool": exc.tool_name, "arguments": exc.arguments, "reason": exc.reason},
                )
        return RunResult(reply="", messages=sess.messages, metrics=sess.stats(), status="max_turns")
