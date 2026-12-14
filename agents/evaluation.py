"""Independent basic route consistency checks and recommendation."""

import math
from distance import ApproximateRoadDistance


class EvaluationAgent:
    name = "evaluation"

    def run(self, scenario: dict, result: dict) -> dict:
        expected = {store["id"] for store in scenario["stores"]}
        served = [stop["store_id"] for route in result["routes"] for stop in route["stops"]]
        unserved = [store["store_id"] for store in result["unserved_stores"]]
        valid = len(served) == len(set(served)) and len(unserved) == len(set(unserved)) and not (set(served) & set(unserved)) and set(served) | set(unserved) == expected
        stores = {store["id"]: store for store in scenario["stores"]}
        trucks = {truck["id"]: truck for truck in scenario["trucks"]}
        provider = ApproximateRoadDistance()
        def to_minutes(clock: str) -> int:
            hour, minute = map(int, clock.split(":"))
            return hour * 60 + minute

        for route in result["routes"]:
            truck = trucks[route["truck_id"]]
            valid = valid and route["load_cartons"] <= truck["capacity_cartons"]
            valid = valid and route["distance_km"] <= truck["max_route_km"]
            valid = valid and route["driving_hours"] <= truck["max_driving_hours"]
            valid = valid and (not route["used"] or route["return_minute"] <= to_minutes(scenario["depot_schedule"]["latest_return_time"]))
            for stop in route["stops"]:
                opening, closing = stop["time_window"]
                minute = stop["arrival_minute"]
                valid = valid and (to_minutes(opening) <= minute <= to_minutes(closing))
            points = [scenario["depot"], *[stores[stop["store_id"]] for stop in route["stops"]]]
            if route["used"]:
                points.append(scenario["depot"])
                recalculated = sum(provider.distance_km(a, b) for a, b in zip(points, points[1:]))
                valid = valid and math.isclose(recalculated, route["distance_km"], abs_tol=0.03)
        if not valid:
            raise RuntimeError("Independent evaluation found missing or duplicate store assignments")
        return {"independent_validation": "passed", "feasible_routes": result["totals"]["trips"], "ranked_alternatives": 1, "recommendation": "Use the OR-Tools plan; only integrated solver candidate."}
