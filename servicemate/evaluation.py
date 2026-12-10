"""Scoring of the understand step's structured output against the gold labels of the frozen test set (Task 2).

A gold label is {intents: [{name, slots, missing, depends_on?, condition?}], confirmation, out_of_scope}.
Predicted intents are paired with gold intents of the same name (the pair with the most equal slots first), and:

* intents       - the multiset of intent names equals the gold one (the order is not scored);
* slots         - micro precision / recall / F1 over structured slots; a wrong value counts as one false positive
                  and one false negative. Free-text slots (description, purpose, ...) are scored separately;
* missing       - precision / recall over the "missing" lists: does it ask for exactly what is missing?
* guessed       - slots filled although the gold lists them as missing, i.e. a detail the model made up;
* free_text     - gold free-text slots that the output has and that share a word with the gold value;
* dependency    - depends_on and condition equal the gold, on turns whose gold has them;
* confirmation, out_of_scope - equal to the gold;
* turn_correct  - intents, structured slots, missing, confirmation and out_of_scope all right (the strictest).
"""
from __future__ import annotations

import json
import re
import statistics

FREE_TEXT_SLOTS = ("description", "location", "purpose", "hint", "request", "items")
_TIME = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$", re.I)
_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = {"the", "and", "for", "with", "not", "has", "was", "are", "outside", "near", "from", "that", "this", "only",
         "keeps", "please", "just"}


def parse_raw(text: str) -> dict | None:
    """The first JSON object in a reply, without any repair (used for the JSON-validity metric)."""
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    value = json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
                return value if isinstance(value, dict) else None
    return None


def as_label(data: dict | None) -> dict:
    """A parsed model output in the gold-label shape (missing fields become empty)."""
    data = data if isinstance(data, dict) else {}
    intents = []
    for raw in data.get("intents") or []:
        if isinstance(raw, dict) and raw.get("name"):
            intents.append({"name": str(raw["name"]).strip(),
                            "slots": raw["slots"] if isinstance(raw.get("slots"), dict) else {},
                            "missing": [str(m) for m in raw.get("missing") or [] if isinstance(m, str)],
                            "depends_on": raw.get("depends_on"), "condition": raw.get("condition")})
    confirmation = data.get("confirmation")
    if isinstance(confirmation, bool):
        confirmation = "yes" if confirmation else "no"
    confirmation = confirmation.strip().lower() if isinstance(confirmation, str) and confirmation.strip() else None
    return {"intents": intents, "confirmation": confirmation, "out_of_scope": bool(data.get("out_of_scope", False))}


def _norm(key: str, value):
    if isinstance(value, dict):
        return {k: _norm(k, v) for k, v in value.items() if v not in (None, "")}
    if isinstance(value, list):
        return [_norm(key, v) for v in value]
    if key in ("nights", "guest_count"):
        try:
            return int(value)
        except (TypeError, ValueError):
            return str(value).strip().casefold()
    text = str(value).strip()
    m = _TIME.match(text)
    if key in ("slot", "new_slot", "value") and m:
        hour = int(m.group(1))
        if m.group(3):
            hour = hour % 12 + (12 if m.group(3).lower().startswith("p") else 0)
        return f"{hour:02d}:{m.group(2) or '00'}"
    return text.casefold()


def _resolve(ref, bookings: list[dict]) -> str | None:
    if isinstance(ref, str):
        return ref.strip().upper()
    if isinstance(ref, dict):
        given = {k: _norm(k, v) for k, v in ref.items() if k in ("amenity", "date", "slot") and v}
        found = [b for b in bookings if given and all(_norm(k, b[k]) == v for k, v in given.items())]
        return found[0]["booking_id"] if len(found) == 1 else None
    return None


def same_value(key: str, gold, pred, bookings: list[dict] = ()) -> bool:
    if key == "booking_ref":
        g, p = _resolve(gold, list(bookings)), _resolve(pred, list(bookings))
        if g and p:
            return g == p
        if isinstance(gold, dict) and isinstance(pred, dict):
            return all(_norm(k, pred.get(k)) == _norm(k, v) for k, v in gold.items() if k in ("amenity", "date"))
        return False
    return _norm(key, gold) == _norm(key, pred)


def _words(value) -> set[str]:
    text = " ".join(map(str, value)) if isinstance(value, list) else str(value)
    return {w for w in _WORD.findall(text.lower().replace("_", " ")) if w not in _STOP}


def _pair(gold: list[dict], pred: list[dict], bookings) -> list[tuple[int | None, int | None]]:
    used, pairs = set(), []
    for gi, g in enumerate(gold):
        best, best_score = None, -1
        for pi, p in enumerate(pred):
            if pi in used or p["name"] != g["name"]:
                continue
            score = sum(1 for k, v in g["slots"].items() if k in p["slots"] and same_value(k, v, p["slots"][k], bookings))
            if score > best_score:
                best, best_score = pi, score
        if best is not None:
            used.add(best)
        pairs.append((gi, best))
    pairs += [(None, pi) for pi in range(len(pred)) if pi not in used]
    return pairs


def _dependency(intent: dict) -> tuple:
    """A condition ("instead_of_first", "only_if_first_unavailable") names the first intent, so it implies
    depends_on 0; both ways of writing it route the same."""
    condition = intent.get("condition") or None
    depends_on = intent.get("depends_on")
    return (depends_on if depends_on is not None else (0 if condition else None)), condition


def score_turn(gold: dict, pred: dict, bookings: list[dict] = ()) -> dict:
    """Per-turn counts; aggregate() turns a list of them into the reported metrics."""
    g_int, p_int = gold.get("intents") or [], pred.get("intents") or []
    s = {"slot_tp": 0, "slot_pred": 0, "slot_gold": 0, "miss_tp": 0, "miss_pred": 0, "miss_gold": 0, "guessed": 0,
         "ft_gold": 0, "ft_present": 0, "ft_overlap": 0, "ft_extra": 0, "wrong_slots": []}
    missing_ok = True
    for gi, pi in _pair(g_int, p_int, bookings):
        g = g_int[gi] if gi is not None else {"name": None, "slots": {}, "missing": []}
        p = p_int[pi] if pi is not None else {"name": None, "slots": {}, "missing": []}
        g_struct = {k: v for k, v in g["slots"].items() if k not in FREE_TEXT_SLOTS}
        p_struct = {k: v for k, v in p["slots"].items() if k not in FREE_TEXT_SLOTS}
        s["slot_gold"] += len(g_struct)
        s["slot_pred"] += len(p_struct)
        for k, v in g_struct.items():
            if k in p_struct and same_value(k, v, p_struct[k], bookings):
                s["slot_tp"] += 1
            else:
                s["wrong_slots"].append(f"{g['name'] or p['name']}.{k}")
        s["wrong_slots"] += [f"{p['name']}.{k}" for k in p_struct if k not in g_struct]
        g_miss, p_miss = set(g.get("missing") or []), set(p.get("missing") or [])
        s["miss_tp"] += len(g_miss & p_miss)
        s["miss_pred"] += len(p_miss)
        s["miss_gold"] += len(g_miss)
        missing_ok &= g_miss == p_miss
        if gi is not None and pi is not None:
            s["guessed"] += len(set(p_struct) & g_miss)
            for k, v in g["slots"].items():
                if k in FREE_TEXT_SLOTS:
                    s["ft_gold"] += 1
                    if k in p["slots"]:
                        s["ft_present"] += 1
                        s["ft_overlap"] += bool(_words(v) & _words(p["slots"][k]))
            s["ft_extra"] += sum(1 for k in p["slots"] if k in FREE_TEXT_SLOTS and k not in g["slots"])
    names_ok = sorted(i["name"] for i in g_int) == sorted(i["name"] for i in p_int)
    s["intent_match"] = names_ok
    s["confirmation_ok"] = gold.get("confirmation") == pred.get("confirmation")
    s["oos_gold"], s["oos_pred"] = bool(gold.get("out_of_scope")), bool(pred.get("out_of_scope"))
    has_dep = any(_dependency(i) != (None, None) for i in g_int)
    s["has_dependency"] = has_dep
    if has_dep:
        pairs = [(g_int[gi], p_int[pi]) for gi, pi in _pair(g_int, p_int, bookings)
                 if gi is not None and pi is not None]
        s["dependency_ok"] = names_ok and all(_dependency(g) == _dependency(p) for g, p in pairs)
    else:
        s["dependency_ok"] = None
    s["spurious_dependency"] = not has_dep and any(_dependency(i) != (None, None) for i in p_int)
    s["turn_correct"] = (names_ok and s["slot_tp"] == s["slot_gold"] == s["slot_pred"] and missing_ok and
                         s["confirmation_ok"] and s["oos_gold"] == s["oos_pred"])
    return s


def _ratio(num: float, den: float) -> float | None:
    return round(num / den, 4) if den else None


def _f1(p: float | None, r: float | None) -> float | None:
    if p is None or r is None:
        return None
    return round(2 * p * r / (p + r), 4) if p + r else 0.0


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def aggregate(rows: list[dict]) -> dict:
    """rows: per-turn dicts with the score_turn() fields, plus optional json_valid, prompt_tokens,
    completion_tokens and latency_ms."""
    n = len(rows)
    if not n:
        return {"n": 0}
    total = {k: sum(r[k] for r in rows) for k in ("slot_tp", "slot_pred", "slot_gold", "miss_tp", "miss_pred",
                                                  "miss_gold", "guessed", "ft_gold", "ft_present", "ft_overlap",
                                                  "ft_extra")}
    slot_p, slot_r = _ratio(total["slot_tp"], total["slot_pred"]), _ratio(total["slot_tp"], total["slot_gold"])
    miss_p, miss_r = _ratio(total["miss_tp"], total["miss_pred"]), _ratio(total["miss_tp"], total["miss_gold"])
    oos_tp = sum(r["oos_gold"] and r["oos_pred"] for r in rows)
    dep = [r["dependency_ok"] for r in rows if r["dependency_ok"] is not None]
    out = {"n": n,
           "json_valid": _ratio(sum(bool(r.get("json_valid", True)) for r in rows), n),
           "intent_match": _ratio(sum(r["intent_match"] for r in rows), n),
           "slot_precision": slot_p, "slot_recall": slot_r, "slot_f1": _f1(slot_p, slot_r),
           "missing_precision": miss_p, "missing_recall": miss_r, "missing_f1": _f1(miss_p, miss_r),
           "guessed": total["guessed"], "missing_gold": total["miss_gold"],
           "oos_precision": _ratio(oos_tp, sum(r["oos_pred"] for r in rows)),
           "oos_recall": _ratio(oos_tp, sum(r["oos_gold"] for r in rows)),
           "confirmation_acc": _ratio(sum(r["confirmation_ok"] for r in rows), n),
           "dependency_acc": _ratio(sum(dep), len(dep)), "dependency_n": len(dep),
           "spurious_dependency": sum(r["spurious_dependency"] for r in rows),
           "free_text_present": _ratio(total["ft_present"], total["ft_gold"]),
           "free_text_overlap": _ratio(total["ft_overlap"], total["ft_gold"]),
           "free_text_extra": total["ft_extra"],
           "turn_acc": _ratio(sum(r["turn_correct"] for r in rows), n)}
    for key in ("prompt_tokens", "completion_tokens", "latency_ms"):
        values = [r[key] for r in rows if r.get(key) is not None]
        if values:
            out[f"{key}_mean"] = round(statistics.mean(values), 1)
            out[f"{key}_p50"] = round(percentile(values, 0.5), 1)
            out[f"{key}_p95"] = round(percentile(values, 0.95), 1)
    return out
