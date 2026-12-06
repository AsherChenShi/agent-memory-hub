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

export function graphLabels(candidates, width, height, reserved = []) {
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
    for (const rect of reserved) {
        for (const key of cells(rect)) {
            if (!occupied.has(key)) occupied.set(key, []);
            occupied.get(key).push(rect);
        }
    }
    const placed = [];
    for (const item of [...candidates].sort((a, b) => b.priority - a.priority)) {
        const {x, y, r, w, h, forced} = item;
        if (x < 0 || y < 0 || x > width || y > height || w > width) continue;
        const clamp = (value, max) => Math.max(0, Math.min(value, max));
        const options = [
            [x + r + 4, y - h / 2], [x - r - 4 - w, y - h / 2],
            [x - w / 2, y - r - h - 4], [x - w / 2, y + r + 4],
        ];
        if (item.anchored) options.unshift([x - w / 2, y - h / 2]);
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
    for (const word of title.match(/[\p{Script=Latin}\p{N}._/-]+|\S|\s/gu) ?? []) {
        if (!line && !word.trim()) continue;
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

export function filterGraph(graph, {colors, types, project, sensitivity, layer = "all", focus, includeContext = false} = {}) {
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
        if (includeContext) return {nodes: allowed, edges: [...semantic, ...edges.filter(edge => edge.type === "evidence")]};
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

export function overviewGraph({nodes, edges}) {
    const degree = new Map();
    for (const edge of edges) {
        const weight = edge.edge_layer === "concept" ? 4 : 1;
        for (const key of [edge.from, edge.to]) degree.set(key, (degree.get(key) ?? 0) + weight);
    }
    const score = node => (degree.get(node.key) ?? 0)
        + (node.color_group === "hub" ? 8 : 0)
        + (node.layer === "entity" ? 5 : node.layer === "memory" ? 2 : 0);
    const ranked = [...nodes].sort((a, b) => score(b) - score(a));
    const main = ranked.slice(0, 20);
    const keys = new Set(main.map(node => node.key));
    const priority = edge => edge.edge_layer === "concept" ? 0 : edge.relation_type ? 1 : 2;
    const candidates = edges.filter(edge => keys.has(edge.from) && keys.has(edge.to))
        .sort((a, b) => priority(a) - priority(b));
    const components = new Map(main.map(node => [node.key, node.key]));
    const backbone = [];
    const extra = [];
    const pairs = new Map();
    for (const edge of candidates) {
        const [left, right] = [edge.from, edge.to].sort();
        if (!pairs.has(left)) pairs.set(left, new Set());
        if (pairs.get(left).has(right)) continue;
        pairs.get(left).add(right);
        const start = components.get(edge.from);
        const end = components.get(edge.to);
        if (start === end) {
            if (edge.edge_layer === "concept" && extra.length < 4) extra.push(edge);
            continue;
        }
        backbone.push(edge);
        for (const [key, value] of components) {
            if (value === end) components.set(key, start);
        }
    }
    return {nodes: main, edges: [...backbone, ...extra]};
}

export function focusGraph({nodes, edges}, focus, connectEvidence = true) {
    const available = new Set(nodes.map(node => node.key));
    if (!available.has(focus)) return {nodes: [], edges: []};

    const keys = new Set([focus]);
    const evidence = new Map();
    for (const edge of edges) {
        if (edge.from === focus || edge.to === focus) {
            keys.add(edge.from);
            keys.add(edge.to);
            for (const key of edge.evidence_keys ?? []) {
                if (connectEvidence && available.has(key) && key !== focus) evidence.set(key, [focus, key]);
            }
        } else if (connectEvidence && edge.evidence_keys?.includes(focus)) {
            // A content card may substantiate a relation without being one of its endpoints.
            evidence.set(edge.from, [edge.from, focus]);
            evidence.set(edge.to, [edge.to, focus]);
        }
    }
    for (const key of evidence.keys()) keys.add(key);
    const visible = edges.filter(edge => keys.has(edge.from) && keys.has(edge.to));
    const directlyLinked = new Set(visible.flatMap(edge =>
        edge.from === focus ? [edge.to] : edge.to === focus ? [edge.from] : []));
    for (const [key, [from, to]] of evidence) {
        if (!directlyLinked.has(key)) visible.push({from, to, type: "evidence", relation_type: "evidenced_by"});
    }
    return {nodes: nodes.filter(node => keys.has(node.key)), edges: visible};
}

export const PLAYBACK_SPEEDS = [0.25, 0.5, 1, 2];
export const DEFAULT_PLAYBACK_SPEED = 0.5;
const PLAYBACK_STEP_MS = 360;

export class GraphPlayback {
    constructor(total, speed = DEFAULT_PLAYBACK_SPEED) {
        this.total = total;
        this.batch = Math.max(1, Math.ceil(total / 32));
        this.steps = Math.ceil(total / this.batch);
        this.speed = PLAYBACK_SPEEDS.includes(speed) ? speed : DEFAULT_PLAYBACK_SPEED;
        this.step = 0;
        this.elapsed = 0;
        this.lastTick = null;
    }

    get playing() { return this.lastTick !== null; }
    get count() { return Math.min(this.total, this.step * this.batch); }

    play(now) {
        if (!this.steps || this.playing) return;
        if (this.step === this.steps) this.seek(0);
        this.lastTick = now;
    }

    pause(now) {
        this.tick(now);
        this.lastTick = null;
    }

    seek(step) {
        this.step = Math.max(0, Math.min(this.steps, Math.round(step)));
        this.elapsed = 0;
        this.lastTick = null;
    }

    setSpeed(speed, now) {
        if (!PLAYBACK_SPEEDS.includes(speed)) return;
        this.tick(now);
        this.speed = speed;
    }

    tick(now) {
        if (!this.playing) return;
        if (now < this.lastTick) return;
        this.elapsed += (now - this.lastTick) * this.speed;
        this.lastTick = now;
        const steps = Math.floor(this.elapsed / PLAYBACK_STEP_MS);
        this.elapsed %= PLAYBACK_STEP_MS;
        this.step = Math.min(this.steps, this.step + steps);
        if (this.step === this.steps) this.lastTick = null;
    }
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
            if (peer === node) continue;
            push(peer.x, peer.y, 1 + Math.min(2.5, peer.degree * 0.12));
            const dx = node.x - peer.x;
            const dy = node.y - peer.y;
            const distance = Math.hypot(dx, dy);
            const gap = node.collisionRadius + peer.collisionRadius - distance;
            if (gap > 0 && distance > 0) {
                node.vx += dx / distance * gap * .095 * alpha;
                node.vy += dy / distance * gap * .095 * alpha;
            }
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

        this.params = options.params;

        const golden = Math.PI * (3 - Math.sqrt(5));
        fullGraph.nodes.forEach((node, index) => {
            const prior = options.positions?.get(node.key);
            const angle = index * golden;
            // Start from a tight inner nebula so the opening Bloom animation visibly expands!
            const startDist = 26 * Math.sqrt(index + 1);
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
        this.browseGraph = {nodes: [], edges: []};
        this.focusKey = null;
        this.localPositions = null;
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
        if (this.focusKey || this.isOverview || this.fitOnResize) this.fitView(false);
        this.fitOnResize = false;
        this.wake(0.08);
    }

    wake(minAlpha = 0.25) {
        if (this.alpha < minAlpha) this.alpha = minAlpha;
        this.startLoop();
    }

    reheat() {
        if (this.focusKey) {
            this.setGraph(this.browseGraph, this.focusKey);
            return;
        }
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

    setGraph(filtered, focusKey = null) {
        const previous = this.localPositions?.get(focusKey) ?? this.positions.get(focusKey);
        if (focusKey && !this.focusKey) this.browseView = {...this.view};
        if (!focusKey && this.focusKey && this.browseView) this.view = this.browseView;
        this.browseGraph = filtered;
        this.focusKey = focusKey;
        this.timelapse = null;
        this.localPositions = focusKey ? this.layoutFocus(filtered.nodes, focusKey) : null;
        if (focusKey && previous && this.nodes.includes(previous)) {
            this.view = {...this.view,
                x: this.view.x + previous.x * this.view.scale,
                y: this.view.y + previous.y * this.view.scale};
        }
        this.applyVisibleSubset(filtered.nodes, filtered.edges, 0.65);
        this.fitOnResize = !this.width;
        this.fitWhenSettled = !focusKey && !this.options.reduceMotion;
        this.fitView(true);
        this.notifyPlayback();
    }

    layoutFocus(nodes, focusKey) {
        const peers = nodes.filter(node => node.key !== focusKey);
        const entities = peers.filter(node => node.layer === "entity");
        const content = peers.filter(node => node.layer !== "entity");
        const positions = new Map([[focusKey, {...this.positions.get(focusKey), x: 0, y: 0}]]);
        let ring = 1;
        for (const group of [entities, content]) {
            for (let start = 0; start < group.length; ring++) {
                const remaining = group.length - start;
                const capacity = 8 * ring;
                const count = Math.ceil(remaining / Math.ceil(remaining / capacity));
                for (let slot = 0; slot < count; slot++, start++) {
                    const angle = 2 * Math.PI * (slot / count + (ring - 1) / 16);
                    const key = group[start].key;
                    positions.set(key, {...this.positions.get(key),
                        x: 210 * ring * Math.cos(angle), y: 145 * ring * Math.sin(angle)});
                }
            }
        }
        return positions;
    }

    applyVisibleSubset(rawNodes, rawEdges, heat) {
        const positions = this.localPositions ?? this.positions;
        this.nodes = rawNodes.map(node => positions.get(node.key));
        const visible = new Set(this.nodes.map(node => node.key));
        this.edges = rawEdges.filter(edge => visible.has(edge.from) && visible.has(edge.to)).map((edge, index) => ({
            ...edge, a: positions.get(edge.from), b: positions.get(edge.to), renderAlpha: .65, seed: (index * .19) % 1,
        }));
        this.hover = null;
        this.selected = this.timelapse ? null : positions.get(this.focusKey) ?? null;
        this.updateSelection();
        this.wake(heat);
    }

    initPlayback() {
        this.timelapse ??= new GraphPlayback(this.browseGraph.nodes.length, this.options.speed());
        return this.timelapse;
    }

    togglePlayback(now) {
        const playback = this.initPlayback();
        if (playback.playing) playback.pause(now);
        else playback.play(now);
        this.showPlaybackFrame();
    }

    seekPlayback(step) {
        this.initPlayback().seek(step);
        this.showPlaybackFrame();
    }

    setPlaybackSpeed(speed, now) {
        if (!this.timelapse) return;
        const prior = this.timelapse.step;
        this.timelapse.setSpeed(speed, now);
        if (prior !== this.timelapse.step) this.showPlaybackFrame();
    }

    stopTimelapse() {
        if (!this.timelapse) return;
        this.timelapse = null;
        this.applyVisibleSubset(this.browseGraph.nodes, this.browseGraph.edges, .45);
        this.notifyPlayback();
    }

    showPlaybackFrame() {
        const {nodes, edges} = this.browseGraph;
        this.applyVisibleSubset(nodes.slice(0, this.timelapse.count), edges, .45);
        this.notifyPlayback();
    }

    notifyPlayback() {
        this.options.onPlayback(this.timelapse, this.browseGraph.nodes.length);
    }

    updateSelection() {
        const focus = this.selected;
        const connections = focus ? this.edges.filter(edge => edge.a === focus || edge.b === focus) : [];
        const status = [
            focus?.title,
            this.options.counts(this.nodes.length, this.edges.length),
            focus?.pinned ? this.options.pinnedText : "",
        ].filter(Boolean).join(" · ");
        if (this.statusEl.textContent !== status) this.statusEl.textContent = status;
        this.options.describe?.(focus, connections);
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
        const isolated = this.focusKey !== null;
        const cx = isolated ? 0 : (minX + maxX) / 2;
        const cy = isolated ? 0 : (minY + maxY) / 2;
        const spanX = Math.max(120, 2 * Math.max(maxX - cx, cx - minX) + (isolated ? 140 : 90));
        const spanY = Math.max(120, 2 * Math.max(maxY - cy, cy - minY) + (isolated ? 100 : 90));
        const scale = Math.max(0.12, Math.min(1.65, (this.width * 0.82) / spanX, (this.height * 0.84) / spanY));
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
        this.fitWhenSettled = false;
        const scale = Math.max(0.12, Math.min(5, this.view.scale * factor));
        this.destination = {
            scale,
            x: this.view.x * (scale / this.view.scale),
            y: this.view.y * (scale / this.view.scale),
        };
        this.startLoop();
    }

    stepPhysics(now) {
        if (this.timelapse?.playing) {
            const prior = this.timelapse.step;
            this.timelapse.tick(now);
            if (prior !== this.timelapse.step) this.showPlaybackFrame();
        }

        // 2. Smooth alpha towards alphaTarget (stays warm during dragging!)
        this.alpha += (this.alphaTarget - this.alpha) * 0.032;
        const activePhysics = !this.options.reduceMotion && !this.focusKey && this.alpha > 0.004 && this.nodes.length > 0;

        if (activePhysics && !this.options.reduceMotion) {
            let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
            for (const node of this.nodes) {
                node.collisionRadius = baseRadius(node, this.params.nodeScale) + 12;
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

        if (this.fitWhenSettled && !this.focusKey && !this.timelapse && this.alpha < 0.075) {
            this.fitWhenSettled = false;
            this.fitView(true);
        }

        // Smooth visual interpolation (Spotlight opacity, hover pop scale, camera fly-to)
        let visualAnimating = false;
        const active = this.hover ?? this.selected;

        for (const node of this.nodes) {
            const targetAlpha = 0.96;
            const targetScale = node === this.hover ? 1.25 : node === this.selected ? 1.2 : 1;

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
            const incident = active && (edge.a === active || edge.b === active);
            const targetAlpha = incident ? 0.88 : this.focusKey && edge.edge_layer === "concept" ? 0.7 : 0.42;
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
        const hasPulses = !this.options.reduceMotion && (Boolean(active) || this.edges.some(e => e.type === "supersedes" || e.type === "conflict"));
        return activePhysics || visualAnimating || Boolean(this.timelapse?.playing) || hasPulses;
    }

    startLoop() {
        if (this.frame || this.destroyed) return;
        const tick = now => {
            this.frame = 0;
            if (this.destroyed) return;
            if (this.width && this.nodes) {
                const keepAlive = this.stepPhysics(now);
                this.draw(now);
                if (keepAlive) this.startLoop();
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
            if ((edge.relation_type || directFocus) && type !== "conflict") {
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
        const measure = value => ctx.measureText(value).width;
        const labelCandidates = [];
        const labelOffsets = new Map();
        for (const edge of this.edges) {
            if (!this.focusKey || !edge.relation_type) continue;
            const label = edge.relation_type;
            const direct = edge.a === this.selected || edge.b === this.selected;
            const hovered = edge.a === this.hover || edge.b === this.hover;
            const pair = JSON.stringify([edge.a.key, edge.b.key].sort());
            const index = labelOffsets.get(pair) ?? 0;
            labelOffsets.set(pair, index + 1);
            const offset = (index % 2 ? -1 : 1) * Math.ceil(index / 2) * 20;
            const start = edge.b === this.selected ? edge.b : edge.a;
            const end = start === edge.a ? edge.b : edge.a;
            const along = direct && label === "evidenced_by" ? 0.72 : 0.5;
            labelCandidates.push({
                lines: [label], anchored: true, r: 0, w: measure(label) + 10, h: 20,
                x: width / 2 + x + (start.x + (end.x - start.x) * along) * scale,
                y: height / 2 + y + (start.y + (end.y - start.y) * along) * scale + offset,
                priority: hovered ? 900 : label !== "evidenced_by" ? 800 : direct ? 600 : 500,
            });
        }
        const reserved = [];
        for (const node of this.nodes) {
            const screenX = width / 2 + x + node.x * scale;
            const screenY = height / 2 + y + node.y * scale;
            const radius = baseRadius(node, sizeScale) * (node.renderScale ?? 1) * scale;
            reserved.push({x: screenX - radius, y: screenY - radius, w: 2 * radius, h: 2 * radius});
            const isHero = node === this.hover || node === this.selected;
            const forced = isHero || Boolean(this.focusKey);
            if (!forced && this.isOverview && width < 500 && node.layer !== "entity" && node.color_group !== "hub") continue;
            if (!forced && !this.isOverview && scale < 0.68
                && !(node.layer === "entity" && node.evidence_count >= 3)) continue;
            const title = String(node.title || node.id || "");
            const chars = Array.from(title);
            const label = forced || chars.length <= 45 ? title : chars.slice(0, 44).join("") + "…";
            const labelWidth = width < 500 ? 148 : forced ? 242 : 230;
            const lines = wrapTitle(label, Math.max(40, Math.min(width - 12, labelWidth)), measure);
            if (!lines.length) continue;
            const importance = node.layer === "entity" ? 1000 + (node.evidence_count ?? 0)
                : node.layer === "memory" ? 1000 : 0;
            labelCandidates.push({
                node, lines, forced, x: screenX, y: screenY, r: radius,
                w: Math.max(...lines.map(measure)) + 10, h: lines.length * 16 + 6,
                priority: (isHero ? 3000 : forced ? 2000 : importance) + (node.degree || 0),
            });
        }
        const labels = graphLabels(labelCandidates, width, height, reserved);
        this.hitLabels = labels.filter(label => label.node).reverse();
        for (const label of labels) {
            ctx.globalAlpha = label.forced ? 1 : 0.94;
            ctx.fillStyle = surface;
            ctx.fillRect(label.x, label.y, label.w, label.h);
            ctx.fillStyle = ink;
            label.lines.forEach((line, index) =>
                ctx.fillText(line, label.x + 5, label.y + 11 + index * 16));
        }
        ctx.globalAlpha = 1;
    }

    togglePin(node = this.selected) {
        if (!node) return;
        node.pinned = !node.pinned;
        if (this.localPositions) {
            const original = this.positions.get(node.key);
            original.pinned = node.pinned;
            original.fx = node.pinned ? original.x : null;
            original.fy = node.pinned ? original.y : null;
        }
        if (node.pinned) {
            node.fx = node.x;
            node.fy = node.y;
        } else {
            node.fx = null;
            node.fy = null;
            this.wake(0.42);
        }
        this.updateSelection();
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
            if (best) return best;
            const sx = pos.x + this.width / 2;
            const sy = pos.y + this.height / 2;
            return this.hitLabels?.find(label => this.nodes.includes(label.node) && sx >= label.x && sy >= label.y
                && sx <= label.x + label.w && sy <= label.y + label.h)?.node ?? null;
        };

        on("wheel", event => {
            event.preventDefault();
            this.destination = null;
            this.fitWhenSettled = false;
            const cursor = point(event);
            const target = world(cursor);
            const scale = Math.max(0.12, Math.min(5, this.view.scale * Math.exp(-event.deltaY * 0.0016)));
            this.view = {scale, x: cursor.x - target.x * scale, y: cursor.y - target.y * scale};
            this.startLoop();
        }, {passive: false});

        on("pointerdown", event => {
            if (event.button !== 0 || this.drag) return;
            this.destination = null;
            this.fitWhenSettled = false;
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
                    this.startLoop();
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
                if (event?.shiftKey && !wasPinned) {
                    this.togglePin(node);
                } else if (!wasPinned) {
                    node.pinned = false;
                    node.fx = null;
                    node.fy = null;
                    this.wake(0.38);
                }
                if (!moved) {
                    if (event) this.options.inspect(node);
                }
                this.updateSelection();
            } else if (event && !moved) {
                this.options.clearFocus?.();
            }
        };

        on("pointerup", finishDrag);
        on("pointercancel", () => finishDrag());
        on("lostpointercapture", () => finishDrag());
        on("pointerleave", () => {
            if (!this.drag) {
                this.hover = null;
                this.startLoop();
            }
        });
        on("contextmenu", event => {
            const node = hit(point(event));
            if (node) {
                event.preventDefault();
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
    const tGraph = ui.t ?? (zh => zh);
    const graph = data.graph;
    const byKey = new Map(graph.nodes.map(node => [node.key, node]));
    for (const [key, node] of Object.entries(data.lineage.nodes)) {
        if (!byKey.has(key)) byKey.set(key, {...node, key});
    }

    const shell = el("div", "", "graph-shell");
    const topbar = el("div", "", "graph-topbar graph-control-row");
    const modeSwitch = el("div", "", "segmented");
    modeSwitch.setAttribute("role", "group");
    modeSwitch.setAttribute("aria-label", tGraph("图谱视图", "Graph view"));
    const forceBtn = button(tGraph("关系图", "Relation graph"), () => changeMode("network"));
    const lineageBtn = button(tGraph("演进树", "Lineage tree"), () => changeMode("lineage"));
    modeSwitch.append(forceBtn, lineageBtn);

    const project = select(
        [...new Set(graph.nodes.map(n => n.project).filter(Boolean))].sort(),
        state.project ?? "",
        tGraph("全部项目", "All projects"),
    );
    project.setAttribute("aria-label", tGraph("项目", "Project"));
    const levels = select(
        [...new Set(graph.nodes.map(n => n.sensitivity).filter(Boolean))]
            .map(key => [key, ui.labelFor?.("sensitivity", key) ?? key]),
        state.sensitivity ?? "",
        tGraph("全部敏感度", "All sensitivities"),
    );
    levels.setAttribute("aria-label", tGraph("敏感度", "Sensitivity"));
    const hop = select([1, 2, 3].map(n => [String(n), tGraph(`${n} 跳`, `${n} hops`)]), String(state.hops ?? 2));
    hop.setAttribute("aria-label", tGraph("追溯深度", "Lineage depth"));
    const layer = select([
        ["all", tGraph("全部图层", "All layers")],
        ["semantic", tGraph("语义层", "Semantic layer")],
        ["memory", tGraph("正式记忆", "Canonical memory")],
    ], state.layer ?? "all");
    layer.setAttribute("aria-label", tGraph("图谱图层", "Graph layer"));
    const entities = select([], "", tGraph("选择实体", "Choose entity"));
    entities.setAttribute("aria-label", tGraph("选择实体", "Choose entity"));
    const display = el("div", "", "segmented");
    display.setAttribute("role", "group");
    display.setAttribute("aria-label", tGraph("节点范围", "Node scope"));
    const overviewBtn = button(tGraph("概览", "Overview"), () => changeScope(false));
    const fullBtn = button(tGraph("全量节点", "All nodes"), () => changeScope(true));
    display.append(overviewBtn, fullBtn);

    const search = input("search", state.search ?? "");
    search.className = "graph-search";
    search.setAttribute("aria-label", tGraph("搜索节点", "Search nodes"));
    search.placeholder = tGraph("搜索节点标题或路径…", "Find node title or path…");
    const hitsBox = el("div", "", "graph-search-hits");
    hitsBox.setAttribute("aria-live", "polite");
    const exitFocus = button(tGraph("退出聚焦", "Exit focus"), () => {
        clearFocus();
        canvasGraph?.canvas.focus({preventScroll: true});
    }, "primary");
    exitFocus.hidden = true;
    topbar.append(modeSwitch, display, layer, project, levels, entities, hop, search, exitFocus);

    const body = el("div");
    shell.append(topbar, hitsBox, body);
    parent.append(shell);

    let canvasGraph = null;
    let focus = state.focus;
    let lineageFocus = focus;
    let full = state.full ?? false;
    let mode = state.mode ?? "network";
    let hops = state.hops ?? 2;
    const selected = state.filters ??= {
        colors: new Set(Object.keys(graph.color_legend)),
        types: new Set(Object.keys(EDGE_NAMES)),
    };
    const physicsParams = state.params ??= {
        repulsion: 2900,
        linkDistance: 115,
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

    function graphSelection(includeContext = false) {
        return filterGraph(graph, {...selected, project: project.value, sensitivity: levels.value,
            layer: layer.value, includeContext});
    }

    function updateEntityPicker(view) {
        entities.hidden = layer.value !== "semantic" || mode !== "network";
        if (entities.hidden) return;
        const options = view.nodes.filter(node => node.layer === "entity").sort((a, b) =>
            a.title.localeCompare(b.title, "zh-CN"));
        entities.replaceChildren(new Option(tGraph("选择实体", "Choose entity"), ""),
            ...options.map(node => new Option(node.title, node.key)));
        entities.value = options.some(node => node.key === focus) ? focus : "";
    }

    function setFocus(key, trigger) {
        if (!byKey.has(key)) return;
        if (mode === "lineage") {
            lineageFocus = focus = state.focus = key;
            drawLineage();
            return;
        }
        focus = state.focus = key;
        hitsBox.replaceChildren();
        renderNetwork();
        if (trigger?.matches(".graph-search-hits button, .graph-node-card button")) {
            canvasGraph?.canvas.focus({preventScroll: true});
        }
    }

    function clearFocus() {
        if (!focus) return;
        focus = state.focus = null;
        renderNetwork();
    }

    function changeScope(next) {
        full = state.full = next;
        focus = state.focus = null;
        renderNetwork();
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
        if (!visible.has(lineageFocus)) lineageFocus = edges[0]?.to ?? view.nodes[0]?.key;
        if (!lineageFocus) return empty(body, t("当前筛选下没有可见节点。", "No visible nodes under current filters."));

        const panel = el("section", "", "section stack");
        const head = el("div", "", "page-heading");
        head.append(el("h2", byKey.get(lineageFocus).title), button(t("打开节点检查器", "Open Inspector"), () => inspect(byKey.get(lineageFocus)), "primary"));
        const picker = select(view.nodes.map(n => [n.key, n.title]), lineageFocus);
        picker.addEventListener("change", () => setFocus(picker.value));
        panel.append(head, field(t("中心节点", "Center node"), picker));

        const columns = el("div", "", "grid");
        for (const [dir, label] of [
            ["in", t("上游证据与历史前代", "Upstream sources & predecessors")],
            ["out", t("下游引用与演进后代", "Downstream references & successors")],
        ]) {
            const col = el("div", "", "card");
            col.append(el("h3", label));
            const branches = lineageBranches(edges, lineageFocus, hops, dir);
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

    function updateSearchHits() {
        hitsBox.replaceChildren();
        const q = search.value.trim().toLocaleLowerCase();
        state.search = search.value;
        if (!q || mode !== "network") return [];
        const title = node => String(node.title ?? "").toLocaleLowerCase();
        const matches = graphSelection(true).nodes
            .filter(n => [n.title, n.id, n.path].some(v => String(v ?? "").toLocaleLowerCase().includes(q)))
            .sort((a, b) => Number(title(b) === q) - Number(title(a) === q)
                || Number(b.layer === "entity") - Number(a.layer === "entity")).slice(0, 8);
        for (const n of matches) hitsBox.append(button(n.title, event => setFocus(n.key, event.currentTarget)));
        if (!matches.length) empty(hitsBox, tGraph("没有匹配的节点。", "No matching nodes."));
        return matches;
    }

    function renderNetwork() {
        if (!canvasGraph) return;
        const scoped = graphSelection();
        const isolated = focus ? focusGraph(graphSelection(true), focus, selected.types.has("evidence")) : null;
        if (focus && !isolated.nodes.length) focus = state.focus = null;
        exitFocus.hidden = !focus;
        overviewBtn.setAttribute("aria-pressed", String(!full));
        fullBtn.setAttribute("aria-pressed", String(full));
        updateEntityPicker(scoped);
        canvasGraph.isOverview = !focus && !full;
        canvasGraph.filteredTotal = scoped.nodes.length;
        canvasGraph.setGraph(focus ? isolated : full ? scoped : overviewGraph(scoped), focus ?? null);
    }

    function refresh() {
        updateSearchHits();
        if (mode === "network") renderNetwork();
        else drawLineage();
    }

    function changeMode(next) {
        if (next === "lineage" && mode === "network") lineageFocus = focus ?? lineageFocus;
        mode = state.mode = next;
        if (mode === "lineage" && layer.value === "semantic") layer.value = state.layer = "memory";
        canvasGraph?.destroy();
        canvasGraph = null;
        body.replaceChildren();
        forceBtn.setAttribute("aria-pressed", String(mode === "network"));
        lineageBtn.setAttribute("aria-pressed", String(mode === "lineage"));
        const network = mode === "network";
        display.hidden = search.hidden = !network;
        hop.hidden = network;
        if (!network) {
            entities.hidden = exitFocus.hidden = true;
            updateSearchHits();
            drawLineage();
            return;
        }

        const stage = el("div", "", "graph-stage");
        const canvas = el("canvas");
        canvas.tabIndex = 0;
        canvas.setAttribute("aria-label", tGraph("知识关系图。可搜索节点，按 Esc 退出聚焦。",
            "Knowledge graph. Search for nodes, or press Escape to exit focus."));
        stage.append(canvas);

        const dock = el("details", "", "graph-settings");
        dock.open = state.settingsOpen ?? false;
        dock.addEventListener("toggle", () => { state.settingsOpen = dock.open; });
        dock.append(el("summary", tGraph("图谱设置", "Graph settings")));
        const dockBody = el("div", "", "graph-settings-body");

        const slidersBox = el("div", "", "stack");
        slidersBox.append(
            makeSlider("节点斥力", "Repulsion", 400, 5400, 50, physicsParams.repulsion, val => {
                physicsParams.repulsion = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("连线距离", "Link distance", 35, 200, 5, physicsParams.linkDistance, val => {
                physicsParams.linkDistance = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("节点大小", "Node size", 0.6, 1.8, 0.1, physicsParams.nodeScale, val => {
                physicsParams.nodeScale = val;
                canvasGraph?.wake(0.15);
            }),
        );

        dockBody.append(
            makeChips(Object.keys(graph.color_legend), selected.colors, COLOR_NAMES, graph.color_legend),
            makeChips(Object.keys(EDGE_NAMES), selected.types, EDGE_NAMES, EDGE_COLORS),
            slidersBox,
        );
        dock.append(dockBody);

        const status = el("span", "", "graph-status");
        status.setAttribute("role", "status");
        const actions = el("div", "", "graph-control-row graph-actions");
        actions.setAttribute("role", "group");
        actions.setAttribute("aria-label", tGraph("画布操作", "Canvas controls"));
        actions.append(
            button(tGraph("重新布局", "Relayout"), () => canvasGraph?.reheat()),
            button(tGraph("放大", "Zoom in"), () => canvasGraph?.zoomBy(1.28)),
            button(tGraph("缩小", "Zoom out"), () => canvasGraph?.zoomBy(0.78)),
            button(tGraph("适应画布", "Fit canvas"), () => canvasGraph?.fitView(true)),
            button(tGraph("切换固定", "Toggle pin"), () => canvasGraph?.togglePin()),
            status,
        );

        const playback = el("div", "", "graph-control-row graph-playback");
        playback.setAttribute("role", "group");
        playback.setAttribute("aria-label", tGraph("演化回放", "Evolution playback"));
        const play = button(tGraph("播放", "Play"), () => canvasGraph?.togglePlayback(performance.now()));
        const speed = select(PLAYBACK_SPEEDS.map(value => [String(value), `${value}×`]),
            String(state.speed ?? DEFAULT_PLAYBACK_SPEED));
        speed.setAttribute("aria-label", tGraph("速度", "Speed"));
        speed.addEventListener("change", () => {
            state.speed = Number(speed.value);
            canvasGraph?.setPlaybackSpeed(state.speed, performance.now());
        });
        const range = input("range", "0");
        range.min = "0";
        range.step = "1";
        range.setAttribute("aria-label", tGraph("回放进度", "Playback progress"));
        range.addEventListener("input", () => canvasGraph?.seekPlayback(Number(range.value)));
        const progress = el("span", "", "graph-playback-count");
        progress.setAttribute("aria-hidden", "true");
        const rewind = button(tGraph("返回当前图", "Return to current graph"), () => {
            canvasGraph?.stopTimelapse();
            play.focus();
        });
        playback.append(el("strong", tGraph("演化回放", "Evolution playback")), play,
            field(tGraph("速度", "Speed"), speed), range, progress, rewind);

        function updatePlayback(clock, total) {
            const active = clock ?? new GraphPlayback(total);
            range.max = String(active.steps);
            range.value = String(clock?.step ?? active.steps);
            const count = clock?.count ?? total;
            progress.textContent = `${count} / ${total}`;
            range.setAttribute("aria-valuetext", tGraph(`${count} / ${total} 个节点`, `${count} / ${total} nodes`));
            play.disabled = range.disabled = !total;
            rewind.disabled = !clock;
            play.textContent = clock?.playing ? tGraph("暂停", "Pause") : tGraph("播放", "Play");
            // Avoid announcing every animation frame through the graph's live status.
            status.setAttribute("aria-live", clock?.playing ? "off" : "polite");
        }

        const card = el("aside", "", "graph-node-card");
        card.setAttribute("aria-label", "当前节点");
        card.hidden = true;
        let describedNode;
        let describedEdges = [];
        let describedPinned;
        function describe(node, connections) {
            if (node === describedNode && connections.every((edge, index) => edge === describedEdges[index])
                && connections.length === describedEdges.length && node?.pinned === describedPinned) return;
            describedNode = node;
            describedEdges = connections;
            describedPinned = node?.pinned;
            card.hidden = !node;
            card.replaceChildren();
            if (!node) return;
            const category = {capture: "采集项", episode: "情景事件", evidence: "来源证据",
                entity: "语义实体", memory: "正式记忆"};
            const heading = el("div", "", "graph-control-row");
            heading.append(el("strong", node.title));
            if (node.layer !== "entity") heading.append(button(tGraph("查看内容", "Inspect content"),
                event => inspect(byKey.get(node.key), event.currentTarget)));
            card.append(heading, el("div", [
                category[node.layer], node.entity_type ?? ui.labelFor?.("type", node.type) ?? node.type,
                node.layer === "entity" ? `${node.evidence_count ?? 0} 张证据卡片` : (node.raw_id ?? node.id),
            ].filter(Boolean).join(" · "), "muted"));
            const list = el("ul");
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
                list.append(item);
            }
            if (connections.length) card.append(list);
        }
        const workspace = el("div", "", "graph-workspace");
        workspace.append(playback, stage, actions, card, dock);
        body.append(workspace);

        canvasGraph = new ObsidianPhysicsGraph(canvas, graph, status, {
            positions: state.positions,
            savedView: state.savedView,
            params: physicsParams,
            speed: () => state.speed ?? DEFAULT_PLAYBACK_SPEED,
            onPlayback: updatePlayback,
            pinnedText: t("已固定", "Pinned"),
            reduceMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
            counts: (n, e) => {
                const total = canvasGraph?.filteredTotal ?? n;
                return canvasGraph?.isOverview && n < total && !canvasGraph?.timelapse
                    ? tGraph(`${n} / ${total} 个节点 · ${e} 条关系`, `${n} / ${total} nodes · ${e} edges`)
                    : tGraph(`${n} 个节点 · ${e} 条关系`, `${n} nodes · ${e} edges`);
            },
            inspect: node => setFocus(node.key, canvas),
            clearFocus,
            describe,
            onViewChange: v => { state.savedView = {...v}; },
        });
        state.positions = canvasGraph.positions;
        refresh();
    }

    search.addEventListener("input", updateSearchHits);
    search.addEventListener("keydown", event => {
        if (event.key !== "Enter" || event.isComposing) return;
        event.preventDefault();
        const match = updateSearchHits()[0];
        if (match) setFocus(match.key);
    });
    shell.addEventListener("keydown", event => {
        if (event.key !== "Escape" || !focus || mode !== "network" || event.isComposing) return;
        event.preventDefault();
        if (event.target === exitFocus || event.target.closest(".graph-node-card")) {
            canvasGraph?.canvas.focus({preventScroll: true});
        }
        clearFocus();
    });
    entities.addEventListener("change", () => entities.value ? setFocus(entities.value) : clearFocus());
    layer.addEventListener("change", () => {
        state.layer = layer.value;
        if (layer.value === "semantic" && mode !== "network") changeMode("network");
        else refresh();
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
        if (mode === "lineage") drawLineage();
    });

    changeMode(mode);
    const themeObserver = new MutationObserver(() => canvasGraph?.wake(0.05));
    themeObserver.observe(document.documentElement, {attributeFilter: ["data-theme"]});
    return () => {
        canvasGraph?.destroy();
        themeObserver.disconnect();
    };
}
