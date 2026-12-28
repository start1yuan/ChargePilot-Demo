"""Backstop for model parameters; never replaces auth, approval or idempotency."""

from decimal import Decimal

from backend.app.db.knowledge import RunContext


async def check_constraints(s, run_id, name, args):
    context = await s.get(RunContext, run_id)
    policy = context.manifest.get("constraint_policy", {}) if context else {}
    if name not in {
        "recommend_stations",
        "reserve_charger",
        "calculate_charging_cost",
        "search_stations",
    }:
        return None
    if policy.get("status") in {"unsatisfiable", "needs_clarification"}:
        comparison = policy.get("read_comparison", {})
        if name == "search_stations" and args.source in comparison.get("search_sources", []):
            return None
        if name != "calculate_charging_cost" or args.pile_id not in comparison.get("pile_ids", []):
            return {"ok": False, "code": "CONSTRAINTS_NEED_CLARIFICATION"}
    values = {k: v["value"] for k, v in policy.get("effective", {}).items()}
    args = args.model_dump(mode="json")
    if args.get("pile_id") in policy.get("excluded_pile_ids", []):
        return {"ok": False, "code": "CONSTRAINT_VIOLATION", "field": "pile_id"}
    desired = values.get("connector_type")
    actual = args.get("charging_type") or (args.get("pile_id", "").split(":")[-1])
    catalog_scan = name == "search_stations" and actual == "all"
    if desired in {"ac", "dc"} and actual and actual != desired and not catalog_scan:
        return {"ok": False, "code": "CONSTRAINT_VIOLATION", "field": "charging_type"}
    if values.get("pile_id") and args.get("pile_id") and args["pile_id"] != values["pile_id"]:
        return {"ok": False, "code": "CONSTRAINT_VIOLATION", "field": "pile_id"}
    for key, parameter in [("energy_kwh", "energy_kwh"), ("budget_yuan", "budget")]:
        if (
            key in values
            and parameter in args
            and Decimal(str(args[parameter])) != Decimal(values[key])
        ):
            return {"ok": False, "code": "CONSTRAINT_VIOLATION", "field": parameter}
    if args.get("pile_id") and args["pile_id"].split(":")[-1] in policy.get("excluded_types", []):
        return {"ok": False, "code": "CONSTRAINT_VIOLATION", "field": "pile_id"}
    return None
