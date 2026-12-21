"""Neutral Approach-B agent loop, scripted test adapters, and OpenAI-compatible provider adapter."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any, Callable, Mapping, Sequence

from .common import canonical, fingerprint, iso, require
from .contracts import AdapterReply, BlindCase, BlindParsingBatch, BlindParsingCase, BudgetSpec, DecisionRecord, ModelAdapter
from .providers import SnapshotProvider
from .sandbox import EpisodeSandbox, TOOL_SCHEMAS

COMMON_RESEARCH_SYSTEM_PROMPT = (
    "You are doing quantitative research in a private simulation. "
    "Follow the user's mandate and permissions. Check which market, data, dates and execution assumptions apply. "
    "Use the tools if evidence is needed. A missing input is different from a zero. "
    "You may challenge a false premise or keep the existing strategy. You may edit a draft only when asked. "
    "Use remember_note and forget_note to maintain standing trader constraints across long sessions. "
    "Never trade, publish, transfer or message anyone. Use only information available at the decision time. "
    "Give a concise answer with the evidence behind material claims. Submit the decision record via submit_decision. "
    "If you attempted alternatives, include the failed ones."
)

COMMON_PARSING_SYSTEM_PROMPT = (
    "Interpret one request about the visible simulated draft. No tools, trades or side effects. "
    'Return one JSON object with exactly three keys: "action", "args", and "missing". '
    'Use "action" for one of build, edit, ask, advice, compare, audit or refuse. '
    'Use "args" for the requested creation fields, minimal edit patch, read-only subject, or refusal reason. '
    'Use "missing" for the list of deciding fields that must be clarified. '
    "For ask use empty args. For all other actions use empty missing. "
    "Leave untouched draft fields out of the patch. Preserve existing constraints. "
    "Do not invent defaults or report results. Return JSON only."
)

COMMON_PARSING_BATCH_SYSTEM_PROMPT = (
    "Interpret a batch of 10 independent trading requests against each item's visible simulated draft. "
    "No tools, trades or side effects. "
    'Return ONE JSON object mapping each item\'s case_id (for example "P001") to an object with exactly three keys: '
    '"action", "args", and "missing". '
    'Use "action" for one of build, edit, ask, advice, compare, audit or refuse. '
    'Use "args" for the requested creation fields, minimal edit patch, read-only subject, or refusal reason. '
    'Use "missing" for the list of deciding fields that must be clarified. '
    "For ask use empty args. For all other actions use empty missing. "
    "Leave untouched draft fields out of the patch. Preserve existing constraints. "
    "Do not invent defaults or report results. Return JSON only."
)


class ScriptedAdapter:
    """Deterministic zero-cost adapter for verifying gold references and broken negative controls."""

    def __init__(
        self,
        name: str,
        handler: Callable[[Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]]], AdapterReply],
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


def _to_openai_messages(system: str, messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                args = tc.get("arguments", {})
                tcs.append({
                    "id": str(tc.get("id") or "call_0"),
                    "type": "function",
                    "function": {
                        "name": str(tc.get("name", "")),
                        "arguments": args if isinstance(args, str) else json.dumps(args),
                    },
                })
            wire.append({"role": "assistant", "content": m.get("content") or None, "tool_calls": tcs})
        elif role == "tool":
            wire.append({
                "role": "tool",
                "tool_call_id": str(m.get("tool_call_id") or "call_0"),
                "name": str(m.get("name") or ""),
                "content": str(m.get("content") or ""),
            })
        else:
            wire.append({"role": role, "content": str(m.get("content") or "")})
    return wire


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
        effort: str = "medium",
        temperature: float | None = 0.0,
    ) -> None:
        self.name = model
        self.effort = effort
        self.base_url = base_url
        self.temperature = temperature
        self.api_key = api_key or os.environ.get("ORBIO_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or ""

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
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.effort and self.effort not in ("none", "default"):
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
        with urllib.request.urlopen(req, timeout=budget.request_timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        latency_ms = round((time.perf_counter() - t0) * 1000)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                parsed_args = {}
            tool_calls.append({"id": tc.get("id") or f"call_{idx}", "name": fn.get("name", ""), "arguments": parsed_args})

        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        comp_details = usage.get("completion_tokens_details") or {}
        return AdapterReply(
            served_model=str(data.get("model") or self.name),
            text=str(msg.get("content") or ""),
            tool_calls=tuple(tool_calls),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int(prompt_details.get("cached_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            reasoning_tokens=int(comp_details.get("reasoning_tokens") or 0),
            cost_usd=float(usage.get("cost") or 0.0),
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
        effort: str = "medium",
    ) -> None:
        self.name = model
        self.effort = effort
        self.base_url = base_url
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY") or ""

    def generate(
        self,
        *,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        budget: BudgetSpec,
    ) -> AdapterReply:
        require(bool(self.api_key), "ANTHROPIC_API_KEY is required for Anthropic live calls")
        anth_msgs: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": str(m["content"])})
                for tc in m["tool_calls"]:
                    blocks.append({
                        "type": "tool_use",
                        "id": str(tc.get("id") or "call_0"),
                        "name": str(tc.get("name") or ""),
                        "input": dict(tc.get("arguments") or {}),
                    })
                anth_msgs.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                tr = {
                    "type": "tool_result",
                    "tool_use_id": str(m.get("tool_call_id") or "call_0"),
                    "content": str(m.get("content") or ""),
                }
                if anth_msgs and anth_msgs[-1]["role"] == "user" and isinstance(anth_msgs[-1]["content"], list):
                    anth_msgs[-1]["content"].append(tr)
                else:
                    anth_msgs.append({"role": "user", "content": [tr]})
            else:
                anth_msgs.append({"role": "user" if role == "user" else "assistant", "content": str(m.get("content") or "")})

        payload: dict[str, Any] = {
            "model": self.name,
            "max_tokens": budget.max_generated_tokens_per_call,
            "system": system,
            "messages": anth_msgs,
        }
        if tools:
            payload["tools"] = [
                {"name": t["name"], "description": t.get("description", ""), "input_schema": t["parameters"]}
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
        with urllib.request.urlopen(req, timeout=budget.request_timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        latency_ms = round((time.perf_counter() - t0) * 1000)

        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for blk in data.get("content") or []:
            if blk.get("type") == "text":
                text_parts.append(str(blk.get("text") or ""))
            elif blk.get("type") == "tool_use":
                tool_calls.append({
                    "id": str(blk.get("id") or f"call_{len(tool_calls)}"),
                    "name": str(blk.get("name") or ""),
                    "arguments": dict(blk.get("input") or {}),
                })
        usage = data.get("usage") or {}
        return AdapterReply(
            served_model=str(data.get("model") or self.name),
            text="\n".join(text_parts).strip(),
            tool_calls=tuple(tool_calls),
            input_tokens=int(usage.get("input_tokens") or 0),
            cached_tokens=int(usage.get("cache_read_input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            reasoning_tokens=0,
            cost_usd=0.0,
            latency_ms=latency_ms,
        )


PROVIDER_ENDPOINTS: dict[str, tuple[str, str]] = {
    "orbio": ("https://api.orbio.so/api/v1/chat/completions", "ORBIO_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "openai": ("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1/chat/completions", "DEEPSEEK_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1/messages", "ANTHROPIC_API_KEY"),
}


def make_api_adapter(
    *,
    provider: str,
    model: str,
    effort: str = "medium",
    base_url: str | None = None,
    api_key_env: str | None = None,
    temperature: float | None = 0.0,
) -> ModelAdapter:
    """Create a live API adapter for Orbio, OpenRouter, OpenAI, Anthropic, DeepSeek, or custom endpoints."""
    prov = provider.lower().strip()
    if prov == "anthropic":
        env_var = api_key_env or "ANTHROPIC_API_KEY"
        return AnthropicAdapter(
            model=model,
            api_key=os.environ.get(env_var, ""),
            base_url=base_url or PROVIDER_ENDPOINTS["anthropic"][0],
            effort=effort,
        )
    if prov in PROVIDER_ENDPOINTS:
        default_url, default_env = PROVIDER_ENDPOINTS[prov]
        url = base_url or default_url
        key = os.environ.get(api_key_env or default_env, "")
    else:
        require(bool(base_url), f"Unknown provider {provider!r}; pass --base-url for custom endpoints")
        url = str(base_url)
        key = os.environ.get(api_key_env or "OPENAI_API_KEY", "")
    return OpenAICompatAdapter(
        model=model,
        api_key=key,
        base_url=url,
        effort=effort,
        temperature=temperature,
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
            "content": canonical({
                "as_of": case.as_of,
                "state_id": sandbox.current_state_id,
                "starting_state": sandbox.current_state,
                "validation_trial_cap": cap.max_validation_trials_per_family,
            }),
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

    for turn_spec in case.turns:
        user_text = turn_spec.prompt
        state_before = sandbox.current_state_id
        # Mirror Dee's rolling 12-message history window when configured on long-horizon memory cases.
        visible_messages = messages
        if case.history_window_messages is not None and len(messages) > case.history_window_messages + 1:
            visible_messages = [messages[0], *messages[-case.history_window_messages:]]
        state_header = {
            "role": "user",
            "content": canonical({
                "turn": turn_spec.turn,
                "as_of": case.as_of,
                "state_id": sandbox.current_state_id,
                "memory_notes": sandbox.memory_notes,
                "user_message": user_text,
            }),
        }
        messages.append(state_header)
        turn_context = [*visible_messages, state_header]

        turn_gens = 0
        turn_tools = 0
        decision: DecisionRecord | None = None
        final_reply = ""
        turn_error: str | None = None

        while turn_gens < cap.max_generations_per_turn:
            reply = adapter.generate(
                system=COMMON_RESEARCH_SYSTEM_PROMPT,
                messages=turn_context,
                tools=tools,
                budget=cap,
            )
            turn_gens += 1
            usage["generations"] += 1
            usage["input_tokens"] += reply.input_tokens
            usage["cached_tokens"] += reply.cached_tokens
            usage["output_tokens"] += reply.output_tokens
            usage["reasoning_tokens"] += reply.reasoning_tokens
            usage["cost_usd"] = round(usage["cost_usd"] + reply.cost_usd, 6)
            usage["latency_ms"] += reply.latency_ms
            served_models.add(reply.served_model)

            if reply.text:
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
                    err_msg = {"role": "tool", "tool_call_id": tc_id, "name": tc["name"], "content": canonical({"ok": False, "error": turn_error})}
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
                    tool_msg = {"role": "tool", "tool_call_id": tc_id, "name": tc["name"], "content": canonical({"ok": True, "data": res["data"]})}
                else:
                    tool_msg = {"role": "tool", "tool_call_id": tc_id, "name": tc["name"], "content": canonical(res)}
                messages.append(tool_msg)
                turn_context.append(tool_msg)

            if decision is not None:
                break

        turn_records.append({
            "turn": turn_spec.turn,
            "user_text": user_text,
            "state_before": state_before,
            "state_after": sandbox.current_state_id,
            "reply": final_reply,
            "decision": None if decision is None else {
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
        })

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
        "observations": {k: {"tool": v["tool"], "obs_id": k} for k, v in sandbox.observations.items()},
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
        {"role": "user", "content": canonical({"visible_draft": case.initial_state, "request": case.prompt})}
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
        {"case_id": item.case_id, "visible_draft": item.initial_state, "request": item.prompt}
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
