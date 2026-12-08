"""
Rule Engine — the "Rule Engine" box in the architecture diagram.

This centralizes every threshold-based health rule in one place, so:
  - services/health.py evaluates metrics against these rules instead of
    hardcoding thresholds inline
  - the rules are viewable/editable at runtime via routes/rules.py
    (GET to list, PATCH to change a threshold) without redeploying
  - env vars still work as the initial default, so existing .env-based
    deployments keep behaving the same on first boot

Each rule is a simple, declarative dict — enough for a first "Rule Engine"
without pulling in a full rules-DSL dependency. `evaluate()` is the single
entry point health.py calls per metric.
"""
import os
import threading

_lock = threading.Lock()

# rule_id -> rule dict. `comparator` is one of "gte" (>=) or "lte" (<=).
_RULES: dict = {
    "cpu_utilization": {
        "id":          "cpu_utilization",
        "label":       "High CPU Utilization",
        "alert_type":  "High CPU Utilization",
        "severity":    "P2",
        "metric":      "cpu_pct",
        "comparator":  "gte",
        "threshold":   float(os.getenv("CPU_ALERT_THRESHOLD", "85")),
        "unit":        "%",
    },
    "memory_utilization": {
        "id":          "memory_utilization",
        "label":       "High Memory Utilization",
        "alert_type":  "High Memory Utilization",
        "severity":    "P2",
        "metric":      "mem_pct",
        "comparator":  "gte",
        "threshold":   float(os.getenv("MEM_ALERT_THRESHOLD", "90")),
        "unit":        "%",
    },
    "bandwidth_utilization": {
        "id":          "bandwidth_utilization",
        "label":       "High Bandwidth Utilization",
        "alert_type":  "High Bandwidth Utilization",
        "severity":    "P2",
        "metric":      "iface_util_pct",
        "comparator":  "gte",
        "threshold":   float(os.getenv("BANDWIDTH_ALERT_THRESHOLD", "90")),
        "unit":        "%",
    },
    "latency": {
        "id":          "latency",
        "label":       "High Latency",
        "alert_type":  "High Latency",
        "severity":    "P3",
        "metric":      "avg_latency_ms",
        "comparator":  "gte",
        "threshold":   float(os.getenv("LATENCY_ALERT_THRESHOLD_MS", "150")),
        "unit":        "ms",
    },
    "packet_loss": {
        "id":          "packet_loss",
        "label":       "Packet Loss",
        "alert_type":  "Packet Loss",
        "severity":    "P2",
        "metric":      "loss_pct",
        "comparator":  "gte",
        "threshold":   float(os.getenv("PACKET_LOSS_ALERT_THRESHOLD", "5")),
        "unit":        "%",
    },
}


def get_all_rules() -> list:
    with _lock:
        return [dict(r) for r in _RULES.values()]


def get_rule(rule_id: str) -> dict | None:
    with _lock:
        r = _RULES.get(rule_id)
        return dict(r) if r else None


def update_rule_threshold(rule_id: str, threshold: float) -> dict | None:
    with _lock:
        if rule_id not in _RULES:
            return None
        _RULES[rule_id]["threshold"] = float(threshold)
        return dict(_RULES[rule_id])


def evaluate(rule_id: str, value: float) -> bool:
    """True if `value` breaches the rule's threshold (i.e. should alert)."""
    rule = _RULES.get(rule_id)
    if rule is None or value is None:
        return False
    if rule["comparator"] == "gte":
        return value >= rule["threshold"]
    if rule["comparator"] == "lte":
        return value <= rule["threshold"]
    return False


def threshold(rule_id: str) -> float:
    rule = _RULES.get(rule_id)
    return rule["threshold"] if rule else float("inf")
