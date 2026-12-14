"""Capability-based solver eligibility and deterministic strategy choice."""


class SolverSelectionAgent:
    name = "solver_selection"

    def run(self, profile: dict, capabilities: dict, budget_seconds: float) -> dict:
        eligible = [name for name, data in capabilities.items() if data["available"] and data["adapter"] in ("native", "integrated")]
        rejected = {name: data.get("reason", "Adapter unavailable or not integrated") for name, data in capabilities.items() if name not in eligible}
        selected = ["ortools"] if "ortools" in eligible else []
        return {"eligible_solvers": eligible, "rejected_solvers": rejected, "selected_solvers": selected, "mode": "single solver", "hybrid": None, "budget_seconds": budget_seconds, "reason": "OR-Tools is the only installed, integrated adapter; competition and hybrid execution are not claimed."}
