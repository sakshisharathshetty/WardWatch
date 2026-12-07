"""Simulated bedside monitors for WardWatch.

Each patient has a baseline for 5 vitals. Every tick each vital moves a fraction
of the way towards a target, plus small random noise. The target depends on the
patient's mode: stable (baseline), deteriorating (the patient's own
`deteriorates_to` values) or a spike.
"""
import random

VITALS = ["hr", "spo2", "sbp", "rr", "temp"]

NOISE = {"hr": 1.5, "spo2": 0.4, "sbp": 2.0, "rr": 0.5, "temp": 0.05}

SPEED = {"stable": 0.12, "deteriorating": 0.06, "spike": 0.35}

SPIKES = {
    "spo2_drop": {"label": "SpO₂ drop", "target": {"spo2": 84, "rr": 9, "hr": 104}},
    "fast_hr": {"label": "Fast heart rate", "target": {"hr": 134}},
    "low_bp": {"label": "Low blood pressure", "target": {"sbp": 82, "hr": 116}},
    "fever": {"label": "Fever", "target": {"temp": 39.4, "hr": 112, "rr": 24}},
    "slow_breathing": {"label": "Slow breathing", "target": {"rr": 7, "spo2": 88}},
}

MODES = ["stable", "deteriorating", *SPIKES.keys()]

# physical limits so noise never produces impossible values
LIMITS = {"hr": (20, 220), "spo2": (50, 100), "sbp": (40, 260), "rr": (3, 60), "temp": (33.0, 42.5)}

DECIMALS = {"hr": 0, "spo2": 0, "sbp": 0, "rr": 0, "temp": 1}


def mode_label(mode: str) -> str:
    if mode == "stable":
        return "Normal"
    if mode == "deteriorating":
        return "Gradual deterioration"
    return SPIKES.get(mode, {}).get("label", mode)


class Monitor:
    """One simulated bedside monitor."""

    def __init__(self, patient: dict):
        self.patient = patient
        self.baseline = {k: float(v) for k, v in patient["baseline"].items()}
        self.values = dict(self.baseline)
        self.mode = "stable"

    def target(self) -> dict:
        t = dict(self.baseline)
        if self.mode == "deteriorating":
            t.update(self.patient.get("deteriorates_to", {}))
        elif self.mode in SPIKES:
            t.update(SPIKES[self.mode]["target"])
        return t

    def set_mode(self, mode: str):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self.mode = mode

    def step(self) -> dict:
        target = self.target()
        speed = SPEED["spike"] if self.mode in SPIKES else SPEED[self.mode]
        reading = {}
        for k in VITALS:
            v = self.values[k] + (target[k] - self.values[k]) * speed
            v += random.uniform(-NOISE[k], NOISE[k])
            lo, hi = LIMITS[k]
            v = max(lo, min(hi, v))
            self.values[k] = v
            reading[k] = round(v, DECIMALS[k]) if DECIMALS[k] else int(round(v))
        return reading
