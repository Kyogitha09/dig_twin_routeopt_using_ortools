from __future__ import annotations

import copy
import unittest

from backend import load_scenario, minutes_from_clock, run_adaptive_job, solve_scenario, solver_capabilities


class RoutingSolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.scenario = load_scenario()
        cls.result = solve_scenario(cls.scenario)
        cls.store_by_id = {
            store["id"]: store for store in cls.scenario["stores"]
        }
        cls.truck_by_id = {
            truck["id"]: truck for truck in cls.scenario["trucks"]
        }

    def test_vehicle_capacity_and_route_limits_are_respected(self) -> None:
        for route in self.result["routes"]:
            truck = self.truck_by_id[route["truck_id"]]
            expected_load = sum(
                self.store_by_id[stop["store_id"]]["demand_cartons"]
                for stop in route["stops"]
            )
            self.assertEqual(route["load_cartons"], expected_load)
            self.assertLessEqual(route["load_cartons"], truck["capacity_cartons"])
            self.assertLessEqual(route["distance_km"], truck["max_route_km"])
            self.assertLessEqual(route["driving_hours"], truck["max_driving_hours"])

    def test_served_arrivals_respect_store_time_windows(self) -> None:
        for route in self.result["routes"]:
            for stop in route["stops"]:
                opening, closing = map(
                    minutes_from_clock, stop["time_window"]
                )
                self.assertLessEqual(opening, stop["arrival_minute"])
                self.assertLessEqual(stop["arrival_minute"], closing)
                self.assertEqual(
                    minutes_from_clock(stop["arrival_time"]),
                    stop["arrival_minute"],
                )

    def test_route_schedule_matches_first_movement_leg(self) -> None:
        for route in self.result["routes"]:
            if not route["used"]:
                continue
            self.assertEqual(
                route["departure_minute"],
                route["route_legs"][0]["departure_minute"],
            )
            self.assertEqual(
                route["route_duration_minutes"],
                route["return_minute"] - route["departure_minute"],
            )

    def test_every_store_is_served_once_or_reported_unserved(self) -> None:
        served_ids = [
            stop["store_id"]
            for route in self.result["routes"]
            for stop in route["stops"]
        ]
        unserved_ids = [
            store["store_id"] for store in self.result["unserved_stores"]
        ]
        all_ids = {store["id"] for store in self.scenario["stores"]}

        self.assertEqual(len(served_ids), len(set(served_ids)))
        self.assertEqual(len(unserved_ids), len(set(unserved_ids)))
        self.assertFalse(set(served_ids) & set(unserved_ids))
        self.assertEqual(set(served_ids) | set(unserved_ids), all_ids)
        self.assertEqual(self.result["totals"]["served_stores"], len(served_ids))
        self.assertEqual(
            self.result["totals"]["unserved_stores"], len(unserved_ids)
        )

    def test_store_that_cannot_meet_time_window_is_reported_unserved(self) -> None:
        scenario = copy.deepcopy(self.scenario)
        impossible_store = copy.deepcopy(scenario["stores"][0])
        impossible_store["time_window"] = ["19:50", "19:50"]
        scenario["stores"] = [impossible_store]

        result = solve_scenario(scenario)

        self.assertEqual(result["totals"]["served_stores"], 0)
        self.assertEqual(result["totals"]["unserved_stores"], 1)
        self.assertEqual(
            result["unserved_stores"][0]["store_id"], impossible_store["id"]
        )
        self.assertIn("time window", result["unserved_stores"][0]["reason"])

    def test_adaptive_job_runs_agents_and_reports_only_integrated_solvers(self) -> None:
        job = run_adaptive_job(self.scenario)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["profile"]["locations"], len(self.scenario["stores"]))
        self.assertEqual(job["plan"]["selected_solvers"], ["ortools"])
        self.assertEqual(job["evaluation"]["independent_validation"], "passed")
        self.assertIn("pyvrp", job["plan"]["rejected_solvers"])
        self.assertEqual(set(solver_capabilities()), {"ortools", "pyvrp", "vroom"})


if __name__ == "__main__":
    unittest.main()
