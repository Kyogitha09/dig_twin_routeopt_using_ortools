"""HTTP entry point and OR-Tools vehicle-routing solver."""

from __future__ import annotations

import json
import math
import mimetypes
import sqlite3
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from datetime import datetime, timezone

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from distance import ApproximateRoadDistance, DistanceProvider
from agents.adaptive_execution import AdaptiveExecutionAgent
from agents.evaluation import EvaluationAgent
from agents.problem_understanding import ProblemUnderstandingAgent
from agents.solver_selection import SolverSelectionAgent


ROOT = Path(__file__).resolve().parent
SCENARIO_PATH = ROOT / "scenario.json"
HISTORY_PATH = ROOT / "routeopt.sqlite3"
COST_SCALE = 100
DISTANCE_SCALE = 1000


class ScenarioError(ValueError):
    pass


class InfeasibleError(RuntimeError):
    pass


def record_job(job: dict) -> None:
    """Persist auditable orchestration output in a small local SQLite history."""
    with sqlite3.connect(HISTORY_PATH) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL, scenario_id TEXT NOT NULL, payload TEXT NOT NULL)")
        connection.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?)", (job["id"], job["created_at"], job["status"], job["scenario_id"], json.dumps(job, ensure_ascii=False)))


def list_jobs() -> list[dict]:
    with sqlite3.connect(HISTORY_PATH) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL, scenario_id TEXT NOT NULL, payload TEXT NOT NULL)")
        rows = connection.execute("SELECT payload FROM jobs ORDER BY created_at DESC LIMIT 50").fetchall()
    return [json.loads(row[0]) for row in rows]


def solver_capabilities() -> dict:
    """Report real installed adapters; never imply unsupported engines ran."""
    import importlib.util
    return {
        "ortools": {"available": importlib.util.find_spec("ortools") is not None, "adapter": "native", "variants": ["CVRP", "heterogeneous fleet", "time windows", "optional visits"]},
        "pyvrp": {"available": importlib.util.find_spec("pyvrp") is not None, "adapter": "not integrated", "variants": []},
        "vroom": {"available": False, "adapter": "not integrated", "variants": [], "reason": "No VROOM service configured"},
    }


def run_adaptive_job(scenario: dict) -> dict:
    """Execute four explainable agents around the genuine OR-Tools adapter."""
    started = time.perf_counter()
    parsed = validate_scenario(scenario)
    capabilities = solver_capabilities()
    profile = ProblemUnderstandingAgent().run(scenario, validate_scenario)
    plan = SolverSelectionAgent().run(profile, capabilities, parsed["routing"]["time_limit_seconds"])
    if not plan["selected_solvers"]:
        raise RuntimeError("No installed, integrated solver is available")
    result, executions = AdaptiveExecutionAgent().run(plan, scenario, solve_scenario)
    evaluation = EvaluationAgent().run(scenario, result)
    elapsed = round(time.perf_counter() - started, 4)
    job = {
        "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "status": "completed",
        "scenario_id": scenario.get("scenario_id", "SAMPLE"), "profile": profile, "plan": plan,
        "executions": executions,
        "evaluation": evaluation,
        "result": result,
    }
    record_job(job)
    return job


def minutes_from_clock(value: str) -> int:
    try:
        hour_text, minute_text = value.split(":", maxsplit=1)
        hour, minute = int(hour_text), int(minute_text)
    except (AttributeError, ValueError) as exc:
        raise ScenarioError(f"Invalid clock value: {value!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScenarioError(f"Invalid clock value: {value!r}")
    return hour * 60 + minute


def clock_from_minutes(value: int) -> str:
    value %= 24 * 60
    return f"{value // 60:02d}:{value % 60:02d}"


def require_number(record: dict, key: str, *, minimum: float, context: str) -> float:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScenarioError(f"{context}.{key} must be a number")
    if not math.isfinite(value) or value < minimum:
        raise ScenarioError(f"{context}.{key} must be at least {minimum}")
    return float(value)


def require_integer(record: dict, key: str, *, minimum: int, context: str) -> int:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScenarioError(f"{context}.{key} must be an integer")
    if value < minimum:
        raise ScenarioError(f"{context}.{key} must be at least {minimum}")
    return value


def validate_coordinate(record: dict, context: str) -> None:
    latitude = require_number(record, "latitude", minimum=-90, context=context)
    longitude = require_number(record, "longitude", minimum=-180, context=context)
    if latitude > 90 or longitude > 180:
        raise ScenarioError(f"{context} coordinates are out of range")


def validate_scenario(scenario: Any) -> dict:
    if not isinstance(scenario, dict):
        raise ScenarioError("Scenario must be a JSON object")
    depot = scenario.get("depot")
    stores = scenario.get("stores")
    trucks = scenario.get("trucks")
    schedule = scenario.get("depot_schedule")
    routing = scenario.get("routing")
    if not isinstance(depot, dict) or not isinstance(stores, list) or not stores:
        raise ScenarioError("Scenario needs a depot and at least one store")
    if not isinstance(trucks, list) or not trucks:
        raise ScenarioError("Scenario needs at least one truck")
    if not isinstance(schedule, dict) or not isinstance(routing, dict):
        raise ScenarioError("Scenario needs depot_schedule and routing settings")
    if not depot.get("id") or not depot.get("label"):
        raise ScenarioError("depot needs id and label")

    validate_coordinate(depot, "depot")
    start_minute = minutes_from_clock(schedule.get("start_time"))
    latest_return = minutes_from_clock(schedule.get("latest_return_time"))
    if start_minute >= latest_return:
        raise ScenarioError("Depot start_time must be earlier than latest_return_time")

    average_speed = require_number(routing, "average_speed_kmh", minimum=0.1, context="routing")
    require_number(routing, "drop_penalty_cost", minimum=1, context="routing")
    time_limit = require_number(routing, "time_limit_seconds", minimum=1, context="routing")
    if time_limit > 30:
        raise ScenarioError("routing.time_limit_seconds must not exceed 30")

    identifiers = [depot.get("id")]
    for index, store in enumerate(stores, start=1):
        context = f"stores[{index - 1}]"
        if not isinstance(store, dict) or not store.get("id") or not store.get("label"):
            raise ScenarioError(f"{context} needs id and label")
        validate_coordinate(store, context)
        require_integer(store, "demand_cartons", minimum=1, context=context)
        require_integer(store, "service_minutes", minimum=0, context=context)
        window = store.get("time_window")
        if not isinstance(window, list) or len(window) != 2:
            raise ScenarioError(f"{context}.time_window must contain opening and closing times")
        window_start, window_end = map(minutes_from_clock, window)
        if window_start > window_end:
            raise ScenarioError(f"{context}.time_window opening must not follow closing")
        identifiers.append(store["id"])

    for index, truck in enumerate(trucks):
        context = f"trucks[{index}]"
        if (
            not isinstance(truck, dict)
            or not truck.get("id")
            or not truck.get("label")
            or not truck.get("type")
        ):
            raise ScenarioError(f"{context} needs id, label, and type")
        require_integer(truck, "capacity_cartons", minimum=1, context=context)
        for field in ("cost_per_km", "max_route_km", "max_driving_hours"):
            require_number(truck, field, minimum=0.1, context=context)
        require_number(truck, "fixed_cost", minimum=0, context=context)
        identifiers.append(truck["id"])

    if len(identifiers) != len(set(identifiers)):
        raise ScenarioError("Depot, store, and truck IDs must be unique")
    return {
        "depot": depot,
        "stores": stores,
        "trucks": trucks,
        "schedule": schedule,
        "routing": routing,
        "start_minute": start_minute,
        "latest_return_minute": latest_return,
        "average_speed_kmh": average_speed,
    }


def load_scenario(path: Path = SCENARIO_PATH) -> dict:
    try:
        scenario = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ScenarioError(f"Scenario file not found: {path.name}") from exc
    except json.JSONDecodeError as exc:
        raise ScenarioError(f"Scenario JSON is invalid: {exc.msg}") from exc
    validate_scenario(scenario)
    return scenario


def _individual_unserved_reason(
    store: dict,
    depot: dict,
    trucks: list[dict],
    distance_provider: DistanceProvider,
    average_speed: float,
    start_minute: int,
    latest_return: int,
) -> str | None:
    capacity_options = [
        truck for truck in trucks
        if truck["capacity_cartons"] >= store["demand_cartons"]
    ]
    if not capacity_options:
        return "Demand exceeds every truck's carton capacity"

    round_trip_km = 2 * distance_provider.distance_km(depot, store)
    distance_options = [
        truck for truck in capacity_options
        if round_trip_km <= truck["max_route_km"]
    ]
    if not distance_options:
        return "Round trip exceeds every suitable truck's distance limit"

    opening, closing = map(minutes_from_clock, store["time_window"])
    for truck in distance_options:
        outbound_minutes = math.ceil(
            distance_provider.distance_km(depot, store) / average_speed * 60
        )
        arrival = max(start_minute + outbound_minutes, opening)
        service_end = arrival + store["service_minutes"]
        return_minute = service_end + outbound_minutes
        driving_hours = 2 * outbound_minutes / 60
        if (
            arrival <= closing
            and return_minute <= latest_return
            and driving_hours <= truck["max_driving_hours"]
        ):
            return None
    return "No suitable truck can meet its time window and return limits"


def solve_scenario(
    scenario: dict,
    distance_provider: DistanceProvider | None = None,
) -> dict:
    parsed = validate_scenario(scenario)
    provider = distance_provider or ApproximateRoadDistance()
    depot = parsed["depot"]
    stores = parsed["stores"]
    trucks = parsed["trucks"]
    nodes = [depot, *stores]
    vehicle_count = len(trucks)
    manager = pywrapcp.RoutingIndexManager(len(nodes), vehicle_count, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distance_meters(from_index: int, to_index: int) -> int:
        origin = nodes[manager.IndexToNode(from_index)]
        destination = nodes[manager.IndexToNode(to_index)]
        return round(provider.distance_km(origin, destination) * DISTANCE_SCALE)

    distance_callback_index = routing.RegisterTransitCallback(distance_meters)
    routing.AddDimensionWithVehicleCapacity(
        distance_callback_index,
        0,
        [round(truck["max_route_km"] * DISTANCE_SCALE) for truck in trucks],
        True,
        "Distance",
    )
    distance_dimension = routing.GetDimensionOrDie("Distance")

    def carton_demand(from_index: int) -> int:
        node_index = manager.IndexToNode(from_index)
        return 0 if node_index == 0 else int(nodes[node_index]["demand_cartons"])

    demand_callback_index = routing.RegisterUnaryTransitCallback(carton_demand)
    routing.AddDimensionWithVehicleCapacity(
        demand_callback_index,
        0,
        [int(truck["capacity_cartons"]) for truck in trucks],
        True,
        "Capacity",
    )

    average_speed = parsed["average_speed_kmh"]

    def driving_minutes(from_index: int, to_index: int) -> int:
        return math.ceil(distance_meters(from_index, to_index) / DISTANCE_SCALE / average_speed * 60)

    driving_callback_index = routing.RegisterTransitCallback(driving_minutes)
    routing.AddDimensionWithVehicleCapacity(
        driving_callback_index,
        0,
        [math.floor(truck["max_driving_hours"] * 60) for truck in trucks],
        True,
        "Driving",
    )

    def travel_and_service_minutes(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        service = 0 if from_node == 0 else int(nodes[from_node]["service_minutes"])
        return driving_minutes(from_index, to_index) + service

    time_callback_index = routing.RegisterTransitCallback(travel_and_service_minutes)
    routing.AddDimension(
        time_callback_index,
        24 * 60,
        24 * 60,
        False,
        "Time",
    )
    time_dimension = routing.GetDimensionOrDie("Time")
    for vehicle in range(vehicle_count):
        time_dimension.CumulVar(routing.Start(vehicle)).SetRange(
            parsed["start_minute"], parsed["start_minute"]
        )
        time_dimension.CumulVar(routing.End(vehicle)).SetRange(
            parsed["start_minute"], parsed["latest_return_minute"]
        )

    for store_index, store in enumerate(stores, start=1):
        index = manager.NodeToIndex(store_index)
        opening, closing = map(minutes_from_clock, store["time_window"])
        time_dimension.CumulVar(index).SetRange(opening, closing)
        routing.AddDisjunction(
            [index],
            round(parsed["routing"]["drop_penalty_cost"] * COST_SCALE),
        )

    for vehicle, truck in enumerate(trucks):
        def vehicle_cost(from_index: int, to_index: int, cost_per_km: float = truck["cost_per_km"]) -> int:
            return round(
                distance_meters(from_index, to_index)
                / DISTANCE_SCALE
                * cost_per_km
                * COST_SCALE
            )

        cost_callback_index = routing.RegisterTransitCallback(vehicle_cost)
        routing.SetArcCostEvaluatorOfVehicle(cost_callback_index, vehicle)
        routing.SetFixedCostOfVehicle(round(truck["fixed_cost"] * COST_SCALE), vehicle)

    search_parameters = pywrapcp.DefaultRoutingSearchParameters()
    search_parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )
    search_parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    search_parameters.time_limit.seconds = int(parsed["routing"]["time_limit_seconds"])

    solution = routing.SolveWithParameters(search_parameters)
    if solution is None:
        raise InfeasibleError(
            "OR-Tools could not find a feasible route plan within the configured time limit"
        )

    used_routes = []
    served_ids: set[str] = set()
    for vehicle, truck in enumerate(trucks):
        index = routing.Start(vehicle)
        stops_out = []
        route_legs = []
        route_node_indices = [0]
        load_cartons = 0
        previous_node_index = 0
        previous_arrival_minute = parsed["start_minute"]
        previous_service_minutes = 0
        while not routing.IsEnd(index):
            index = solution.Value(routing.NextVar(index))
            if routing.IsEnd(index):
                break
            node_index = manager.IndexToNode(index)
            store = stores[node_index - 1]
            served_ids.add(store["id"])
            route_node_indices.append(node_index)
            load_cartons += int(store["demand_cartons"])
            arrival_minute = solution.Value(time_dimension.CumulVar(index))
            origin = nodes[previous_node_index]
            destination = nodes[node_index]
            leg_distance_km = provider.distance_km(origin, destination)
            leg_drive_minutes = math.ceil(
                round(leg_distance_km * DISTANCE_SCALE)
                / DISTANCE_SCALE
                / average_speed
                * 60
            )
            leg_departure_minute = arrival_minute - leg_drive_minutes
            leg_wait_minutes = max(
                0,
                leg_departure_minute
                - previous_arrival_minute
                - previous_service_minutes,
            )
            route_legs.append({
                "from_id": origin["id"],
                "to_id": destination["id"],
                "from_latitude": origin["latitude"],
                "from_longitude": origin["longitude"],
                "to_latitude": destination["latitude"],
                "to_longitude": destination["longitude"],
                "departure_minute": leg_departure_minute,
                "arrival_minute": arrival_minute,
                "drive_minutes": leg_drive_minutes,
                "wait_minutes": leg_wait_minutes,
                "distance_km": round(leg_distance_km, 2),
            })
            stops_out.append({
                "store_id": store["id"],
                "label": store["label"],
                "latitude": store["latitude"],
                "longitude": store["longitude"],
                "arrival_time": clock_from_minutes(arrival_minute),
                "arrival_minute": arrival_minute,
                "demand_cartons": int(store["demand_cartons"]),
                "service_minutes": int(store["service_minutes"]),
                "time_window": store["time_window"],
            })
            previous_node_index = node_index
            previous_arrival_minute = arrival_minute
            previous_service_minutes = int(store["service_minutes"])

        if stops_out:
            route_node_indices.append(0)
            end_minute = solution.Value(time_dimension.CumulVar(routing.End(vehicle)))
            origin = nodes[previous_node_index]
            destination = depot
            leg_distance_km = provider.distance_km(origin, destination)
            leg_drive_minutes = math.ceil(
                round(leg_distance_km * DISTANCE_SCALE)
                / DISTANCE_SCALE
                / average_speed
                * 60
            )
            leg_departure_minute = end_minute - leg_drive_minutes
            leg_wait_minutes = max(
                0,
                leg_departure_minute
                - previous_arrival_minute
                - previous_service_minutes,
            )
            route_legs.append({
                "from_id": origin["id"],
                "to_id": destination["id"],
                "from_latitude": origin["latitude"],
                "from_longitude": origin["longitude"],
                "to_latitude": destination["latitude"],
                "to_longitude": destination["longitude"],
                "departure_minute": leg_departure_minute,
                "arrival_minute": end_minute,
                "drive_minutes": leg_drive_minutes,
                "wait_minutes": leg_wait_minutes,
                "distance_km": round(leg_distance_km, 2),
            })
        route_distance_km = sum(
            provider.distance_km(nodes[a], nodes[b])
            for a, b in zip(route_node_indices, route_node_indices[1:])
        )
        route_cost = (
            truck["fixed_cost"] + route_distance_km * truck["cost_per_km"]
            if stops_out else 0
        )
        return_minute = (
            solution.Value(time_dimension.CumulVar(routing.End(vehicle)))
            if stops_out else None
        )
        departure_minute = route_legs[0]["departure_minute"] if stops_out else None
        route_minutes = (
            return_minute - departure_minute if stops_out else 0
        )
        driving_minutes_total = (
            solution.Value(
                routing.GetDimensionOrDie("Driving").CumulVar(routing.End(vehicle))
            )
            if stops_out else 0
        )
        used_routes.append({
            "truck_id": truck["id"],
            "label": truck["label"],
            "type": truck["type"],
            "capacity_cartons": int(truck["capacity_cartons"]),
            "stops": stops_out,
            "route_legs": route_legs,
            "departure_minute": departure_minute,
            "return_minute": return_minute,
            "load_cartons": load_cartons,
            "fill_percent": round(load_cartons / truck["capacity_cartons"] * 100, 1),
            "distance_km": round(route_distance_km, 2),
            "cost": round(route_cost, 2),
            "driving_hours": round(driving_minutes_total / 60, 2),
            "route_duration_minutes": int(route_minutes),
            "used": bool(stops_out),
        })

    unserved = [
        {
            "store_id": store["id"],
            "label": store["label"],
            "reason": _individual_unserved_reason(
                store,
                depot,
                trucks,
                provider,
                average_speed,
                parsed["start_minute"],
                parsed["latest_return_minute"],
            ) or "Cannot be combined with the other stops within fleet constraints",
        }
        for store in stores
        if store["id"] not in served_ids
    ]

    baseline = _calculate_baseline(scenario, provider)
    active_routes = [route for route in used_routes if route["used"]]
    total_distance = sum(route["distance_km"] for route in active_routes)
    total_cost = sum(route["cost"] for route in active_routes)
    drop_penalty = parsed["routing"]["drop_penalty_cost"]
    optimization_comparison_cost = total_cost + len(unserved) * drop_penalty
    baseline_comparison_cost = (
        baseline["vehicle_cost"]
        + len(baseline["unserved_stores"]) * drop_penalty
    )
    savings = baseline_comparison_cost - optimization_comparison_cost
    dispatched_capacity = sum(route["capacity_cartons"] for route in active_routes)
    delivered_cartons = sum(route["load_cartons"] for route in active_routes)

    return {
        "scenario_id": scenario.get("scenario_id", "SAMPLE"),
        "source_label": scenario.get("label", "Synthetic sample"),
        "routes": used_routes,
        "unserved_stores": unserved,
        "totals": {
            "trips": len(active_routes),
            "distance_km": round(total_distance, 2),
            "vehicle_cost": round(total_cost, 2),
            "fill_percent": round(
                delivered_cartons / dispatched_capacity * 100, 1
            ) if dispatched_capacity else 0.0,
            "served_stores": len(served_ids),
            "unserved_stores": len(unserved),
            "unserved_penalty_cost": round(len(unserved) * drop_penalty, 2),
            "comparison_cost": round(optimization_comparison_cost, 2),
        },
        "baseline": baseline,
        "comparison": {
            "baseline_cost": round(baseline_comparison_cost, 2),
            "optimised_cost": round(optimization_comparison_cost, 2),
            "saving": round(savings, 2),
            "saving_percent": round(
                savings / baseline_comparison_cost * 100, 1
            ) if baseline_comparison_cost else 0.0,
            "explanation": (
                "Baseline dispatches one suitable truck per individually feasible store. "
                "Both totals include the same penalty for each unserved store."
            ),
        },
        "solver": {
            "status": "solution",
            "first_solution": "PATH_CHEAPEST_ARC",
            "local_search": "GUIDED_LOCAL_SEARCH",
            "time_limit_seconds": int(parsed["routing"]["time_limit_seconds"]),
        },
    }


def _calculate_baseline(scenario: dict, provider: DistanceProvider) -> dict:
    parsed = validate_scenario(scenario)
    depot = parsed["depot"]
    average_speed = parsed["average_speed_kmh"]
    baseline_routes = []
    unserved = []
    total_distance = 0.0
    vehicle_cost = 0.0

    for store in parsed["stores"]:
        reason = _individual_unserved_reason(
            store,
            depot,
            parsed["trucks"],
            provider,
            average_speed,
            parsed["start_minute"],
            parsed["latest_return_minute"],
        )
        if reason is not None:
            unserved.append({"store_id": store["id"], "label": store["label"], "reason": reason})
            continue

        distance = 2 * provider.distance_km(depot, store)
        candidates = [
            truck for truck in parsed["trucks"]
            if truck["capacity_cartons"] >= store["demand_cartons"]
            and distance <= truck["max_route_km"]
            and 2 * math.ceil(provider.distance_km(depot, store) / average_speed * 60) / 60
                <= truck["max_driving_hours"]
        ]
        truck = min(
            candidates,
            key=lambda item: item["fixed_cost"] + distance * item["cost_per_km"],
        )
        store_cost = truck["fixed_cost"] + distance * truck["cost_per_km"]
        total_distance += distance
        vehicle_cost += store_cost
        baseline_routes.append({
            "store_id": store["id"],
            "truck_type": truck["type"],
            "distance_km": round(distance, 2),
            "cost": round(store_cost, 2),
        })

    return {
        "method": "One separate truck trip per individually feasible store",
        "trips": len(baseline_routes),
        "distance_km": round(total_distance, 2),
        "vehicle_cost": round(vehicle_cost, 2),
        "unserved_stores": unserved,
    }


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "DemoServer/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        print(f"{self.address_string()} - {format % args}")

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/health":
            self._send_json({"status": "ok", "solvers": solver_capabilities()})
            return
        if path == "/api/history":
            self._send_json({"jobs": list_jobs()})
            return
        relative = "index.html" if path == "/" else path.lstrip("/")
        target = (ROOT / relative).resolve()
        if ROOT.resolve() not in target.parents and target != ROOT.resolve():
            self._send_json({"error": "Invalid path"}, 400)
            return
        if not target.is_file():
            self._send_json({"error": "Not found"}, 404)
            return
        body = target.read_bytes()
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in ("/optimise", "/api/optimise"):
            self._send_json({"error": "Not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 2_000_000:
                self._send_json({"error": "Request body exceeds 2 MB"}, 413)
                return
            body = self.rfile.read(length) if length else b"{}"
            supplied = json.loads(body.decode("utf-8"))
            scenario = load_scenario() if not supplied else supplied
            if path == "/optimise":
                self._send_json(solve_scenario(scenario))
            else:
                self._send_json(run_adaptive_job(scenario))
        except ScenarioError as exc:
            self._send_json({"error": str(exc)}, 400)
        except InfeasibleError as exc:
            self._send_json({"error": str(exc)}, 422)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json({"error": f"Invalid JSON request: {exc}"}, 400)
        except RuntimeError as exc:
            self._send_json({"error": str(exc)}, 503)


def create_server(host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), RequestHandler)


if __name__ == "__main__":
    server = create_server()
    print("Sample routing service listening at http://127.0.0.1:8080")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
