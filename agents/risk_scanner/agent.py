"""
Risk Scanner: the flagship ReAct loop on Nemotron Super.

For each clause chunk: Reason -> Act (score_risk / retrieve_precedent / mark_standard)
-> Observe the tool results -> Re-reason, for up to RISK_MAX_STEPS rounds.
Chunks are scanned in parallel (RISK_WORKERS at a time).
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from agents.config.models import NEMOTRON_SUPER, call_nemotron
from agents.orchestrator.state import LexSimpleState
from agents.risk_scanner.prompts import SYSTEM_PROMPT
from agents.risk_scanner.taxonomy import RISK_TAXONOMY_TEXT
from agents.tools.rag import retrieve_precedent
from agents.tools.tool_schemas import MARK_STANDARD_TOOL, RETRIEVE_PRECEDENT_TOOL, SCORE_RISK_TOOL

log = logging.getLogger(__name__)

MAX_STEPS = int(os.environ.get("RISK_MAX_STEPS", "3"))
MAX_CHUNKS = int(os.environ.get("RISK_MAX_CHUNKS", "8"))
WORKERS = int(os.environ.get("RISK_WORKERS", "4"))
TOOLS = [SCORE_RISK_TOOL, RETRIEVE_PRECEDENT_TOOL, MARK_STANDARD_TOOL]
SEVERITY_ORDER = {"RED": 0, "AMBER": 1, "GREEN": 2}


def _assistant_message(msg) -> dict:
    """Turn the model's reply back into a message, keeping its tool calls so the loop can continue."""
    out = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        out["tool_calls"] = [
            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in msg.tool_calls
        ]
    return out


def scan_chunk(chunk: dict, doc_type: str, jurisdiction: str) -> list[dict]:
    """Run the ReAct loop on one chunk and return its flags (the latest verdict per clause and category)."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT.format(jurisdiction=jurisdiction, doc_type=doc_type, taxonomy=RISK_TAXONOMY_TEXT)},
        {"role": "user", "content": f"Analyze this clause for risks:\n\n{chunk['text']}"},
    ]
    flags: dict[tuple[str, str], dict] = {}

    for step in range(MAX_STEPS):
        msg = call_nemotron(messages=messages, model=NEMOTRON_SUPER, tools=TOOLS).choices[0].message
        if not msg.tool_calls:
            break
        messages.append(_assistant_message(msg))
        wants_more = False

        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": "Arguments were not valid JSON."})
                continue

            if tc.function.name == "score_risk":
                flag = {
                    "clause_ref": args.get("clause_ref") or chunk.get("chunk_id", ""),
                    "severity": str(args.get("severity", "GREEN")).upper(),
                    "category": args.get("category", ""),
                    "headline": args.get("headline", ""),
                    "explanation": args.get("explanation", ""),
                    "suggestion": args.get("suggestion", ""),
                }
                flags[(str(flag["clause_ref"]), flag["category"])] = flag  # a later re-assessment replaces the first
                result = "Recorded."
            elif tc.function.name == "retrieve_precedent":
                precedents = retrieve_precedent(args.get("category", ""), args.get("doc_type", doc_type))
                result = json.dumps({"precedents": precedents}) + "\nRevise your assessment with score_risk if needed."
                wants_more = True
            elif tc.function.name == "mark_standard":
                result = "Noted as standard."
            else:
                result = f"Unknown tool {tc.function.name}."
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

        if not wants_more:
            break  # nothing new to reason about
        log.debug("chunk %s: re-reasoning after precedent lookup (step %d)", chunk.get("chunk_id"), step + 1)

    return list(flags.values())


def run(state: LexSimpleState) -> dict:
    chunks = state.get("chunks", [])[:MAX_CHUNKS]
    doc_type = state.get("doc_type", "unknown")
    jurisdiction = state.get("jurisdiction", "unknown")

    def task(chunk):
        try:
            return scan_chunk(chunk, doc_type, jurisdiction)
        except Exception:  # one failed chunk shouldn't sink the whole report
            log.exception("risk scan failed for chunk %s", chunk.get("chunk_id"))
            return []

    # copy_context keeps the request's precedent store visible inside the worker threads
    with ThreadPoolExecutor(max_workers=max(1, WORKERS)) as pool:
        results = list(pool.map(lambda c: contextvars.copy_context().run(task, c), chunks))

    merged: dict[tuple[str, str], dict] = {}
    for flag in (f for r in results for f in r):
        key = (str(flag["clause_ref"]), flag["category"])
        if key not in merged or SEVERITY_ORDER.get(flag["severity"], 3) < SEVERITY_ORDER.get(merged[key]["severity"], 3):
            merged[key] = flag
    return {"risk_flags": sorted(merged.values(), key=lambda f: SEVERITY_ORDER.get(f["severity"], 3))}
