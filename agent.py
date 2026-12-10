"""WardWatch AI agent (LangGraph): check_vitals -> retrieve_context -> reason -> decide.

The `reason` step asks IBM Granite (running locally via Ollama) to judge the
reading for this patient. If Ollama is unavailable, backup rules are used.
Safety rules in `decide` always win over the model for dangerous values.
"""
import json
import time
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

import ollama

NAMES = {"hr": "Heart rate", "spo2": "SpO₂", "sbp": "Systolic BP", "rr": "Breathing rate", "temp": "Temperature"}
UNITS = {"hr": "/min", "spo2": "%", "sbp": "mmHg", "rr": "/min", "temp": "°C"}

DEFAULT_SCREEN = {
    "hr": [50, 100],
    "spo2": [94, 100],
    "sbp": [100, 200],
    "rr": [10, 22],
    "temp": [36.0, 38.0],
}

BASELINE_TOLERANCE = {"hr": 10, "spo2": 2, "sbp": 12, "rr": 3, "temp": 0.6}

SYSTEM_PROMPT = """You are a clinical early-warning assistant on a hospital ward.
You receive one patient's latest vital signs, the readings that are outside the
general screening ranges, passages from THIS patient's medical record and
passages from clinical guidelines.

Judge what the reading means FOR THIS PATIENT:
- A value that matches the patient's documented usual/baseline value is NOT deterioration (urgency "low").
- A new change from the patient's own baseline is a concern; several changes at once, or a dangerous value, is "high".
- Use only the information given. Do not invent facts. Do not give medicine doses.

Urgency meanings: "low" = keep watching, no alert; "medium" = alert the nurse; "high" = alert nurse and doctor now.

Reply ONLY with JSON in exactly this form:
{"urgency": "low" | "medium" | "high", "reason": "one sentence", "action": "one sentence"}"""


def news2(v: dict) -> int:
    """Simplified NEWS2 score from the 5 simulated vitals (assumes air, alert)."""
    s = 0
    rr, spo2, sbp, hr, t = v["rr"], v["spo2"], v["sbp"], v["hr"], v["temp"]
    s += 3 if rr <= 8 else 1 if rr <= 11 else 0 if rr <= 20 else 2 if rr <= 24 else 3
    s += 3 if spo2 <= 91 else 2 if spo2 <= 93 else 1 if spo2 <= 95 else 0
    s += 3 if sbp <= 90 else 2 if sbp <= 100 else 1 if sbp <= 110 else 0 if sbp <= 219 else 3
    s += 3 if hr <= 40 else 1 if hr <= 50 else 0 if hr <= 90 else 1 if hr <= 110 else 2 if hr <= 130 else 3
    s += 3 if t <= 35.0 else 1 if t <= 36.0 else 0 if t <= 38.0 else 1 if t <= 39.0 else 2
    return s


def find_abnormal(vitals: dict, screen: dict) -> list:
    out = []
    for k, (lo, hi) in screen.items():
        v = vitals.get(k)
        if v is None:
            continue
        if v < lo:
            out.append({"vital": k, "value": v, "direction": "low", "text": f"{NAMES[k]} {v}{UNITS[k]} (low, below {lo})"})
        elif v > hi:
            out.append({"vital": k, "value": v, "direction": "high", "text": f"{NAMES[k]} {v}{UNITS[k]} (high, above {hi})"})
    return out


def find_concerns(vitals: dict, screen: dict, baseline: dict) -> list:
    """Readings outside the screening ranges that are ALSO away from this patient's
    own usual value. A value at the patient's documented baseline (for example
    SpO2 90% in COPD) is normal for them and is not a concern."""
    return [f for f in find_abnormal(vitals, screen)
            if abs(f["value"] - baseline.get(f["vital"], f["value"])) > BASELINE_TOLERANCE[f["vital"]]]


def safety_rules(v: dict) -> list:
    hits = []
    if v["spo2"] < 85:
        hits.append("SpO₂ below 85%")
    if v["rr"] < 8:
        hits.append("Breathing rate below 8")
    if v["rr"] > 30:
        hits.append("Breathing rate above 30")
    if v["sbp"] < 90:
        hits.append("Systolic BP below 90")
    if v["hr"] > 130:
        hits.append("Heart rate above 130")
    if v["temp"] > 39.5:
        hits.append("Temperature above 39.5°C")
    return hits


class AgentState(TypedDict, total=False):
    patient: dict
    vitals: dict
    settings: dict
    findings: list
    context: list
    decision: dict
    prompt: str
    raw: str
    trace: list


class WardAgent:
    def __init__(self, kb, get_settings):
        self.kb = kb
        self.get_settings = get_settings
        g = StateGraph(AgentState)
        g.add_node("check_vitals", self.check_vitals)
        g.add_node("retrieve_context", self.retrieve_context)
        g.add_node("reason", self.reason)
        g.add_node("decide", self.decide)
        g.set_entry_point("check_vitals")
        g.add_conditional_edges("check_vitals", lambda s: "retrieve_context" if s["findings"] else END,
                                {"retrieve_context": "retrieve_context", END: END})
        g.add_edge("retrieve_context", "reason")
        g.add_edge("reason", "decide")
        g.add_edge("decide", END)
        self.graph = g.compile()

    # ---------- helpers ----------
    @staticmethod
    def _trace(state, step, t0, note):
        return (state.get("trace") or []) + [{"step": step, "ms": int((time.perf_counter() - t0) * 1000), "note": note}]

    # ---------- nodes ----------
    def check_vitals(self, state: AgentState):
        t0 = time.perf_counter()
        screen = state["settings"]["screen"]
        findings = find_concerns(state["vitals"], screen, state["patient"]["baseline"])
        # dangerous values always go on, even if the patient's baseline is unusual
        if not findings and safety_rules(state["vitals"]):
            findings = find_abnormal(state["vitals"], screen)
        note = ("All vitals normal for this patient - no AI call needed." if not findings
                else f"{len(findings)} outside range: " + "; ".join(f["text"] for f in findings))
        return {"findings": findings, "trace": self._trace(state, "check_vitals", t0, note)}

    def retrieve_context(self, state: AgentState):
        t0 = time.perf_counter()
        p = state["patient"]
        q = f"{p['diagnosis']}. " + "; ".join(f["text"] for f in state["findings"])
        ctx = self.kb.search(p["id"], q)
        n_rec = sum(1 for c in ctx if c["kind"] == "patient_record")
        note = f"Found {n_rec} patient-record and {len(ctx) - n_rec} guideline passages."
        return {"context": ctx, "trace": self._trace(state, "retrieve_context", t0, note)}

    def build_prompt(self, state: AgentState) -> str:
        p, v = state["patient"], state["vitals"]
        b = p["baseline"]
        lines = [
            f"PATIENT: {p['name']}, {p['age']} {p['gender']}, {p['bed']}. Diagnosis: {p['diagnosis']}.",
            "LATEST VITALS (usual baseline in brackets): " + ", ".join(
                f"{NAMES[k]} {v[k]}{UNITS[k]} [{b.get(k)}]" for k in NAMES),
            "OUTSIDE SCREENING RANGES: " + "; ".join(f["text"] for f in state["findings"]),
            "",
            "RETRIEVED PASSAGES:",
        ]
        for i, c in enumerate(state.get("context") or [], 1):
            lines.append(f"[{i}] ({c['source']}) {c['text']}")
        lines += ["", "Is this deterioration for THIS patient? Reply with the JSON only."]
        return "\n".join(lines)

    def backup_rules(self, state: AgentState) -> dict:
        b, v = state["patient"]["baseline"], state["vitals"]
        real = [f for f in state["findings"]
                if abs(v[f["vital"]] - b.get(f["vital"], v[f["vital"]])) > BASELINE_TOLERANCE[f["vital"]]]
        if not real:
            return {"urgency": "low",
                    "reason": "Out-of-range values are close to this patient's documented baseline.",
                    "action": "Keep watching and recheck at the next reading."}
        names = ", ".join(NAMES[f["vital"]] for f in real)
        if len(real) == 1:
            return {"urgency": "medium", "reason": f"{names} has moved away from this patient's baseline.",
                    "action": "Nurse to review the patient and recheck vitals within 15 minutes."}
        return {"urgency": "high", "reason": f"Several vitals ({names}) have moved away from this patient's baseline.",
                "action": "Nurse to assess the patient now and call the doctor."}

    def reason(self, state: AgentState):
        t0 = time.perf_counter()
        prompt = self.build_prompt(state)
        model = state["settings"]["model"]
        raw, decided_by = "", "IBM Granite"
        try:
            res = ollama.chat(
                model=model,
                messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                format="json",
                options={"temperature": 0.1},
                keep_alive="30m",
            )
            raw = res["message"]["content"]
            d = json.loads(raw)
            urg = str(d.get("urgency", "")).lower().strip()
            if urg not in ("low", "medium", "high"):
                raise ValueError(f"bad urgency {urg!r}")
            decision = {"urgency": urg, "reason": str(d.get("reason", "")).strip(),
                        "action": str(d.get("action", "")).strip()}
            note = f"{model} answered: {urg.upper()}"
        except Exception as e:  # Ollama down, model missing, bad JSON...
            decision = self.backup_rules(state)
            decided_by = "Backup rules"
            raw = raw or f"(no answer: {type(e).__name__}: {e})"
            note = f"Model unavailable ({type(e).__name__}); backup rules gave {decision['urgency'].upper()}"
        decision["decided_by"] = decided_by
        decision["model"] = model if decided_by == "IBM Granite" else None
        return {"decision": decision, "prompt": prompt, "raw": raw,
                "trace": self._trace(state, "reason", t0, note)}

    def decide(self, state: AgentState):
        t0 = time.perf_counter()
        d = dict(state["decision"])
        hits = safety_rules(state["vitals"])
        if hits and d["urgency"] != "high":
            d["ai_urgency"] = d["urgency"]
            d["urgency"] = "high"
            d["reason"] = f"Safety rule: {', '.join(hits)}. " + d["reason"]
            d["decided_by"] = d["decided_by"] + " + Safety rules"
        d["safety_rules"] = hits
        d["notify"] = {"low": [], "medium": ["Nurse"], "high": ["Nurse", "Doctor"]}[d["urgency"]]
        note = f"Urgency {d['urgency'].upper()}" + (f" (safety rules: {', '.join(hits)})" if hits else "") + \
               (f" -> notify {' + '.join(d['notify'])}" if d["notify"] else " -> keep watching")
        return {"decision": d, "trace": self._trace(state, "decide", t0, note)}

    # ---------- public ----------
    def run(self, patient: dict, vitals: dict) -> dict:
        state = self.graph.invoke({"patient": patient, "vitals": vitals, "settings": self.get_settings(), "trace": []})
        return state


def model_status(model: str) -> dict:
    """Is Ollama running and is the model pulled?"""
    try:
        res = ollama.list()
        models = res.get("models", []) if isinstance(res, dict) else getattr(res, "models", [])
        names = []
        for m in models:
            n = m.get("model") or m.get("name") if isinstance(m, dict) else getattr(m, "model", None)
            if n:
                names.append(n)
        ok = any(n == model or n.split(":")[0] == model or n == f"{model}:latest" for n in names)
        return {"ollama": True, "model": model, "available": ok, "installed": names}
    except Exception as e:
        return {"ollama": False, "model": model, "available": False, "installed": [], "error": str(e)}
