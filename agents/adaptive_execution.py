"""Budget-aware execution boundary; isolates solver exceptions as job failures."""

import time


class AdaptiveExecutionAgent:
    name = "adaptive_execution"

    def run(self, plan: dict, scenario: dict, solve) -> tuple[dict, list[dict]]:
        outputs, executions = [], []
        for solver in plan["selected_solvers"]:
            started = time.perf_counter()
            try:
                result = solve(scenario)
                elapsed = round(time.perf_counter() - started, 4)
                result["solver"]["runtime_seconds"] = elapsed
                outputs.append(result)
                executions.append({"solver": solver, "status": "success", "runtime_seconds": elapsed})
            except Exception as exc:
                executions.append({"solver": solver, "status": "failed", "error": str(exc), "runtime_seconds": round(time.perf_counter() - started, 4)})
        if not outputs:
            raise RuntimeError("All selected solver executions failed")
        return outputs[0], executions
