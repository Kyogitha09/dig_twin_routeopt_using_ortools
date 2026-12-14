"""Input validation and explainable routing problem classification."""


class ProblemUnderstandingAgent:
    name = "problem_understanding"

    def run(self, scenario: dict, validator) -> dict:
        parsed = validator(scenario)
        types = ["CVRP"]
        if len(parsed["trucks"]) > 1:
            types.append("heterogeneous fleet")
        if any(store.get("time_window") for store in parsed["stores"]):
            types.append("VRP with time windows")
        return {
            "problem_type": types, "locations": len(parsed["stores"]),
            "vehicles": len(parsed["trucks"]), "depots": 1,
            "constraints": ["vehicle capacity", "maximum route distance", "maximum driving time", "store time windows", "depot return deadline"],
            "objectives": ["minimise fleet operating cost", "serve as many deliveries as possible"],
            "complexity": "small" if len(parsed["stores"]) <= 30 else "medium",
            "validation": "valid",
        }
