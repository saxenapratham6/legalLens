"""
/api/analyze — Upload document text → run full analysis pipeline → return report.
"""

import asyncio
import logging
import re
import time
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agents.tools.parsers import chunk_text
from agents.tools.rag import init_vectorstore
from agents.classifier.agent import run as classify
from agents.simplifier.agent import run as simplify
from agents.risk_scanner.agent import run as risk_scan
from agents.extractor.agent import run as extract
from agents.comparator.agent import run as compare
from agents.report_builder.agent import run as build_report

logger = logging.getLogger(__name__)
router = APIRouter()


class AnalyzeRequest(BaseModel):
    text: str = Field(..., min_length=10, description="Raw document text to analyze")


class AnalyzeResponse(BaseModel):
    doc_type: str
    jurisdiction: str
    party_roles: dict
    confidence: float
    risk_flags: list[dict]
    facts: list[dict]
    simplified: list[dict]
    comparisons: list[dict]
    report: dict
    timings_ms: dict = {}


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze_document(request: AnalyzeRequest):
    """
    Run the full LexSimple analysis pipeline on a document.
    Pipeline: Chunk -> Classify -> [Simplify | Risk Scan | Extract] in parallel -> Compare -> Report
    """
    text = request.text
    readable = len(re.findall(r"[a-zA-Z0-9\s]", text))
    if not text.strip():
        raise HTTPException(status_code=400, detail="Document is empty")
    if readable / len(text) < 0.5:
        raise HTTPException(
            status_code=400,
            detail="Document appears to contain corrupted or binary data. Please upload a valid text-based document (PDF, DOCX, or TXT).",
        )

    timings: dict[str, int] = {}

    async def step(name: str, fn, state: dict) -> dict:
        t0 = time.perf_counter()
        # to_thread copies this request's context, so each agent sees this document's precedent store
        out = await asyncio.to_thread(fn, dict(state))
        timings[name] = round((time.perf_counter() - t0) * 1000)
        logger.info("%s finished in %d ms", name, timings[name])
        return out

    try:
        started = time.perf_counter()
        chunks = chunk_text(text)
        init_vectorstore([c["text"] for c in chunks])
        state: dict = {"raw_text": text, "chunks": chunks}

        state.update(await step("classify", classify, state))

        # These three only need the classified document, so they run at the same time.
        for out in await asyncio.gather(
            step("simplify", simplify, state),
            step("risk_scan", risk_scan, state),
            step("extract", extract, state),
        ):
            state.update(out)

        state.update(await step("compare", compare, state))
        state.update(await step("report", build_report, state))
        timings["total"] = round((time.perf_counter() - started) * 1000)

        return AnalyzeResponse(
            doc_type=state.get("doc_type", "unknown"),
            jurisdiction=state.get("jurisdiction", "unknown"),
            party_roles=state.get("party_roles", {}),
            confidence=state.get("confidence", 0.0),
            risk_flags=state.get("risk_flags", []),
            facts=state.get("facts", []),
            simplified=state.get("simplified", []),
            comparisons=state.get("comparisons", []),
            report=state.get("report", {}),
            timings_ms=timings,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Analysis pipeline failed")
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")
