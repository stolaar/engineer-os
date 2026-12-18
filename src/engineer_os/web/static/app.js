(() => {
  "use strict";

  const TYPE_CONFIG = {
    responsibility: { label: "Responsibilities", color: "#0f4c81", layer: 0, radius: 16 },
    project: { label: "Projects", color: "#1d4ed8", layer: 1, radius: 15 },
    objective: { label: "Objectives", color: "#0284c7", layer: 2, radius: 13 },
    commitment: { label: "Commitments", color: "#0d9488", layer: 3, radius: 12 },
    waiting: { label: "Waiting items", color: "#b45309", layer: 3, radius: 12 },
    blocker: { label: "Blockers", color: "#b91c1c", layer: 3, radius: 12 },
    risk: { label: "Risks", color: "#c2410c", layer: 3, radius: 11 },
    action: { label: "Actions", color: "#475569", layer: 4, radius: 10 },
    decision: { label: "Decisions", color: "#6d28d9", layer: 2, radius: 12 },
    activity: { label: "Activities", color: "#64748b", layer: 4, radius: 9 },
    person: { label: "People", color: "#4338ca", layer: 5, radius: 14 },
  };

  const STATUS_COLOR = {
    completed: "#157347",
    active: "#0f4c81",
    carried: "#b45309",
    blocked: "#b91c1c",
    dropped: "#64748b",
  };

  const state = {
    data: null,
    view: "graph",
    layout: "force",
    filters: {
      search: "",
      range: "all",
      status: "all",
      priority: "all",
      person: "all",
      types: new Set(Object.keys(TYPE_CONFIG)),
      showIsolated: true,
      flowEntityIds: null,
    },
    selectedId: null,
    hoveredId: null,
    showEdgeLabels: false,
    camera: { x: 0, y: 0, scale: 1 },
    simNodes: [],
    simEdges: [],
    simById: new Map(),
    animFrame: null,
    simEnergy: 0,
    dragNode: null,
    isPanning: false,
    panStart: { x: 0, y: 0 },
    camStart: { x: 0, y: 0 },
  };

  const el = {
    workspaceSelect: document.getElementById("workspace-select"),
    visibleSummary: document.getElementById("visible-summary"),
    refreshBtn: document.getElementById("refresh-btn"),
    searchInput: document.getElementById("search-input"),
    rangeSelect: document.getElementById("range-select"),
    statusSelect: document.getElementById("status-select"),
    prioritySelect: document.getElementById("priority-select"),
    personSelect: document.getElementById("person-select"),
    typeChecklist: document.getElementById("type-checklist"),
    toggleAllTypes: document.getElementById("toggle-all-types"),
    showIsolated: document.getElementById("show-isolated"),
    resetFiltersBtn: document.getElementById("reset-filters-btn"),
    activeFilterCount: document.getElementById("active-filter-count"),
    errorBanner: document.getElementById("error-banner"),
    canvas: document.getElementById("graph-canvas"),
    graphEmpty: document.getElementById("graph-empty"),
    graphTooltip: document.getElementById("graph-tooltip"),
    showEdgeLabels: document.getElementById("show-edge-labels"),
    zoomInBtn: document.getElementById("zoom-in-btn"),
    zoomOutBtn: document.getElementById("zoom-out-btn"),
    zoomFitBtn: document.getElementById("zoom-fit-btn"),
    sankeyContainer: document.getElementById("sankey-container"),
    clearFlowFilter: document.getElementById("clear-flow-filter"),
    swimlaneContainer: document.getElementById("swimlane-container"),
    swimlaneCount: document.getElementById("swimlane-count"),
    ledgerTbody: document.getElementById("ledger-tbody"),
    ledgerCount: document.getElementById("ledger-count"),
    inspector: document.getElementById("inspector"),
    inspectorTitle: document.getElementById("inspector-title"),
    inspectorBody: document.getElementById("inspector-body"),
    inspectorClose: document.getElementById("inspector-close"),
  };

  const ctx = el.canvas.getContext("2d");

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function daysBetween(dayA, dayB) {
    if (!dayA || !dayB) return 9999;
    const a = new Date(`${dayA}T00:00:00Z`).getTime();
    const b = new Date(`${dayB}T00:00:00Z`).getTime();
    return Math.round((b - a) / 86400000);
  }

  function formatTimestamp(iso) {
    if (!iso) return "";
    return iso.replace("T", " ").slice(0, 16);
  }

  function showError(msg) {
    if (!msg) {
      el.errorBanner.hidden = true;
      el.errorBanner.textContent = "";
      return;
    }
    el.errorBanner.hidden = false;
    el.errorBanner.textContent = msg;
  }

  async function loadWorkspace(workspaceName) {
    showError("");
    el.visibleSummary.textContent = "Loading workspace...";
    const qs = workspaceName ? `?workspace=${encodeURIComponent(workspaceName)}` : "";
    try {
      const resp = await fetch(`/api/graph${qs}`, { cache: "no-store" });
      const payload = await resp.json();
      if (!resp.ok) {
        throw new Error(payload.error || `HTTP ${resp.status}`);
      }
      state.data = payload;
      state.filters.flowEntityIds = null;
      syncWorkspaceControls();
      rebuildFilterOptions();
      applyFiltersAndRender(true);
    } catch (err) {
      showError(`Could not load workspace data: ${err.message}`);
      el.visibleSummary.textContent = "Load failed";
    }
  }

  function syncWorkspaceControls() {
    const ws = state.data.workspace;
    const names = ws.available_workspaces || [ws.name];
    el.workspaceSelect.innerHTML = names
      .map((name) => `<option value="${escapeHtml(name)}"${name === ws.name ? " selected" : ""}>${escapeHtml(name)}</option>`)
      .join("");
  }

  function rebuildFilterOptions() {
    const people = (state.data.summary && state.data.summary.people) || [];
    const currentPerson = state.filters.person;
    el.personSelect.innerHTML =
      `<option value="all">All people (${people.length})</option>` +
      people
        .map((p) => `<option value="${escapeHtml(p)}"${p === currentPerson ? " selected" : ""}>${escapeHtml(p)}</option>`)
        .join("");

    const counts = (state.data.summary && state.data.summary.by_type) || {};
    el.typeChecklist.innerHTML = Object.entries(TYPE_CONFIG)
      .map(([key, cfg]) => {
        const count = counts[key] || 0;
        const checked = state.filters.types.has(key) ? " checked" : "";
        return `
          <label class="checkbox-row">
            <input type="checkbox" data-type="${key}"${checked}>
            <span class="type-swatch" style="background:${cfg.color}"></span>
            <span>${escapeHtml(cfg.label)}</span>
            <span class="type-count">${count}</span>
          </label>
        `;
      })
      .join("");

    el.typeChecklist.querySelectorAll('input[type="checkbox"]').forEach((box) => {
      box.addEventListener("change", () => {
        const t = box.dataset.type;
        if (box.checked) state.filters.types.add(t);
        else state.filters.types.delete(t);
        applyFiltersAndRender(false);
      });
    });
  }

  function getFilteredGraph() {
    if (!state.data) return { nodes: [], edges: [], auditEvents: [] };
    const { search, range, status, priority, person, types, showIsolated } = state.filters;
    const today = state.data.workspace.local_date;
    const q = search.trim().toLowerCase();

    const matchedIds = new Set();
    const rawNodes = state.data.nodes;

    for (const node of rawNodes) {
      if (!types.has(node.type)) continue;
      if (node.type !== "person") {
        if (status !== "all" && node.status_bucket !== status) continue;
        if (priority !== "all" && node.priority !== priority) continue;
        if (range !== "all") {
          const age = daysBetween(node.date, today);
          if (range === "today" && age !== 0) continue;
          if (range === "7d" && (age < 0 || age > 7)) continue;
          if (range === "30d" && (age < 0 || age > 30)) continue;
        }
      }
      if (person !== "all") {
        const isPersonNode = node.type === "person" && node.title === person;
        const mentionsPerson = Array.isArray(node.people) && node.people.includes(person);
        if (!isPersonNode && !mentionsPerson) continue;
      }
      if (q) {
        const haystack = `${node.id} ${node.title} ${node.description} ${node.status} ${(node.people || []).join(" ")}`.toLowerCase();
        if (!haystack.includes(q)) continue;
      }
      matchedIds.add(node.id);
    }

    let edges = state.data.edges.filter((e) => matchedIds.has(e.source) && matchedIds.has(e.target));

    const connectedIds = new Set();
    for (const e of edges) {
      connectedIds.add(e.source);
      connectedIds.add(e.target);
    }

    const nodes = rawNodes.filter((n) => {
      if (!matchedIds.has(n.id)) return false;
      if (!showIsolated && !connectedIds.has(n.id)) return false;
      return true;
    });

    const visibleSet = new Set(nodes.map((n) => n.id));
    edges = edges.filter((e) => visibleSet.has(e.source) && visibleSet.has(e.target));

    const auditEvents = (state.data.audit_events || []).filter((ev) => {
      if (visibleSet.has(ev.entity_id)) return true;
      if (q && `${ev.entity_title} ${ev.entity_id} ${ev.action} ${ev.actor}`.toLowerCase().includes(q)) {
        return true;
      }
      return false;
    });

    return { nodes, edges, auditEvents };
  }

  function updateFilterCounter() {
    let count = 0;
    if (state.filters.search.trim()) count += 1;
    if (state.filters.range !== "all") count += 1;
    if (state.filters.status !== "all") count += 1;
    if (state.filters.priority !== "all") count += 1;
    if (state.filters.person !== "all") count += 1;
    if (state.filters.types.size < Object.keys(TYPE_CONFIG).length) count += 1;
    if (!state.filters.showIsolated) count += 1;
    el.activeFilterCount.textContent = count > 0 ? `${count} active` : "";
  }

  function applyFiltersAndRender(resetLayout) {
    updateFilterCounter();
    const filtered = getFilteredGraph();
    el.visibleSummary.textContent = `${filtered.nodes.length} items / ${filtered.edges.length} links`;

    syncSimulation(filtered.nodes, filtered.edges, resetLayout);
    renderGraph();
    renderFlow(filtered.nodes);
    renderLedger(filtered.auditEvents);

    if (state.selectedId && !filtered.nodes.some((n) => n.id === state.selectedId)) {
      closeInspector();
    } else if (state.selectedId) {
      renderInspector(state.selectedId);
    }
  }

  /* ---------------- Force & Layered Graph Engine ---------------- */

  function syncSimulation(nodes, edges, resetPositions) {
    const prevById = resetPositions ? new Map() : state.simById;
    const width = el.canvas.clientWidth || 900;
    const height = el.canvas.clientHeight || 600;

    state.simNodes = nodes.map((node, index) => {
      const existing = prevById.get(node.id);
      const cfg = TYPE_CONFIG[node.type] || { color: "#475569", layer: 3, radius: 11 };
      if (existing) {
        existing.data = node;
        existing.radius = cfg.radius;
        existing.color = cfg.color;
        existing.layer = cfg.layer;
        return existing;
      }
      const angle = (index / Math.max(1, nodes.length)) * Math.PI * 2;
      const spread = Math.min(width, height) * 0.28;
      return {
        id: node.id,
        data: node,
        x: Math.cos(angle) * spread + (index % 5) * 14,
        y: Math.sin(angle) * spread + ((index * 7) % 5) * 12,
        vx: 0,
        vy: 0,
        radius: cfg.radius,
        color: cfg.color,
        layer: cfg.layer,
        pinned: false,
      };
    });

    state.simById = new Map(state.simNodes.map((n) => [n.id, n]));
    state.simEdges = edges
      .map((e) => ({
        data: e,
        source: state.simById.get(e.source),
        target: state.simById.get(e.target),
      }))
      .filter((e) => e.source && e.target);

    if (state.layout === "layered") {
      applyLayeredPositions();
      state.simEnergy = 0;
    } else {
      state.simEnergy = 1.0;
    }

    if (resetPositions || state.simNodes.length > 0) {
      if (state.layout === "force") {
        for (let i = 0; i < 65; i += 1) {
          stepForce(0.65);
        }
      }
      fitGraphToView();
    }
    startLoop();
  }

  function applyLayeredPositions() {
    const groups = new Map();
    for (const node of state.simNodes) {
      if (!groups.has(node.layer)) groups.set(node.layer, []);
      groups.get(node.layer).push(node);
    }
    const layers = [...groups.keys()].sort((a, b) => a - b);
    const colGap = 230;
    const rowGap = 72;
    layers.forEach((layer, colIdx) => {
      const list = groups.get(layer);
      list.sort((a, b) => a.data.title.localeCompare(b.data.title));
      const x = (colIdx - (layers.length - 1) / 2) * colGap;
      list.forEach((node, rowIdx) => {
        node.x = x;
        node.y = (rowIdx - (list.length - 1) / 2) * rowGap;
        node.vx = 0;
        node.vy = 0;
      });
    });
  }

  function stepForce(alpha) {
    const nodes = state.simNodes;
    const edges = state.simEdges;
    const count = nodes.length;
    if (count === 0) return;

    const repulsion = 9500;
    for (let i = 0; i < count; i += 1) {
      const a = nodes[i];
      for (let j = i + 1; j < count; j += 1) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distSq = dx * dx + dy * dy;
        if (distSq < 1) {
          dx = 1;
          dy = 1;
          distSq = 2;
        }
        const dist = Math.sqrt(distSq);
        const force = (repulsion / distSq) * alpha;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        a.vx -= fx;
        a.vy -= fy;
        b.vx += fx;
        b.vy += fy;

        // Label bounding-box separation so node titles stay legible
        const minXGap = 150;
        const minYGap = 52;
        if (Math.abs(dx) < minXGap && Math.abs(dy) < minYGap) {
          const pushY = (dy >= 0 ? 1 : -1) * (minYGap - Math.abs(dy)) * 0.14 * alpha;
          const pushX = (dx >= 0 ? 1 : -1) * (minXGap - Math.abs(dx)) * 0.06 * alpha;
          a.vx -= pushX;
          b.vx += pushX;
          a.vy -= pushY;
          b.vy += pushY;
        }
      }
    }

    const linkDist = 165;
    const springK = 0.04;
    for (const e of edges) {
      const dx = e.target.x - e.source.x;
      const dy = e.target.y - e.source.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      const delta = (dist - linkDist) * springK * alpha;
      const fx = (dx / dist) * delta;
      const fy = (dy / dist) * delta;
      e.source.vx += fx;
      e.source.vy += fy;
      e.target.vx -= fx;
      e.target.vy -= fy;
    }

    const gravity = 0.015 * alpha;
    for (const n of nodes) {
      if (n.pinned || n === state.dragNode) {
        n.vx = 0;
        n.vy = 0;
        continue;
      }
      n.vx -= n.x * gravity;
      n.vy -= n.y * gravity;
      n.vx *= 0.82;
      n.vy *= 0.82;
      n.x += n.vx;
      n.y += n.vy;
    }
  }

  function startLoop() {
    if (state.animFrame) cancelAnimationFrame(state.animFrame);
    const tick = () => {
      if (state.layout === "force" && state.simEnergy > 0.02) {
        stepForce(state.simEnergy);
        state.simEnergy *= 0.96;
        renderGraph();
        state.animFrame = requestAnimationFrame(tick);
      } else {
        state.animFrame = null;
        renderGraph();
      }
    };
    state.animFrame = requestAnimationFrame(tick);
  }

  function resizeCanvas() {
    const rect = el.canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    el.canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    el.canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    renderGraph();
  }

  function fitGraphToView() {
    const rect = el.canvas.parentElement.getBoundingClientRect();
    const w = rect.width || 800;
    const h = rect.height || 520;
    if (state.simNodes.length === 0) {
      state.camera = { x: w / 2, y: h / 2, scale: 1 };
      return;
    }
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const n of state.simNodes) {
      if (n.x < minX) minX = n.x;
      if (n.x > maxX) maxX = n.x;
      if (n.y < minY) minY = n.y;
      if (n.y > maxY) maxY = n.y;
    }
    const pad = 125;
    const spanX = Math.max(200, maxX - minX + pad * 2);
    const spanY = Math.max(180, maxY - minY + pad * 2);
    const scale = Math.max(0.35, Math.min(1.45, Math.min(w / spanX, h / spanY)));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    state.camera = {
      x: w / 2 - cx * scale,
      y: h / 2 - cy * scale,
      scale,
    };
    renderGraph();
  }

  function screenToWorld(sx, sy) {
    return {
      x: (sx - state.camera.x) / state.camera.scale,
      y: (sy - state.camera.y) / state.camera.scale,
    };
  }

  function getNeighborhood(focusId) {
    if (!focusId) return null;
    const set = new Set([focusId]);
    for (const e of state.simEdges) {
      if (e.source.id === focusId) set.add(e.target.id);
      if (e.target.id === focusId) set.add(e.source.id);
    }
    return set;
  }

  function renderGraph() {
    const rect = el.canvas.parentElement.getBoundingClientRect();
    const w = rect.width || 800;
    const h = rect.height || 520;
    ctx.clearRect(0, 0, w, h);

    const isEmpty = state.simNodes.length === 0;
    el.graphEmpty.hidden = !isEmpty;
    if (isEmpty) return;

    const focusId = state.hoveredId || state.selectedId;
    const neighborhood = getNeighborhood(focusId);

    ctx.save();
    ctx.translate(state.camera.x, state.camera.y);
    ctx.scale(state.camera.scale, state.camera.scale);

    // Draw edges
    for (const e of state.simEdges) {
      const active =
        !neighborhood || e.source.id === focusId || e.target.id === focusId;
      const sx = e.source.x;
      const sy = e.source.y;
      const tx = e.target.x;
      const ty = e.target.y;
      const dx = tx - sx;
      const dy = ty - sy;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      const ux = dx / dist;
      const uy = dy / dist;

      const startX = sx + ux * (e.source.radius + 3);
      const startY = sy + uy * (e.source.radius + 3);
      const endX = tx - ux * (e.target.radius + 6);
      const endY = ty - uy * (e.target.radius + 6);

      const isCarry = e.data.kind === "carried_from";
      ctx.beginPath();
      if (isCarry) ctx.setLineDash([5, 4]);
      else ctx.setLineDash([]);
      ctx.moveTo(startX, startY);
      ctx.lineTo(endX, endY);
      ctx.strokeStyle = active
        ? isCarry
          ? "#b45309"
          : e.data.kind === "blocks"
          ? "#b91c1c"
          : "#64748b"
        : "rgba(148, 163, 184, 0.25)";
      ctx.lineWidth = active && focusId ? 2 : 1.3;
      ctx.stroke();
      ctx.setLineDash([]);

      // Arrowhead
      const arrowSize = 6;
      ctx.beginPath();
      ctx.moveTo(endX, endY);
      ctx.lineTo(endX - ux * arrowSize - uy * 3.5, endY - uy * arrowSize + ux * 3.5);
      ctx.lineTo(endX - ux * arrowSize + uy * 3.5, endY - uy * arrowSize - ux * 3.5);
      ctx.closePath();
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fill();

      if ((state.showEdgeLabels || (focusId && active)) && dist > 60) {
        const mx = (startX + endX) / 2;
        const my = (startY + endY) / 2 - 4;
        ctx.font = '500 11px "Plus Jakarta Sans", sans-serif';
        ctx.textAlign = "center";
        ctx.fillStyle = active ? "#334155" : "rgba(100, 116, 139, 0.45)";
        ctx.fillText(e.data.label, mx, my);
      }
    }

    // Draw nodes
    for (const n of state.simNodes) {
      const inFocus = !neighborhood || neighborhood.has(n.id);
      const isSelected = n.id === state.selectedId;
      const isHovered = n.id === state.hoveredId;
      const statusRing = STATUS_COLOR[n.data.status_bucket] || n.color;

      ctx.save();
      ctx.globalAlpha = inFocus ? 1 : 0.22;

      if (isSelected || isHovered) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.radius + 5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(15, 76, 129, 0.14)";
        ctx.fill();
      }

      ctx.beginPath();
      if (n.data.type === "person") {
        // Diamond for people/stakeholders
        const r = n.radius + 1;
        ctx.moveTo(n.x, n.y - r);
        ctx.lineTo(n.x + r, n.y);
        ctx.lineTo(n.x, n.y + r);
        ctx.lineTo(n.x - r, n.y);
        ctx.closePath();
      } else {
        ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
      }
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.lineWidth = isSelected ? 3 : 2.2;
      ctx.strokeStyle = n.data.type === "person" ? n.color : statusRing;
      ctx.stroke();

      // Inner type dot
      ctx.beginPath();
      ctx.arc(n.x, n.y, Math.max(4, n.radius * 0.42), 0, Math.PI * 2);
      ctx.fillStyle = n.color;
      ctx.fill();

      // Label with subtle background halo so edges never cut through text
      const label = n.data.title.length > 26 ? `${n.data.title.slice(0, 25)}...` : n.data.title;
      ctx.font = `${isSelected || isHovered ? 700 : 500} 12px "Plus Jakarta Sans", sans-serif`;
      ctx.textAlign = "center";
      const textW = ctx.measureText(label).width;
      const labelY = n.y + n.radius + 15;
      ctx.fillStyle = "rgba(255, 255, 255, 0.88)";
      ctx.fillRect(n.x - textW / 2 - 4, labelY - 11, textW + 8, 15);
      ctx.fillStyle = "#111827";
      ctx.fillText(label, n.x, labelY);
      ctx.restore();
    }

    ctx.restore();
  }

  function hitTestNode(sx, sy) {
    const world = screenToWorld(sx, sy);
    for (let i = state.simNodes.length - 1; i >= 0; i -= 1) {
      const n = state.simNodes[i];
      const dx = world.x - n.x;
      const dy = world.y - n.y;
      const r = n.radius + 6;
      if (dx * dx + dy * dy <= r * r) return n;
    }
    return null;
  }

  /* ---------------- Movement Flow (Sankey + Daily Swimlane) ---------------- */

  function renderFlow(visibleNodes) {
    const visibleIds = new Set(visibleNodes.map((n) => n.id));
    const allLinks = (state.data && state.data.flow && state.data.flow.links) || [];
    const filteredLinks = allLinks
      .map((l) => {
        const ids = l.entity_ids.filter((id) => visibleIds.has(id));
        return { ...l, entity_ids: ids, count: ids.length };
      })
      .filter((l) => l.count > 0);

    el.clearFlowFilter.hidden = !state.filters.flowEntityIds;

    if (filteredLinks.length === 0) {
      el.sankeyContainer.innerHTML = `<p class="section-note">No lifecycle transitions match the current filters.</p>`;
    } else {
      el.sankeyContainer.innerHTML = buildSankeySvg(filteredLinks);
      el.sankeyContainer.querySelectorAll(".sankey-ribbon").forEach((ribbon) => {
        ribbon.addEventListener("click", () => {
          const ids = ribbon.dataset.ids ? ribbon.dataset.ids.split(",") : [];
          const key = ribbon.dataset.key;
          if (state.filters.flowEntityIds && state.filters.flowEntityIds.key === key) {
            state.filters.flowEntityIds = null;
          } else {
            state.filters.flowEntityIds = { key, ids: new Set(ids) };
          }
          renderFlow(visibleNodes);
        });
      });
    }

    renderSwimlane(visibleNodes);
  }

  function buildSankeySvg(links) {
    const width = 820;
    const height = 300;
    const colX = [14, 330, 646];
    const boxW = 160;
    const padY = 12;

    const colNames = [new Set(), new Set(), new Set()];
    for (const l of links) {
      if (l.stage === 0) {
        colNames[0].add(l.source);
        colNames[1].add(l.target);
      } else {
        colNames[1].add(l.source);
        colNames[2].add(l.target);
      }
    }

    const colTotals = [new Map(), new Map(), new Map()];
    for (const l of links) {
      if (l.stage === 0) {
        colTotals[0].set(l.source, (colTotals[0].get(l.source) || 0) + l.count);
        colTotals[1].set(l.target, (colTotals[1].get(l.target) || 0) + l.count);
      } else {
        colTotals[2].set(l.target, (colTotals[2].get(l.target) || 0) + l.count);
      }
    }

    const layoutCol = (idx) => {
      const entries = [...colNames[idx]].map((name) => ({
        name,
        total: colTotals[idx].get(name) || 1,
      }));
      entries.sort((a, b) => b.total - a.total || a.name.localeCompare(b.name));
      const sum = entries.reduce((acc, e) => acc + e.total, 0) || 1;
      const availH = height - padY * 2 - Math.max(0, entries.length - 1) * 10;
      let y = padY;
      const map = new Map();
      for (const e of entries) {
        const h = Math.max(22, (e.total / sum) * availH);
        map.set(e.name, { x: colX[idx], y, h, total: e.total, outY: y, inY: y });
        y += h + 10;
      }
      return map;
    };

    const cols = [layoutCol(0), layoutCol(1), layoutCol(2)];
    const stageColor = (name) => {
      if (name.includes("Completed")) return "#157347";
      if (name.includes("Blocked") || name.includes("Escalated")) return "#b91c1c";
      if (name.includes("Carried") || name.includes("Waiting")) return "#b45309";
      if (name.includes("Dropped")) return "#64748b";
      return "#0f4c81";
    };

    const selectedKey = state.filters.flowEntityIds ? state.filters.flowEntityIds.key : null;
    const ribbonPaths = links
      .map((l) => {
        const srcCol = cols[l.stage];
        const dstCol = cols[l.stage + 1];
        const s = srcCol.get(l.source);
        const d = dstCol.get(l.target);
        if (!s || !d) return "";
        const sh = Math.max(4, (l.count / s.total) * s.h);
        const dh = Math.max(4, (l.count / d.total) * d.h);
        const y0 = s.outY;
        const y1 = d.inY;
        s.outY += sh;
        d.inY += dh;
        const x0 = s.x + boxW;
        const x1 = d.x;
        const mx = (x0 + x1) / 2;
        const key = `${l.stage}:${l.source}->${l.target}`;
        const isSel = selectedKey === key;
        const color = stageColor(l.stage === 1 ? l.target : l.target);
        const pathD = `M ${x0} ${y0} C ${mx} ${y0}, ${mx} ${y1}, ${x1} ${y1} L ${x1} ${y1 + dh} C ${mx} ${y1 + dh}, ${mx} ${y0 + sh}, ${x0} ${y0 + sh} Z`;
        return `<path class="sankey-ribbon${isSel ? " is-selected" : ""}" data-key="${escapeHtml(key)}" data-ids="${escapeHtml(l.entity_ids.join(","))}" d="${pathD}" fill="${color}" fill-opacity="${isSel ? "0.65" : "0.26"}"><title>${escapeHtml(l.source)} -> ${escapeHtml(l.target)} (${l.count})</title></path>`;
      })
      .join("");

    const boxes = cols
      .flatMap((colMap) =>
        [...colMap.entries()].map(([name, box]) => {
          const color = stageColor(name);
          return `
            <g>
              <rect x="${box.x}" y="${box.y}" width="${boxW}" height="${box.h}" rx="4" fill="#ffffff" stroke="${color}" stroke-width="1.5"></rect>
              <text x="${box.x + 10}" y="${box.y + box.h / 2 + 4}" font-family="Plus Jakarta Sans, sans-serif" font-size="12" font-weight="600" fill="#111827">${escapeHtml(name)}</text>
              <text x="${box.x + boxW - 10}" y="${box.y + box.h / 2 + 4}" text-anchor="end" font-family="Plus Jakarta Sans, sans-serif" font-size="12" font-weight="600" fill="#4b5563">${box.total}</text>
            </g>
          `;
        })
      )
      .join("");

    return `<svg class="sankey-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Lifecycle movement diagram">${ribbonPaths}${boxes}</svg>`;
  }

  function renderSwimlane(visibleNodes) {
    const flowSet = state.filters.flowEntityIds ? state.filters.flowEntityIds.ids : null;
    const items = visibleNodes.filter(
      (n) => n.type !== "person" && (!flowSet || flowSet.has(n.id))
    );

    const byDay = new Map();
    for (const item of items) {
      const day = item.date || "Undated";
      if (!byDay.has(day)) byDay.set(day, []);
      byDay.get(day).push(item);
    }

    const runsByDay = new Map();
    for (const run of (state.data && state.data.workflow_runs) || []) {
      const d = run.scheduled_date;
      if (!runsByDay.has(d)) runsByDay.set(d, []);
      runsByDay.get(d).push(`${run.checkpoint}: ${run.status}`);
    }

    const days = [...byDay.keys()].sort((a, b) => b.localeCompare(a));
    el.swimlaneCount.textContent = `${items.length} items across ${days.length} day(s)`;

    if (days.length === 0) {
      el.swimlaneContainer.innerHTML = `<p class="section-note">No dated items match the current selection.</p>`;
      return;
    }

    el.swimlaneContainer.innerHTML = days
      .map((day) => {
        const list = byDay.get(day);
        const runText = (runsByDay.get(day) || []).join(", ");
        const cards = list
          .map((n) => {
            const borderColor = STATUS_COLOR[n.status_bucket] || "#0f4c81";
            const carryNote = n.meta && n.meta.carried_from_id ? " / carried forward" : "";
            return `
              <li>
                <button type="button" class="day-item" data-node-id="${escapeHtml(n.id)}" style="border-left-color:${borderColor}">
                  <span class="day-item-title">${escapeHtml(n.title)}</span>
                  <span class="day-item-meta">${escapeHtml(n.type_label)} / ${escapeHtml(n.status)}${carryNote}</span>
                </button>
              </li>
            `;
          })
          .join("");
        return `
          <div class="day-column">
            <div class="day-column-head">
              <span class="day-column-date">${escapeHtml(day)}</span>
              <span class="day-column-runs">${escapeHtml(runText || `${list.length} ${list.length === 1 ? "item" : "items"}`)}</span>
            </div>
            <ul class="day-items">${cards}</ul>
          </div>
        `;
      })
      .join("");

    el.swimlaneContainer.querySelectorAll(".day-item").forEach((btn) => {
      btn.addEventListener("click", () => selectNode(btn.dataset.nodeId));
    });
  }

  /* ---------------- Activity & Audit Ledger ---------------- */

  function renderLedger(events) {
    el.ledgerCount.textContent = `${events.length} audit entries`;
    if (events.length === 0) {
      el.ledgerTbody.innerHTML = `<tr><td colspan="5">No audit entries match the current filters.</td></tr>`;
      return;
    }

    el.ledgerTbody.innerHTML = events
      .slice(0, 250)
      .map((ev) => {
        const detailPairs = Object.entries(ev.details || {})
          .filter(([, v]) => v !== null && v !== undefined && v !== "")
          .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`)
          .join(", ");
        return `
          <tr>
            <td>${escapeHtml(formatTimestamp(ev.created_at))}</td>
            <td><button type="button" class="entity-link" data-node-id="${escapeHtml(ev.entity_id)}">${escapeHtml(ev.entity_title)}</button></td>
            <td>${escapeHtml(ev.action)}</td>
            <td>${escapeHtml(ev.actor)}</td>
            <td>${escapeHtml(detailPairs || ev.entity_type)}</td>
          </tr>
        `;
      })
      .join("");

    el.ledgerTbody.querySelectorAll(".entity-link").forEach((btn) => {
      btn.addEventListener("click", () => selectNode(btn.dataset.nodeId));
    });
  }

  /* ---------------- Right-hand Entity Inspector ---------------- */

  function selectNode(nodeId) {
    state.selectedId = nodeId;
    renderInspector(nodeId);
    renderGraph();
  }

  function closeInspector() {
    state.selectedId = null;
    el.inspector.hidden = true;
    renderGraph();
  }

  function renderInspector(nodeId) {
    if (!state.data) return;
    const node = state.data.nodes.find((n) => n.id === nodeId);
    if (!node) {
      el.inspector.hidden = true;
      return;
    }

    el.inspector.hidden = false;
    el.inspectorTitle.textContent = node.title;

    const statusClass = `status-${node.status_bucket || "active"}`;
    const metaRows = [
      ["ID", node.id],
      ["Type", node.type_label],
      ["Status", `<span class="${statusClass}">${escapeHtml(node.status)}</span>`],
      ["Priority", escapeHtml(node.priority)],
      ["Date", escapeHtml(node.date || "")],
    ];
    if (node.provenance) metaRows.push(["Provenance", escapeHtml(node.provenance)]);
    for (const [k, v] of Object.entries(node.meta || {})) {
      metaRows.push([k.replace(/_/g, " "), escapeHtml(v)]);
    }

    const neighbors = [];
    for (const e of state.data.edges) {
      if (e.source === nodeId) {
        const target = state.data.nodes.find((n) => n.id === e.target);
        if (target) neighbors.push({ relation: e.label, node: target });
      } else if (e.target === nodeId) {
        const source = state.data.nodes.find((n) => n.id === e.source);
        if (source) neighbors.push({ relation: `from (${e.label})`, node: source });
      }
    }

    const history = (state.data.audit_events || []).filter((ev) => ev.entity_id === nodeId);

    el.inspectorBody.innerHTML = `
      <div class="inspector-section">
        <dl class="meta-list">
          ${metaRows.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${v}</dd>`).join("")}
        </dl>
      </div>
      ${
        node.description
          ? `<div class="inspector-section"><h3>Notes</h3><p class="inspector-desc">${escapeHtml(node.description)}</p></div>`
          : ""
      }
      <div class="inspector-section">
        <h3>Connected items (${neighbors.length})</h3>
        ${
          neighbors.length
            ? `<ul class="neighbor-list">${neighbors
                .map(
                  (nb) =>
                    `<li><button type="button" class="entity-link" data-node-id="${escapeHtml(nb.node.id)}">${escapeHtml(nb.node.title)}</button><span class="history-time">${escapeHtml(nb.relation)} / ${escapeHtml(nb.node.type_label)}</span></li>`
                )
                .join("")}</ul>`
            : `<p class="section-note">No linked entities.</p>`
        }
      </div>
      <div class="inspector-section">
        <h3>State history (${history.length})</h3>
        ${
          history.length
            ? `<ul class="history-list">${history
                .map((ev) => {
                  const detailStr = Object.entries(ev.details || {})
                    .filter(([, v]) => v !== null && v !== undefined && v !== "")
                    .map(([k, v]) => `${k}: ${v}`)
                    .join(", ");
                  return `<li><strong>${escapeHtml(ev.action)}</strong> by ${escapeHtml(ev.actor)}${detailStr ? ` (${escapeHtml(detailStr)})` : ""}<span class="history-time">${escapeHtml(formatTimestamp(ev.created_at))}</span></li>`;
                })
                .join("")}</ul>`
            : `<p class="section-note">No recorded audit transitions.</p>`
        }
      </div>
    `;

    el.inspectorBody.querySelectorAll(".entity-link").forEach((btn) => {
      btn.addEventListener("click", () => selectNode(btn.dataset.nodeId));
    });
  }

  /* ---------------- Event Wiring ---------------- */

  document.querySelectorAll('[data-view]').forEach((tab) => {
    tab.addEventListener("click", () => {
      state.view = tab.dataset.view;
      document.querySelectorAll('[data-view]').forEach((t) => {
        const active = t.dataset.view === state.view;
        t.classList.toggle("is-active", active);
        t.setAttribute("aria-selected", String(active));
      });
      ["graph", "flow", "ledger"].forEach((name) => {
        const panel = document.getElementById(`view-${name}`);
        panel.hidden = name !== state.view;
      });
      if (state.view === "graph") {
        resizeCanvas();
        fitGraphToView();
      }
    });
  });

  document.querySelectorAll('[data-layout]').forEach((btn) => {
    btn.addEventListener("click", () => {
      state.layout = btn.dataset.layout;
      document.querySelectorAll('[data-layout]').forEach((b) => {
        b.classList.toggle("is-active", b.dataset.layout === state.layout);
      });
      if (state.layout === "layered") {
        applyLayeredPositions();
        state.simEnergy = 0;
        fitGraphToView();
      } else {
        state.simEnergy = 0.9;
        startLoop();
      }
    });
  });

  el.workspaceSelect.addEventListener("change", () => loadWorkspace(el.workspaceSelect.value));
  el.refreshBtn.addEventListener("click", () => loadWorkspace(el.workspaceSelect.value));
  el.searchInput.addEventListener("input", () => {
    state.filters.search = el.searchInput.value;
    applyFiltersAndRender(false);
  });
  el.rangeSelect.addEventListener("change", () => {
    state.filters.range = el.rangeSelect.value;
    applyFiltersAndRender(false);
  });
  el.statusSelect.addEventListener("change", () => {
    state.filters.status = el.statusSelect.value;
    applyFiltersAndRender(false);
  });
  el.prioritySelect.addEventListener("change", () => {
    state.filters.priority = el.prioritySelect.value;
    applyFiltersAndRender(false);
  });
  el.personSelect.addEventListener("change", () => {
    state.filters.person = el.personSelect.value;
    applyFiltersAndRender(false);
  });
  el.showIsolated.addEventListener("change", () => {
    state.filters.showIsolated = el.showIsolated.checked;
    applyFiltersAndRender(false);
  });
  el.showEdgeLabels.addEventListener("change", () => {
    state.showEdgeLabels = el.showEdgeLabels.checked;
    renderGraph();
  });

  el.toggleAllTypes.addEventListener("click", () => {
    const allKeys = Object.keys(TYPE_CONFIG);
    if (state.filters.types.size === allKeys.length) {
      state.filters.types.clear();
    } else {
      state.filters.types = new Set(allKeys);
    }
    rebuildFilterOptions();
    applyFiltersAndRender(false);
  });

  el.resetFiltersBtn.addEventListener("click", () => {
    state.filters.search = "";
    state.filters.range = "all";
    state.filters.status = "all";
    state.filters.priority = "all";
    state.filters.person = "all";
    state.filters.types = new Set(Object.keys(TYPE_CONFIG));
    state.filters.showIsolated = true;
    state.filters.flowEntityIds = null;

    el.searchInput.value = "";
    el.rangeSelect.value = "all";
    el.statusSelect.value = "all";
    el.prioritySelect.value = "all";
    el.personSelect.value = "all";
    el.showIsolated.checked = true;
    rebuildFilterOptions();
    applyFiltersAndRender(true);
  });

  el.clearFlowFilter.addEventListener("click", () => {
    state.filters.flowEntityIds = null;
    applyFiltersAndRender(false);
  });

  el.inspectorClose.addEventListener("click", closeInspector);

  // Zoom & Pan interactions on Canvas
  function zoomBy(factor) {
    const rect = el.canvas.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const nextScale = Math.max(0.25, Math.min(2.6, state.camera.scale * factor));
    const ratio = nextScale / state.camera.scale;
    state.camera.x = cx - (cx - state.camera.x) * ratio;
    state.camera.y = cy - (cy - state.camera.y) * ratio;
    state.camera.scale = nextScale;
    renderGraph();
  }

  el.zoomInBtn.addEventListener("click", () => zoomBy(1.2));
  el.zoomOutBtn.addEventListener("click", () => zoomBy(0.82));
  el.zoomFitBtn.addEventListener("click", fitGraphToView);

  el.canvas.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const rect = el.canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    const factor = ev.deltaY < 0 ? 1.12 : 0.89;
    const nextScale = Math.max(0.25, Math.min(2.6, state.camera.scale * factor));
    const ratio = nextScale / state.camera.scale;
    state.camera.x = sx - (sx - state.camera.x) * ratio;
    state.camera.y = sy - (sy - state.camera.y) * ratio;
    state.camera.scale = nextScale;
    renderGraph();
  }, { passive: false });

  el.canvas.addEventListener("pointerdown", (ev) => {
    const rect = el.canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    const hit = hitTestNode(sx, sy);
    if (hit) {
      state.dragNode = hit;
      hit.pinned = true;
      selectNode(hit.id);
    } else {
      state.isPanning = true;
      state.panStart = { x: sx, y: sy };
      state.camStart = { x: state.camera.x, y: state.camera.y };
      el.canvas.classList.add("is-dragging");
    }
    el.canvas.setPointerCapture(ev.pointerId);
  });

  el.canvas.addEventListener("pointermove", (ev) => {
    const rect = el.canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    if (state.dragNode) {
      const world = screenToWorld(sx, sy);
      state.dragNode.x = world.x;
      state.dragNode.y = world.y;
      renderGraph();
      return;
    }
    if (state.isPanning) {
      state.camera.x = state.camStart.x + (sx - state.panStart.x);
      state.camera.y = state.camStart.y + (sy - state.panStart.y);
      renderGraph();
      return;
    }
    const hit = hitTestNode(sx, sy);
    const nextHover = hit ? hit.id : null;
    if (nextHover !== state.hoveredId) {
      state.hoveredId = nextHover;
      el.canvas.classList.toggle("is-hovering", Boolean(hit));
      renderGraph();
    }
    if (hit) {
      el.graphTooltip.hidden = false;
      el.graphTooltip.innerHTML = `<strong>${escapeHtml(hit.data.title)}</strong><span>${escapeHtml(hit.data.type_label)} / ${escapeHtml(hit.data.status)} / ${escapeHtml(hit.data.date || "")}</span>`;
      const tx = Math.min(rect.width - 290, Math.max(12, sx + 14));
      const ty = Math.min(rect.height - 64, Math.max(12, sy + 14));
      el.graphTooltip.style.left = `${tx}px`;
      el.graphTooltip.style.top = `${ty}px`;
    } else {
      el.graphTooltip.hidden = true;
    }
  });

  el.canvas.addEventListener("pointerup", (ev) => {
    state.dragNode = null;
    state.isPanning = false;
    el.canvas.classList.remove("is-dragging");
    if (el.canvas.hasPointerCapture(ev.pointerId)) {
      el.canvas.releasePointerCapture(ev.pointerId);
    }
  });

  el.canvas.addEventListener("pointerleave", () => {
    state.hoveredId = null;
    el.graphTooltip.hidden = true;
    renderGraph();
  });

  window.addEventListener("resize", () => {
    if (state.view === "graph") resizeCanvas();
  });

  // Collapse filter drawer by default on narrow viewports
  if (window.matchMedia("(max-width: 960px)").matches) {
    const drawer = document.querySelector(".filter-drawer");
    if (drawer) drawer.open = false;
  }

  resizeCanvas();
  loadWorkspace("");
})();
