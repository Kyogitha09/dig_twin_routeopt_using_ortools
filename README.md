# Adaptive Hybrid Route Optimisation (V1)

Local route-planning application for the included Delhi NCR sample. The current version keeps the existing OR-Tools routing model and adds a deterministic orchestration workflow, a visible four-agent trace, solver capability reporting, and SQLite run history.

## Requirements

- Windows 10/11
- Python 3.13 (tested with OR-Tools 9.15.6755; Python 3.15 is not supported by the installed solver package)
- Internet access is optional. OpenStreetMap OSRM road geometry is requested by the browser when available; the optimiser itself uses the local great-circle distance estimate with a configurable detour factor.

## Start in PowerShell

```powershell
cd "C:\Users\syrin0087\Desktop\routeopt module 1"
& "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe" -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python backend.py
```

Open http://127.0.0.1:8080. Click **Run adaptive optimisation** to create a job, execute the route solver, and persist the result in `routeopt.sqlite3`. The History control displays saved jobs. Run checks with `python -m unittest discover -s tests -v`.

## Current implementation

- Input scenario validation and a genuine OR-Tools heterogeneous-fleet VRP with capacity, distance, driving-time, service-time, time-window, and optional-visit constraints.
- Four deterministic orchestration stages: problem understanding, capability-based selection, execution, and independent route result checks. The saved job contains the profile, selection reasons, solver status, runtime, recommendation, and result.
- `/api/health` reports solver availability, `/api/optimise` runs a recorded job, `/api/history` returns the last 50 jobs. Existing `/optimise` remains as a compatibility endpoint.
- SQLite persistence; frontend route map and vehicle simulation from the existing project.

## Limitations

- PyVRP and VROOM adapters are not implemented. The capability panel reports that honestly. Therefore there is no solver competition or verified hybrid optimisation in this version.
- The four stages are separate deterministic functions in the orchestration module, not independent trained models or asynchronous worker services. The current UI shows the completed job trace, not live progress events.
- The frontend remains vanilla JavaScript and SVG. It does not yet implement the requested React/TypeScript, Leaflet, Recharts, editable scenario screens, CSV upload, what-if controls, or side-by-side alternatives.
- Evaluation records the solver output and checks the existing constraint-derived solution fields. A complete second-pass independent validator and diverse multi-solution ranking are still needed before treating recommendations as a production dispatch authority.
- Map routing geometry uses the existing optional public OSRM browser request. Optimisation distances are approximate and may differ from real roads.

The application does not claim that unavailable solver integrations, live agent progress, multiple alternatives, or external road-network optimisation are implemented.
