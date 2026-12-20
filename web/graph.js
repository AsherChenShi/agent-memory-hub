import {
    blend, bloomProgress, clamp, expandedGraph, fitDistance, graphEdgeWidth, graphNodeRadius, identity,
    interpolateRotation, mix, NODE_RADIUS_FACTOR,
    observatoryStars, orbit, photonPosition, project, rotate, seedPosition, sphere, starProjection, stepForces,
    subtract, unrotate, zoomCamera,
} from "./graph-space.js";

const EDGE_NAMES = {
    semantic: "语义关系",
    evidence: "证据溯源",
    supersedes: "版本演进",
    wikilink: "双链引用",
    conflict: "现行冲突",
};
const COLOR_NAMES = {
    entity: "语义实体",
    core: "核心记忆",
    project: "项目与决策",
    inbox: "待审与来源",
    restricted: "高敏受控",
    history: "历史版本",
    hub: "主题枢纽",
};

const SPECTRUM_KEYS = [...Object.keys(COLOR_NAMES), "capture", "episode", "evidence"];
const swatches = (keys, group) => Object.fromEntries(keys.map(key => [key, `var(--graph-${group}-${key})`]));
const NODE_SWATCHES = swatches(SPECTRUM_KEYS, "node");
const EDGE_SWATCHES = swatches(Object.keys(EDGE_NAMES), "edge");
const spectrumKey = ({layer, color_group: group}) => {
    if (["hub", "project", "restricted", "history"].includes(group)) return group;
    if (SPECTRUM_KEYS.includes(layer)) return layer;
    return SPECTRUM_KEYS.includes(group) ? group : "core";
};

function readGraphPaint(canvas) {
    const css = getComputedStyle(canvas);
    const read = name => css.getPropertyValue(`--${name}`).trim();
    const channels = hex => [1, 3, 5].map(index => Number.parseInt(hex.slice(index, index + 2), 16));
    const surface = channels(read("surface"));
    const tone = (hex, amount) => {
        const rgb = channels(hex).map((value, index) => Math.round(mix(value, surface[index], amount)));
        return `rgb(${rgb.join(",")})`;
    };
    const nodes = Object.fromEntries(SPECTRUM_KEYS.map(key => {
        const solid = read("graph-node-" + key);
        return [key, {solid, distant: tone(solid, 0.21), muted: tone(solid, 0.62)}];
    }));
    return {
        nodes,
        edges: Object.fromEntries(Object.keys(EDGE_NAMES).map(key => [key, read("graph-edge-" + key)])),
        stars: ["near", "middle", "far"].map(key => read("graph-dust-" + key)),
        surface: read("surface"), ink: read("ink"), accent: read("accent"), accentSoft: read("accent-soft"),
        reticle: read("graph-reticle"), photon: read("graph-photon"), satellite: read("graph-satellite"),
    };
}

const edgeName = edge => edge.relation_type ?? EDGE_NAMES[edge.type] ?? edge.type;
const isStellar = node => node.color_group === "hub" || node.color_group === "project"
    || (node.layer === "entity" && node.degree >= 3);
const sky = observatoryStars();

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

function lineageAdjacency(edges, direction) {
    const adjacent = new Map();
    const endpoint = direction === "out" ? "from" : "to";
    const target = endpoint === "from" ? "to" : "from";
    for (const edge of edges) {
        const key = edge[endpoint];
        if (!adjacent.has(key)) adjacent.set(key, []);
        adjacent.get(key).push({key: edge[target], edge});
    }
    return adjacent;
}

function traceLineage(adjacent, focus, limit) {
    const seen = new Set([focus]);
    const root = {key: focus, children: [], depth: 0};
    const queue = [root];
    for (const branch of queue) {
        if (branch.depth >= limit) continue;
        for (const {key, edge} of adjacent.get(branch.key) ?? []) {
            if (seen.has(key)) continue;
            seen.add(key);
            const child = {key, edge, depth: branch.depth + 1, children: []};
            branch.children.push(child);
            queue.push(child);
        }
    }
    return {children: root.children, seen, depth: queue.at(-1).depth};
}

export function lineageBranches(edges, focus, limit, direction) {
    return traceLineage(lineageAdjacency(edges, direction), focus, limit).children;
}

export function lineageExamples({nodes, edges}, maxExamples = 3) {
    const incoming = lineageAdjacency(edges, "in");
    const outgoing = lineageAdjacency(edges, "out");
    const linked = nodes.filter(node => incoming.has(node.key) || outgoing.has(node.key));
    const memories = linked.filter(node => node.layer === "memory");
    const candidates = (memories.length ? memories : linked).map(node => {
        const upstream = traceLineage(incoming, node.key, Infinity);
        const downstream = traceLineage(outgoing, node.key, Infinity);
        const keys = new Set([...upstream.seen, ...downstream.seen]);
        return {node, count: keys.size, depth: Math.max(upstream.depth, downstream.depth),
            signature: JSON.stringify([...keys].sort())};
    }).sort((a, b) => b.count - a.count || b.depth - a.depth
        || a.node.title.localeCompare(b.node.title, "zh-CN") || a.node.key.localeCompare(b.node.key));
    const seen = new Set();
    return candidates.filter(({signature}) => {
        if (seen.has(signature)) return false;
        seen.add(signature);
        return true;
    }).slice(0, maxExamples).map(({node, count, depth}) => ({node, count, depth}));
}

const LINEAGE_ACTIONS = {
    slice: "采集拆解", refine: "提炼提案", archive: "批准归档", supersede: "版本替代",
    derive: "派生记忆", evidence: "提供证据", cite: "引用参考", target: "指向目标页",
};
const LINEAGE_STAGES = [
    ["source", "原始采集源", "拆解"],
    ["proposal", "待审 / 候选提案", "审批入库"],
    ["memory", "正式记忆", "修订替代"],
    ["successor", "新版记忆"],
];
const LINEAGE_ROLES = {
    source: ["source", "原始采集源"], evidence: ["source", "来源证据"], episode: ["source", "情景记录"],
    capture: ["proposal", "待审材料"], proposal: ["proposal", "候选提案"],
    memory: ["memory", "正式记忆"], successor: ["successor", "新版记忆"],
};

const VERSION_RELATIONS = new Set(["supersede", "derive"]);
const CROSS_REFERENCES = new Set(["cite", "target"]);

export function lineageOverview(lineage, view, {mode = "history", focus} = {}) {
    const nodes = view.nodes.filter(node => node.layer !== "entity");
    const visible = new Set(nodes.map(node => node.key));
    const withinScope = edge => visible.has(edge.from) && visible.has(edge.to);
    const scoped = lineage.edges.filter(withinScope);
    const edges = scoped.filter(edge => mode === "versions" ? VERSION_RELATIONS.has(edge.kind)
        : mode === "all" || !CROSS_REFERENCES.has(edge.kind));
    if (mode === "all") {
        const known = new Set(scoped.filter(edge => ["evidence", "slice"].includes(edge.kind))
            .map(edge => JSON.stringify([edge.from, edge.to])));
        for (const edge of view.edges) {
            const key = JSON.stringify([edge.to, edge.from]);
            if (edge.type === "evidence" && withinScope(edge) && !known.has(key)) {
                edges.push({from: edge.to, to: edge.from, kind: "evidence", label: "提供依据"});
                known.add(key);
            }
        }
    }

    const scores = new Map();
    for (const edge of edges) {
        const weight = VERSION_RELATIONS.has(edge.kind) ? 8 : edge.kind === "archive" ? 4 : 1;
        scores.set(edge.from, (scores.get(edge.from) ?? 0) + weight);
        scores.set(edge.to, (scores.get(edge.to) ?? 0) + weight);
    }
    const linked = nodes.filter(node => scores.has(node.key)).sort((a, b) =>
        scores.get(b.key) - scores.get(a.key)
        || Number(b.layer === "memory") - Number(a.layer === "memory")
        || a.title.localeCompare(b.title, "zh-CN"));
    const counts = Object.fromEntries(["supersede", "derive", "archive", "refine", "slice", "evidence", "cite", "target"]
        .map(kind => [kind, 0]));
    for (const edge of lineage.edges) counts[edge.kind] = (counts[edge.kind] ?? 0) + 1;
    const selected = visible.has(focus) ? focus : linked[0]?.key ?? nodes[0]?.key;
    const touchesFocus = edge => edge.from === selected || edge.to === selected;
    return {nodes, edges, linked, scores, counts, focus: selected,
        hasHidden: lineage.edges.some(edge => touchesFocus(edge) && !withinScope(edge)),
        hasOutsideMode: scoped.some(touchesFocus) && !scores.has(selected)};
}

const position = node => [node.x, node.y, node.z];
const defaultRotation = orbit(identity, 24, -26, 720);
const BLOOM_MS = 510;
const FLY_MS = 420;

class SpatialGraph {
    constructor(canvas, fullGraph, status, options) {
        this.canvas = canvas;
        this.ctx = canvas.getContext("2d");
        this.status = status;
        this.options = options;
        this.params = options.params;
        this.positions = new Map(fullGraph.nodes.map((node, index) => {
            const seed = seedPosition(node, index, fullGraph.nodes.length);
            const prior = options.positions?.get(node.key);
            const [x, y, z] = prior && Number.isFinite(prior.z) ? position(prior) : seed;
            return [node.key, {...node, seed, x, y, z, vx: 0, vy: 0, vz: 0, pinned: prior?.pinned ?? false}];
        }));
        this.scene = new Map();
        this.edges = [];
        this.nodes = [];
        this.browseGraph = {nodes: [], edges: [], owners: new Map()};
        this.camera = options.savedView?.rotation ? options.savedView
            : {center: [0, 0, 0], distance: 350, rotation: defaultRotation};
        this.events = new AbortController();
        this.pointers = new Map();
        this.titleCache = new Map();
        this.observer = new ResizeObserver(() => this.resize());
        this.observer.observe(canvas);
        this.bind();
    }

    resize() {
        const {width, height} = this.canvas.getBoundingClientRect();
        if (!width || !height) return;
        const oldFocal = this.focal;
        this.width = width;
        this.height = height;
        this.focal = Math.min(width, height) * 1.12;
        this.dpr = Math.min(2, window.devicePixelRatio || 1);
        this.canvas.width = Math.round(width * this.dpr);
        this.canvas.height = Math.round(height * this.dpr);
        this.cardObstacle = this.options.labelObstacle();
        if (this.pendingFocus && this.selected) {
            this.pendingFocus = false;
            this.flyToSelection(this.selected, false);
        } else if (!oldFocal || this.autoFit) {
            this.fitView(false);
        } else {
            this.cancelCamera();
            this.camera = {...this.camera, distance: this.camera.distance * this.focal / oldFocal};
        }
        this.startLoop();
    }

    wake(heat = 0) {
        this.heat = Math.max(this.heat ?? 0, heat);
        this.startLoop();
    }

    reheat() {
        this.nodes.forEach((node, index) => {
            const [x, y, z] = sphere(index, this.nodes.length);
            node.vx = x * 5;
            node.vy = y * 5;
            node.vz = z * 5;
        });
        this.wake(1);
    }

    setGraph(filtered, focusKey, {reframe = false} = {}) {
        const previous = this.selected;
        this.browseGraph = filtered;
        this.focusKey = focusKey;
        this.timelapse = null;
        this.selected = this.positions.get(focusKey);
        const arrivals = this.selected && filtered.nodes.some(node => filtered.owners.get(node.key) === focusKey
            && (!this.scene.has(node.key) || this.scene.get(node.key).leaving));
        const departures = this.selected && this.nodes.some(node => this.browseOwners?.get(node.key) === focusKey
            && !filtered.owners.has(node.key));
        if (this.selected && (arrivals || departures)) {
            this.ripple = {key: focusKey, since: performance.now(), closing: !arrivals};
        }
        this.browseOwners = filtered.owners;
        this.applyVisibleSubset(filtered.nodes, filtered.edges, filtered.owners);
        if (this.selected && this.selected !== previous) {
            if (!previous) this.browseCamera = this.camera;
            this.flyToSelection(this.selected);
        } else if (!this.selected && previous && !reframe && this.browseCamera) {
            this.fly(this.browseCamera);
        } else if (reframe) {
            this.fitView(true);
        }
        this.pendingFocus = Boolean(this.selected && !this.width);
        this.notifyPlayback();
    }

    applyVisibleSubset(rawNodes, rawEdges, owners = new Map()) {
        const now = performance.now();
        const nodes = rawNodes.map(node => this.positions.get(node.key));
        const keys = new Set(nodes.map(node => node.key));
        const newcomers = new Map();
        const familySizes = new Map();
        for (const [key, owner] of owners) {
            if (keys.has(key) && keys.has(owner) && !this.scene.has(key)) {
                familySizes.set(owner, (familySizes.get(owner) ?? 0) + 1);
            }
        }
        for (const node of nodes) {
            const owner = owners.get(node.key);
            const entry = this.scene.get(node.key);
            if (entry && !entry.leaving) {
                entry.owner = owner;
                continue;
            }
            const parent = keys.has(owner) ? this.positions.get(owner) : null;
            const start = entry?.point ?? (parent ? position(parent) : position(node));
            if (!entry && parent && !node.pinned) {
                const direction = sphere(newcomers.get(owner) ?? 0, familySizes.get(owner));
                newcomers.set(owner, (newcomers.get(owner) ?? 0) + 1);
                [node.x, node.y, node.z] = start.map((value, i) => value + direction[i] * 16);
                [node.vx, node.vy, node.vz] = direction.map(value => value * 19);
            }
            this.scene.set(node.key, {node, owner, start, point: start, alpha: entry?.alpha ?? 0,
                startAlpha: entry?.alpha ?? 0, since: now});
        }
        for (const [key, entry] of this.scene) {
            if (keys.has(key) || entry.leaving) continue;
            let owner = entry.owner;
            while (owner && !keys.has(owner)) owner = this.scene.get(owner)?.owner;
            Object.assign(entry, {owner, start: entry.point, startAlpha: entry.alpha, since: now, leaving: true});
        }

        const prior = new Map(this.edges.map(edge => [edge.id, edge]));
        this.edges = rawEdges.filter(edge => keys.has(edge.from) && keys.has(edge.to)).map((edge, index) => {
            const id = JSON.stringify([edge.from, edge.to, edge.type, edge.relation_type, edge.edge_layer]);
            const item = prior.get(id) ?? {...edge, id, a: this.positions.get(edge.from),
                b: this.positions.get(edge.to), phase: (index * 0.618) % 1};
            prior.delete(id);
            return item;
        });
        const activeEdges = new Set(this.edges.map(edge => edge.id));
        this.outgoingEdges = [...new Map([...(this.outgoingEdges ?? []).map(edge => [edge.id, edge]), ...prior]).values()]
            .filter(edge => !activeEdges.has(edge.id) && (this.scene.get(edge.from)?.leaving || this.scene.get(edge.to)?.leaving));
        this.nodes = nodes;
        this.hover = null;
        this.updateSelection();
        this.autoFit = false;
        this.settleFit = false;
        if (this.options.reduceMotion) {
            for (let i = 0; i < 8; i++) stepForces(nodes, this.edges, this.params, 0.9, this.selected);
        }
        this.wake(0.85);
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
        const {nodes, edges, owners} = this.browseGraph;
        this.selected = this.positions.get(this.focusKey);
        this.applyVisibleSubset(nodes, edges, owners);
        this.notifyPlayback();
    }

    showPlaybackFrame() {
        const {nodes, edges, owners} = this.browseGraph;
        const visible = nodes.slice(0, this.timelapse.count);
        this.selected = visible.some(node => node.key === this.focusKey) ? this.positions.get(this.focusKey) : null;
        this.applyVisibleSubset(visible, edges, owners);
        this.notifyPlayback();
    }

    notifyPlayback() {
        this.options.onPlayback(this.timelapse, this.browseGraph.nodes.length);
    }

    updateSelection() {
        const node = this.selected;
        this.connections = node ? this.edges.filter(edge => edge.a === node || edge.b === node) : [];
        this.related = new Set(this.connections.flatMap(edge => [edge.from, edge.to]));
        const status = [node?.title, this.options.counts(this.nodes.length, this.edges.length),
            node?.pinned ? this.options.pinnedText : ""].filter(Boolean).join(" · ");
        if (this.status.textContent !== status) this.status.textContent = status;
        this.options.describe(node, this.connections);
        this.cardObstacle = this.options.labelObstacle();
    }

    fly(target, animate = true) {
        this.zoom = null;
        this.spin = null;
        this.flight = null;
        this.warp = 0;
        if (animate && !this.options.reduceMotion) {
            this.flight = {from: this.camera, target, since: performance.now(),
                warp: Math.hypot(...subtract(target.center, this.camera.center)) > 30};
        } else {
            this.camera = target;
        }
        this.startLoop();
    }

    flyToSelection(node, animate = true) {
        if (!this.focal) return;
        this.autoFit = this.settleFit = false;
        const center = position(node);
        const [x, y] = rotate(this.camera.rotation, subtract(center, this.camera.center));
        const range = Math.max(this.camera.distance, this.focal);
        const rotation = orbit(this.camera.rotation, clamp(x / range, -0.25, 0.25) * 70,
            clamp(y / range, -0.25, 0.25) * 70, 720);
        const peers = this.connections.map(edge => position(edge.a === node ? edge.b : edge.a));
        const peerRadii = peers.map(point => Math.hypot(...subtract(point, center))).sort((a, b) => a - b);
        const radius = peerRadii[Math.floor(peerRadii.length * 0.82)] ?? 0;
        const points = peers.filter(point => Math.hypot(...subtract(point, center)) <= radius);
        const distance = clamp(fitDistance(points, center, rotation, this.focal, this.width, this.height, 20),
            this.focal * 0.67, this.focal * 1.65);
        this.fly({center, rotation, distance}, animate);
    }

    fitView(animate = true, reset = false) {
        if (!this.focal) return;
        const points = this.nodes.map(position);
        const center = [0, 0, 0];
        for (const point of points) {
            for (let i = 0; i < 3; i++) center[i] += point[i] / points.length;
        }
        const rotation = reset ? defaultRotation : this.camera.rotation;
        const distance = fitDistance(points, center, rotation, this.focal, this.width, this.height);
        this.autoFit = true;
        this.settleFit = this.heat > 0.07 && !this.options.reduceMotion;
        this.fly({center, rotation, distance}, animate);
    }

    resetView() {
        this.setCruise(false);
        this.fitView(true, true);
    }

    setCruise(active) {
        this.cruise = active && !this.options.reduceMotion;
        this.options.onCruiseChange?.(this.cruise);
        if (!this.cruise && this.options.reduceMotion) this.spin = null;
        if (this.cruise) this.autoFit = this.settleFit = false;
        this.startLoop();
    }

    cancelCamera() {
        this.flight = this.zoom = this.spin = null;
        this.warp = 0;
        this.autoFit = this.settleFit = false;
    }

    zoomBy(factor, x = 0, y = 0) {
        if (!this.focal || !Number.isFinite(factor) || factor <= 0) return;
        this.flight = this.spin = null;
        this.warp = 0;
        this.autoFit = this.settleFit = false;
        const current = this.zoom?.distance ?? this.camera.distance;
        // A fitted very large graph may start beyond the regular overview distance.
        const max = Math.max(this.focal * 12, this.camera.distance);
        const distance = clamp(current / factor, Math.max(32, this.focal * 0.14), max);
        if (this.options.reduceMotion) {
            this.camera = zoomCamera(this.camera, distance, x, y, this.focal);
        } else {
            this.zoom = {distance, x, y};
        }
        this.startLoop();
    }

    pan(dx, dy) {
        const scale = this.camera.distance / this.focal;
        const shift = unrotate(this.camera.rotation, [-dx * scale, -dy * scale, 0]);
        this.camera = {...this.camera, center: this.camera.center.map((value, i) => value + shift[i])};
        this.startLoop();
    }

    turn(dx, dy) {
        this.camera = {...this.camera, rotation: orbit(this.camera.rotation, dx, dy,
            Math.max(160, Math.min(this.width, this.height) * 0.94))};
        this.startLoop();
    }

    step(now, dt) {
        if (this.timelapse?.playing) {
            const step = this.timelapse.step;
            this.timelapse.tick(now);
            if (step !== this.timelapse.step) this.showPlaybackFrame();
        }

        // Use a fixed simulation step; cap catch-up to bound work after a slow frame.
        const activePhysics = !this.options.reduceMotion && this.heat > 0.055 && this.nodes.length > 0;
        if (activePhysics) {
            this.physicsTime = Math.min(33.4, (this.physicsTime ?? 0) + dt);
            while (this.physicsTime >= 16.7) {
                stepForces(this.nodes, this.edges, this.params, this.heat, this.selected);
                this.heat *= 0.962;
                this.physicsTime -= 16.7;
            }
        }
        if (this.settleFit && !activePhysics && !this.flight) this.fitView();
        if (this.flight) {
            const {from, target, since, warp} = this.flight;
            const progress = clamp((now - since) / FLY_MS, 0, 1);
            const t = progress ** 3 * (10 - 15 * progress + 6 * progress ** 2);
            this.warp = warp ? Math.sin(Math.PI * progress) ** 2 : 0;
            this.camera = {center: blend(from.center, target.center, t),
                rotation: interpolateRotation(from.rotation, target.rotation, t),
                distance: Math.exp(mix(Math.log(from.distance), Math.log(target.distance), t))};
            if (progress === 1 || this.options.reduceMotion) {
                this.camera = target;
                this.flight = null;
                this.warp = 0;
            }
        }
        if (this.zoom) {
            const {distance, x, y} = this.zoom;
            const ratio = Math.log(distance / this.camera.distance);
            const done = this.options.reduceMotion || Math.abs(ratio) < 0.001;
            const next = done ? distance : this.camera.distance * Math.exp(ratio * (1 - Math.exp(-dt / 72)));
            this.camera = zoomCamera(this.camera, next, x, y, this.focal);
            if (done) this.zoom = null;
        }
        if (!this.flight && !this.zoom && !this.pointers.size) {
            if (this.spin) {
                this.turn(this.spin.x * dt, this.spin.y * dt);
                const damp = Math.exp(-dt / 125);
                this.spin.x *= damp;
                this.spin.y *= damp;
                if (Math.hypot(this.spin.x, this.spin.y) < 0.016) this.spin = null;
            } else if (this.cruise) {
                this.turn(dt * 0.014, dt * 0.003);
            }
        }

        let transitioning = false;
        for (const [key, entry] of this.scene) {
            const t = this.options.reduceMotion ? 1 : clamp((now - entry.since) / BLOOM_MS, 0, 1);
            if (entry.leaving && t === 1) {
                this.scene.delete(key);
                continue;
            }
            const parent = this.positions.get(entry.owner);
            const target = entry.leaving && parent ? position(parent) : position(entry.node);
            entry.point = t === 1 ? target : blend(entry.start, target,
                entry.leaving ? t * t * (3 - 2 * t) : bloomProgress(t));
            entry.alpha = mix(entry.startAlpha, entry.leaving ? 0 : 1, Math.min(1, t * 2));
            transitioning ||= t < 1;
        }
        this.options.onViewChange(this.camera);
        if (this.ripple && now - this.ripple.since >= 680) this.ripple = null;
        return activePhysics || transitioning || this.flight || this.zoom || this.spin || this.cruise
            || this.timelapse?.playing || (!this.options.reduceMotion && (this.selected || this.hover || this.ripple));
    }

    startLoop() {
        if (this.frame || this.destroyed || !this.width) return;
        clearTimeout(this.sparkle);
        this.frame = requestAnimationFrame(now => {
            const dt = this.lastFrame == null ? 16.7 : clamp(now - this.lastFrame, 1, 34);
            this.lastFrame = now;
            const active = this.step(now, dt);
            this.draw(now);
            this.frame = 0;
            if (active) this.startLoop();
            else {
                this.lastFrame = null;
                if (!this.options.reduceMotion) this.sparkle = setTimeout(() => this.startLoop(), 180);
            }
        });
    }

    repaintTheme() {
        this.paint = null;
        this.startLoop();
    }

    paintSky(now) {
        const {ctx, camera, width, height} = this;
        const reduced = this.options.reduceMotion;
        const warp = reduced ? 0 : (this.warp ?? 0);
        for (const star of sky) {
            const p = starProjection(star, camera, width, height);
            if (!p || p.x < 0 || p.x > width || p.y < 0 || p.y > height) continue;
            const twinkle = reduced ? 0 : Math.sin(now * 0.002 + star.phase * 36) * 0.12;
            ctx.globalAlpha = clamp(0.18 + star.phase * 0.47 + twinkle, 0.08, 0.83);
            ctx.fillStyle = this.paint.stars[star.shell];
            const size = star.size * 0.8 + Math.min(0.4, p.scale);
            if (warp > 0.12 && star.phase > 0.77) {
                ctx.strokeStyle = ctx.fillStyle;
                ctx.lineWidth = clamp(size * 0.52, 0.55, 0.85);
                ctx.beginPath();
                ctx.moveTo(p.x, p.y);
                ctx.lineTo(mix(p.x, width / 2, warp * 0.093), mix(p.y, height / 2, warp * 0.093));
                ctx.stroke();
            } else {
                ctx.fillRect(p.x, p.y, size, size);
            }
        }
        ctx.globalAlpha = 1;
    }

    orbitalRing(item, fill, front, now) {
        const {ctx, camera} = this;
        const {x, y, r, depth, node, inkAlpha} = item;
        const band = r * 1.64;
        const a = rotate(camera.rotation, [0.91, -0.35, 0.22]);
        const b = rotate(camera.rotation, [0.04, 0.58, 0.81]);
        const ringPoint = angle => {
            const c = Math.cos(angle), s = Math.sin(angle);
            const z = band * (a[2] * c + b[2] * s);
            const scale = depth / Math.max(12, depth - z / item.scale);
            return [x + band * (a[0] * c + b[0] * s) * scale,
                y + band * (a[1] * c + b[1] * s) * scale];
        };
        const seam = Math.atan2(b[2], a[2]) + (front ? -0.5 : 0.5) * Math.PI;
        ctx.globalAlpha = inkAlpha * (front ? 0.62 : 0.30);
        ctx.strokeStyle = fill;
        ctx.lineWidth = 0.75;
        ctx.beginPath();
        ctx.moveTo(...ringPoint(seam));
        for (let i = 1; i <= 14; i++) ctx.lineTo(...ringPoint(seam + i * Math.PI / 14));
        ctx.stroke();
        if (front && this.hiddenNeighbors.has(node.key)) {
            const angle = this.options.reduceMotion ? 0.54 : now * 0.0012;
            ctx.globalAlpha = inkAlpha * (0.71 + Math.sin(angle) * 0.21);
            ctx.fillStyle = this.paint.satellite;
            ctx.beginPath();
            ctx.arc(...ringPoint(angle), 1.1, 0, Math.PI * 2);
            ctx.fill();
        }
    }

    reticle(item, now) {
        const {ctx} = this;
        const {x, y, r, alpha} = item;
        const spin = this.options.reduceMotion ? 0 : (this.warp ?? 0) * 0.9;
        const radius = r + 6 + spin * 8;
        ctx.strokeStyle = this.paint.reticle;
        ctx.lineWidth = 0.9;
        ctx.globalAlpha = alpha * 0.88;
        ctx.beginPath();
        for (let i = 0; i < 4; i++) {
            const angle = i * Math.PI / 2 + spin;
            ctx.moveTo(x + radius * Math.cos(angle + 0.19), y + radius * Math.sin(angle + 0.19));
            ctx.arc(x, y, radius, angle + 0.19, angle + 1.13);
            ctx.moveTo(x + (radius + 3) * Math.cos(angle), y + (radius + 3) * Math.sin(angle));
            ctx.lineTo(x + (radius + 6) * Math.cos(angle), y + (radius + 6) * Math.sin(angle));
        }
        ctx.stroke();
        if (!this.options.reduceMotion && this.ripple?.key === item.node.key) {
            ctx.lineWidth = 0.75;
            const t = clamp((now - this.ripple.since) / 680, 0, 1);
            for (let wave = 0; wave < 2; wave++) {
                const p = clamp((t - wave * 0.14) / 0.86, 0, 1);
                ctx.globalAlpha = (1 - p) * (wave ? 0.22 : 0.42) * alpha;
                ctx.beginPath();
                ctx.arc(x, y, radius + 60 * (this.ripple.closing ? 1 - p : p), 0, Math.PI * 2);
                ctx.stroke();
            }
        }
    }

    draw(now) {
        const {ctx, dpr, width, height, camera, focal} = this;
        const {nodes: colors, edges, surface, ink, accent, accentSoft, photon} =
            this.paint ??= readGraphPaint(this.canvas);
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, width, height);
        this.paintSky(now);
        const byKey = new Map();
        const visible = [];
        for (const entry of this.scene.values()) {
            const p = project(entry.point, camera, focal, width, height);
            if (!p || entry.alpha < 0.025) continue;
            const {node} = entry;
            const radius = graphNodeRadius(node, this.params.nodeScale, p.scale);
            const fog = clamp(1.15 - (p.depth - camera.distance) / Math.max(180, camera.distance * 0.7), 0.27, 1);
            const onScreen = p.x > -radius && p.x < width + radius && p.y > -radius && p.y < height + radius;
            const related = !this.selected || node === this.selected || this.related.has(node.key);
            const item = {...p, r: radius, node, fog, related, alpha: entry.alpha, leaving: entry.leaving};
            byKey.set(node.key, item);
            if (onScreen) visible.push(item);
        }
        visible.sort((a, b) => b.depth - a.depth);
        this.hits = visible;

        const captions = [];
        const detailed = focal / camera.distance > 1.65;
        this.outgoingEdges = this.outgoingEdges.filter(edge => this.scene.get(edge.from)?.leaving
            || this.scene.get(edge.to)?.leaving);
        ctx.lineCap = "round";
        const target = this.hover ?? this.selected;
        let photons = 0;
        for (const edge of [...this.outgoingEdges, ...this.edges]) {
            const a = byKey.get(edge.from), b = byKey.get(edge.to);
            if (!a || !b || Math.max(a.x, b.x) < -20 || Math.min(a.x, b.x) > width + 20
                || Math.max(a.y, b.y) < -20 || Math.min(a.y, b.y) > height + 20) continue;
            const direct = target && (edge.a === target || edge.b === target);
            const opacity = Math.min(a.alpha, b.alpha) * (a.fog + b.fog) / 2;
            const dx = b.x - a.x, dy = b.y - a.y;
            const length = Math.hypot(dx, dy) || 1;
            const bend = Math.min(25, length * 0.11) * (edge.phase < 0.5 ? -1 : 1);
            const control = {x: mix(a.x, b.x, 0.5) - dy / length * bend,
                y: mix(a.y, b.y, 0.5) + dx / length * bend};
            const color = edges[edge.type] ?? edges.wikilink;
            ctx.strokeStyle = color;
            ctx.setLineDash(edge.type === "conflict" ? [4, 4] : []);
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.quadraticCurveTo(control.x, control.y, b.x, b.y);
            ctx.lineWidth = graphEdgeWidth(a.scale, b.scale, direct);
            ctx.globalAlpha = opacity * (direct ? 0.88 : this.selected ? 0.25 : 0.60);
            ctx.stroke();
            if (direct && length > a.r + b.r + 16 && photons++ < 34) {
                if (!this.options.reduceMotion) {
                    const t = (now * 0.00067 + edge.phase) % 1;
                    const head = photonPosition(a, b, control, t);
                    ctx.globalAlpha = opacity;
                    ctx.fillStyle = photon;
                    ctx.beginPath();
                    ctx.arc(head.x, head.y, 1.0, 0, Math.PI * 2);
                    ctx.fill();
                }
                if (edge.relation_type && edge.type !== "conflict") {
                    const ex = b.x - control.x, ey = b.y - control.y;
                    const distance = Math.hypot(ex, ey) || 1;
                    const ux = ex / distance, uy = ey / distance;
                    const x = b.x - ux * (b.r + 3), y = b.y - uy * (b.r + 3);
                    ctx.fillStyle = color;
                    ctx.beginPath();
                    ctx.moveTo(x, y);
                    ctx.lineTo(x - ux * 5 + uy * 2, y - uy * 5 - ux * 2);
                    ctx.lineTo(x - ux * 5 - uy * 2, y - uy * 5 + ux * 2);
                    ctx.fill();
                }
            }
            if (length > 54 && (direct && (a.scale + b.scale) / 2 > 0.9 || detailed && !this.selected)
                && opacity > 0.5 && captions.length < 32) {
                captions.push({...photonPosition(a, b, control, 0.5), title: edgeName(edge),
                    r: 0, h: 17, anchored: true, priority: direct ? 38 : 8, alpha: opacity});
            }
        }
        ctx.setLineDash([]);
        for (const item of visible) {
            const {node, x, y, r, fog, related, alpha} = item;
            const selected = node === this.selected;
            const hover = node === this.hover;
            const palette = colors[spectrumKey(node)];
            const solid = selected || hover ? palette.solid : !related ? palette.muted
                : fog < 0.8 ? palette.distant : palette.solid;
            const stellar = isStellar(node) && r >= 2.6;
            item.inkAlpha = alpha * (related || hover ? 0.65 + fog * 0.35 : 0.4);
            if (stellar) {
                this.orbitalRing(item, solid, false, now);
                this.orbitalRing(item, solid, true, now);
            }
            ctx.globalAlpha = selected ? 1 : alpha;
            ctx.fillStyle = solid;
            ctx.beginPath();
            ctx.arc(x, y, r, 0, Math.PI * 2);
            ctx.fill();
            if (hover && !selected) {
                ctx.strokeStyle = accent;
                ctx.lineWidth = 0.8;
                ctx.beginPath();
                ctx.arc(x, y, r + 3, 0, Math.PI * 2);
                ctx.stroke();
            }
            if (selected) this.reticle(item, now);
            if (node.pinned) {
                ctx.globalAlpha = alpha;
                ctx.fillStyle = ink;
                ctx.beginPath();
                ctx.arc(x + r + 2, y - r - 1, 1.2, 0, Math.PI * 2);
                ctx.fill();
            }
        }

        ctx.font = "12px system-ui, sans-serif";
        const candidates = [];
        for (const item of visible) {
            const {node, r, alpha, fog, related, scale} = item;
            if (item.leaving || alpha < 0.32) continue;
            const forced = node === this.selected || node === this.hover;
            const priority = forced ? (node === this.selected ? 200 : 120)
                : (this.selected && related ? 64 : 0) + (node.color_group === "hub" ? 35 : 0)
                + (node.layer === "entity" ? 14 : 0) + Math.min(node.degree ?? 0, 18) + fog * 10;
            const lodRadius = r / NODE_RADIUS_FACTOR;
            if (!forced && (this.selected && !related || lodRadius < 4.4 || priority < (detailed ? 8 : 20))) continue;
            const subtitle = scale > 1.05 && (forced || detailed) ? this.options.category(node) : "";
            candidates.push({...item, title: node.title, subtitle, forced, priority,
                alpha: forced ? 1 : alpha * clamp((lodRadius - 3) / 3.5, 0.32, 1)});
        }
        const budget = Math.max(8, Math.floor(width * height / (detailed ? 7800 : 16500)));
        candidates.sort((a, b) => b.priority - a.priority);
        const labelWidth = Math.min(190, width * 0.41);
        const labels = [...candidates.slice(0, budget), ...captions].map(item => {
            const key = JSON.stringify([item.title, item.subtitle, labelWidth, Boolean(item.node)]);
            let size = this.titleCache.get(key);
            if (!size) {
                const lines = wrapTitle(item.title, labelWidth - 12, value => ctx.measureText(value).width);
                if (lines.length > 2) lines.splice(1, lines.length - 1, lines[1].slice(0, -1) + "…");
                size = {lines, w: Math.max(24, ...[...lines, item.subtitle ?? ""].map(line =>
                    ctx.measureText(line).width + 12)), h: lines.length * 15 + (item.subtitle ? 16 : 0) + 4};
                this.titleCache.set(key, size);
            }
            return {...item, ...size};
        });
        if (this.titleCache.size > 1500) this.titleCache.clear();
        const reserved = visible.filter(item => !item.leaving && item.r > 4).map(({x, y, r}) =>
            ({x: x - r, y: y - r, w: r * 2, h: r * 2}));
        if (this.cardObstacle) reserved.push(this.cardObstacle);
        reserved.push({x: 8, y: 8, w: Math.min(365, width - 16), h: 38});
        const placed = graphLabels(labels, width, height, reserved);
        this.hitLabels = placed.filter(label => label.node);
        for (const label of placed) {
            ctx.globalAlpha = label.alpha * 0.92;
            ctx.fillStyle = surface;
            ctx.fillRect(label.x, label.y, label.w, label.h);
            ctx.globalAlpha = label.forced ? 1 : Math.max(0.58, label.alpha);
            ctx.fillStyle = label.node ? ink : accent;
            label.lines.forEach((line, index) => ctx.fillText(line, label.x + 6, label.y + 13 + index * 15));
            if (label.subtitle) {
                const y = label.y + 13 + label.lines.length * 15;
                ctx.fillStyle = accentSoft;
                ctx.fillRect(label.x + 3, y - 11, ctx.measureText(label.subtitle).width + 6, 14);
                ctx.fillStyle = accent;
                ctx.fillText(label.subtitle, label.x + 6, y);
            }
        }
        ctx.globalAlpha = 1;
    }

    togglePin() {
        if (!this.selected) return;
        this.selected.pinned = !this.selected.pinned;
        this.updateSelection();
        this.wake(0.45);
    }

    hit(x, y) {
        for (let i = (this.hitLabels?.length ?? 0) - 1; i >= 0; i--) {
            const item = this.hitLabels[i];
            if (x >= item.x && x <= item.x + item.w && y >= item.y && y <= item.y + item.h) return item.node;
        }
        for (let i = (this.hits?.length ?? 0) - 1; i >= 0; i--) {
            const item = this.hits[i];
            if (!item.leaving && item.alpha > 0.25 && Math.hypot(item.x - x, item.y - y) <= Math.max(8, item.r + 4)) {
                return item.node;
            }
        }
        return null;
    }

    bind() {
        const {canvas, pointers} = this;
        const on = (type, listener, opts = {}) => canvas.addEventListener(
            type, listener, {...opts, signal: this.events.signal});
        const point = event => {
            const bounds = canvas.getBoundingClientRect();
            return {x: event.clientX - bounds.left, y: event.clientY - bounds.top};
        };
        const gesture = () => {
            const [a, b] = pointers.values();
            return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2,
                distance: Math.hypot(a.x - b.x, a.y - b.y)};
        };

        on("wheel", event => {
            event.preventDefault();
            const p = point(event);
            if (event.ctrlKey && this.gestureScale) return;
            const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? this.height : 1;
            const sensitivity = event.ctrlKey ? 0.006 : 0.0016;
            this.zoomBy(Math.exp(clamp(-event.deltaY * unit * sensitivity, -0.65, 0.65)),
                p.x - this.width / 2, p.y - this.height / 2);
        }, {passive: false});
        // WebKit trackpads also supply cumulative pinch scale through gesture events.
        on("gesturestart", event => {
            event.preventDefault();
            this.gestureScale = 1;
        }, {passive: false});
        on("gesturechange", event => {
            event.preventDefault();
            if (pointers.size || !this.gestureScale || !Number.isFinite(event.scale) || event.scale <= 0) return;
            const p = point(event);
            const x = Number.isFinite(p.x) ? p.x - this.width / 2 : 0;
            const y = Number.isFinite(p.y) ? p.y - this.height / 2 : 0;
            this.zoomBy(event.scale / this.gestureScale, x, y);
            this.gestureScale = event.scale;
        }, {passive: false});
        on("gestureend", event => {
            event.preventDefault();
            this.gestureScale = null;
        }, {passive: false});
        on("contextmenu", event => event.preventDefault());
        on("pointerdown", event => {
            if (event.button !== 0 && event.button !== 1 && event.button !== 2) return;
            if (pointers.size >= 2) return;
            this.cancelCamera();
            const p = point(event);
            pointers.set(event.pointerId, p);
            if (pointers.size === 1) {
                this.drag = {start: p, last: p, at: event.timeStamp, moved: false,
                    node: this.hit(p.x, p.y), pan: event.button !== 0 || event.shiftKey || event.altKey,
                    click: event.button === 0 && !event.shiftKey && !event.altKey};
            } else {
                this.drag.moved = true;
                this.pinch = gesture();
            }
            canvas.setPointerCapture(event.pointerId);
            canvas.focus({preventScroll: true});
        });
        on("pointermove", event => {
            const p = point(event);
            if (!pointers.has(event.pointerId)) {
                if (pointers.size) return;
                const node = this.hit(p.x, p.y);
                if (this.hover !== node) {
                    this.hover = node;
                    canvas.toggleAttribute("data-node-hover", Boolean(node));
                    this.startLoop();
                }
                return;
            }
            pointers.set(event.pointerId, p);
            const drag = this.drag;
            if (pointers.size === 2) {
                const next = gesture();
                this.pan(next.x - this.pinch.x, next.y - this.pinch.y);
                if (this.pinch.distance > 4 && next.distance > 4) {
                    this.zoomBy(next.distance / this.pinch.distance, next.x - this.width / 2,
                        next.y - this.height / 2);
                }
                this.pinch = next;
                return;
            }
            drag.moved ||= Math.hypot(p.x - drag.start.x, p.y - drag.start.y) > 4;
            if (!drag.moved) return;
            const dx = p.x - drag.last.x, dy = p.y - drag.last.y;
            if (drag.pan) this.pan(dx, dy);
            else {
                this.turn(dx, dy);
                const dt = Math.max(8, event.timeStamp - drag.at);
                drag.velocity = {x: clamp(dx / dt, -1.8, 1.8), y: clamp(dy / dt, -1.8, 1.8)};
            }
            drag.last = p;
            drag.at = event.timeStamp;
        });
        const release = (event, activate) => {
            if (!pointers.delete(event.pointerId)) return;
            const drag = this.drag;
            if (pointers.size) {
                const [remaining] = pointers.values();
                this.drag = {start: remaining, last: remaining, pan: true, moved: true, at: event.timeStamp};
                return;
            }
            this.drag = this.pinch = null;
            if (activate && drag.click && !drag.moved) {
                if (drag.node) this.options.inspect(drag.node);
                else this.options.clearFocus();
            } else if (activate && !this.options.reduceMotion && event.timeStamp - drag.at < 85) {
                this.spin = drag.velocity;
            }
            this.startLoop();
        };
        on("pointerup", event => release(event, true));
        on("pointercancel", event => release(event, false));
        on("lostpointercapture", event => release(event, false));
        on("pointerleave", () => {
            this.hover = null;
            canvas.removeAttribute("data-node-hover");
            this.startLoop();
        });
        on("keydown", event => {
            const keys = {ArrowLeft: [-22, 0], ArrowRight: [22, 0], ArrowUp: [0, -22], ArrowDown: [0, 22]};
            const direction = keys[event.key];
            if (direction) {
                this.cancelCamera();
                if (event.shiftKey) this.pan(...direction);
                else this.turn(...direction);
            } else if (event.key === "Enter" && this.selected && !event.repeat) {
                this.options.inspect(this.selected);
            } else if (event.key === "+" || event.key === "=") this.zoomBy(1.25);
            else if (event.key === "-") this.zoomBy(0.8);
            else if (event.key === "0") this.resetView();
            else if (event.key.toLowerCase() === "p") this.togglePin();
            else if (event.key === " " && !event.repeat) this.reheat();
            else return;
            event.preventDefault();
        });
    }

    destroy() {
        this.destroyed = true;
        this.events.abort();
        this.observer.disconnect();
        cancelAnimationFrame(this.frame);
        clearTimeout(this.sparkle);
    }
}

export function mountGraph(parent, data, ui, state, inspect) {
    const {el, button, field, select, input, empty, labelFor} = ui;
    const graph = data.graph;
    const byKey = new Map(graph.nodes.map(node => [node.key, node]));
    for (const [key, node] of Object.entries(data.lineage.nodes)) {
        if (!byKey.has(key)) byKey.set(key, {...node, key});
    }

    const shell = el("div", "", "graph-shell");
    const topbar = el("div", "", "graph-topbar graph-control-row");
    const modeSwitch = el("div", "", "segmented");
    modeSwitch.setAttribute("role", "group");
    modeSwitch.setAttribute("aria-label", "图谱视图");
    const forceBtn = button("关系图", () => changeMode("network"));
    const lineageBtn = button("演进树", () => changeMode("lineage"));
    modeSwitch.append(forceBtn, lineageBtn);
    const guideButton = button("用法 ?", () => {
        state.lineageGuideOpen = true;
        if (mode !== "lineage") changeMode("lineage");
        const disclosure = body.querySelector("#lineage-guide");
        if (!disclosure) return;
        disclosure.open = true;
        disclosure.querySelector("summary").focus();
    }, "lineage-help");
    guideButton.setAttribute("aria-label", "查看演进树用法");

    const project = select(
        [...new Set(graph.nodes.map(n => n.project).filter(Boolean))].sort(),
        state.project ?? "",
        "全部项目",
    );
    project.setAttribute("aria-label", "项目");
    const levels = select(
        [...new Set(graph.nodes.map(n => n.sensitivity).filter(Boolean))]
            .map(key => [key, labelFor?.("sensitivity", key) ?? key]),
        state.sensitivity ?? "",
        "全部敏感度",
    );
    levels.setAttribute("aria-label", "敏感度");
    const hop = select([["1", "1 层"], ["2", "2 层"], ["3", "3 层"], ["0", "全部层级"]], String(state.hops ?? 2));
    hop.setAttribute("aria-label", "追溯深度");
    const layer = select([
        ["all", "全部图层"],
        ["semantic", "语义层"],
        ["memory", "正式记忆"],
    ], state.layer ?? "all");
    layer.setAttribute("aria-label", "图谱图层");
    const entities = select([], "", "选择实体");
    entities.setAttribute("aria-label", "选择实体");
    const display = el("div", "", "segmented");
    display.setAttribute("role", "group");
    display.setAttribute("aria-label", "节点范围");
    const overviewBtn = button("收拢星系", () => changeScope(false));
    const fullBtn = button("展开星系", () => changeScope(true));
    display.append(overviewBtn, fullBtn);

    const search = input("search", state.search ?? "");
    search.className = "graph-search";
    search.setAttribute("aria-label", "搜索节点");
    search.placeholder = "搜索节点标题或路径…";
    const hitsBox = el("div", "", "graph-search-hits");
    hitsBox.setAttribute("aria-live", "polite");
    const exitFocus = button("退出聚焦", () => {
        clearFocus();
        canvasGraph?.canvas.focus({preventScroll: true});
    }, "primary");
    exitFocus.hidden = true;
    topbar.append(modeSwitch, guideButton, display, layer, project, levels, entities, hop, search, exitFocus);

    const body = el("div");
    shell.append(topbar, hitsBox, body);
    parent.append(shell);

    let canvasGraph = null;
    let graphContext;
    let focus = state.focus;
    let anchor = state.anchor;
    const expanded = state.expanded ??= new Set(focus ? [focus] : []);
    let lineageFocus = state.lineageFocus;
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
            const chip = button(names[value] ?? value, () => {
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
        entities.replaceChildren(new Option("选择实体", ""),
            ...options.map(node => new Option(node.title, node.key)));
        entities.value = options.some(node => node.key === focus) ? focus : "";
    }

    function setFocus(key, trigger, toggle = false) {
        if (!byKey.has(key)) return;
        if (mode === "lineage") {
            lineageFocus = state.lineageFocus = focus = state.focus = key;
            anchor = state.anchor = key;
            expanded.add(key);
            drawLineage();
            return;
        }
        if (toggle && focus === key && expanded.has(key)) {
            expanded.delete(key);
        } else {
            expanded.add(key);
        }
        if (!canvasGraph?.nodes.some(node => node.key === key)) anchor = state.anchor = key;
        focus = state.focus = key;
        hitsBox.replaceChildren();
        renderNetwork();
        if (trigger?.matches(".graph-search-hits button, .graph-node-card button")) {
            canvasGraph?.canvas.focus({preventScroll: true});
        }
    }

    function clearFocus() {
        if (!focus && !expanded.size) return;
        focus = state.focus = anchor = state.anchor = null;
        expanded.clear();
        renderNetwork();
    }

    function changeScope(next) {
        full = state.full = next;
        focus = state.focus = anchor = state.anchor = null;
        expanded.clear();
        renderNetwork(true);
    }

    function makeSlider(label, min, max, step, initial, onChange) {
        const wrap = el("label", "", "slider-row");
        const valSpan = el("span", String(initial));
        valSpan.setAttribute("aria-hidden", "true");
        const slider = el("input");
        slider.type = "range";
        slider.name = label;
        slider.min = String(min);
        slider.max = String(max);
        slider.step = String(step);
        slider.value = String(initial);
        slider.addEventListener("input", () => {
            const num = Number(slider.value);
            valSpan.textContent = String(num);
            onChange(num);
        });
        wrap.append(el("span", label), valSpan, slider);
        return wrap;
    }

    const versionNodes = new Set(data.lineage.edges.filter(edge => edge.kind === "supersede").map(edge => edge.to));

    function roleBadge(node) {
        const role = data.lineage.nodes[node.key]?.layer ?? node.layer;
        const [tone, label] = LINEAGE_ROLES[role === "memory" && versionNodes.has(node.key) ? "successor" : role]
            ?? ["source", "档案节点"];
        const badge = el("span", label, "lineage-role");
        badge.dataset.stage = tone;
        return badge;
    }

    function jumpLineage(key, showInspector = false) {
        setFocus(key);
        const heading = body.querySelector("#lineage-anchor");
        if (!heading) return;
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "nearest"});
        const trigger = body.querySelector("#lineage-inspect");
        if (showInspector && trigger) inspect(byKey.get(key), trigger);
    }

    function openFullLineage(key) {
        state.lineageMode = "history";
        hop.value = "0";
        hops = state.hops = 0;
        jumpLineage(key);
    }

    function renderLineageGuide(examples) {
        const guide = el("details", "", "lineage-guide");
        guide.id = "lineage-guide";
        guide.open = state.lineageGuideOpen !== false;
        guide.addEventListener("toggle", () => {
            if (guide.isConnected) state.lineageGuideOpen = guide.open;
        });
        const summary = el("summary");
        summary.append(el("strong", "演进树使用指南"),
            el("span", "展开用法说明", "lineage-guide-open"),
            el("span", "收起说明", "lineage-guide-close"));
        guide.append(summary);
        const content = el("div", "", "lineage-guide-content");
        content.append(el("p", "关系图看主题关联，演进树看一条记忆的前世今生。"));
        const flow = el("ol", "", "lineage-flow");
        flow.setAttribute("aria-label", "常见血缘流向示意");
        for (const [tone, title, action] of LINEAGE_STAGES) {
            const step = el("li");
            const phase = el("span", title, "lineage-role");
            phase.dataset.stage = tone;
            step.append(phase);
            if (action) {
                const arrow = el("span", action, "lineage-flow-arrow");
                const glyph = el("span", "→");
                glyph.setAttribute("aria-hidden", "true");
                arrow.append(glyph);
                step.append(arrow);
            }
            flow.append(step);
        }
        content.append(flow, el("p", "这是常见流向。实际档案会按记录显示阶段，箭头指向关系终点。", "muted"));
        const steps = el("ol", "", "lineage-guide-steps");
        for (const [title, description] of [
            ["选定记忆", "从「中心节点」选一条记忆，或点击下方实库示例。"],
            ["沿链路追溯", "上游看来源和旧版本，下游看产物和新版。手机上按上游、下游顺序排列。"],
            ["接力查看", "点击分支节点设为新中心并打开档案。链路太短时，选择「全链路血缘」和「全部层级」。"],
        ]) {
            const step = el("li");
            step.append(el("strong", title), el("span", description, "muted"));
            steps.append(step);
        }
        content.append(steps);
        if (examples.length) {
            const demo = el("div", "", "lineage-examples");
            demo.append(el("h3", "一键查看实库血缘示例"));
            const choices = el("div", "", "lineage-example-list");
            for (const {node, count} of examples) {
                const example = button("", () => openFullLineage(node.key), "lineage-example");
                example.append(el("span", node.title), el("small", `${count} 个血缘节点`));
                choices.append(example);
            }
            demo.append(choices);
            content.append(demo);
        } else {
            content.append(el("p", "当前筛选范围内暂无实库链路示例。可调整项目或敏感度查看其他记忆。", "muted"));
        }
        guide.append(content);
        return guide;
    }

    function drawLineage(preferLinked = false) {
        body.replaceChildren();
        const view = filterGraph(graph, {project: project.value, sensitivity: levels.value});
        const model = lineageOverview(data.lineage, view, {mode: state.lineageMode, focus: lineageFocus});
        const fullModel = !state.lineageMode || state.lineageMode === "history" ? model : lineageOverview(data.lineage, view);
        const examples = lineageExamples(fullModel);
        lineageFocus = state.lineageFocus = preferLinked && !model.scores.has(model.focus)
            ? model.linked[0]?.key ?? model.focus : model.focus;
        const panel = el("section", "", "section stack lineage-panel");
        body.append(panel);
        panel.append(el("h2", "演进与溯源"), renderLineageGuide(examples));

        const {supersede, derive, archive, refine, slice, evidence, cite, target} = model.counts;
        const totals = el("div", "", "lineage-totals");
        for (const [value, label] of [
            [supersede, "版本替代"], [derive, "派生"], [archive, "审批归档"],
            [slice + refine + evidence, "采集、提炼与证据"], [cite + target, "引用与目标"],
        ]) {
            const metric = el("div", "", "lineage-metric");
            metric.append(el("strong", String(value)), el("span", label));
            totals.append(metric);
        }
        totals.setAttribute("role", "group");
        totals.setAttribute("aria-label", "全库血缘统计");
        panel.append(totals);

        const controls = el("div", "", "graph-control-row lineage-controls");
        const relation = select([["history", "全链路血缘（含采集源与提案）"], ["versions", "仅版本替代与派生"], ["all", "全部血缘（含引用）"]],
            state.lineageMode ?? "history");
        relation.id = "lineage-relation";
        relation.addEventListener("change", () => {
            state.lineageMode = relation.value;
            drawLineage(true);
            body.querySelector("#lineage-relation")?.focus({preventScroll: true});
        });
        controls.append(field("关系范围", relation));
        panel.append(controls);

        if (model.nodes.length) {
            const picker = select([], "");
            picker.id = "lineage-node";
            for (const [label, nodes] of [
                ["有可追溯链路", model.linked],
                ["当前范围无链路", model.nodes.filter(node => !model.scores.has(node.key))],
            ]) {
                if (!nodes.length) continue;
                const group = el("optgroup");
                group.label = label;
                group.append(...nodes.map(node => new Option(node.title, node.key)));
                picker.append(group);
            }
            picker.value = lineageFocus;
            picker.addEventListener("change", () => {
                setFocus(picker.value);
                body.querySelector("#lineage-node")?.focus({preventScroll: true});
            });
            controls.append(field("中心节点", picker));
        }
        const status = el("p", `当前范围 · ${model.edges.length} 条关系 · ${model.linked.length} 个链路节点`, "muted");
        status.setAttribute("role", "status");
        panel.append(status);

        if (!lineageFocus) {
            panel.append(el("p", "当前项目与敏感度筛选下没有可查看的节点。", "lineage-empty"));
            return;
        }
        const node = byKey.get(lineageFocus);
        const head = el("div", "", "page-heading lineage-current");
        const anchorTitle = el("h3", node.title);
        anchorTitle.id = "lineage-anchor";
        anchorTitle.tabIndex = -1;
        const context = el("div", "", "lineage-anchor");
        const tags = el("div", "", "lineage-anchor-tags");
        tags.append(el("span", "当前追溯中心", "lineage-center"), roleBadge(node));
        context.append(tags, anchorTitle);
        const openInspector = button("打开节点检查器", event => inspect(node, event.currentTarget), "primary");
        openInspector.id = "lineage-inspect";
        head.append(context, openInspector);
        panel.append(head);

        if (!model.scores.has(lineageFocus)) {
            const hint = el("div", "", "lineage-empty");
            const noVersions = state.lineageMode === "versions" && !supersede && !derive;
            const explanation = noVersions ? "实库目前还没有记录版本替代或派生关系。"
                : model.hasOutsideMode ? "这个节点在其他关系范围下有链路。"
                : model.hasHidden ? "部分关系端点被项目或敏感度筛选隐藏。"
                : "这个节点暂无已记录的上游或下游关系。";
            hint.append(el("strong", "暂无可展开分支"), el("p", explanation, "muted"),
                el("p", "采集拆解、审批归档或用新记忆替代旧记忆后，相应链路会显示在这里。", "muted"));
            if (fullModel.scores.has(lineageFocus)) {
                hint.append(button("一键展开完整来源血缘", () => openFullLineage(lineageFocus), "primary"));
            } else if (examples.length) {
                hint.append(button("切换到有演进链路的示例记忆", () => openFullLineage(examples[0].node.key), "primary"));
            } else if (model.linked.length) {
                hint.append(button("切换到有链路的节点", () => jumpLineage(model.linked[0].key), "primary"));
            }
            panel.append(hint);
            return;
        }

        const columns = el("div", "", "lineage-columns");
        for (const [dir, label, blank] of [
            ["in", "上游来源与旧版本", "暂无上游关系。"],
            ["out", "下游产物与后续版本", "暂无下游关系。"],
        ]) {
            const col = el("section", "", "card");
            col.append(el("h4", label));
            const branches = lineageBranches(model.edges, lineageFocus, hops || Infinity, dir);
            function renderTree(items) {
                const list = el("ul", "", "tree-list");
                for (const branch of items) {
                    const peer = byKey.get(branch.key);
                    const li = el("li");
                    const relationName = LINEAGE_ACTIONS[branch.edge.kind] ?? branch.edge.label;
                    const row = el("div", "", "lineage-branch-row");
                    const action = el("small", "", "lineage-kind");
                    const arrow = el("span", "→");
                    arrow.setAttribute("aria-hidden", "true");
                    action.append(arrow, el("span", relationName));
                    row.append(action, roleBadge(peer), button(peer.title, () => jumpLineage(peer.key, true), "note-link"));
                    li.append(row);
                    if (branch.children.length) li.append(renderTree(branch.children));
                    list.append(li);
                }
                return list;
            }
            col.append(branches.length ? renderTree(branches) : el("p", blank, "muted"));
            columns.append(col);
        }
        panel.append(columns);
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
        if (!matches.length) empty(hitsBox, "没有匹配的节点。");
        return matches;
    }

    function renderNetwork(reframe = false) {
        if (!canvasGraph) return;
        const scoped = graphSelection();
        const context = graphContext = graphSelection(true);
        const available = new Map(context.nodes.map(node => [node.key, node]));
        const base = full ? scoped : overviewGraph(scoped);
        if (!available.has(focus)) focus = state.focus = null;
        if (!available.has(anchor)) anchor = state.anchor = null;
        for (const key of expanded) {
            if (!available.has(key)) expanded.delete(key);
        }
        const branches = new Map([...expanded].map(key => [key,
            focusGraph(context, key, selected.types.has("evidence"))]));
        const visible = expandedGraph(base, branches, available.get(anchor));
        if (focus && !visible.nodes.some(node => node.key === focus)) {
            focus = state.focus = null;
        }
        // In full mode there may still be semantic evidence outside the base graph.
        exitFocus.hidden = !focus && !expanded.size;
        overviewBtn.setAttribute("aria-pressed", String(!full));
        fullBtn.setAttribute("aria-pressed", String(full));
        updateEntityPicker(scoped);
        const present = new Set(visible.nodes.map(node => node.key));
        const hiddenNeighbors = new Set();
        for (const edge of context.edges) {
            const from = present.has(edge.from), to = present.has(edge.to);
            if (from && !to) hiddenNeighbors.add(edge.from);
            if (to && !from) hiddenNeighbors.add(edge.to);
            if (selected.types.has("evidence") && edge.evidence_keys?.some(key => available.has(key) && !present.has(key))) {
                if (from) hiddenNeighbors.add(edge.from);
                if (to) hiddenNeighbors.add(edge.to);
            }
        }
        canvasGraph.hiddenNeighbors = hiddenNeighbors;
        canvasGraph.isOverview = !full;
        canvasGraph.filteredTotal = Math.max(scoped.nodes.length, visible.nodes.length);
        canvasGraph.setGraph(visible, focus, {reframe});
    }

    function refresh() {
        updateSearchHits();
        if (mode === "network") renderNetwork(true);
        else drawLineage();
    }

    function changeMode(next) {
        if (next === "lineage" && mode === "network") lineageFocus = focus ?? lineageFocus;
        mode = state.mode = next;
        canvasGraph?.destroy();
        canvasGraph = null;
        body.replaceChildren();
        forceBtn.setAttribute("aria-pressed", String(mode === "network"));
        lineageBtn.setAttribute("aria-pressed", String(mode === "lineage"));
        const network = mode === "network";
        shell.toggleAttribute("data-observatory", network);
        display.hidden = search.hidden = layer.hidden = !network;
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
        canvas.setAttribute("aria-label", "三维知识关系图");
        canvas.setAttribute("aria-describedby", "graph-gestures");
        stage.append(canvas);
        const gestures = el("p", "拖动旋转 · 滚轮或双指捏合缩放 · 右键、Shift 或双指拖动平移 · 点击节点展开", "graph-gestures");
        gestures.id = "graph-gestures";
        const keyboard = el("span", "。方向键旋转，Shift 加方向键平移，加减号缩放，0 重置视角。可搜索节点，Enter 切换展开，Esc 退出聚焦。", "sr-only");
        gestures.append(keyboard);

        const dock = el("details", "", "graph-settings");
        dock.open = state.settingsOpen ?? false;
        dock.addEventListener("toggle", () => { state.settingsOpen = dock.open; });
        dock.append(el("summary", "图谱设置"));
        const dockBody = el("div", "", "graph-settings-body");

        const slidersBox = el("div", "", "stack");
        slidersBox.append(
            makeSlider("节点斥力", 400, 5400, 50, physicsParams.repulsion, val => {
                physicsParams.repulsion = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("连线距离", 35, 200, 5, physicsParams.linkDistance, val => {
                physicsParams.linkDistance = val;
                canvasGraph?.wake(0.65);
            }),
            makeSlider("节点大小", 0.6, 1.8, 0.1, physicsParams.nodeScale, val => {
                physicsParams.nodeScale = val;
                canvasGraph?.wake(0.15);
            }),
        );

        dockBody.append(
            makeChips(Object.keys(graph.color_legend), selected.colors, COLOR_NAMES, NODE_SWATCHES),
            makeChips(Object.keys(EDGE_NAMES), selected.types, EDGE_NAMES, EDGE_SWATCHES),
            slidersBox,
        );
        dock.append(dockBody);

        const status = el("span", "", "graph-status");
        status.setAttribute("role", "status");
        const actions = el("div", "", "graph-control-row graph-actions");
        actions.setAttribute("role", "group");
        actions.setAttribute("aria-label", "画布操作");
        const motion = matchMedia("(prefers-reduced-motion: reduce)");
        const cruise = button("星轨巡航", () => {
            const active = cruise.getAttribute("aria-pressed") !== "true";
            canvasGraph?.setCruise(active);
        });
        cruise.setAttribute("aria-pressed", "false");
        cruise.disabled = motion.matches;
        const refocus = button("回到焦点", () => {
            if (canvasGraph?.selected) canvasGraph.flyToSelection(canvasGraph.selected);
        });
        refocus.disabled = true;
        const pin = button("固定节点", () => canvasGraph?.togglePin());
        pin.disabled = true;
        pin.setAttribute("aria-pressed", "false");
        const zoomIn = button("+", () => canvasGraph?.zoomBy(1.28));
        zoomIn.setAttribute("aria-label", "放大");
        const zoomOut = button("−", () => canvasGraph?.zoomBy(1 / 1.28));
        zoomOut.setAttribute("aria-label", "缩小");
        actions.append(zoomOut, zoomIn,
            button("适配全局", () => canvasGraph?.fitView(true)),
            button("重置视角", () => canvasGraph?.resetView()),
            refocus, cruise, pin,
        );
        const telemetry = el("div", "", "graph-telemetry");
        const lens = el("span", "", "graph-lens");
        lens.setAttribute("aria-hidden", "true");
        telemetry.append(status, lens);
        stage.append(telemetry);
        dockBody.append(button("重新布局", () => canvasGraph?.reheat()));

        const playback = el("div", "", "graph-control-row graph-playback");
        playback.setAttribute("role", "group");
        playback.setAttribute("aria-label", "演化回放");
        const play = button("播放", () => canvasGraph?.togglePlayback(performance.now()));
        const speed = select(PLAYBACK_SPEEDS.map(value => [String(value), `${value}×`]),
            String(state.speed ?? DEFAULT_PLAYBACK_SPEED));
        speed.setAttribute("aria-label", "速度");
        speed.addEventListener("change", () => {
            state.speed = Number(speed.value);
            canvasGraph?.setPlaybackSpeed(state.speed, performance.now());
        });
        const range = input("range", "0");
        range.min = "0";
        range.step = "1";
        range.setAttribute("aria-label", "回放进度");
        range.addEventListener("input", () => canvasGraph?.seekPlayback(Number(range.value)));
        const progress = el("span", "", "graph-playback-count");
        progress.setAttribute("aria-hidden", "true");
        const rewind = button("返回当前图", () => {
            canvasGraph?.stopTimelapse();
            play.focus();
        });
        playback.append(el("strong", "演化回放"), play,
            field("速度", speed), range, progress, rewind);

        function updatePlayback(clock, total) {
            const active = clock ?? new GraphPlayback(total);
            range.max = String(active.steps);
            range.value = String(clock?.step ?? active.steps);
            const count = clock?.count ?? total;
            progress.textContent = `${count} / ${total}`;
            range.setAttribute("aria-valuetext", `${count} / ${total} 个节点`);
            play.disabled = range.disabled = !total;
            rewind.disabled = !clock;
            play.textContent = clock?.playing ? "暂停" : "播放";
            // Avoid announcing every animation frame through the graph's live status.
            status.setAttribute("aria-live", clock?.playing ? "off" : "polite");
        }

        const card = el("aside", "", "graph-node-card");
        card.setAttribute("aria-labelledby", "graph-dossier-title");
        card.hidden = true;
        let describedNode;
        let describedContext;
        let describedExpanded;
        const category = {capture: "采集项", episode: "情景事件", evidence: "来源证据",
            entity: "语义实体", memory: "正式记忆"};
        const label = (kind, value) => value && (labelFor?.(kind, value) ?? value);

        function describe(node) {
            const open = expanded.has(node?.key);
            refocus.disabled = pin.disabled = !node;
            pin.setAttribute("aria-pressed", String(Boolean(node?.pinned)));
            if (node === describedNode && open === describedExpanded && graphContext === describedContext) return;
            const changed = node !== describedNode;
            describedNode = node;
            describedContext = graphContext;
            describedExpanded = open;
            card.hidden = !node;
            card.replaceChildren();
            if (!node) return;
            if (changed) {
                card.scrollTop = 0;
                card.getAnimations().forEach(animation => animation.cancel());
                if (!motion.matches) card.animate(
                    [{opacity: 0.64, transform: "translateY(6px)"}, {opacity: 1, transform: "none"}],
                    {duration: 275, easing: "cubic-bezier(.2,.75,.3,1)"},
                );
            }
            card.style.setProperty("--star", NODE_SWATCHES[spectrumKey(node)]);
            const branch = focusGraph(graphContext, node.key, selected.types.has("evidence"));
            const neighbors = branch.edges.filter(edge => edge.from === node.key || edge.to === node.key);
            const count = branch.nodes.length - 1;

            const heading = el("header", "", "dossier-heading");
            const identity = el("div", "", "dossier-identity");
            identity.append(el("span", "", "dossier-star"));
            const title = el("h2", node.title);
            title.id = "graph-dossier-title";
            identity.append(title);
            const badges = el("div", "", "dossier-badges");
            const addBadge = value => {
                if (value && ![...badges.children].some(chip => chip.textContent === value)) {
                    badges.append(el("span", value));
                }
            };
            addBadge(category[node.layer]);
            addBadge(node.entity_type ?? label("type", node.type));
            addBadge(label("status", node.status));
            addBadge(node.project ?? node.projects?.join(" · "));
            heading.append(identity, badges);

            const commands = el("div", "", "dossier-actions");
            const expand = button(open ? "收拢子星团" : "展开子星团", () => {
                setFocus(node.key, null, true);
                card.querySelector("[aria-expanded]")?.focus({preventScroll: true});
            });
            expand.append(el("span", String(Math.max(0, count)), "dossier-count"));
            expand.disabled = count < 1;
            expand.setAttribute("aria-expanded", String(open));
            expand.setAttribute("aria-controls", "graph-stage");
            const id = node.raw_id ?? node.id;
            const feedback = el("span", "", "dossier-feedback");
            feedback.setAttribute("role", "status");
            const copy = (title, value) => button(title, async () => {
                try {
                    await navigator.clipboard.writeText(value);
                    feedback.textContent = "已复制";
                } catch {
                    feedback.textContent = "复制失败，可手动选择档案标识。";
                }
            });
            commands.append(expand, button("环绕聚焦", () => canvasGraph?.flyToSelection(node)));
            if (node.path) commands.append(copy("复制路径", node.path));
            if (id && id !== node.path) commands.append(copy("复制 ID", id));
            const hasNote = node.layer !== "entity" && (node.path || node.layer === "episode" || node.key.startsWith("inbox/"));
            if (hasNote) commands.append(button("查看全文", event => inspect(byKey.get(node.key), event.currentTarget)));
            card.append(heading, commands, feedback);
            if (node.path) card.append(el("p", node.path, "dossier-reference"));
            if (id && id !== node.path) card.append(el("p", id, "dossier-reference"));

            const summary = el("div", "", "dossier-summary");
            if (hasNote) {
                card.append(el("h3", "记忆摘要", "dossier-section-title"), summary);
                summary.textContent = "正在读取…";
                ui.fetchNote(byKey.get(node.key)).then(note => {
                    if (!summary.isConnected) return;
                    const meta = note.frontmatter ?? {};
                    addBadge(label("scope", meta.scope));
                    if (meta.verification) addBadge(label("verification", meta.verification));
                    const content = typeof meta.summary === "string" ? meta.summary : String(note.body ?? "").trim();
                    const excerpt = content.length > 760 ? content.slice(0, 760).trimEnd() + "…" : content;
                    summary.replaceChildren(excerpt ? ui.markdown(excerpt) : el("p", "此条记忆没有正文。"));
                }).catch(() => {
                    if (summary.isConnected) summary.textContent = "暂时无法读取摘要，可通过查看全文重试。";
                });
            } else if (node.layer === "entity") {
                card.append(el("p", `关联 ${node.evidence_count ?? 0} 张证据卡片`, "dossier-reference"));
            }

            card.append(el("h3", "星际邻域", "dossier-section-title"));
            if (!neighbors.length) {
                card.append(el("p", "当前筛选范围内没有直接关系。", "dossier-reference"));
                return;
            }
            const list = el("ul", "", "dossier-connections");
            for (const edge of neighbors) {
                const outgoing = edge.from === node.key;
                const peer = byKey.get(outgoing ? edge.to : edge.from);
                const item = el("li");
                const jump = button("", event => {
                    setFocus(peer.key, event.currentTarget);
                    stage.scrollIntoView({block: "nearest", behavior: motion.matches ? "instant" : "smooth"});
                }, "dossier-jump");
                const dot = el("span", "", "dossier-peer-star");
                dot.style.setProperty("--peer-star", NODE_SWATCHES[spectrumKey(peer)]);
                const details = el("span", "", "dossier-peer");
                details.append(el("strong", peer.title),
                    el("small", `${outgoing ? "出向" : "入向"} · ${edgeName(edge)}`));
                const arrow = el("span", "↗", "dossier-jump-icon");
                arrow.setAttribute("aria-hidden", "true");
                jump.append(dot, details, arrow);
                item.append(jump);
                if (edge.evidence_refs?.length) {
                    const details = el("details", "", "dossier-evidence");
                    details.append(el("summary", edge.inferred ? "推断依据" : "关系依据"));
                    for (const ref of edge.evidence_refs) details.append(el("div", ref));
                    item.append(details);
                }
                list.append(item);
            }
            card.append(list);
        }
        const workspace = el("div", "", "graph-workspace");
        stage.id = "graph-stage";
        const viewport = el("div", "", "graph-viewport");
        viewport.append(stage, card);
        workspace.append(playback, actions, viewport, gestures, dock);
        body.append(workspace);

        canvasGraph = new SpatialGraph(canvas, graph, status, {
            positions: state.positions,
            savedView: state.savedView,
            params: physicsParams,
            speed: () => state.speed ?? DEFAULT_PLAYBACK_SPEED,
            onPlayback: updatePlayback,
            pinnedText: "已固定",
            reduceMotion: motion.matches,
            category: node => category[node.layer] ?? (labelFor?.("type", node.type) || ""),
            onCruiseChange: active => cruise.setAttribute("aria-pressed", String(active)),
            labelObstacle: () => {
                if (card.hidden || getComputedStyle(card).position !== "absolute") return null;
                const panel = card.getBoundingClientRect();
                const bounds = canvas.getBoundingClientRect();
                return {x: panel.left - bounds.left - 5, y: panel.top - bounds.top - 5,
                    w: panel.width + 10, h: panel.height + 10};
            },
            counts: (n, e) => {
                const total = canvasGraph?.filteredTotal ?? n;
                return canvasGraph?.isOverview && n < total && !canvasGraph?.timelapse
                    ? `${n} / ${total} 个节点 · ${e} 条关系`
                    : `${n} 个节点 · ${e} 条关系`;
            },
            inspect: node => setFocus(node.key, canvas, true),
            clearFocus,
            describe,
            onViewChange: v => {
                state.savedView = v;
                const scale = canvasGraph?.focal;
                if (!scale) return;
                const value = `${(scale / v.distance).toFixed(2)}×`;
                if (lens.textContent !== value) lens.textContent = value;
            },
        });
        const spatial = canvasGraph;
        motion.addEventListener("change", () => {
            spatial.options.reduceMotion = motion.matches;
            cruise.disabled = motion.matches;
            if (motion.matches) spatial.setCruise(false);
            spatial.startLoop();
        }, {signal: spatial.events.signal});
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
        if (event.key !== "Escape" || (!focus && !expanded.size) || mode !== "network" || event.isComposing) return;
        event.preventDefault();
        if (event.target === exitFocus || event.target.closest(".graph-node-card")) {
            canvasGraph?.canvas.focus({preventScroll: true});
        }
        clearFocus();
    });
    entities.addEventListener("change", () => entities.value ? setFocus(entities.value) : clearFocus());
    layer.addEventListener("change", () => {
        state.layer = layer.value;
        refresh();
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
    const themeObserver = new MutationObserver(() => canvasGraph?.repaintTheme());
    themeObserver.observe(document.documentElement, {attributeFilter: ["data-theme"]});
    return () => {
        canvasGraph?.destroy();
        themeObserver.disconnect();
    };
}
