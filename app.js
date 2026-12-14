"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const OSRM_BASE = "https://router.project-osrm.org/route/v1/driving";
const GEOMETRY_CACHE_PREFIX = "delivery-demo-road-leg-v1:";
const ROUTE_COLORS = ["--truck-a", "--truck-b", "--truck-c", "--truck-d"].map(
  (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim(),
);
const MINUTES_PER_REAL_SECOND = 1;
const COORDINATE_DIGITS = 5;

const state = {
  scenario: null,
  result: null,
  selectedTruckId: null,
  geometryCache: new Map(),
  events: [],
  simulationMinute: 0,
  simulationStart: 0,
  simulationEnd: 0,
  speed: 5,
  playing: false,
  previousFrame: 0,
  animationFrameId: 0,
  lastPaint: 0,
  projection: null,
};

const element = (id) => document.getElementById(id);
const svgElement = (tag, attributes = {}) => {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
};

function setStatus(message, kind = "") {
  const node = element("statusMessage");
  node.textContent = message;
  node.className = `status-message ${kind}`.trim();
}

function formatCurrency(value) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(value);
}

function formatClock(totalMinutes) {
  const safeMinutes = Math.max(0, Math.floor(totalMinutes)) % (24 * 60);
  return `${String(Math.floor(safeMinutes / 60)).padStart(2, "0")}:${String(safeMinutes % 60).padStart(2, "0")}`;
}

function localPoint(latitude, longitude) {
  const p = state.projection;
  const x = (longitude - p.minLon) * p.longitudeScale * p.scale;
  const y = (p.maxLat - latitude) * p.scale;
  return { x: p.offsetX + x, y: p.offsetY + y };
}

function configureProjection() {
  const routeLegs = state.result
    ? state.result.routes.flatMap((route) => route.route_legs)
    : [];
  const coordinates = [
    state.scenario.depot,
    ...state.scenario.stores,
    ...routeLegs.flatMap((leg) => [
      { latitude: leg.from_latitude, longitude: leg.from_longitude },
      { latitude: leg.to_latitude, longitude: leg.to_longitude },
    ]),
  ];
  const padding = 88;
  const longitudes = coordinates.map((point) => point.longitude);
  const latitudes = coordinates.map((point) => point.latitude);
  const minLon = Math.min(...longitudes) - 0.025;
  const maxLon = Math.max(...longitudes) + 0.025;
  const minLat = Math.min(...latitudes) - 0.02;
  const maxLat = Math.max(...latitudes) + 0.02;
  const longitudeScale = Math.cos(((minLat + maxLat) / 2) * Math.PI / 180);
  const width = (maxLon - minLon) * longitudeScale;
  const height = maxLat - minLat;
  const scale = Math.min((1200 - 2 * padding) / width, (800 - 2 * padding) / height);
  state.projection = {
    minLon,
    maxLat,
    longitudeScale,
    scale,
    offsetX: (1200 - width * scale) / 2,
    offsetY: (800 - height * scale) / 2,
  };
}

function legCacheKey(leg) {
  const point = (latitude, longitude) =>
    `${latitude.toFixed(COORDINATE_DIGITS)},${longitude.toFixed(COORDINATE_DIGITS)}`;
  return `${GEOMETRY_CACHE_PREFIX}${point(leg.from_latitude, leg.from_longitude)}>${point(leg.to_latitude, leg.to_longitude)}`;
}

function readCachedGeometry(key) {
  if (state.geometryCache.has(key)) return state.geometryCache.get(key);
  try {
    const saved = localStorage.getItem(key);
    if (saved) {
      const cached = JSON.parse(saved);
      if (Array.isArray(cached.coordinates) && cached.coordinates.length >= 2) {
        state.geometryCache.set(key, cached);
        return cached;
      }
    }
  } catch (error) {
    console.warn("Road geometry cache could not be read.", error);
  }
  return null;
}

async function fetchRoadGeometry(leg) {
  const key = legCacheKey(leg);
  const cached = readCachedGeometry(key);
  if (cached) return cached;

  const coordinatePair = `${leg.from_longitude},${leg.from_latitude};${leg.to_longitude},${leg.to_latitude}`;
  const url = `${OSRM_BASE}/${coordinatePair}?overview=full&geometries=geojson&steps=false`;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 6500);
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) throw new Error(`Road service returned HTTP ${response.status}`);
    const payload = await response.json();
    const coordinates = payload.routes?.[0]?.geometry?.coordinates;
    if (!Array.isArray(coordinates) || coordinates.length < 2) {
      throw new Error("Road service returned no route geometry");
    }
    return cacheGeometry(key, coordinates, false);
  } finally {
    clearTimeout(timeout);
  }
}

function cacheGeometry(key, coordinates, approximate) {
  const cached = { coordinates, approximate };
  state.geometryCache.set(key, cached);
  try {
    localStorage.setItem(key, JSON.stringify(cached));
  } catch (error) {
    console.warn("Road geometry cache could not be saved.", error);
  }
  return cached;
}

async function loadRoadGeometries() {
  const jobs = state.result.routes
    .filter((route) => route.used)
    .flatMap((route) => route.route_legs.map((leg) => ({ route, leg })));
  let cursor = 0;
  let failed = 0;
  async function worker() {
    while (cursor < jobs.length) {
      const job = jobs[cursor++];
      try {
        const path = await fetchRoadGeometry(job.leg);
        job.leg.geometry = path.coordinates;
        job.leg.approximate = path.approximate;
        if (path.approximate) failed += 1;
      } catch (error) {
        const fallback = [
          [job.leg.from_longitude, job.leg.from_latitude],
          [job.leg.to_longitude, job.leg.to_latitude],
        ];
        const path = cacheGeometry(legCacheKey(job.leg), fallback, true);
        job.leg.geometry = path.coordinates;
        job.leg.approximate = path.approximate;
        failed += 1;
        console.warn(`Road path unavailable for ${job.leg.from_id} to ${job.leg.to_id}.`, error);
      }
      renderMap();
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, jobs.length) }, () => worker()));
  configureProjection();
  renderMap();
  if (failed) {
    element("geometryNotice").hidden = false;
    element("geometryNotice").textContent =
      `${failed} leg${failed === 1 ? "" : "s"} could not load road geometry; dashed lines show approximate path.`;
  } else {
    element("geometryNotice").hidden = true;
  }
  element("mapCaption").textContent = failed
    ? "Solid lines follow road geometry; dashed lines are approximate path"
    : "Road geometry loaded · trucks move on simulated time";
}

function buildTimeline() {
  const events = [];
  for (const route of state.result.routes) {
    if (!route.used) continue;
    events.push({
      minute: route.departure_minute,
      truck: route.label,
      type: "departure",
      title: `${route.label} departed Central Depot`,
    });
    for (const stop of route.stops) {
      events.push({
        minute: stop.arrival_minute,
        truck: route.label,
        type: "arrival",
        title: `${route.label} arrived at ${stop.label}`,
      });
      events.push({
        minute: stop.arrival_minute,
        truck: route.label,
        type: "unload",
        title: `${route.label} started unloading at ${stop.label}`,
      });
      events.push({
        minute: stop.arrival_minute + stop.service_minutes,
        truck: route.label,
        type: "delivery",
        title: `${route.label} delivered ${stop.demand_cartons} cartons to ${stop.label}`,
      });
    }
    events.push({
      minute: route.return_minute,
      truck: route.label,
      type: "arrival",
      title: `${route.label} returned to Central Depot`,
    });
  }
  state.events = events
    .filter((event) => Number.isFinite(event.minute))
    .sort((a, b) => a.minute - b.minute || a.truck.localeCompare(b.truck));
}

function renderFleetLimits() {
  element("depotLabel").textContent = state.scenario.depot.label;
  element("storeCount").textContent = `${state.scenario.stores.length} stores`;
  element("fleetCount").textContent = `${state.scenario.trucks.length} truck types`;
  element("fleetLimits").innerHTML = state.scenario.trucks.map((truck) => `
    <div class="limit-row">
      <span class="limit-label">${truck.label}</span>
      <span class="limit-values">${truck.capacity_cartons} ctn · ₹${truck.cost_per_km}/km · ${truck.max_route_km} km · ${truck.max_driving_hours} h</span>
    </div>`).join("");
  element("storeWindows").innerHTML = state.scenario.stores.map((store) => `
    <span><span>${store.label}</span><b>${store.time_window[0]}–${store.time_window[1]} · ${store.service_minutes}m</b></span>`).join("");
  element("depotWindow").textContent =
    `Dispatch ${state.scenario.depot_schedule.start_time} · Return by ${state.scenario.depot_schedule.latest_return_time} · ${state.scenario.routing.average_speed_kmh} km/h estimate`;
}

function renderResults() {
  const totals = state.result.totals;
  element("resultsSection").hidden = false;
  element("routesSection").hidden = false;
  element("tripsValue").textContent = totals.trips;
  element("distanceValue").textContent = `${totals.distance_km.toFixed(1)} km`;
  element("fillValue").textContent = `${totals.fill_percent.toFixed(1)}%`;
  element("costValue").textContent = formatCurrency(totals.vehicle_cost);
  element("dashServed").textContent = `${totals.served_stores}/${totals.served_stores + totals.unserved_stores}`;
  element("dashServedNote").textContent = totals.unserved_stores ? `${totals.unserved_stores} stops unserved` : "All planned stops assigned";
  element("dashRoutes").textContent = totals.trips;
  element("dashDistance").textContent = `${totals.distance_km.toFixed(1)} km`;
  element("dashFill").textContent = `${totals.fill_percent.toFixed(1)}%`;
  element("dashCost").textContent = formatCurrency(totals.vehicle_cost);
  const unserved = state.result.unserved_stores;
  element("unservedNotice").hidden = unserved.length === 0;
  element("unservedNotice").textContent = unserved.length
    ? `Unserved: ${unserved.map((store) => `${store.label} — ${store.reason}`).join("; ")}`
    : "";
  const saving = state.result.comparison.saving;
  element("savingValue").textContent = `${saving >= 0 ? "+" : "−"}${formatCurrency(Math.abs(saving))} (${state.result.comparison.saving_percent.toFixed(1)}%)`;
  element("baselineNote").textContent =
    `${state.result.baseline.trips} single-store trips · ${state.result.baseline.distance_km.toFixed(1)} km · ${formatCurrency(state.result.comparison.baseline_cost)} comparison cost.`;
  element("solverBadge").textContent =
    `${state.result.solver.first_solution} + guided local search`;
  renderTruckPlans();
  renderEventLog();
}

function renderTruckPlans() {
  element("truckPlans").innerHTML = state.result.routes.map((route, index) => {
    const color = ROUTE_COLORS[index % ROUTE_COLORS.length];
    const stops = route.stops.length
      ? `<table class="stop-table"><thead><tr><th>Stop</th><th>ETA</th><th>Cartons</th></tr></thead><tbody>${
          route.stops.map((stop) => `<tr><td>${stop.label}</td><td>${stop.arrival_time}</td><td>${stop.demand_cartons}</td></tr>`).join("")
        }</tbody></table>`
      : `<p class="truck-plan-meta">No stops assigned.</p>`;
    return `<article class="truck-plan ${state.selectedTruckId === route.truck_id ? "selected" : ""}" data-truck="${route.truck_id}" style="--route-color:${color}" tabindex="0" role="button" aria-label="Highlight ${route.label} route">
      <div class="truck-plan-head"><i class="truck-swatch"></i><strong>${route.label} · ${route.type}</strong><span>${route.load_cartons}/${route.capacity_cartons} ctn</span></div>
      <p class="truck-plan-meta">${route.stops.length} stops · ${route.distance_km.toFixed(1)} km · ${formatCurrency(route.cost)} · ${route.fill_percent.toFixed(1)}% fill</p>
      ${stops}
    </article>`;
  }).join("");
  element("truckPlans").querySelectorAll("[data-truck]").forEach((card) => {
    const select = () => selectTruck(card.dataset.truck);
    card.addEventListener("click", select);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select();
      }
    });
  });
}

function selectTruck(truckId) {
  state.selectedTruckId = state.selectedTruckId === truckId ? null : truckId;
  renderTruckPlans();
  renderMap();
}

function buildProjectionPointList(points) {
  return points.map(([longitude, latitude]) => localPoint(latitude, longitude));
}

function svgPolyline(points) {
  return points.map((point, index) => `${index ? "L" : "M"}${point.x.toFixed(2)},${point.y.toFixed(2)}`).join(" ");
}

function routeAssignments() {
  const assignments = new Map();
  state.result.routes.forEach((route, routeIndex) => {
    route.stops.forEach((stop, stopIndex) => {
      assignments.set(stop.store_id, { routeIndex, stopNumber: stopIndex + 1 });
    });
  });
  return assignments;
}

function renderMap() {
  const layer = element("mapLayer");
  layer.replaceChildren();
  element("mapEmpty").hidden = Boolean(state.result);
  if (!state.scenario) return;

  const assignments = state.result ? routeAssignments() : new Map();
  if (state.result) {
    state.result.routes.forEach((route, routeIndex) => {
      if (!route.used) return;
      const color = ROUTE_COLORS[routeIndex % ROUTE_COLORS.length];
      const dimmed = state.selectedTruckId && state.selectedTruckId !== route.truck_id;
      for (const leg of route.route_legs) {
        const coords = leg.geometry || [
          [leg.from_longitude, leg.from_latitude],
          [leg.to_longitude, leg.to_latitude],
        ];
        const points = buildProjectionPointList(coords);
        const path = svgElement("path", {
          d: svgPolyline(points),
          class: `route-line${leg.approximate ? " approximate" : ""}`,
          stroke: color,
          "stroke-width": state.selectedTruckId === route.truck_id ? 5 : 3.2,
          "stroke-opacity": dimmed ? 0.17 : 0.86,
          "data-truck-route": route.truck_id,
        });
        path.append(svgElement("title"));
        path.firstChild.textContent = `${route.label}: ${leg.from_id} to ${leg.to_id}`;
        layer.append(path);
        if (leg.approximate && points.length > 1) {
          const midpoint = points[Math.floor(points.length / 2)];
          const label = svgElement("text", {
            x: midpoint.x + 5,
            y: midpoint.y - 5,
            class: "approx-label",
            "data-truck-route": route.truck_id,
          });
          label.textContent = "approximate path";
          layer.append(label);
        }
      }
    });
  }

  const depotPoint = localPoint(state.scenario.depot.latitude, state.scenario.depot.longitude);
  layer.append(svgElement("circle", {
    cx: depotPoint.x,
    cy: depotPoint.y,
    r: 12,
    class: "depot-marker",
  }));
  const depotLabel = svgElement("text", {
    x: depotPoint.x + 17,
    y: depotPoint.y + 4,
    class: "depot-label",
  });
  depotLabel.textContent = state.scenario.depot.label;
  layer.append(depotLabel);

  state.scenario.stores.forEach((store) => {
    const point = localPoint(store.latitude, store.longitude);
    const assignment = assignments.get(store.id);
    const routeColor = assignment
      ? ROUTE_COLORS[assignment.routeIndex % ROUTE_COLORS.length]
      : "var(--muted)";
    const dimmed = assignment && state.selectedTruckId &&
      state.result.routes[assignment.routeIndex].truck_id !== state.selectedTruckId;
    layer.append(svgElement("circle", {
      cx: point.x,
      cy: point.y,
      r: 10,
      fill: routeColor,
      class: "store-marker",
      opacity: dimmed ? 0.22 : 1,
    }));
    const number = svgElement("text", {
      x: point.x,
      y: point.y + 0.5,
      class: "store-number",
    });
    number.textContent = assignment ? assignment.stopNumber : "!";
    layer.append(number);
    const label = svgElement("text", {
      x: point.x + 13,
      y: point.y - 10,
      class: "store-label",
      opacity: dimmed ? 0.25 : 1,
    });
    label.textContent = store.label;
    layer.append(label);
  });

  if (state.result) {
    state.result.routes.forEach((route, routeIndex) => {
      if (!route.used) return;
      const truck = locateTruck(route, state.simulationMinute);
      const point = localPoint(truck.latitude, truck.longitude);
      const color = ROUTE_COLORS[routeIndex % ROUTE_COLORS.length];
      const marker = svgElement("g", {
        class: "truck-marker",
        transform: `translate(${point.x} ${point.y}) rotate(${truck.heading})`,
        "data-truck-marker": route.truck_id,
        "data-truck-route": route.truck_id,
        opacity: state.selectedTruckId && state.selectedTruckId !== route.truck_id ? 0.28 : 1,
      });
      marker.append(svgElement("circle", { cx: 0, cy: 0, r: 13, fill: color }));
      const arrow = svgElement("path", {
        d: "M -7 -6 L 8 0 L -7 6 L -3 0 Z",
        fill: "var(--bg)",
      });
      marker.append(arrow);
      const title = svgElement("title");
      title.textContent = `${route.label} · ${truck.status}`;
      marker.append(title);
      const label = svgElement("text", {
        x: -18,
        y: -19,
        "text-anchor": "middle",
        transform: `rotate(${-truck.heading})`,
      });
      label.textContent = route.label;
      marker.append(label);
      marker.addEventListener("click", () => selectTruck(route.truck_id));
      layer.append(marker);
    });
  }
}

function locateTruck(route, minute) {
  const depot = state.scenario.depot;
  if (!route.route_legs.length || minute < route.departure_minute) {
    return { latitude: depot.latitude, longitude: depot.longitude, heading: 0, status: "at depot" };
  }
  for (const leg of route.route_legs) {
    if (minute < leg.departure_minute) {
      return {
        latitude: leg.from_latitude,
        longitude: leg.from_longitude,
        heading: 0,
        status: leg.from_id === depot.id ? "at depot" : "at stop",
      };
    }
    if (minute < leg.arrival_minute) {
      const duration = Math.max(1, leg.arrival_minute - leg.departure_minute);
      const fraction = Math.min(1, Math.max(0, (minute - leg.departure_minute) / duration));
      const coordinates = leg.geometry || [
        [leg.from_longitude, leg.from_latitude],
        [leg.to_longitude, leg.to_latitude],
      ];
      return { ...interpolateCoordinates(coordinates, fraction), status: "moving" };
    }
    if (leg.to_id !== depot.id && minute === leg.arrival_minute) {
      return {
        latitude: leg.to_latitude,
        longitude: leg.to_longitude,
        heading: 0,
        status: "at stop",
      };
    }
  }
  return {
    latitude: depot.latitude,
    longitude: depot.longitude,
    heading: 0,
    status: "returned",
  };
}

function interpolateCoordinates(coordinates, fraction) {
  const lengths = [];
  let total = 0;
  for (let index = 1; index < coordinates.length; index += 1) {
    const [lon1, lat1] = coordinates[index - 1];
    const [lon2, lat2] = coordinates[index];
    const length = Math.hypot((lon2 - lon1) * Math.cos(lat1 * Math.PI / 180), lat2 - lat1);
    lengths.push(length);
    total += length;
  }
  if (total === 0) {
    return {
      longitude: coordinates[0][0],
      latitude: coordinates[0][1],
      heading: 0,
    };
  }
  let remaining = total * fraction;
  for (let index = 0; index < lengths.length; index += 1) {
    const [lon1, lat1] = coordinates[index];
    const [lon2, lat2] = coordinates[index + 1];
    if (remaining <= lengths[index] || index === lengths.length - 1) {
      const part = lengths[index] ? remaining / lengths[index] : 0;
      const dx = (lon2 - lon1) * Math.cos((lat1 + lat2) * Math.PI / 360);
      const dy = lat2 - lat1;
      return {
        longitude: lon1 + (lon2 - lon1) * part,
        latitude: lat1 + (lat2 - lat1) * part,
        heading: Math.atan2(-dy, dx) * 180 / Math.PI,
      };
    }
    remaining -= lengths[index];
  }
  return { longitude: coordinates.at(-1)[0], latitude: coordinates.at(-1)[1], heading: 0 };
}

function renderEventLog() {
  const visibleEvents = state.events.filter((event) => event.minute <= state.simulationMinute);
  element("eventCount").textContent = `${visibleEvents.length} event${visibleEvents.length === 1 ? "" : "s"}`;
  if (!visibleEvents.length) {
    element("eventLog").innerHTML = '<p class="empty-state">Events appear as the simulated clock advances.</p>';
    return;
  }
  element("eventLog").innerHTML = visibleEvents.slice(-50).reverse().map((event) => `
    <div class="event-item ${event.type}">
      <i class="event-dot"></i>
      <div><strong>${event.title}</strong><small>${formatClock(event.minute)} · ${event.truck} · simulated</small></div>
    </div>`).join("");
}

function setSimulationControls(enabled) {
  element("playBtn").disabled = !enabled || state.playing;
  element("pauseBtn").disabled = !enabled || !state.playing;
  element("resetBtn").disabled = !enabled;
  element("speedSelect").disabled = !enabled;
}

function setPlaying(playing) {
  const canSimulate = state.result && state.result.routes.some((route) => route.used);
  if (!canSimulate || state.playing === playing) return;
  state.playing = playing;
  state.previousFrame = 0;
  element("simState").textContent = playing ? "Simulation running" : "Simulation paused";
  setSimulationControls(true);
  if (playing) {
    state.animationFrameId = requestAnimationFrame(animate);
  } else {
    if (state.animationFrameId) cancelAnimationFrame(state.animationFrameId);
    state.animationFrameId = 0;
    element("simulationClock").textContent = formatClock(state.simulationMinute);
    element("clock").textContent = formatClock(state.simulationMinute);
    renderMap();
    renderEventLog();
  }
}

function animate(timestamp) {
  if (!state.playing) {
    state.animationFrameId = 0;
    return;
  }
  state.animationFrameId = 0;
  if (state.previousFrame) {
    const elapsedSeconds = (timestamp - state.previousFrame) / 1000;
    state.simulationMinute = Math.min(
      state.simulationEnd,
      state.simulationMinute + elapsedSeconds * state.speed * MINUTES_PER_REAL_SECOND,
    );
  }
  state.previousFrame = timestamp;
  if (timestamp - state.lastPaint >= 160 || state.simulationMinute >= state.simulationEnd) {
    state.lastPaint = timestamp;
    element("simulationClock").textContent = formatClock(state.simulationMinute);
    element("clock").textContent = formatClock(state.simulationMinute);
    renderMap();
    renderEventLog();
  }
  if (state.simulationMinute >= state.simulationEnd) {
    setPlaying(false);
    element("simState").textContent = "Simulation complete";
    return;
  }
  state.animationFrameId = requestAnimationFrame(animate);
}

function resetSimulation() {
  setPlaying(false);
  state.simulationMinute = state.simulationStart;
  element("simulationClock").textContent = formatClock(state.simulationMinute);
  element("clock").textContent = formatClock(state.simulationMinute);
  element("simState").textContent = "Simulation reset";
  renderMap();
  renderEventLog();
}

function renderOrchestration(job) {
  element("intelligenceSection").hidden = false;
  element("jobBadge").textContent = job.id.slice(0, 8);
  const rows = [
    ["Agent 1 · Problem understanding", `${job.profile.problem_type.join(", ")} · ${job.profile.locations} locations · ${job.profile.vehicles} vehicles`, `Constraints: ${job.profile.constraints.join(", ")}`],
    ["Agent 2 · Solver selection", `Selected: ${job.plan.selected_solvers.join(", ") || "none"} · ${job.plan.mode}`, `${Object.entries(job.plan.rejected_solvers).map(([name, reason]) => `${name}: ${reason}`).join("; ") || job.plan.reason}`],
    ["Agent 3 · Adaptive execution", job.executions.map((run) => `${run.solver}: ${run.status} (${run.runtime_seconds}s)`).join(" · "), job.plan.reason],
    ["Agent 4 · Evaluation", `${job.evaluation.independent_validation} · ${job.evaluation.feasible_routes} routes validated`, job.evaluation.recommendation],
  ];
  element("agentTrace").innerHTML = rows.map(([title, summary, detail]) => `<article class="agent-row"><strong>${title}</strong><span>${summary}</span><small>${detail}</small></article>`).join("");
}

async function loadCapabilities() {
  const response = await fetch("/api/health");
  const data = await response.json();
  element("solverAvailability").innerHTML = Object.entries(data.solvers).map(([name, info]) => `<div><b>${name}</b><span class="${info.available ? "available" : "unavailable"}">${info.available ? (info.adapter === "native" ? "Available · integrated" : "Installed · adapter pending") : "Unavailable"}</span></div>`).join("");
}

async function loadHistory() {
  const response = await fetch("/api/history");
  const data = await response.json();
  const panel = element("historyList");
  panel.hidden = !panel.hidden;
  panel.innerHTML = data.jobs.length ? data.jobs.map((job) => `<div><b>${job.scenario_id}</b><span>${new Date(job.created_at).toLocaleString()} · ${job.result.totals.served_stores} served · ${job.result.totals.distance_km} km</span></div>`).join("") : "No optimisation runs saved yet.";
}

async function optimise() {
  const button = element("optimiseBtn");
  if (state.playing) setPlaying(false);
  setSimulationControls(false);
  button.disabled = true;
  button.textContent = "Optimising…";
  setStatus("Running adaptive orchestration workflow…");
  try {
    const response = await fetch("/api/optimise", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const job = await response.json();
    if (!response.ok) throw new Error(job.error || `Request failed with HTTP ${response.status}`);
    renderOrchestration(job);
    const payload = job.result;
    state.result = payload;
    state.selectedTruckId = null;
    const activeRoutes = payload.routes.filter((route) => route.used);
    state.simulationStart = activeRoutes.length
      ? Math.min(...activeRoutes.map((route) => route.departure_minute))
      : 0;
    state.simulationEnd = activeRoutes.length
      ? Math.max(...activeRoutes.map((route) => route.return_minute))
      : state.simulationStart;
    state.simulationMinute = state.simulationStart;
    buildTimeline();
    configureProjection();
    renderResults();
    setSimulationControls(activeRoutes.length > 0);
    element("simulationClock").textContent = formatClock(state.simulationMinute);
    element("clock").textContent = formatClock(state.simulationMinute);
    element("simState").textContent = "Simulation paused";
    renderMap();
    setStatus(
      `${payload.totals.served_stores} stores served; ${payload.totals.unserved_stores} unserved.`,
      payload.totals.unserved_stores ? "error" : "success",
    );
    await loadRoadGeometries();
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "Optimisation failed.", "error");
  } finally {
    button.disabled = false;
    button.innerHTML = "<span aria-hidden=\"true\">✦</span> Run adaptive optimisation";
    setSimulationControls(
      Boolean(state.result && state.result.routes.some((route) => route.used)),
    );
  }
}

async function initialise() {
  try {
    const response = await fetch("/scenario.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`Scenario could not be loaded (HTTP ${response.status})`);
    state.scenario = await response.json();
    renderFleetLimits();
    configureProjection();
    renderMap();
    element("optimiseBtn").addEventListener("click", optimise);
    element("playBtn").addEventListener("click", () => setPlaying(true));
    element("pauseBtn").addEventListener("click", () => setPlaying(false));
    element("resetBtn").addEventListener("click", resetSimulation);
    element("speedSelect").addEventListener("change", (event) => {
      state.speed = Number(event.target.value);
    });
    element("clearSelection").addEventListener("click", () => {
      state.selectedTruckId = null;
      renderTruckPlans();
      renderMap();
    });
    element("historyRefresh").addEventListener("click", () => loadHistory().catch((error) => setStatus(error.message, "error")));
    loadCapabilities().catch((error) => { element("solverAvailability").textContent = `Capability check failed: ${error.message}`; });
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "Application could not be initialized.", "error");
    element("optimiseBtn").disabled = true;
  }
}

initialise();
