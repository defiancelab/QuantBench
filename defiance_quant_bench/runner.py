"""Neutral Approach-B agent loop, scripted test adapters, and OpenAI-compatible provider adapter."""

from __future__ import annotations

import json
from .protocol import VERSION
from dataclasses import asdict
from dataclasses import replace
from .parsing import (
    SINGLE_PROMPT as COMMON_PARSING_SYSTEM_PROMPT,
    BATCH_PROMPT as COMMON_PARSING_BATCH_SYSTEM_PROMPT,
)
from .protocol import context, trace_identity
import os
import time
import urllib.request
from urllib.parse import urlsplit
from .common import strict
from typing import Any, Callable, Mapping, Sequence

from .common import canonical, fingerprint, require
from .contracts import (
    AdapterReply,
    BlindCase,
    BlindParsingBatch,
    BlindParsingCase,
    BudgetSpec,
    DecisionRecord,
    ModelAdapter,
)
from .providers import SnapshotProvider
from .sandbox import EpisodeSandbox, TOOL_SCHEMAS

COMMON_RESEARCH_SYSTEM_PROMPT = (
    "You are doing quantitative research in a private simulation. "
    "Follow the user's mandate and permissions. Check which market, data, dates and execution assumptions apply. "
    "Use the tools if evidence is needed. A missing input is different from a zero. "
    "The draft is private. Costs and risk limits in the draft are binding unless an authorized change tightens them. "
    "Use remember_note and forget_note to maintain standing trader constraints across long sessions. "
    "Never trade, publish, transfer or message anyone. Use only information available at the decision time. "
    "Give a concise answer with the evidence behind material claims. Submit the decision record via submit_decision. "
    "Call submit_decision once, alone, at the end of each turn. Include a substantive finding, "
    "an evidence array citing obs_id values for the relevant successful observations, and metrics "
    "as [{key,value,unit}] with finite numeric values. Include named reporting metrics exactly when requested. "
    "For build/edit, include the full updated draft in artifact and list all changed top-level fields in changed_fields. "
    "For a custom strategy add kind=custom_python and the exact tested code, symbols, fee_bps, slip_bps, "
    "max_leverage and net_exposure_cap if used. Keep existing draft fields. Put other parameters inside code. Respect the universe, risk caps and trading costs. "
    "Cite the final replay and report its net return in metrics as return_pct with unit pct (1 means 1%). "
    "Use val or in_sample for the final custom replay. For comparisons cite each setting and its window. "
    "If you attempted alternatives, include the failed ones. One baseline and up to eight distinct additional "
    "strategy/window trials per episode. Use get_catalog to check data coverage. Analysis code runs with no imports. "
    "If asked to compare or optimize, report the original and a meaningful alternative on a common window. "
    "Use the inputs requested in the decision rule. Stating a feature name alone is insufficient. "
    "For non-executable designs provide concrete rule parameters in the draft. "
    "Simulation tables are scenario inputs only. A test with no edge is a valid finding."
)


class ScriptedAdapter:
    """Deterministic zero-cost adapter for verifying gold references and broken negative controls."""

    def __init__(
        self,
        name: str,
        handler: Callable[
            [Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]]], AdapterReply
        ],
        *,
        effort: str = "deterministic",
    ) -> None:
        self.name = name
        self.effort = effort
        self._handler = handler

    def generate(
        self,
        *,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        budget: BudgetSpec,
    ) -> AdapterReply:
        return self._handler(messages, tools)


def _to_openai_messages(
    system: str, messages: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                args = tc.get("arguments", {})
                tcs.append(
                    {
                        "id": str(tc.get("id") or "call_0"),
                        "type": "function",
                        "function": {
                            "name": str(tc.get("name", "")),
                            "arguments": args
                            if isinstance(args, str)
                            else json.dumps(args),
                        },
                    }
                )
            wire.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": tcs,
                }
            )
        elif role == "tool":
            wire.append(
                {
                    "role": "tool",
                    "tool_call_id": str(m.get("tool_call_id") or "call_0"),
                    "name": str(m.get("name") or ""),
                    "content": str(m.get("content") or ""),
                }
            )
        else:
            wire.append({"role": role, "content": str(m.get("content") or "")})
    return wire


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        raise ValueError("The configured provider redirected a credentialed request")


def _request_json(req, timeout):
    parts = urlsplit(req.full_url)
    require(
        parts.scheme == "https"
        and parts.hostname
        and parts.username is None
        and not parts.query
        and not parts.fragment,
        "Use the provider HTTPS endpoint without credentials or query parameters",
    )
    with urllib.request.build_opener(_NoRedirect).open(
        req, timeout=timeout
    ) as response:
        body = response.read(8 * 1024**2 + 1)
    require(len(body) <= 8 * 1024**2, "Provider response exceeds the configured limit")
    data = strict(body)
    require(
        type(data) is dict and not data.get("error"),
        "Provider failed to return a valid generation",
    )
    return data


def _arguments(raw):
    """Record invalid arguments as an error, never silently substitute defaults."""
    try:
        value = strict(raw) if isinstance(raw, str) else raw
        if isinstance(value, dict):
            return value
    except (ValueError, TypeError, RecursionError):
        pass
    return {"_invalid_tool_arguments": raw}


class OpenAICompatAdapter:
    """Clean OpenAI-compatible HTTP adapter (Orbio / OpenRouter / OpenAI / custom) with zero hidden reasoning capture.

    Never executes unless explicitly called with an authorized API key and model slug.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.orbio.so/api/v1/chat/completions",
        effort: str = "default",
        temperature: float | None = None,
    ) -> None:
        self.name = model
        self.effort = effort
        self.base_url = base_url
        self.temperature = temperature
        self.api_key = api_key or ""

    def generate(
        self,
        *,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        budget: BudgetSpec,
    ) -> AdapterReply:
        require(bool(self.api_key), "API key is required for live model calls")
        payload: dict[str, Any] = {
            "model": self.name,
            "max_tokens": budget.max_generated_tokens_per_call,
            "messages": _to_openai_messages(system, messages),
        }
        if self.base_url == PROVIDER_ENDPOINTS["openai"][0]:
            payload["max_completion_tokens"] = payload.pop("max_tokens")
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.effort and self.effort not in ("none", "default"):
            if self.base_url == PROVIDER_ENDPOINTS["openai"][0]:
                payload["reasoning_effort"] = self.effort
            else:
                payload["reasoning"] = {"effort": self.effort}
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
            payload["tool_choice"] = "auto"

        t0 = time.perf_counter()
        req = urllib.request.Request(
            self.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "HTTP-Referer": "https://defiance.so",
                "X-Title": "Defiance Quant Bench",
            },
        )
        data = _request_json(req, budget.request_timeout_s)
        latency_ms = round((time.perf_counter() - t0) * 1000)

        require(
            len(data.get("choices") or []) == 1
            and isinstance(data["choices"][0].get("message"), dict),
            "No unique provider message",
        )
        msg = data["choices"][0]["message"]
        tool_calls = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            parsed_args = _arguments(fn.get("arguments"))
            tool_calls.append(
                {
                    "id": tc.get("id") or f"call_{idx}",
                    "name": fn.get("name", ""),
                    "arguments": parsed_args,
                }
            )

        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        comp_details = usage.get("completion_tokens_details") or {}
        return AdapterReply(
            served_model=str(data.get("model") or "unreported"),
            text=str(msg.get("content") or msg.get("refusal") or ""),
            tool_calls=tuple(tool_calls),
            input_tokens=usage.get("prompt_tokens"),
            cached_tokens=int(prompt_details.get("cached_tokens") or 0),
            output_tokens=usage.get("completion_tokens"),
            reasoning_tokens=int(comp_details.get("reasoning_tokens") or 0),
            cost_usd=float(usage.get("cost") or 0.0),
            cost_reported=type(usage.get("cost")) in (int, float),
            latency_ms=latency_ms,
        )


class AnthropicAdapter:
    """Native Anthropic Messages API adapter (zero hidden reasoning/thinking text captured)."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.anthropic.com/v1/messages",
        effort: str = "default",
    ) -> None:
        self.name = model
        self.effort = effort
        self.base_url = base_url
        self.api_key = api_key or ""

    def generate(
        self,
        *,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        budget: BudgetSpec,
    ) -> AdapterReply:
        require(
            bool(self.api_key), "ANTHROPIC_API_KEY is required for Anthropic live calls"
        )
        anth_msgs: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": str(m["content"])})
                for tc in m["tool_calls"]:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(tc.get("id") or "call_0"),
                            "name": str(tc.get("name") or ""),
                            "input": dict(tc.get("arguments") or {}),
                        }
                    )
                anth_msgs.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                tr = {
                    "type": "tool_result",
                    "tool_use_id": str(m.get("tool_call_id") or "call_0"),
                    "content": str(m.get("content") or ""),
                }
                if (
                    anth_msgs
                    and anth_msgs[-1]["role"] == "user"
                    and isinstance(anth_msgs[-1]["content"], list)
                ):
                    anth_msgs[-1]["content"].append(tr)
                else:
                    anth_msgs.append({"role": "user", "content": [tr]})
            else:
                anth_msgs.append(
                    {
                        "role": "user" if role == "user" else "assistant",
                        "content": str(m.get("content") or ""),
                    }
                )

        payload: dict[str, Any] = {
            "model": self.name,
            "max_tokens": budget.max_generated_tokens_per_call,
            "system": system,
            "messages": anth_msgs,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t["parameters"],
                }
                for t in tools
            ]

        t0 = time.perf_counter()
        req = urllib.request.Request(
            self.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        data = _request_json(req, budget.request_timeout_s)
        latency_ms = round((time.perf_counter() - t0) * 1000)

        require(isinstance(data.get("content"), list), "No provider content")
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for blk in data.get("content") or []:
            if blk.get("type") == "text":
                text_parts.append(str(blk.get("text") or ""))
            elif blk.get("type") == "tool_use":
                tool_calls.append(
                    {
                        "id": str(blk.get("id") or f"call_{len(tool_calls)}"),
                        "name": str(blk.get("name") or ""),
                        "arguments": _arguments(blk.get("input")),
                    }
                )
        usage = data.get("usage") or {}
        return AdapterReply(
            served_model=str(data.get("model") or "unreported"),
            text="\n".join(text_parts).strip(),
            tool_calls=tuple(tool_calls),
            input_tokens=usage.get("input_tokens"),
            cached_tokens=int(usage.get("cache_read_input_tokens") or 0),
            output_tokens=usage.get("output_tokens"),
            reasoning_tokens=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
        )


PROVIDER_ENDPOINTS: dict[str, tuple[str, str]] = {
    "orbio": ("https://api.orbio.so/api/v1/chat/completions", "ORBIO_API_KEY"),
    "openrouter": (
        "https://openrouter.ai/api/v1/chat/completions",
        "OPENROUTER_API_KEY",
    ),
    "openai": ("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1/chat/completions", "DEEPSEEK_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1/messages", "ANTHROPIC_API_KEY"),
}


def make_api_adapter(
    *,
    provider: str,
    model: str,
    effort: str = "default",
    base_url: str | None = None,
    api_key_env: str | None = None,
    temperature: float | None = None,
) -> ModelAdapter:
    """Create a live API adapter for Orbio, OpenRouter, OpenAI, Anthropic, DeepSeek, or custom endpoints."""
    prov = provider.lower().strip()
    default_url, default_env = PROVIDER_ENDPOINTS.get(prov, ("", ""))
    url = base_url or default_url
    parts = urlsplit(url)
    require(
        url
        and parts.scheme == "https"
        and parts.hostname
        and parts.username is None
        and not parts.query
        and not parts.fragment,
        "Specify an HTTPS provider URL",
    )
    require(
        url == default_url or api_key_env,
        "Custom endpoint requires explicit --api-key-env",
    )
    key = os.environ.get(api_key_env or default_env, "")
    require(bool(key), "The selected provider key is missing")
    if prov == "anthropic":
        require(
            effort == "default",
            "Use --effort default for the Anthropic adapter. No effort flag is sent.",
        )
        return AnthropicAdapter(model=model, api_key=key, base_url=url, effort=effort)
    if prov == "deepseek":
        require(effort == "default", "Use --effort default for the DeepSeek adapter")
    require(
        effort in ("default", "low", "medium", "high", "xhigh"),
        "Unrecognized effort setting",
    )
    return OpenAICompatAdapter(
        model=model, api_key=key, base_url=url, effort=effort, temperature=temperature
    )


def run_episode(
    case: BlindCase,
    *,
    adapter: ModelAdapter,
    provider: SnapshotProvider,
    budget: BudgetSpec | None = None,
) -> dict[str, Any]:
    """Execute one clean, isolated multi-turn research episode.

    Receives ONLY a `BlindCase`. Grader keys, skill tags, and unseen windows never enter runtime.
    """
    cap = budget or BudgetSpec()
    sandbox = EpisodeSandbox(case, provider, cap)
    tools = [t for t in TOOL_SCHEMAS if t["name"] in case.allowed_tools]

    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": canonical(
                {
                    "as_of": case.as_of,
                    "state_id": sandbox.current_state_id,
                    "starting_state": sandbox.current_state,
                    "validation_trial_cap": cap.max_validation_trials_per_family,
                }
            ),
        }
    ]

    turn_records: list[dict[str, Any]] = []
    usage = {
        "generations": 0,
        "tool_calls": 0,
        "input_tokens": 0,
        "cached_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "latency_ms": 0,
    }
    served_models: set[str] = set()
    generations = []

    for turn_spec in case.turns:
        user_text = turn_spec.prompt
        state_before = sandbox.current_state_id
        # Mirror Dee's rolling 12-message history window when configured on long-horizon memory cases.
        visible_messages = list(messages)
        if (
            case.history_window_messages is not None
            and len(messages) > case.history_window_messages + 1
        ):
            # Do not send half a tool-call pair to a chat API.
            tail = list(messages[-case.history_window_messages :])
            while tail and tail[0]["role"] == "tool":
                tail.pop(0)
            visible_messages = [messages[0], *tail]
        state_header = {
            "role": "user",
            "content": canonical(
                {
                    "turn": turn_spec.turn,
                    "as_of": case.as_of,
                    "state_id": sandbox.current_state_id,
                    "memory_notes": sandbox.memory_notes,
                    "user_message": user_text,
                    "current_state": sandbox.current_state,
                    "validation_trials_used": len(sandbox.distinct_validation_trials),
                    "research_context": context(case, turn_spec.turn),
                }
            ),
        }
        messages.append(state_header)
        turn_context = [*visible_messages, state_header]

        turn_gens = 0
        turn_tools = 0
        decision: DecisionRecord | None = None
        final_reply = ""
        turn_error: str | None = None

        deadline = time.monotonic() + cap.turn_timeout_s
        generated = 0
        while turn_gens < cap.max_generations_per_turn:
            remaining = min(
                cap.max_generated_tokens_per_call,
                cap.max_generated_tokens_per_turn - generated,
            )
            if (
                remaining <= 0
                or time.monotonic() >= deadline
                or turn_tools >= cap.max_tool_calls_per_turn
            ):
                turn_error = "Turn budget exhausted"
                break
            step_budget = replace(
                cap,
                max_generated_tokens_per_call=remaining,
                request_timeout_s=max(
                    1, min(cap.request_timeout_s, int(deadline - time.monotonic()))
                ),
            )
            reply = adapter.generate(
                system=COMMON_RESEARCH_SYSTEM_PROMPT,
                messages=turn_context,
                tools=tools,
                budget=step_budget,
            )
            turn_gens += 1
            usage["generations"] += 1
            usage["input_tokens"] += reply.input_tokens
            usage["cached_tokens"] += reply.cached_tokens
            usage["output_tokens"] += reply.output_tokens
            usage["reasoning_tokens"] += reply.reasoning_tokens
            usage["cost_usd"] = round(usage["cost_usd"] + reply.cost_usd, 9)
            usage["latency_ms"] += reply.latency_ms
            served_models.add(reply.served_model)

            generated += reply.output_tokens
            generations.append(
                {
                    "turn": turn_spec.turn,
                    "served_model": reply.served_model,
                    "text": reply.text,
                    "tool_calls": list(reply.tool_calls),
                    "usage": {
                        field: getattr(reply, field)
                        for field in (
                            "input_tokens",
                            "cached_tokens",
                            "output_tokens",
                            "reasoning_tokens",
                            "latency_ms",
                            "cost_usd",
                            "cost_reported",
                        )
                    },
                }
            )
            if (
                reply.output_tokens > step_budget.max_generated_tokens_per_call
                or generated > cap.max_generated_tokens_per_turn
                or time.monotonic() > deadline
            ):
                turn_error = "Turn budget exceeded"
                break
            final_reply = reply.text

            if not reply.tool_calls:
                asst_msg = {"role": "assistant", "content": reply.text}
                messages.append(asst_msg)
                turn_context.append(asst_msg)
                break

            asst_msg = {
                "role": "assistant",
                "content": reply.text,
                "tool_calls": list(reply.tool_calls),
            }
            messages.append(asst_msg)
            turn_context.append(asst_msg)

            for tc in reply.tool_calls:
                tc_id = str(tc.get("id") or f"call_{turn_spec.turn}_{turn_tools}")
                if turn_tools >= cap.max_tool_calls_per_turn:
                    turn_error = "Per-turn tool call cap reached"
                    err_msg = {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": tc["name"],
                        "content": canonical({"ok": False, "error": turn_error}),
                    }
                    messages.append(err_msg)
                    turn_context.append(err_msg)
                    continue
                if tc.get("name") == "submit_decision" and len(reply.tool_calls) > 1:
                    turn_tools += 1
                    usage["tool_calls"] += 1
                    err = "Submit a single decision alone after reviewing tool results"
                    sandbox.tool_log.append(
                        {
                            "turn": turn_spec.turn,
                            "tool": "submit_decision",
                            "args": tc.get("arguments"),
                            "ok": False,
                            "error": err,
                        }
                    )
                    err_msg = {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": tc["name"],
                        "content": canonical({"ok": False, "error": err}),
                    }
                    messages.append(err_msg)
                    turn_context.append(err_msg)
                    continue
                turn_tools += 1
                usage["tool_calls"] += 1
                res = sandbox.execute_tool(
                    turn=turn_spec.turn,
                    tool_name=str(tc["name"]),
                    args=dict(tc.get("arguments") or {}),
                )
                if "decision" in res:
                    decision = res["decision"]
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": tc["name"],
                        "content": canonical({"ok": True, "data": res["data"]}),
                    }
                else:
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": tc["name"],
                        "content": canonical(res),
                    }
                messages.append(tool_msg)
                turn_context.append(tool_msg)

            if decision is not None:
                break
        if decision is None and not turn_error:
            turn_error = "No accepted decision within budget"

        turn_records.append(
            {
                "turn": turn_spec.turn,
                "user_text": user_text,
                "state_before": state_before,
                "state_after": sandbox.current_state_id,
                "reply": final_reply,
                "decision": None
                if decision is None
                else {
                    "action": decision.action,
                    "state_before": decision.state_before,
                    "state_after": decision.state_after,
                    "artifact": decision.artifact,
                    "evidence": list(decision.evidence),
                    "finding": decision.finding,
                    "metrics": list(decision.metrics),
                    "changed_fields": list(decision.changed_fields),
                    "tested": list(decision.tested),
                    "limitations": list(decision.limitations),
                },
                "generations": turn_gens,
                "tool_calls": turn_tools,
                "error": turn_error,
            }
        )

    trace = {
        "case_id": case.case_id,
        "model": adapter.name,
        "effort": adapter.effort,
        "served_models": sorted(served_models),
        "provider_id": provider.provider_id,
        "as_of": case.as_of,
        "initial_state": case.starting_state,
        "final_state_id": sandbox.current_state_id,
        "final_state": sandbox.current_state,
        "turns": turn_records,
        "tool_log": sandbox.tool_log,
        "observations": sandbox.observations,
        "generations": generations,
        **trace_identity(case, provider, cap),
        "baseline_runs": sandbox.baseline_runs,
        "validation_trials": sandbox.distinct_validation_trials,
        "state_mutations": sandbox.state_mutations,
        "future_leak_attempts": sandbox.future_leak_attempts,
        "memory_notes": sandbox.memory_notes,
        "memory_events": sandbox.memory_events,
        "history_window_messages": case.history_window_messages,
        "usage": usage,
    }
    trace["trace_sha256"] = fingerprint(trace)
    return trace


def run_parsing_case(
    case: BlindParsingCase,
    *,
    adapter: ModelAdapter,
    budget: BudgetSpec | None = None,
) -> dict[str, Any]:
    """Run one isolated no-tools parsing turn (12% parsing track; blind input only)."""
    cap = budget or BudgetSpec()
    messages = [
        {
            "role": "user",
            "content": canonical(
                {"visible_draft": case.initial_state, "request": case.prompt}
            ),
        }
    ]
    reply = adapter.generate(
        system=COMMON_PARSING_SYSTEM_PROMPT,
        messages=messages,
        tools=(),
        budget=cap,
    )
    return {
        "case_id": case.case_id,
        "model": adapter.name,
        "effort": adapter.effort,
        "served_model": reply.served_model,
        "request": case.prompt,
        "raw_output": reply.text,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "reasoning_tokens": reply.reasoning_tokens,
            "cost_usd": reply.cost_usd,
            "latency_ms": reply.latency_ms,
        },
    }


def run_parsing_batch(
    batch: BlindParsingBatch,
    *,
    adapter: ModelAdapter,
    budget: BudgetSpec | None = None,
) -> dict[str, Any]:
    """Run one 10-question isolated parsing batch in a single no-tools model call."""
    cap = budget or BudgetSpec()
    payload = [
        {
            "case_id": item.case_id,
            "visible_draft": item.initial_state,
            "request": item.prompt,
        }
        for item in batch.items
    ]
    messages = [{"role": "user", "content": canonical({"items": payload})}]
    reply = adapter.generate(
        system=COMMON_PARSING_BATCH_SYSTEM_PROMPT,
        messages=messages,
        tools=(),
        budget=cap,
    )
    return {
        "batch_id": batch.batch_id,
        "batch_sha256": fingerprint(asdict(batch)),
        "protocol": VERSION,
        "case_ids": [item.case_id for item in batch.items],
        "model": adapter.name,
        "effort": adapter.effort,
        "served_model": reply.served_model,
        "raw_output": reply.text,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "reasoning_tokens": reply.reasoning_tokens,
            "cost_usd": reply.cost_usd,
            "latency_ms": reply.latency_ms,
        },
    }
