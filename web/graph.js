const EDGE_COLORS = {
    semantic: "#527a70",
    evidence: "#f59e0b",
    supersedes: "#10b981",
    wikilink: "#64748b",
    conflict: "#fb7185",
};
const EDGE_NAMES = {
    semantic: ["语义关系", "Semantic relation"],
    evidence: ["证据溯源", "Evidence"],
    supersedes: ["版本演进", "Supersedes"],
    wikilink: ["双链引用", "Wikilink"],
    conflict: ["现行冲突", "Conflict"],
};
const COLOR_NAMES = {
    entity: ["语义实体", "Semantic entity"],
    core: ["核心记忆", "Core"],
    project: ["项目与决策", "Projects & decisions"],
    inbox: ["待审与来源", "Review & sources"],
    restricted: ["高敏受控", "Restricted"],
    history: ["历史版本", "History"],
    hub: ["主题枢纽", "Topics"],
};

const NODE_APPEARANCE = {
    capture: {fill: "#b47d35", outline: "#775017"},
    episode: {fill: "#8b607d", outline: "#6d3f60"},
    entity: {fill: "#65847e", outline: "#245953"},
};

export function graphLabels(candidates, width, height) {
    const occupied = new Map();
    const cellSize = 64;
    function cells(rect) {
        const keys = [];
        for (let x = Math.floor(rect.x / cellSize); x <= Math.floor((rect.x + rect.w) / cellSize); x++) {
            for (let y = Math.floor(rect.y / cellSize); y <= Math.floor((rect.y + rect.h) / cellSize); y++) {
                keys.push(x + ":" + y);
            }
        }
        return keys;
    }
    function overlaps(a, b) {
        return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
    }
    const placed = [];
    for (const item of [...candidates].sort((a, b) => b.priority - a.priority)) {
        const {x, y, r, w, h, forced} = item;
        if (!forced && (x < 0 || y < 0 || x > width || y > height || w > width)) continue;
        const clamp = (value, max) => Math.max(0, Math.min(value, max));
        const options = [
            [x + r + 4, y - h / 2], [x - r - 4 - w, y - h / 2],
            [x - w / 2, y - r - h - 4], [x - w / 2, y + r + 4],
        ];
        let chosen;
        for (const [left, top] of options) {
            const rect = {x: clamp(left, width - w), y: clamp(top, height - h), w, h};
            const keys = cells(rect);
            if (keys.some(key => occupied.get(key)?.some(other => overlaps(rect, other)))) continue;
            chosen = rect;
            break;
        }
        if (!chosen && forced) {
            const left = clamp(options[0][0], width - w);
            const top = clamp(options[0][1], height - h);
            for (let offset = h + 4; offset < height && !chosen; offset += h + 4) {
                for (const direction of [1, -1]) {
                    const y = top + direction * offset;
                    if (y < 0 || y + h > height) continue;
                    const rect = {x: left, y, w, h};
                    if (!cells(rect).some(key => occupied.get(key)?.some(other => overlaps(rect, other)))) {
                        chosen = rect;
                        break;
                    }
                }
            }
            chosen ??= {x: left, y: top, w, h};
        }
        if (!chosen) continue;
        for (const key of cells(chosen)) {
            if (!occupied.has(key)) occupied.set(key, []);
            occupied.get(key).push(chosen);
        }
        placed.push({...item, ...chosen});
    }
    return placed.reverse();
}

function wrapTitle(title, maxWidth, measure) {
    const lines = [];
    let line = "";
    for (const word of title.match(/[\x00-˿]+|\S|\s/gu) ?? []) {
        if (line && measure(line + word) > maxWidth) {
            lines.push(line.trimEnd());
            line = "";
        }
        for (const character of word) {
            if (line && measure(line + character) > maxWidth) {
                lines.push(line.trimEnd());
                line = "";
            }
            line += character;
        }
    }
    if (line.trim()) lines.push(line.trimEnd());
    return lines;
}

export function filterGraph(graph, {colors, types, project, sensitivity, layer = "all", focus} = {}) {
    const scoped = graph.nodes.filter(node => (!project || node.project === project || node.projects?.includes(project))
        && (!sensitivity || node.sensitivity === sensitivity));
    const allowed = scoped.filter(node => !colors || colors.has(node.color_group));
    const keys = new Set(allowed.map(node => node.key));
    const edges = graph.edges.filter(edge => keys.has(edge.from) && keys.has(edge.to)
        && (!types || types.has(edge.type)));
    if (layer === "all") return {nodes: allowed, edges};
    const selected = new Set(allowed.filter(node => node.layer === (layer === "semantic" ? "entity" : "memory"))
        .map(node => node.key));
    if (layer === "semantic") {
        const scopeKeys = new Set(scoped.map(node => node.key));
        const semantic = edges.filter(edge => edge.type === "semantic"
            && (!edge.evidence_keys?.length || edge.evidence_keys.some(key => scopeKeys.has(key))));
        const concepts = new Set(selected);
        if (concepts.has(focus)) {
            for (const edge of semantic) {
                if (edge.from !== focus && edge.to !== focus) continue;
                for (const key of [edge.from, edge.to, ...(edge.evidence_keys ?? [])]) {
                    if (keys.has(key)) selected.add(key);
                }
            }
        }
        return {
            nodes: allowed.filter(node => selected.has(node.key)),
            edges: semantic.filter(edge => selected.has(edge.from) && selected.has(edge.to)
                && ((concepts.has(edge.from) && concepts.has(edge.to)) || edge.from === focus || edge.to === focus)),
        };
    }
    return {nodes: allowed.filter(node => selected.has(node.key)),
        edges: edges.filter(edge => selected.has(edge.from) && selected.has(edge.to))};
}

export function neighborhood(edges, focus, limit) {
    const adjacent = new Map();
    for (const {from, to} of edges) {
        if (!adjacent.has(from)) adjacent.set(from, []);
        if (!adjacent.has(to)) adjacent.set(to, []);
        adjacent.get(from).push(to);
        adjacent.get(to).push(from);
    }
    const distances = new Map([[focus, 0]]);
    const queue = [focus];
    for (const key of queue) {
        const next = distances.get(key) + 1;
        if (next > limit) continue;
        for (const peer of adjacent.get(key) ?? []) {
            if (distances.has(peer)) continue;
            distances.set(peer, next);
            queue.push(peer);
        }
    }
    return distances;
}

export function lineageBranches(edges, focus, limit, direction) {
    const adjacent = new Map();
    const endpoint = direction === "out" ? "from" : "to";
    const target = endpoint === "from" ? "to" : "from";
    for (const edge of edges) {
        const key = edge[endpoint];
        if (!adjacent.has(key)) adjacent.set(key, []);
        adjacent.get(key).push(edge);
    }
    const seen = new Set([focus]);
    const root = {key: focus, children: [], depth: 0};
    const queue = [root];
    for (const branch of queue) {
        if (branch.depth >= limit) continue;
        for (const edge of adjacent.get(branch.key) ?? []) {
            const key = edge[target];
            if (seen.has(key)) continue;
            seen.add(key);
            const child = {key, edge, depth: branch.depth + 1, children: []};
            branch.children.push(child);
            queue.push(child);
        }
    }
    return root.children;
}

function buildQuadtree(nodes, x, y, size, depth = 0) {
    const mass = nodes.length;
    let cx = 0;
    let cy = 0;
    for (const node of nodes) {
        cx += node.x;
        cy += node.y;
    }
    const cell = {x, y, size, mass, cx: cx / mass, cy: cy / mass};
    if (mass <= 4 || depth >= 13) {
        cell.nodes = nodes;
        return cell;
    }
    const half = size / 2;
    const groups = [[], [], [], []];
    for (const node of nodes) {
        const col = Number(node.x >= x + half);
        const row = Number(node.y >= y + half);
        groups[col + row * 2].push(node);
    }
    cell.children = groups.flatMap((group, idx) => group.length
        ? [buildQuadtree(group, x + (idx % 2) * half, y + Math.floor(idx / 2) * half, half, depth + 1)]
        : []);
    return cell;
}

function applyRepulsion(node, cell, charge, alpha) {
    function push(px, py, mass) {
        let dx = node.x - px;
        let dy = node.y - py;
        if (dx === 0 && dy === 0) {
            dx = (Math.random() - 0.5) * 0.5;
            dy = (Math.random() - 0.5) * 0.5;
        }
        const distSq = dx * dx + dy * dy + 36;
        const force = Math.min(3.8, (charge * mass) / (distSq * Math.sqrt(distSq))) * alpha;
        node.vx += dx * force;
        node.vy += dy * force;
    }
    if (cell.nodes) {
        for (const peer of cell.nodes) {
            if (peer !== node) push(peer.x, peer.y, 1 + Math.min(2.5, peer.degree * 0.12));
        }
        return;
    }
    const inside = node.x >= cell.x && node.x <= cell.x + cell.size
        && node.y >= cell.y && node.y <= cell.y + cell.size;
    const dist = Math.hypot(node.x - cell.cx, node.y - cell.cy);
    if (!inside && cell.size < 0.82 * dist) push(cell.cx, cell.cy, cell.mass);
    else for (const child of cell.children) applyRepulsion(node, child, charge, alpha);
}

function baseRadius(node, sizeScale = 1) {
    if (node.layer === "entity") {
        return Math.min(21, (6 + Math.sqrt(node.evidence_count || 0) * 2.1) * sizeScale);
    }
    return Math.min(15, (4.3 + Math.sqrt(node.degree || 0) * 1.55) * sizeScale);
}

class ObsidianPhysicsGraph {
    constructor(canvas, fullGraph, statusEl, options) {
        this.canvas = canvas;
        this.ctx = canvas.getContext("2d");
        this.statusEl = statusEl;
        this.options = options;
        this.positions = new Map();

        // Physics parameters (live adjustable via sliders!)
        this.params = options.params ?? {
            repulsion: 1850,
            linkDistance: 78,
            gravity: 0.0042,
            nodeScale: 1.0,
        };

        const golden = Math.PI * (3 - Math.sqrt(5));
        fullGraph.nodes.forEach((node, index) => {
            const prior = options.positions?.get(node.key);
            const angle = index * golden;
            // Start from a tight inner nebula so the opening Bloom animation visibly expands!
            const startDist = prior ? 0 : 4.5 * Math.sqrt(index + 1);
            const x = prior?.x ?? startDist * Math.cos(angle);
            const y = prior?.y ?? startDist * Math.sin(angle);
            this.positions.set(node.key, {
                ...node,
                x,
                y,
                vx: prior ? 0 : Math.cos(angle) * 2.4,
                vy: prior ? 0 : Math.sin(angle) * 2.4,
                fx: prior?.pinned ? x : null,
                fy: prior?.pinned ? y : null,
                pinned: prior?.pinned ?? false,
                renderAlpha: prior ? 0.95 : 0.05,
                renderScale: prior ? 1 : 0.35,
            });
        });

        this.nodes = [];
        this.edges = [];
        this.allFiltered = {nodes: [], edges: []};
        this.timelapse = null;

        const initialScale = Math.max(0.38, Math.min(1.05, 13.5 / Math.sqrt(Math.max(8, fullGraph.nodes.length))));
        this.view = options.savedView ? {...options.savedView} : {x: 0, y: 0, scale: initialScale};
        this.destination = null;

        this.alpha = options.positions ? 0.35 : 1.0;
        this.alphaTarget = 0;
        this.frame = 0;
        this.destroyed = false;
        this.events = new AbortController();
        this.observer = new ResizeObserver(() => this.resize());
        this.observer.observe(canvas);
        this.bind();
        this.startLoop();
    }

    resize() {
        const bounds = this.canvas.getBoundingClientRect();
        if (!bounds.width || !bounds.height) return;
        this.width = bounds.width;
        this.height = bounds.height;
        this.dpr = Math.min(2, window.devicePixelRatio || 1);
        this.canvas.width = Math.round(this.width * this.dpr);
        this.canvas.height = Math.round(this.height * this.dpr);
        this.wake(0.08);
    }

    wake(minAlpha = 0.25) {
        if (this.alpha < minAlpha) this.alpha = minAlpha;
        this.startLoop();
    }

    reheat() {
        for (const node of this.nodes) {
            if (!node.pinned) {
                const angle = Math.atan2(node.y, node.x) + (Math.random() - 0.5) * 0.6;
                node.vx += Math.cos(angle) * 4.2;
                node.vy += Math.sin(angle) * 4.2;
            }
        }
        this.alpha = 1.0;
        this.startLoop();
    }

    setGraph(filtered) {
        this.stopTimelapse(false);
        this.allFiltered = filtered;
        this.applyVisibleSubset(filtered.nodes, filtered.edges, 0.65);
    }

    applyVisibleSubset(rawNodes, rawEdges, heat = 0.5) {
        this.nodes = rawNodes.map(n => this.positions.get(n.key)).filter(Boolean);
        const visibleSet = new Set(this.nodes.map(n => n.key));
        this.edges = rawEdges
            .filter(e => visibleSet.has(e.from) && visibleSet.has(e.to))
            .map((edge, idx) => ({
                ...edge,
                a: this.positions.get(edge.from),
                b: this.positions.get(edge.to),
                renderAlpha: 0.65,
                seed: (idx * 0.19) % 1,
            }));
        if (!this.nodes.includes(this.hover)) this.hover = null;
        if (!this.nodes.includes(this.selected)) this.selected = null;
        this.updateSpotlight();
        this.wake(heat);
    }

    startTimelapse(onStateChange) {
        if (this.timelapse) {
            this.stopTimelapse(true);
            onStateChange?.(false);
            return;
        }
        const ordered = [...this.allFiltered.nodes];
        if (!ordered.length) return;
        const golden = Math.PI * (3 - Math.sqrt(5));
        ordered.forEach((raw, idx) => {
            const p = this.positions.get(raw.key);
            if (!p || p.pinned) return;
            const angle = idx * golden;
            const dist = 5 * Math.sqrt(idx + 1);
            p.x = dist * Math.cos(angle);
            p.y = dist * Math.sin(angle);
            p.vx = Math.cos(angle) * 3.0;
            p.vy = Math.sin(angle) * 3.0;
            p.renderAlpha = 0.0;
            p.renderScale = 0.15;
        });

        this.hover = null;
        this.selected = null;
        this.timelapse = {
            count: 0,
            total: ordered.length,
            ordered,
            lastTick: performance.now(),
            onStateChange,
        };
        onStateChange?.(true);
        this.applyVisibleSubset([], [], 0.9);
    }

    stopTimelapse(restoreFull = true) {
        if (!this.timelapse) return;
        const cb = this.timelapse.onStateChange;
        this.timelapse = null;
        cb?.(false);
        if (restoreFull && this.allFiltered) {
            this.applyVisibleSubset(this.allFiltered.nodes, this.allFiltered.edges, 0.45);
        }
    }

    updateSpotlight() {
        const focus = this.hover ?? this.selected;
        this.near = focus ? neighborhood(this.edges, focus.key, this.options.hops()) : null;
        if (this.timelapse) {
            this.statusEl.textContent = this.options.timelapseText(this.nodes.length, this.timelapse.total);
        } else if (focus) {
            this.statusEl.textContent = [
                focus.title,
                this.options.connections(Math.max(0, (this.near?.size ?? 1) - 1)),
                focus.pinned ? this.options.pinnedText : "",
            ].filter(Boolean).join(" · ");
        } else {
            this.statusEl.textContent = this.options.counts(this.nodes.length, this.edges.length);
        }
        this.options.describe?.(focus, focus ? this.edges.filter(edge => edge.a === focus || edge.b === focus) : []);
        this.startLoop();
    }

    fitView(animate = true) {
        if (!this.nodes.length || !this.width) return;
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        for (const n of this.nodes) {
            minX = Math.min(minX, n.x);
            minY = Math.min(minY, n.y);
            maxX = Math.max(maxX, n.x);
            maxY = Math.max(maxY, n.y);
        }
        const spanX = Math.max(120, maxX - minX + 90);
        const spanY = Math.max(120, maxY - minY + 90);
        const scale = Math.max(0.22, Math.min(1.65, Math.min((this.width * 0.78) / spanX, (this.height * 0.80) / spanY)));
        const cx = (minX + maxX) / 2;
        const cy = (minY + maxY) / 2;
        const target = {x: -cx * scale, y: -cy * scale, scale};
        if (animate && !this.options.reduceMotion) {
            this.destination = target;
            this.startLoop();
        } else {
            this.view = target;
            this.destination = null;
            this.startLoop();
        }
    }

    zoomBy(factor) {
        const scale = Math.max(0.12, Math.min(5, this.view.scale * factor));
        this.destination = {
            scale,
            x: this.view.x * (scale / this.view.scale),
            y: this.view.y * (scale / this.view.scale),
        };
        this.startLoop();
    }

    stepPhysics(now) {
        // 1. Advance timelapse growth if active
        if (this.timelapse) {
            const elapsed = now - this.timelapse.lastTick;
            if (elapsed >= 42) {
                this.timelapse.lastTick = now;
                const batch = Math.max(1, Math.ceil(this.timelapse.total / 48));
                this.timelapse.count = Math.min(this.timelapse.total, this.timelapse.count + batch);
                const slice = this.timelapse.ordered.slice(0, this.timelapse.count);
                this.nodes = slice.map(n => this.positions.get(n.key)).filter(Boolean);
                const vis = new Set(this.nodes.map(n => n.key));
                this.edges = this.allFiltered.edges
                    .filter(e => vis.has(e.from) && vis.has(e.to))
                    .map((edge, idx) => ({
                        ...edge,
                        a: this.positions.get(edge.from),
                        b: this.positions.get(edge.to),
                        renderAlpha: 0.75,
                        seed: (idx * 0.19) % 1,
                    }));
                this.alpha = 0.72;
                this.updateSpotlight();
                if (this.timelapse.count >= this.timelapse.total) {
                    const cb = this.timelapse.onStateChange;
                    this.timelapse = null;
                    cb?.(false);
                    this.updateSpotlight();
                    this.fitView(true);
                }
            }
        }

        // 2. Smooth alpha towards alphaTarget (stays warm during dragging!)
        this.alpha += (this.alphaTarget - this.alpha) * 0.032;
        const activePhysics = this.alpha > 0.004 && this.nodes.length > 0;

        if (activePhysics && !this.options.reduceMotion) {
            let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
            for (const node of this.nodes) {
                minX = Math.min(minX, node.x);
                minY = Math.min(minY, node.y);
                maxX = Math.max(maxX, node.x);
                maxY = Math.max(maxY, node.y);
            }
            const span = Math.max(60, Math.max(maxX - minX, maxY - minY) + 4);
            const tree = buildQuadtree(this.nodes, minX - 2, minY - 2, span);
            const {repulsion, linkDistance, gravity} = this.params;

            for (const node of this.nodes) {
                if (node.fx != null) {
                    node.x = node.fx;
                    node.y = node.fy;
                    node.vx = 0;
                    node.vy = 0;
                    continue;
                }
                applyRepulsion(node, tree, repulsion, this.alpha);
                // Gentle centering gravity
                node.vx -= node.x * gravity * this.alpha;
                node.vy -= node.y * gravity * this.alpha;
            }

            // Hooke's law elastic springs (pulling connected neighbors like a spiderweb!)
            for (const {a, b, type} of this.edges) {
                const dx = b.x - a.x;
                const dy = b.y - a.y;
                const dist = Math.max(0.8, Math.hypot(dx, dy));
                const ideal = type === "conflict" ? linkDistance * 1.25 : type === "supersedes" ? linkDistance * 0.85 : linkDistance;
                const stiffness = 0.048 * this.alpha;
                const pull = ((dist - ideal) * stiffness) / dist;
                const fx = dx * pull;
                const fy = dy * pull;
                if (a.fx == null) {
                    a.vx += fx;
                    a.vy += fy;
                }
                if (b.fx == null) {
                    b.vx -= fx;
                    b.vy -= fy;
                }
            }

            // Velocity integration with smooth damping
            for (const node of this.nodes) {
                if (node.fx != null) continue;
                node.vx *= 0.80;
                node.vy *= 0.80;
                node.x += Math.max(-22, Math.min(22, node.vx));
                node.y += Math.max(-22, Math.min(22, node.vy));
            }
        }

        // 3. Smooth visual interpolation (Spotlight opacity, hover pop scale, camera fly-to)
        let visualAnimating = false;
        const near = this.near;
        const focus = this.hover ?? this.selected;

        for (const node of this.nodes) {
            const dist = near ? near.get(node.key) : 0;
            const targetAlpha = !near ? 0.96 : dist === 0 ? 1.0 : dist === 1 ? 0.95 : dist != null ? 0.78 : 0.11;
            const targetScale = node === this.hover ? 1.42 : node === this.selected ? 1.26 : near && dist === 1 ? 1.08 : 1.0;

            const da = targetAlpha - (node.renderAlpha ?? 0.96);
            const ds = targetScale - (node.renderScale ?? 1.0);
            if (Math.abs(da) > 0.006 || Math.abs(ds) > 0.006) {
                node.renderAlpha = (node.renderAlpha ?? 0.96) + da * 0.18;
                node.renderScale = (node.renderScale ?? 1.0) + ds * 0.22;
                visualAnimating = true;
            } else {
                node.renderAlpha = targetAlpha;
                node.renderScale = targetScale;
            }
        }

        for (const edge of this.edges) {
            const highlighted = near ? (near.has(edge.a.key) && near.has(edge.b.key)) : false;
            const directFocus = focus && (edge.a === focus || edge.b === focus);
            const targetAlpha = !near ? 0.46 : directFocus ? 0.92 : highlighted ? 0.62 : 0.05;
            const de = targetAlpha - (edge.renderAlpha ?? 0.46);
            if (Math.abs(de) > 0.006) {
                edge.renderAlpha = (edge.renderAlpha ?? 0.46) + de * 0.18;
                visualAnimating = true;
            } else {
                edge.renderAlpha = targetAlpha;
            }
        }

        if (this.destination) {
            const {x, y, scale} = this.destination;
            const ease = this.options.reduceMotion ? 1 : 0.16;
            this.view.x += (x - this.view.x) * ease;
            this.view.y += (y - this.view.y) * ease;
            this.view.scale += (scale - this.view.scale) * ease;
            if (Math.hypot(x - this.view.x, y - this.view.y) < 0.35 && Math.abs(scale - this.view.scale) < 0.0015) {
                this.view = {...this.destination};
                this.destination = null;
            } else {
                visualAnimating = true;
            }
        }
        this.options.onViewChange?.(this.view);

        // Keep loop alive if physics, camera, timelapse, or focus directional pulses are active!
        const hasPulses = !this.options.reduceMotion && (Boolean(focus) || this.edges.some(e => e.type === "supersedes" || e.type === "conflict"));
        return activePhysics || visualAnimating || Boolean(this.timelapse) || hasPulses;
    }

    startLoop() {
        if (this.frame || this.destroyed) return;
        const tick = now => {
            this.frame = 0;
            if (this.destroyed) return;
            if (this.width && this.nodes) {
                const keepAlive = this.stepPhysics(now);
                this.draw(now);
                if (keepAlive) this.frame = requestAnimationFrame(tick);
            }
        };
        this.frame = requestAnimationFrame(tick);
    }

    draw(now = performance.now()) {
        const {ctx, dpr, width, height} = this;
        const {x, y, scale} = this.view;
        const style = getComputedStyle(this.canvas);
        const ink = style.getPropertyValue("--ink").trim() || "#f1f5f9";
        const isDark = document.documentElement.dataset.theme === "dark";
        const focus = this.hover ?? this.selected;

        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, width, height);
        ctx.translate(width / 2 + x, height / 2 + y);
        ctx.scale(scale, scale);

        const sizeScale = this.params.nodeScale;

        // 1. Draw Edges + Directional Flow Pulses
        for (const edge of this.edges) {
            const {a, b, type, renderAlpha, seed} = edge;
            if (renderAlpha < 0.02) continue;
            const color = EDGE_COLORS[type] || "#64748b";
            const directFocus = focus && (a === focus || b === focus);

            ctx.globalAlpha = renderAlpha;
            ctx.strokeStyle = color;
            ctx.lineWidth = (directFocus ? 1.85 : type === "supersedes" ? 1.4 : 1.0) / scale;
            ctx.setLineDash(type === "conflict" ? [5 / scale, 4 / scale] : []);
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();

            // Arrowhead for directed edges
            if (type === "supersedes" || edge.edge_layer === "concept" || (directFocus && type !== "conflict")) {
                const angle = Math.atan2(b.y - a.y, b.x - a.x);
                const rb = baseRadius(b, sizeScale) * (b.renderScale || 1);
                const tipX = b.x - Math.cos(angle) * (rb + 2.5 / scale);
                const tipY = b.y - Math.sin(angle) * (rb + 2.5 / scale);
                const head = 6.5 / scale;
                ctx.setLineDash([]);
                ctx.fillStyle = color;
                ctx.beginPath();
                ctx.moveTo(tipX, tipY);
                ctx.lineTo(tipX - Math.cos(angle - 0.48) * head, tipY - Math.sin(angle - 0.48) * head);
                ctx.lineTo(tipX - Math.cos(angle + 0.48) * head, tipY - Math.sin(angle + 0.48) * head);
                ctx.closePath();
                ctx.fill();
            }

            // Animated energy particle flowing along active / directed edges!
            if (!this.options.reduceMotion && renderAlpha > 0.35 && (directFocus || type === "supersedes")) {
                const t = ((now * 0.00048) + seed) % 1;
                const px = a.x + (b.x - a.x) * t;
                const py = a.y + (b.y - a.y) * t;
                ctx.setLineDash([]);
                ctx.globalAlpha = Math.min(1, renderAlpha * 1.15);
                ctx.fillStyle = isDark ? "#ffffff" : color;
                ctx.beginPath();
                ctx.arc(px, py, (directFocus ? 2.4 : 1.8) / scale, 0, Math.PI * 2);
                ctx.fill();
            }
        }
        ctx.setLineDash([]);

        // 2. Draw Nodes with Obsidian Radial Glow Halos
        for (const node of this.nodes) {
            const alpha = node.renderAlpha ?? 0.96;
            const r = baseRadius(node, sizeScale) * (node.renderScale ?? 1);
            const isHero = node === this.hover || node === this.selected;

            const appearance = NODE_APPEARANCE[node.layer];
            ctx.globalAlpha = alpha;
            ctx.beginPath();
            if (node.layer === "episode") {
                ctx.moveTo(node.x, node.y - r);
                ctx.lineTo(node.x + r, node.y);
                ctx.lineTo(node.x, node.y + r);
                ctx.lineTo(node.x - r, node.y);
                ctx.closePath();
            } else if (node.layer === "capture") {
                ctx.roundRect(node.x - r, node.y - r, 2 * r, 2 * r, r / 3);
            } else {
                ctx.arc(node.x, node.y, r, 0, Math.PI * 2);
            }
            ctx.fillStyle = appearance?.fill ?? node.color_hex;
            ctx.fill();
            ctx.strokeStyle = isHero || node.pinned ? ink : appearance?.outline
                ?? (isDark ? "rgba(255,255,255,0.36)" : "rgba(29,38,38,0.32)");
            ctx.lineWidth = (isHero ? 2.2 : appearance ? 1.3 : 1) / scale;
            ctx.stroke();
            if (node.layer === "entity" && r > 2 / scale) {
                ctx.beginPath();
                ctx.arc(node.x, node.y, r - 2 / scale, 0, Math.PI * 2);
                ctx.lineWidth = 1 / scale;
                ctx.stroke();
            }
        }

        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const surface = style.getPropertyValue("--surface").trim() || "#ffffff";
        ctx.font = "550 13px " + (style.getPropertyValue("--sans").trim() || "system-ui");
        ctx.textBaseline = "middle";
        const selectedNear = this.selected && this.selected !== focus
            ? neighborhood(this.edges, this.selected.key, 1) : null;
        const measure = value => ctx.measureText(value).width;
        const labelCandidates = [];
        for (const edge of this.edges) {
            if (!focus || !edge.relation_type || (edge.a !== focus && edge.b !== focus)) continue;
            const label = edge.relation_type;
            labelCandidates.push({
                lines: [label], forced: false, r: 0, w: measure(label) + 10, h: 20,
                x: width / 2 + x + (edge.a.x + edge.b.x) * scale / 2,
                y: height / 2 + y + (edge.a.y + edge.b.y) * scale / 2,
                priority: 500,
            });
        }
        for (const node of this.nodes) {
            const isHero = node === this.hover || node === this.selected;
            const isNear = this.near?.get(node.key) === 1 || selectedNear?.get(node.key) === 1;
            const forced = isHero || isNear;
            if (!forced && scale < 0.68 && !(node.layer === "entity" && node.evidence_count >= 3)) continue;
            const title = String(node.title || node.id || "");
            const chars = Array.from(title);
            const label = forced || chars.length <= 45 ? title : chars.slice(0, 44).join("") + "…";
            const lines = wrapTitle(label, Math.max(40, Math.min(width - 12, forced ? 320 : 230)), measure);
            if (!lines.length) continue;
            const importance = node.layer === "entity" ? 1000 + (node.evidence_count ?? 0)
                : node.layer === "memory" ? 1000 : 0;
            labelCandidates.push({
                node, lines, forced, x: width / 2 + x + node.x * scale,
                y: height / 2 + y + node.y * scale,
                r: baseRadius(node, sizeScale) * (node.renderScale ?? 1) * scale,
                w: Math.max(...lines.map(measure)) + 10, h: lines.length * 16 + 6,
                priority: (isHero ? 3000 : isNear ? 2000 : importance) + (node.degree || 0),
            });
        }
        for (const label of graphLabels(labelCandidates, width, height)) {
            ctx.globalAlpha = label.forced ? 1 : 0.94;
            ctx.fillStyle = surface;
            ctx.fillRect(label.x, label.y, label.w, label.h);
            ctx.fillStyle = ink;
            label.lines.forEach((line, index) =>
                ctx.fillText(line, label.x + 5, label.y + 11 + index * 16));
        }
        ctx.globalAlpha = 1;
    }

    locate(key) {
        const node = this.positions.get(key);
        if (!node || !this.nodes.includes(node)) return false;
        this.selected = node;
        this.hover = null;
        const scale = Math.max(1.15, this.view.scale);
        this.destination = {x: -node.x * scale, y: -node.y * scale, scale};
        this.updateSpotlight();
        return true;
    }

    togglePin(node = this.selected) {
        if (!node) return;
        node.pinned = !node.pinned;
        if (node.pinned) {
            node.fx = node.x;
            node.fy = node.y;
        } else {
            node.fx = null;
            node.fy = null;
            this.wake(0.42);
        }
        this.updateSpotlight();
    }

    bind() {
        const canvas = this.canvas;
        const on = (type, listener, opts = {}) => canvas.addEventListener(
            type, listener, {...opts, signal: this.events.signal},
        );
        const point = event => {
            const bounds = canvas.getBoundingClientRect();
            return {
                x: event.clientX - bounds.left - this.width / 2,
                y: event.clientY - bounds.top - this.height / 2,
            };
        };
        const world = ({x, y}) => ({
            x: (x - this.view.x) / this.view.scale,
            y: (y - this.view.y) / this.view.scale,
        });
        const hit = pos => {
            const {x, y} = world(pos);
            let best = null;
            let minDist = Infinity;
            for (const node of this.nodes) {
                const r = baseRadius(node, this.params.nodeScale) * (node.renderScale ?? 1);
                const d = Math.hypot(node.x - x, node.y - y);
                if (d < minDist && d < r + 6 / this.view.scale) {
                    minDist = d;
                    best = node;
                }
            }
            return best;
        };

        on("wheel", event => {
            event.preventDefault();
            this.destination = null;
            const cursor = point(event);
            const target = world(cursor);
            const scale = Math.max(0.12, Math.min(5, this.view.scale * Math.exp(-event.deltaY * 0.0016)));
            this.view = {scale, x: cursor.x - target.x * scale, y: cursor.y - target.y * scale};
            this.startLoop();
        }, {passive: false});

        on("pointerdown", event => {
            if (event.button !== 0 || this.drag) return;
            this.destination = null;
            const pos = point(event);
            const node = hit(pos);
            const w = world(pos);
            this.drag = {
                node,
                pos,
                pointer: event.pointerId,
                moved: false,
                wasPinned: node?.pinned ?? false,
                offsetX: node ? node.x - w.x : this.view.x,
                offsetY: node ? node.y - w.y : this.view.y,
            };
            if (node) {
                node.fx = node.x;
                node.fy = node.y;
                // Heat up physics continuously while holding & dragging!
                this.alphaTarget = 0.38;
                this.wake(0.45);
            }
            canvas.setPointerCapture(event.pointerId);
        });

        on("pointermove", event => {
            const pos = point(event);
            const drag = this.drag;
            if (!drag) {
                const node = hit(pos);
                canvas.style.cursor = node ? "pointer" : "grab";
                if (node !== this.hover) {
                    this.hover = node;
                    this.updateSpotlight();
                }
                return;
            }
            if (event.pointerId !== drag.pointer) return;
            const dx = pos.x - drag.pos.x;
            const dy = pos.y - drag.pos.y;
            drag.moved ||= Math.hypot(dx, dy) > 3;
            if (!drag.moved) return;

            if (drag.node) {
                const w = world(pos);
                drag.node.fx = w.x + drag.offsetX;
                drag.node.fy = w.y + drag.offsetY;
                drag.node.x = drag.node.fx;
                drag.node.y = drag.node.fy;
                this.hover = drag.node;
                this.alphaTarget = 0.42;
                this.wake(0.5);
                this.updateSpotlight();
            } else {
                this.view.x = drag.offsetX + dx;
                this.view.y = drag.offsetY + dy;
                this.startLoop();
            }
        });

        const finishDrag = event => {
            if (!this.drag || (event && this.drag.pointer !== event.pointerId)) return;
            const {node, moved, wasPinned} = this.drag;
            this.drag = null;
            this.alphaTarget = 0;

            if (node) {
                // Release back into the elastic spring web unless explicitly pinned (or Shift-dragged)!
                if (event?.shiftKey) {
                    node.pinned = true;
                    node.fx = node.x;
                    node.fy = node.y;
                } else if (!wasPinned) {
                    node.pinned = false;
                    node.fx = null;
                    node.fy = null;
                    this.wake(0.38);
                }
                if (!moved) {
                    this.selected = node;
                    this.options.inspect(node);
                }
                this.updateSpotlight();
            } else if (!moved) {
                this.options.clearFocus?.();
            }
        };

        on("pointerup", finishDrag);
        on("lostpointercapture", () => finishDrag());
        on("pointerleave", () => {
            if (!this.drag) {
                this.hover = null;
                this.updateSpotlight();
            }
        });
        on("contextmenu", event => {
            const node = hit(point(event));
            if (node) {
                event.preventDefault();
                this.selected = node;
                this.togglePin(node);
            }
        });
        on("keydown", event => {
            if (event.key === "Enter" && this.selected) this.options.inspect(this.selected);
            if (event.key.toLowerCase() === "p") this.togglePin();
            if (event.key === " " && !event.repeat) {
                event.preventDefault();
                this.reheat();
            }
        });
    }

    destroy() {
        this.destroyed = true;
        this.events.abort();
        this.observer.disconnect();
        cancelAnimationFrame(this.frame);
    }
}

export function mountGraph(parent, data, ui, state, inspect) {
    const {el, t, button, field, select, input, empty} = ui;
    const graph = data.graph;
    const byKey = new Map(graph.nodes.map(node => [node.key, node]));
    for (const [key, node] of Object.entries(data.lineage.nodes)) {
        if (!byKey.has(key)) byKey.set(key, {...node, key});
    }

    const shell = el("div", "", "graph-shell");
    const topbar = el("div", "", "graph-topbar");
    const modeSwitch = el("div", "", "segmented");
    const forceBtn = button(t("◎ 力导向星图", "◎ Force Graph"), () => changeMode("network"));
    const lineageBtn = button(t("↝ 多跳演进树", "↝ Lineage Tree"), () => changeMode("lineage"));
    modeSwitch.append(forceBtn, lineageBtn);

    const quickFilters = el("div", "", "badges");
    const project = select(
        [...new Set(graph.nodes.map(n => n.project).filter(Boolean))].sort(),
        state.project ?? "",
        t("全部项目", "All projects"),
    );
    const levels = select(
        [...new Set(graph.nodes.map(n => n.sensitivity).filter(Boolean))],
        state.sensitivity ?? "",
        t("全部敏感度", "All sensitivities"),
    );
    const hop = select([["1", t("1 跳聚光", "1-hop")], ["2", t("2 跳聚光", "2-hop")], ["3", t("3 跳聚光", "3-hop")]], String(state.hops ?? 2));
    const layer = select([["all", "全部图层"], ["semantic", "语义层 · 实体关系"],
                          ["memory", "仅正式记忆"]], state.layer ?? "all");
    layer.setAttribute("aria-label", "图谱图层");
    const entities = select([], "", "选择实体");
    entities.setAttribute("aria-label", "选择实体");
    const entityPicker = field("实体", entities);
    quickFilters.append(layer, entityPicker);
    quickFilters.append(project, levels, hop);
    topbar.append(modeSwitch, quickFilters);

    const body = el("div");
    shell.append(topbar, body);
    parent.append(shell);

    let canvasGraph = null;
    let focus = state.focus;
    let mode = state.mode ?? "network";
    let hops = state.hops ?? 2;
    const selected = state.filters ??= {
        colors: new Set(Object.keys(graph.color_legend)),
        types: new Set(Object.keys(EDGE_NAMES)),
    };
    const physicsParams = state.params ??= {
        repulsion: 1850,
        linkDistance: 78,
        gravity: 0.0042,
        nodeScale: 1.0,
    };

    function makeChips(values, set, names, swatches = {}) {
        const row = el("div", "", "badges");
        for (const value of values) {
            const chip = button(t(...names[value]), () => {
                if (set.has(value)) set.delete(value);
                else set.add(value);
                chip.setAttribute("aria-pressed", String(set.has(value)));
                refresh();
            }, "legend-chip");
            chip.setAttribute("aria-pressed", String(set.has(value)));
            if (swatches[value]) {
                const dot = el("span", "", "swatch");
                dot.style.backgroundColor = swatches[value];
                dot.style.color = swatches[value];
                chip.prepend(dot);
            }
            row.append(chip);
        }
        return row;
    }

    function graphSelection() {
        return filterGraph(graph, {...selected, project: project.value, sensitivity: levels.value, layer: layer.value, focus});
    }

    function updateEntityPicker(view) {
        entityPicker.hidden = layer.value !== "semantic" || mode !== "network";
        if (entityPicker.hidden) return;
        const options = view.nodes.filter(node => node.layer === "entity").sort((a, b) =>
            a.title.localeCompare(b.title, "zh-CN"));
        entities.replaceChildren(new Option("选择实体", ""), ...options.map(node => new Option(node.title, node.key)));
        entities.value = options.some(node => node.key === focus) ? focus : "";
    }

    function setFocus(key, trigger) {
        const node = byKey.get(key);
        if (!node) return;
        if (node.layer !== "entity" && trigger) inspect(node, trigger);
        if (layer.value === "semantic" && node.layer !== "entity") return;
        focus = state.focus = key;
        if (mode === "network") {
            if (layer.value === "semantic") refresh();
            canvasGraph?.locate(key);
        } else drawLineage();
    }

    function clearFocus() {
        focus = state.focus = null;
        if (canvasGraph) canvasGraph.selected = null;
        refresh();
    }

    function makeSlider(labelZh, labelEn, min, max, step, initial, onChange) {
        const wrap = el("label", "", "slider-row");
        const valSpan = el("span", String(initial));
        const slider = el("input");
        slider.type = "range";
        slider.min = String(min);
        slider.max = String(max);
        slider.step = String(step);
        slider.value = String(initial);
        slider.addEventListener("input", () => {
            const num = Number(slider.value);
            valSpan.textContent = String(num);
            onChange(num);
        });
        wrap.append(el("span", t(labelZh, labelEn)), valSpan, slider);
        return wrap;
    }

    function drawLineage() {
        body.replaceChildren();
        const view = graphSelection();
        const visible = new Set(view.nodes.map(n => n.key));
        const allowed = edge => visible.has(edge.from) && visible.has(edge.to);
        const typed = {slice: "evidence", evidence: "evidence", supersede: "supersedes", cite: "wikilink", target: "wikilink"};
        const edges = data.lineage.edges.filter(edge => allowed(edge) && (!typed[edge.kind] || selected.types.has(typed[edge.kind])));
        const pairs = new Set(edges.filter(e => ["evidence", "slice"].includes(e.kind)).map(e => JSON.stringify([e.to, e.from])));
        for (const edge of view.edges) {
            if (edge.type === "evidence" && !pairs.has(JSON.stringify([edge.from, edge.to]))) {
                edges.push({from: edge.to, to: edge.from, label: "提供依据", label_en: "Evidence for"});
            }
        }
        if (!visible.has(focus)) focus = edges[0]?.to ?? view.nodes[0]?.key;
        if (!focus) return empty(body, t("当前筛选下没有可见节点。", "No visible nodes under current filters."));

        const panel = el("section", "", "section stack");
        const head = el("div", "", "page-heading");
        head.append(el("h2", byKey.get(focus).title), button(t("打开节点检查器", "Open Inspector"), () => inspect(byKey.get(focus)), "primary"));
        const picker = select(view.nodes.map(n => [n.key, n.title]), focus);
        picker.addEventListener("change", () => setFocus(picker.value));
        panel.append(head, field(t("中心节点", "Center node"), picker));

        const columns = el("div", "", "grid");
        for (const [dir, label] of [
            ["in", t("上游证据与历史前代", "Upstream sources & predecessors")],
            ["out", t("下游引用与演进后代", "Downstream references & successors")],
        ]) {
            const col = el("div", "", "card");
            col.append(el("h3", label));
            const branches = lineageBranches(edges, focus, hops, dir);
            function renderTree(items) {
                const list = el("ul", "", "tree-list");
                for (const branch of items) {
                    const node = byKey.get(branch.key);
                    const li = el("li");
                    li.append(
                        el("small", t(branch.edge.label, branch.edge.label_en) + " · ", "muted"),
                        button(node.title, () => inspect(node), "note-link"),
                    );
                    if (branch.children.length) li.append(renderTree(branch.children));
                    list.append(li);
                }
                return list;
            }
            if (branches.length) col.append(renderTree(branches));
            else empty(col);
            columns.append(col);
        }
        panel.append(columns);
        body.append(panel);
    }

    let updateSearchHits = () => {};

    function refresh() {
        updateSearchHits();
        if (mode === "network") {
            const view = graphSelection();
            updateEntityPicker(view);
            canvasGraph?.setGraph(view);
        } else drawLineage();
    }

    function changeMode(next) {
        mode = state.mode = next;
        if (mode === "lineage" && layer.value === "semantic") layer.value = state.layer = "memory";
        canvasGraph?.destroy();
        canvasGraph = null;
        body.replaceChildren();
        forceBtn.setAttribute("aria-pressed", String(mode === "network"));
        lineageBtn.setAttribute("aria-pressed", String(mode === "lineage"));
        forceBtn.classList.toggle("selected", mode === "network");
        lineageBtn.classList.toggle("selected", mode === "lineage");

        if (mode !== "network") {
            drawLineage();
            return;
        }

        // Immersive Obsidian-style Canvas Stage + Floating Glass Dock + Bottom HUD
        const stage = el("div", "", "graph-stage");
        const canvas = el("canvas");
        canvas.tabIndex = 0;
        canvas.setAttribute("aria-label", t("交互式知识图谱（支持拖拽、缩放与演化回放）", "Interactive knowledge graph"));

        // Top-right floating glass control dock
        const dock = el("aside", "", "graph-dock");
        dock.dataset.collapsed = state.dockCollapsed ? "true" : "false";
        const dockHead = el("div", "", "graph-dock-head");
        const collapseBtn = button(
            state.dockCollapsed ? t("展开控制面板", "Expand") : t("收起", "Hide"),
            () => {
                state.dockCollapsed = !state.dockCollapsed;
                dock.dataset.collapsed = String(state.dockCollapsed);
                collapseBtn.textContent = state.dockCollapsed ? t("展开面板", "Controls") : t("收起", "Hide");
            },
            "ghost-btn",
        );
        dockHead.append(el("span", t("图谱引擎与过滤", "Graph Controls")), collapseBtn);

        const dockBody = el("div", "", "graph-dock-body");
        const search = input("search", state.search ?? "");
        search.placeholder = t("搜索节点标题或路径…", "Find node…");
        const hitsBox = el("div", "", "graph-search-hits");

        updateSearchHits = () => {
            hitsBox.replaceChildren();
            const q = search.value.trim().toLocaleLowerCase();
            state.search = search.value;
            if (!q) return [];
            const matches = graphSelection().nodes
                .filter(n => [n.title, n.id, n.path].some(v => String(v ?? "").toLocaleLowerCase().includes(q)))
                .slice(0, 8);
            for (const n of matches) {
                hitsBox.append(button(n.title, event => setFocus(n.key, event.currentTarget)));
            }
            return matches;
        };

        search.addEventListener("input", () => {
            const first = updateSearchHits()[0];
            if (first) setFocus(first.key);
            else if (canvasGraph) {
                canvasGraph.selected = null;
                canvasGraph.updateSpotlight();
            }
        });
        search.addEventListener("keydown", event => {
            if (event.key === "Enter" && focus && search.value.trim()) setFocus(focus, search);
        });

        const slidersBox = el("div", "", "stack");
        slidersBox.append(
            makeSlider("节点斥力", "Repulsion", 400, 4200, 50, physicsParams.repulsion, val => {
                physicsParams.repulsion = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("连线距离", "Link distance", 35, 160, 5, physicsParams.linkDistance, val => {
                physicsParams.linkDistance = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("节点大小", "Node size", 0.6, 1.8, 0.1, physicsParams.nodeScale, val => {
                physicsParams.nodeScale = val;
                canvasGraph?.wake(0.15);
            }),
        );

        dockBody.append(
            search,
            hitsBox,
            makeChips(Object.keys(graph.color_legend), selected.colors, COLOR_NAMES, graph.color_legend),
            makeChips(Object.keys(EDGE_NAMES), selected.types, EDGE_NAMES, EDGE_COLORS),
            slidersBox,
        );
        dock.append(dockHead, dockBody);

        // Bottom HUD: status pill + Zoom / Reheat / Obsidian Timelapse Animate bar!
        const hudBottom = el("div", "", "graph-hud-bottom");
        const status = el("span", "", "graph-status");
        status.setAttribute("role", "status");
        const zoomBar = el("div", "", "graph-zoom-bar");
        const timelapseBtn = button(t("✦ 演化回放", "✦ Animate"), () => {
            canvasGraph?.startTimelapse(active => {
                timelapseBtn.classList.toggle("active-anim", active);
                timelapseBtn.textContent = active ? t("⏹ 停止回放", "⏹ Stop") : t("✦ 演化回放", "✦ Animate");
            });
        });
        zoomBar.append(
            timelapseBtn,
            button(t("⚡ 重新弹射", "⚡ Reheat"), () => canvasGraph?.reheat()),
            button("＋", () => canvasGraph?.zoomBy(1.28)),
            button("－", () => canvasGraph?.zoomBy(0.78)),
            button(t("自适应全图", "Fit"), () => {
                if (!canvasGraph) return;
                clearFocus();
                canvasGraph.fitView(true);
            }),
            button(t("固定/释放", "Pin"), () => canvasGraph?.togglePin()),
        );
        hudBottom.append(status, zoomBar);

        const card = el("aside", "", "graph-node-card");
        card.setAttribute("aria-label", "当前节点");
        card.hidden = true;
        function describe(node, connections) {
            if (card.contains(document.activeElement) && node?.key === card.dataset.nodeKey) return;
            card.dataset.nodeKey = node?.key ?? "";
            card.hidden = !node;
            card.replaceChildren();
            if (!node) return;
            const category = {capture: "采集项", episode: "情景事件", evidence: "来源证据",
                entity: "语义实体", memory: "正式记忆"};
            card.append(el("strong", node.title), el("div", [
                category[node.layer], node.entity_type ?? ui.labelFor?.("type", node.type) ?? node.type,
                node.layer === "entity" ? `${node.evidence_count ?? 0} 张证据卡片` : (node.raw_id ?? node.id),
            ].filter(Boolean).join(" · "), "muted"));
            const list = el("ul");
            const evidenceKeys = new Set();
            for (const edge of connections) {
                const outgoing = edge.a === node;
                const peer = outgoing ? edge.b : edge.a;
                const predicate = edge.relation_type ?? EDGE_NAMES[edge.type] ?? edge.type;
                const item = el("li", `${outgoing ? "→" : "←"} ${predicate} `);
                item.append(button(peer.title, event => setFocus(peer.key, event.currentTarget), "note-link"));
                if (edge.evidence_refs?.length) {
                    const refs = edge.evidence_refs;
                    item.append(el("br"), el("small", (edge.inferred ? "推断 · 依据 " : "依据 ") + refs.slice(0, 2).join(" · ")
                        + (refs.length > 2 ? ` 等 ${refs.length} 条锚点` : ""), "muted"));
                }
                for (const key of edge.evidence_keys ?? []) evidenceKeys.add(key);
                list.append(item);
            }
            if (connections.length) card.append(list);
            if (node.layer === "entity") {
                const visible = new Set(canvasGraph?.allFiltered.nodes.map(item => item.key));
                const evidence = el("ul");
                for (const key of evidenceKeys) {
                    if (!visible.has(key)) continue;
                    const note = byKey.get(key);
                    const item = el("li");
                    item.append(button(note.title, event => inspect(note, event.currentTarget), "note-link"));
                    evidence.append(item);
                }
                if (evidence.childElementCount) card.append(el("strong", "证据卡片"), evidence);
            }
        }
        stage.append(canvas, hudBottom, dock, card);
        body.append(stage);

        canvasGraph = new ObsidianPhysicsGraph(canvas, graph, status, {
            positions: state.positions,
            savedView: state.savedView,
            params: physicsParams,
            hops: () => hops,
            pinnedText: t("已固定", "Pinned"),
            reduceMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
            counts: (n, e) => t(`${n} 节点 · ${e} 关系 · 拖拽拉动蛛网 / 右键固定`, `${n} nodes · ${e} edges · Drag web / Right-click pin`),
            connections: c => t(`${c} 个关联邻居`, `${c} neighbors`),
            timelapseText: (cur, tot) => t(`演化生长中 ${cur} / ${tot}…`, `Growing ${cur} / ${tot}…`),
            inspect: node => setFocus(node.key, canvas),
            clearFocus,
            describe,
            onViewChange: v => { state.savedView = {...v}; },
        });
        state.positions = canvasGraph.positions;
        refresh();
        if (focus) canvasGraph.locate(focus);
    }

    entities.addEventListener("change", () => entities.value ? setFocus(entities.value) : clearFocus());
    layer.addEventListener("change", () => {
        state.layer = layer.value;
        if (layer.value === "semantic" && mode !== "network") changeMode("network");
        else refresh();
        canvasGraph?.fitView(true);
    });
    project.addEventListener("change", () => {
        state.project = project.value;
        refresh();
    });
    levels.addEventListener("change", () => {
        state.sensitivity = levels.value;
        refresh();
    });
    hop.addEventListener("change", () => {
        hops = state.hops = Number(hop.value);
        if (mode === "network") canvasGraph?.updateSpotlight();
        else drawLineage();
    });

    changeMode(mode);
    const themeObserver = new MutationObserver(() => canvasGraph?.wake(0.05));
    themeObserver.observe(document.documentElement, {attributeFilter: ["data-theme"]});
    return () => {
        canvasGraph?.destroy();
        themeObserver.disconnect();
    };
}
