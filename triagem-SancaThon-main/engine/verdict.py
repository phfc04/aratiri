#!/usr/bin/env python3
"""Triagem verdict engine: agent report JSON in, machine passport out.

Rules live in rules.yaml (transparent, tweakable without code changes);
prices in data/prices.csv and typical weights in data/mass.csv. Every
verdict cites the rule id that produced it.

Usage:
  python3 engine/verdict.py report.json
  python3 agent/collect.py --mock agent/fixtures/wsl-partial | python3 engine/verdict.py

Exit codes: 0 ok (passport printed), 2 bad input/rules (error JSON printed).
"""

import argparse
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ENGINE_VERSION = "0.1.0"
RULES_VERSION = 1
HERE = Path(__file__).resolve().parent
DEFAULT_RULES = HERE / "rules.yaml"
DEFAULT_PRICES = HERE.parent / "data" / "prices.csv"
DEFAULT_MASS = HERE.parent / "data" / "mass.csv"

TARGETS = ("disk", "ram", "cpu", "motherboard", "machine")
PART_FATES = ("reusar", "revender", "reciclar", "testar")
MACHINE_FATES = ("reusar_inteira", "desmontar", "pendente")
OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "exists", "missing",
       "contains", "bit_set")


class EngineError(Exception):
    pass


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def dotted_get(node, dotted, default=None):
    cur = node
    for key in dotted.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def eval_condition(cond, ctx, thresholds):
    if not isinstance(cond, dict) or "field" not in cond or "op" not in cond:
        raise EngineError("bad condition: %r" % (cond,))
    op = cond["op"]
    want = cond.get("value")
    if isinstance(want, str) and want.startswith("$"):
        key = want[1:]
        if key not in thresholds:
            raise EngineError("unknown threshold $%s" % key)
        want = thresholds[key]
    got = dotted_get(ctx, cond["field"])
    if op == "eq":
        return got == want
    if op == "ne":
        return got != want
    if op == "exists":
        return got is not None
    if op == "missing":
        return got is None
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_num(got) and is_num(want)):
            return False
        return {"gt": got > want, "gte": got >= want,
                "lt": got < want, "lte": got <= want}[op]
    if op == "contains":
        if isinstance(got, str) and isinstance(want, str):
            return want.lower() in got.lower()
        if isinstance(got, list):
            return want in got
        return False
    if op == "bit_set":
        if not isinstance(got, int) or isinstance(got, bool):
            return False
        if not isinstance(want, int) or not 0 <= want <= 30:
            raise EngineError("bit_set needs a bit 0..30, got %r" % (want,))
        return bool((got >> want) & 1)
    raise EngineError("unknown op %r" % (op,))


def rule_matches(rule, ctx, thresholds):
    for cond in rule.get("all") or []:
        if not eval_condition(cond, ctx, thresholds):
            return False
    groups = rule.get("any")
    if groups:
        for group in groups:
            if all(eval_condition(cond, ctx, thresholds) for cond in group):
                break
        else:
            return False
    return True


def render_value(value):
    if value is None:
        return "?"
    if isinstance(value, bool):
        return "sim" if value else "não"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def render_reason(template, ctx, thresholds):
    def replace(match):
        key = match.group(1)
        value = dotted_get(ctx, key)
        if value is None and "." not in key and key in thresholds:
            value = thresholds[key]
        return render_value(value)

    return re.sub(r"\{([\w.]+)\}", replace, template or "")


def validate_rules(doc, path):
    problems = []
    if not isinstance(doc, dict):
        raise EngineError("rules %s must be a mapping" % path)
    if doc.get("version") != RULES_VERSION:
        problems.append("version must be %d" % RULES_VERSION)
    thresholds = doc.get("thresholds") or {}
    if not isinstance(thresholds, dict):
        problems.append("thresholds must be a mapping")
        thresholds = {}
    rules = doc.get("rules")
    if not isinstance(rules, list) or not rules:
        problems.append("rules must be a non-empty list")
        rules = []

    def check_cond(cond, where):
        if not isinstance(cond, dict):
            problems.append("%s: condition must be a mapping" % where)
            return
        if not isinstance(cond.get("field"), str):
            problems.append("%s: condition needs a field" % where)
        if cond.get("op") not in OPS:
            problems.append("%s: unknown op %r" % (where, cond.get("op")))
        want = cond.get("value")
        if isinstance(want, str) and want.startswith("$") \
                and want[1:] not in thresholds:
            problems.append("%s: unknown threshold %s" % (where, want))

    for pos, rule in enumerate(rules):
        where = "rule #%d (%s)" % (pos, (rule or {}).get("id", "?"))
        if not isinstance(rule, dict):
            problems.append("%s: must be a mapping" % where)
            continue
        if not isinstance(rule.get("id"), str):
            problems.append("%s: needs a string id" % where)
        target = rule.get("target")
        if target not in TARGETS:
            problems.append("%s: bad target %r" % (where, target))
        allowed = MACHINE_FATES if target == "machine" else PART_FATES
        if rule.get("fate") not in allowed:
            problems.append("%s: bad fate %r" % (where, rule.get("fate")))
        if not isinstance(rule.get("reason"), str):
            problems.append("%s: needs a reason string" % where)
        if "caveats" in rule and not isinstance(rule["caveats"], list):
            problems.append("%s: caveats must be a list" % where)
        for cond in rule.get("all") or []:
            check_cond(cond, where + " all:")
        groups = rule.get("any")
        if groups is not None:
            if not isinstance(groups, list):
                problems.append("%s: any: must be a list of groups" % where)
            else:
                for group in groups:
                    if not isinstance(group, list):
                        problems.append("%s: any: group must be a list"
                                        % where)
                    else:
                        for cond in group:
                            check_cond(cond, where + " any:")
    if problems:
        raise EngineError("bad rules %s:\n- %s" % (path, "\n- ".join(problems)))
    return doc


def load_rules(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise EngineError("cannot read rules %s: %s" % (path, exc))
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise EngineError("invalid YAML in %s: %s" % (path, exc))
    return validate_rules(doc, path)


def first_match(rules, ctx, thresholds, fallback_fate):
    for rule in rules:
        if rule_matches(rule, ctx, thresholds):
            return rule
    return {"id": None, "fate": fallback_fate,
            "reason": "nenhuma regra cobriu este caso", "caveats": []}


def join_words(*values):
    return " ".join(v for v in values if v)


def build_parts(report):
    parts, excluded = [], []
    for disk in report.get("disks") or []:
        if not isinstance(disk, dict):
            continue
        if disk.get("is_boot_media"):
            excluded.append(disk.get("name") or "disk")
            continue
        smart = disk.get("smart") or {}
        size = disk.get("size_bytes")
        size_gb = round(size / 1e9, 1) if isinstance(size, (int, float)) \
            else None
        data = dict(disk)
        data["size_gb"] = size_gb
        parts.append({"kind": "disk", "name": disk.get("name") or "disk",
                      "price_key": "disk", "size_gb": size_gb,
                      "descriptor": join_words(
                          disk.get("type"),
                          smart.get("form_factor") if isinstance(smart, dict)
                          else None,
                          disk.get("model"), disk.get("transport")),
                      "data": data})
    for pos, mod in enumerate((report.get("memory") or {}).get("modules")
                              or []):
        if not isinstance(mod, dict):
            continue
        size_mb = mod.get("size_mb")
        size_gb = round(size_mb / 1024, 1) \
            if isinstance(size_mb, (int, float)) else None
        data = dict(mod)
        data["size_gb"] = size_gb
        parts.append({"kind": "ram",
                      "name": mod.get("slot") or "module-%d" % pos,
                      "price_key": "ram", "size_gb": size_gb,
                      "descriptor": join_words(
                          mod.get("type"), mod.get("slot"),
                          "ECC" if mod.get("ecc") else None),
                      "data": data})
    cpu = report.get("cpu")
    cpu = cpu if isinstance(cpu, dict) else {}
    parts.append({"kind": "cpu", "name": cpu.get("model") or "cpu",
                  "price_key": "cpu", "size_gb": None,
                  "descriptor": cpu.get("model") or "", "data": cpu})
    board = report.get("motherboard")
    board = board if isinstance(board, dict) else {}
    parts.append({"kind": "motherboard",
                  "name": board.get("product") or "motherboard",
                  "price_key": "motherboard", "size_gb": None,
                  "descriptor": join_words(board.get("manufacturer"),
                                           board.get("product")),
                  "data": board})
    return parts, excluded


def load_table(path):
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    except OSError:
        return []


def iter_matches(rows, component, descriptor):
    desc = (descriptor or "").lower()
    for row in rows or []:
        if (row.get("component") or "").strip().lower() != component:
            continue
        tokens = [(token or "").strip().lower()
                  for token in (row.get("match") or "").split(",")]
        tokens = [token for token in tokens if token]
        if all(token in desc for token in tokens):
            yield row


def price_part(rows, part):
    for row in iter_matches(rows, part["price_key"], part["descriptor"]):
        try:
            low, high = float(row["min_brl"]), float(row["max_brl"])
        except (KeyError, TypeError, ValueError):
            continue
        unit = (row.get("unit") or "unit").strip().lower()
        if unit == "gb":
            if part["size_gb"] is None:
                continue
            low_v, high_v = round(low * part["size_gb"], 2), \
                round(high * part["size_gb"], 2)
            if low == high:
                basis = "R$ %g/GB × %g GB" % (low, part["size_gb"])
            else:
                basis = "R$ %g–%g/GB × %g GB" % (low, high, part["size_gb"])
        else:
            low_v, high_v = round(low, 2), round(high, 2)
            basis = ("R$ %g" % low) if low == high \
                else ("R$ %g–%g" % (low, high))
        return {"status": "ok", "estimate": True,
                "min_brl": low_v, "max_brl": high_v, "basis": basis,
                "matched": row.get("match"), "unit": unit,
                "price_source": row.get("price_source"),
                "collected_at": row.get("collected_at"),
                "note": row.get("note")}
    return {"status": "sem preço",
            "reason": "sem linha de preço para '%s'" % part["descriptor"]}


def mass_part(rows, part):
    for row in iter_matches(rows, part["price_key"], part["descriptor"]):
        try:
            kg = float(row["kg"])
        except (KeyError, TypeError, ValueError):
            continue
        return {"kg": kg, "basis": row.get("match"),
                "source": row.get("source"), "note": row.get("note")}
    return None


def judge(report, rules_path=DEFAULT_RULES, prices_path=DEFAULT_PRICES,
          mass_path=DEFAULT_MASS):
    if not isinstance(report, dict):
        raise EngineError("report must be a JSON object")
    if report.get("schema_version") != 1:
        raise EngineError("unsupported report schema_version %r"
                          % (report.get("schema_version"),))
    doc = load_rules(rules_path)
    thresholds = doc.get("thresholds") or {}
    by_target = {}
    for rule in doc["rules"]:
        by_target.setdefault(rule["target"], []).append(rule)

    parts, excluded = build_parts(report)
    judged = []
    for part in parts:
        rule = first_match(by_target.get(part["kind"], []), part["data"],
                           thresholds, "testar")
        judged.append({"kind": part["kind"], "name": part["name"],
                       "size_gb": part["size_gb"], "fate": rule["fate"],
                       "rule": rule["id"],
                       "reason": render_reason(rule["reason"], part["data"],
                                               thresholds),
                       "caveats": list(rule.get("caveats") or [])})
    counts = {fate: 0 for fate in PART_FATES}
    for part in judged:
        counts[part["fate"]] += 1
    machine_ctx = {"counts": counts, "total": len(judged)}
    machine_rule = first_match(by_target.get("machine", []), machine_ctx,
                               thresholds, "pendente")

    prices = load_table(prices_path)
    masses = load_table(mass_path)
    for part, full in zip(judged, parts):
        part["value"] = price_part(prices, full)
        part["mass"] = mass_part(masses, full)

    resale = [part for part in judged
              if part["fate"] == "revender"
              and part["value"]["status"] == "ok"]
    totals = {
        "revenda_brl": {
            "min": round(sum(p["value"]["min_brl"] for p in resale), 2),
            "max": round(sum(p["value"]["max_brl"] for p in resale), 2),
            "parts": len(resale), "estimate": True},
        "unpriced_parts": sum(1 for p in judged
                              if p["value"]["status"] != "ok"),
        "diverted_kg": round(sum(p["mass"]["kg"] for p in judged
                                 if p["mass"]), 3),
        "unknown_mass_parts": sum(1 for p in judged if not p["mass"]),
        "mass_method": "pesos típicos de datasheet (estimativa)",
        "counts": counts,
    }
    return {
        "schema_version": 1,
        "engine": {"name": "triagem-engine", "version": ENGINE_VERSION,
                   "rules_version": doc["version"]},
        "judged_at": now_iso(),
        "inputs": {key: report.get(key) for key in
                   ("source", "collected_at", "collection_duration_ms",
                    "boot_media_detection", "anonymized")},
        "machine": {
            "fate": machine_rule["fate"], "rule": machine_rule["id"],
            "reason": render_reason(machine_rule["reason"], machine_ctx,
                                    thresholds)},
        "excluded_boot_media": excluded,
        "parts": judged,
        "totals": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Triagem verdict engine: report JSON -> passport JSON.")
    parser.add_argument("report", nargs="?",
                        help="report JSON file (default: stdin)")
    parser.add_argument("--rules", default=str(DEFAULT_RULES))
    parser.add_argument("--prices", default=str(DEFAULT_PRICES))
    parser.add_argument("--mass", default=str(DEFAULT_MASS))
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not args.report or args.report == "-":
            text = sys.stdin.read()
        else:
            text = Path(args.report).read_text(encoding="utf-8")
        report = json.loads(text)
        passport = judge(report, args.rules, args.prices, args.mass)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": "bad input: %s" % exc}))
        return 2
    except EngineError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(passport, indent=None if args.compact else 2,
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
