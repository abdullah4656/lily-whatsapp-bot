"""Usage meter and transcript recorder for the real-model scenarios. Every API call is recorded
(tokens from the API's own usage field, exact cost from app/ai/cost.py) together with every
customer message and bot reply. After the run, three files in reports/llm/<timestamp>:
  .md   readable report: summary, results table, then every conversation in full
  .csv  one row per customer message (opens in Excel; Arabic-safe UTF-8)
  .json everything, for tools"""

from __future__ import annotations

import csv
import json
import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.ai.cost import call_cost
from app.ai.orchestrator import AnthropicModel

REPORTS = Path(__file__).resolve().parents[2] / "reports" / "llm"
TOKEN_KINDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)

CALLS: dict[str, list[dict]] = defaultdict(list)  # scenario → calls
TURNS: dict[str, list[float]] = defaultdict(list)  # scenario → seconds per customer turn
OUTCOMES: dict[str, str] = {}
FAILURES: dict[str, str] = {}
CONVERSATIONS: dict[str, list[dict]] = defaultdict(list)  # scenario → turns
SCENARIO_INFO: dict[str, dict] = {}  # scenario → expectations, escalations


class MeteredModel(AnthropicModel):
    def __init__(self, api_key: str, scenario: str, **kw) -> None:
        super().__init__(api_key, **kw)
        self.scenario = scenario

    async def create(self, config, system, messages, tools, tool_choice=None):
        started = time.perf_counter()
        reply = await super().create(config, system, messages, tools, tool_choice)
        CALLS[self.scenario].append({
            "model": reply.model, "seconds": round(time.perf_counter() - started, 2),
            **{k: int(reply.usage.get(k) or 0) for k in TOKEN_KINDS},
            "cost": str(call_cost(reply.usage, reply.model)),
        })  # fmt: skip
        return reply


def record_turn(
    scenario: str, seconds: float, customer=None, reply: str = "", tools=(), media=()
) -> None:
    TURNS[scenario].append(seconds)
    msgs = [customer] if isinstance(customer, str) else list(customer or [])
    CONVERSATIONS[scenario].append({"customer": msgs, "reply": reply, "tools": list(tools),
                                    "images": list(media), "seconds": round(seconds, 1)})  # fmt: skip


def record_scenario(scenario: str, expected: str, escalations=()) -> None:
    SCENARIO_INFO[scenario] = {"expected": expected, "escalations": sorted(escalations)}


def _short_failure(text: str) -> str:
    for line in text.splitlines():
        if "AssertionError" in line or line.startswith("E "):
            return line.removeprefix("E").strip()[:300]
    return text.strip().splitlines()[-1][:300] if text.strip() else ""


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if "test_scenario" in item.name and (rep.when == "call" or rep.outcome != "passed"):
        name = item.callspec.params["sc"].name
        OUTCOMES[name] = rep.outcome
        if rep.failed:
            FAILURES[name] = str(rep.longrepr)[-1500:]


def pytest_sessionfinish(session, exitstatus):
    if not CALLS:
        return
    rows, total = [], defaultdict(Decimal)
    for name in OUTCOMES:
        calls = CALLS.get(name, [])
        cost = sum((Decimal(c["cost"]) for c in calls), Decimal(0))
        turns = TURNS.get(name, [])
        row = {"scenario": name, "outcome": OUTCOMES[name], "api_calls": len(calls),
               "customer_turns": len(turns), "cost_usd": str(round(cost, 4)),
               "avg_reply_seconds": round(sum(turns) / len(turns), 1) if turns else None,
               **{k: sum(c[k] for c in calls) for k in TOKEN_KINDS}}  # fmt: skip
        rows.append(row)
        total["cost"] += cost
        total["calls"] += len(calls)
        total["turns"] += len(turns)
        for k in TOKEN_KINDS:
            total[k] += row[k]
    all_turns = [t for v in TURNS.values() for t in v]
    passed = sum(1 for r in rows if r["outcome"] == "passed")
    summary = {
        "when": datetime.now().isoformat(timespec="seconds"),
        "models": sorted({c["model"] for v in CALLS.values() for c in v}),
        "scenarios": len(rows), "passed": passed,
        "api_calls": int(total["calls"]), "customer_turns": int(total["turns"]),
        "total_cost_usd": str(round(total["cost"], 4)),
        "cost_per_customer_turn_usd": str(round(total["cost"] / total["turns"], 4)) if total["turns"] else None,
        "avg_reply_seconds": round(sum(all_turns) / len(all_turns), 1) if all_turns else None,
        "slowest_reply_seconds": round(max(all_turns), 1) if all_turns else None,
        **{k: int(total[k]) for k in TOKEN_KINDS},
    }  # fmt: skip
    for r in rows:
        r.update(SCENARIO_INFO.get(r["scenario"], {}))
        r["failure"] = _short_failure(FAILURES.get(r["scenario"], ""))
        r["conversation"] = CONVERSATIONS.get(r["scenario"], [])
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    data = {"summary": summary, "scenarios": rows, "failures": FAILURES}
    (REPORTS / f"{stamp}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    lines = [f"# Real-model run {summary['when']}", "",
             f"- Passed: **{passed}/{len(rows)}**",
             f"- Total cost: **${summary['total_cost_usd']}** for {summary['customer_turns']} customer "
             f"messages ({summary['api_calls']} API calls)",
             f"- Per customer message: ${summary['cost_per_customer_turn_usd']} · average reply "
             f"{summary['avg_reply_seconds']} s · slowest {summary['slowest_reply_seconds']} s",
             f"- Tokens: input {summary['input_tokens']:,} · output (incl. thinking) "
             f"{summary['output_tokens']:,} · cache read {summary['cache_read_input_tokens']:,} · "
             f"cache write {summary['cache_creation_input_tokens']:,}", "",
             "| Scenario | Result | Messages | Cost $ | Avg reply s |", "|---|---|---|---|---|"]  # fmt: skip
    lines += [f"| {r['scenario']} | {r['outcome']} | {r['customer_turns']} | {r['cost_usd']} | "
              f"{r['avg_reply_seconds']} |" for r in rows]  # fmt: skip
    lines += ["", "## Conversations", ""]
    for i, r in enumerate(rows, 1):
        mark = "✅ PASSED" if r["outcome"] == "passed" else "❌ FAILED"
        lines += [f"### {i}. {r['scenario']} — {mark}", "",
                  f"- Checked: {r.get('expected') or '-'}",
                  f"- Sent to owner: {', '.join(r.get('escalations') or []) or 'no'}",
                  f"- Cost: ${r['cost_usd']} · average reply {r['avg_reply_seconds']} s"]  # fmt: skip
        if r["failure"]:
            lines.append(f"- Why it failed: {r['failure']}")
        lines.append("")
        for t in r["conversation"]:
            for m in t["customer"]:
                lines.append(f"> **Customer:** {m}  ")
            lines.append("")
            lines.append("**Lily:** " + (t["reply"] or "(no text)").replace("\n", "  \n"))
            extra = []
            if t["images"]:
                extra.append("images: " + ", ".join(t["images"]))
            if t["tools"]:
                extra.append("actions: " + ", ".join(t["tools"]))
            lines += ["", f"<sub>{' · '.join(extra) or 'no actions'} · {t['seconds']} s</sub>", ""]
        lines.append("---")
    (REPORTS / f"{stamp}.md").write_text("\n".join(lines) + "\n")
    with (REPORTS / f"{stamp}.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "#",
                "Scenario",
                "Result",
                "Turn",
                "Customer message",
                "Lily reply",
                "Images sent",
                "Actions",
                "Sent to owner",
                "Reply seconds",
                "Scenario cost $",
                "Why it failed",
            ]
        )
        for i, r in enumerate(rows, 1):
            for n, t in enumerate(r["conversation"], 1):
                w.writerow([i, r["scenario"], r["outcome"], n, "\n".join(t["customer"]), t["reply"],
                            ", ".join(t["images"]), ", ".join(t["tools"]),
                            ", ".join(r.get("escalations") or []) if n == len(r["conversation"]) else "",
                            t["seconds"], r["cost_usd"] if n == 1 else "", r["failure"] if n == 1 else ""])  # fmt: skip
    print(
        f"\nLLM report: {REPORTS / stamp}.md (.csv, .json)  ·  total ${summary['total_cost_usd']}"
    )
