"""Tests that run with no API key: the model calls are replaced with fakes."""
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.risk_scanner import agent as risk
from agents.tools import rag
from backend.main import app
from backend.routes import analyze

LEASE = "1. Rent. Tenant pays $2,000 monthly.\n\n2. Termination. Landlord may end this lease at any time without notice."


def tool_call(id_, name, **args):
    return SimpleNamespace(id=id_, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def reply(*calls, content=""):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=list(calls) or None))])


def test_risk_scanner_reasons_again_after_precedent(monkeypatch):
    """The scanner looks up precedent, sees the result, then revises its score."""
    rag.init_vectorstore(["Termination clause lease: either party may end with 30 days notice."])
    turns = iter([
        reply(
            tool_call("a", "score_risk", clause_ref="2", severity="AMBER", category="termination", headline="One-sided exit"),
            tool_call("b", "retrieve_precedent", category="termination", doc_type="lease"),
        ),
        reply(tool_call("c", "score_risk", clause_ref="2", severity="RED", category="termination", headline="No notice period")),
        reply(content="done"),
    ])
    seen = []

    def fake_call(messages, **kw):
        seen.append(list(messages))
        return next(turns)

    monkeypatch.setattr(risk, "call_nemotron", fake_call)
    flags = risk.scan_chunk({"chunk_id": "c1", "text": LEASE}, "lease", "CA")

    assert [f["severity"] for f in flags] == ["RED"]  # the revised verdict replaced the first one
    second_turn = seen[1]
    assert second_turn[-1]["role"] == "tool" and "30 days notice" in second_turn[-1]["content"]
    assert any(m.get("tool_calls") for m in second_turn if m["role"] == "assistant")


def test_risk_scanner_merges_and_sorts(monkeypatch):
    monkeypatch.setattr(risk, "scan_chunk", lambda c, d, j: [
        {"clause_ref": c["chunk_id"], "severity": "GREEN", "category": "rent", "headline": "", "explanation": "", "suggestion": ""},
        {"clause_ref": "x", "severity": "RED" if c["chunk_id"] == "2" else "AMBER", "category": "termination",
         "headline": "", "explanation": "", "suggestion": ""},
    ])
    out = risk.run({"chunks": [{"chunk_id": "1", "text": "a"}, {"chunk_id": "2", "text": "b"}]})
    sev = [f["severity"] for f in out["risk_flags"]]
    assert sev[0] == "RED" and sev == sorted(sev, key=risk.SEVERITY_ORDER.get)
    assert len([f for f in out["risk_flags"] if f["clause_ref"] == "x"]) == 1  # most severe kept


def test_one_failed_chunk_does_not_sink_the_scan(monkeypatch):
    def flaky(c, d, j):
        if c["chunk_id"] == "bad":
            raise RuntimeError("model timeout")
        return [{"clause_ref": "1", "severity": "AMBER", "category": "rent"}]

    monkeypatch.setattr(risk, "scan_chunk", flaky)
    out = risk.run({"chunks": [{"chunk_id": "bad"}, {"chunk_id": "ok"}]})
    assert len(out["risk_flags"]) == 1


def test_precedent_store_is_per_request():
    """Two documents analyzed at once each search only their own text."""
    results = {}

    def worker(name, text):
        rag.init_vectorstore([text])
        time.sleep(0.05)
        results[name] = rag.retrieve_precedent("termination", "lease")

    import contextvars
    a = threading.Thread(target=lambda: contextvars.copy_context().run(worker, "a", "termination by alpha"))
    b = threading.Thread(target=lambda: contextvars.copy_context().run(worker, "b", "termination by bravo"))
    a.start(); b.start(); a.join(); b.join()
    assert results["a"] == ["termination by alpha"]
    assert results["b"] == ["termination by bravo"]


def _fake_agents(monkeypatch, delay=0.3):
    def slow(key, value):
        def run(state):
            assert state["doc_type"] == "lease"  # classify ran first
            time.sleep(delay)
            return {key: value}
        return run

    monkeypatch.setattr(analyze, "classify", lambda s: {"doc_type": "lease", "jurisdiction": "CA", "party_roles": {}, "confidence": 0.9})
    monkeypatch.setattr(analyze, "simplify", slow("simplified", [{"clause": "1"}]))
    monkeypatch.setattr(analyze, "risk_scan", slow("risk_flags", [{"severity": "RED"}]))
    monkeypatch.setattr(analyze, "extract", slow("facts", [{"label": "Rent"}]))
    monkeypatch.setattr(analyze, "compare", lambda s: {"comparisons": [{"n": len(s["risk_flags"])}]})
    monkeypatch.setattr(analyze, "build_report", lambda s: {"report": {"flags": len(s["risk_flags"]), "facts": len(s["facts"])}})


def test_analyze_runs_the_three_agents_in_parallel(monkeypatch):
    _fake_agents(monkeypatch, delay=0.3)
    client = TestClient(app)
    t0 = time.perf_counter()
    res = client.post("/api/analyze", json={"text": LEASE})
    elapsed = time.perf_counter() - t0

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["report"] == {"flags": 1, "facts": 1}
    assert body["comparisons"] == [{"n": 1}]
    assert set(body["timings_ms"]) >= {"classify", "simplify", "risk_scan", "extract", "total"}
    assert elapsed < 0.8, f"agents looked sequential ({elapsed:.2f}s for three 0.3s agents)"


@pytest.mark.parametrize("text", ["\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0e\x0f\x10", "          \n\n\n   "])
def test_analyze_rejects_binary_or_empty(text, monkeypatch):
    _fake_agents(monkeypatch)
    res = TestClient(app).post("/api/analyze", json={"text": text})
    assert res.status_code == 400
