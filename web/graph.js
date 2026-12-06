const EDGE_COLORS = {evidence: "#b18437", supersedes: "#34a878", wikilink: "#8393ac", conflict: "#e16a7c"};
const EDGE_NAMES = {
    evidence: ["证据", "Evidence"], supersedes: ["替代", "Supersedes"],
    wikilink: ["双链", "Wikilink"], conflict: ["冲突", "Conflict"],
};
const COLOR_NAMES = {
    core: ["核心记忆", "Core"], project: ["项目与决策", "Projects & decisions"],
    inbox: ["待审与来源", "Review & sources"], restricted: ["敏感", "Restricted"],
    history: ["历史版本", "History"], hub: ["主题", "Topics"],
};

export function filterGraph(graph, {colors, types, project, sensitivity} = {}) {
    const nodes = graph.nodes.filter(node => (!colors || colors.has(node.color_group))
        && (!project || node.project === project) && (!sensitivity || node.sensitivity === sensitivity));
    const keys = new Set(nodes.map(node => node.key));
    return {nodes, edges: graph.edges.filter(edge => keys.has(edge.from) && keys.has(edge.to)
        && (!types || types.has(edge.type)))};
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

function partition(nodes, x, y, size, depth = 0) {
    const mass = nodes.length;
    let cx = 0;
    let cy = 0;
    for (const node of nodes) {
        cx += node.x;
        cy += node.y;
    }
    const cell = {x, y, size, mass, cx: cx / mass, cy: cy / mass};
    if (mass <= 4 || depth >= 14) {
        cell.nodes = nodes;
        return cell;
    }
    const half = size / 2;
    const groups = [[], [], [], []];
    for (const node of nodes) {
        const column = Number(node.x >= x + half);
        const row = Number(node.y >= y + half);
        groups[column + row * 2].push(node);
    }
    cell.children = groups.flatMap((group, i) => group.length
        ? [partition(group, x + (i % 2) * half, y + Math.floor(i / 2) * half, half, depth + 1)] : []);
    return cell;
}

function repel(node, cell, alpha) {
    function push(x, y, mass) {
        const dx = node.x - x;
        const dy = node.y - y;
        const squared = dx * dx + dy * dy + 25;
        const strength = Math.min(2.2, (1100 * mass) / (squared * Math.sqrt(squared))) * alpha;
        node.vx += dx * strength;
        node.vy += dy * strength;
    }
    if (cell.nodes) {
        for (const peer of cell.nodes) {
            if (peer !== node) push(peer.x, peer.y, 1);
        }
        return;
    }
    const contains = node.x >= cell.x && node.x <= cell.x + cell.size
        && node.y >= cell.y && node.y <= cell.y + cell.size;
    const distance = Math.hypot(node.x - cell.cx, node.y - cell.cy);
    if (!contains && cell.size < .84 * distance) push(cell.cx, cell.cy, cell.mass);
    else for (const child of cell.children) repel(node, child, alpha);
}

function radius(node) {
    return Math.min(13, 4.1 + Math.sqrt(node.degree) * 1.4);
}

class CanvasGraph {
    constructor(canvas, graph, status, options) {
        this.canvas = canvas;
        this.context = canvas.getContext("2d");
        this.status = status;
        this.options = options;
        this.positions = new Map();
        graph.nodes.forEach((node, index) => {
            const angle = index * Math.PI * (3 - Math.sqrt(5));
            const distance = 20 * Math.sqrt(index + 1);
            const prior = options.positions?.get(node.key);
            this.positions.set(node.key, {...node, x: prior?.x ?? distance * Math.cos(angle),
                y: prior?.y ?? distance * Math.sin(angle), vx: 0, vy: 0, pinned: prior?.pinned ?? false});
        });
        this.view = {x: 0, y: 0, scale: Math.max(.24, Math.min(1, 15 / Math.sqrt(graph.nodes.length)))};
        this.frame = 0;
        this.events = new AbortController();
        this.observer = new ResizeObserver(() => this.resize());
        this.observer.observe(canvas);
        this.bind();
    }

    resize() {
        const bounds = this.canvas.getBoundingClientRect();
        if (!bounds.width || !bounds.height) return;
        this.width = bounds.width;
        this.height = bounds.height;
        this.dpr = Math.min(2, window.devicePixelRatio || 1);
        this.canvas.width = Math.round(this.width * this.dpr);
        this.canvas.height = Math.round(this.height * this.dpr);
        this.drawSoon();
    }

    setGraph(graph) {
        this.nodes = graph.nodes.map(node => this.positions.get(node.key));
        this.edges = graph.edges.map(edge => (
            {...edge, a: this.positions.get(edge.from), b: this.positions.get(edge.to)}
        ));
        if (!this.nodes.includes(this.hover)) this.hover = null;
        if (!this.nodes.includes(this.selected)) this.selected = null;
        this.alpha = 1;
        this.spotlight();
    }

    spotlight() {
        const focus = this.hover ?? this.selected;
        this.near = focus && neighborhood(this.edges, focus.key, this.options.hops());
        this.status.textContent = focus
            ? [focus.title, this.options.connections(this.near.size - 1), focus.pinned && this.options.pinned]
                .filter(Boolean).join(" · ")
            : this.options.counts(this.nodes.length, this.edges.length);
        this.drawSoon();
    }

    advance() {
        if (this.alpha < .015 || !this.nodes.length) return false;
        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;
        for (const node of this.nodes) {
            minX = Math.min(minX, node.x);
            minY = Math.min(minY, node.y);
            maxX = Math.max(maxX, node.x);
            maxY = Math.max(maxY, node.y);
        }
        const tree = partition(this.nodes, minX - 1, minY - 1, Math.max(maxX - minX, maxY - minY) + 2);
        for (const node of this.nodes) {
            if (node.pinned || this.drag?.node === node) continue;
            repel(node, tree, this.alpha);
            node.vx -= node.x * .003 * this.alpha;
            node.vy -= node.y * .003 * this.alpha;
        }
        for (const {a, b, type} of this.edges) {
            const dx = b.x - a.x;
            const dy = b.y - a.y;
            const distance = Math.max(1, Math.hypot(dx, dy));
            const spring = (distance - (type === "conflict" ? 94 : 67)) * .018 * this.alpha / distance;
            a.vx += dx * spring;
            a.vy += dy * spring;
            b.vx -= dx * spring;
            b.vy -= dy * spring;
        }
        for (const node of this.nodes) {
            if (node.pinned || this.drag?.node === node) {
                node.vx = node.vy = 0;
                continue;
            }
            node.vx *= .78;
            node.vy *= .78;
            node.x += Math.max(-18, Math.min(18, node.vx));
            node.y += Math.max(-18, Math.min(18, node.vy));
        }
        this.alpha *= .975;
        return true;
    }

    drawSoon() {
        if (this.frame) return;
        this.frame = requestAnimationFrame(() => {
            this.frame = 0;
            if (!this.width || !this.nodes) return;
            const moving = this.advance();
            if (this.destination) {
                const {x, y, scale} = this.destination;
                const fraction = this.options.reduceMotion ? 1 : .2;
                this.view.x += (x - this.view.x) * fraction;
                this.view.y += (y - this.view.y) * fraction;
                this.view.scale += (scale - this.view.scale) * fraction;
                if (Math.hypot(x - this.view.x, y - this.view.y) < .4 && Math.abs(scale - this.view.scale) < .002) {
                    this.view = this.destination;
                    this.destination = null;
                }
            }
            this.draw();
            if (moving || this.destination) this.drawSoon();
        });
    }

    draw() {
        const {context: ctx, dpr, width, height, near} = this;
        const {x, y, scale} = this.view;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, width, height);
        ctx.translate(width / 2 + x, height / 2 + y);
        ctx.scale(scale, scale);
        ctx.lineWidth = 1 / scale;
        for (const {a, b, type} of this.edges) {
            ctx.globalAlpha = near && !(near.has(a.key) && near.has(b.key)) ? .12 : .67;
            ctx.strokeStyle = EDGE_COLORS[type];
            ctx.setLineDash(type === "conflict" ? [5 / scale, 4 / scale] : []);
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
            if (type === "supersedes") {
                const angle = Math.atan2(b.y - a.y, b.x - a.x);
                const tipX = b.x - Math.cos(angle) * (radius(b) + 2 / scale);
                const tipY = b.y - Math.sin(angle) * (radius(b) + 2 / scale);
                const head = 7 / scale;
                ctx.fillStyle = EDGE_COLORS[type];
                ctx.beginPath();
                ctx.moveTo(tipX, tipY);
                ctx.lineTo(tipX - Math.cos(angle - .5) * head, tipY - Math.sin(angle - .5) * head);
                ctx.lineTo(tipX - Math.cos(angle + .5) * head, tipY - Math.sin(angle + .5) * head);
                ctx.fill();
            }
        }
        ctx.setLineDash([]);
        const ink = getComputedStyle(this.canvas).getPropertyValue("--ink").trim();
        for (const node of this.nodes) {
            ctx.globalAlpha = near && !near.has(node.key) ? .18 : .96;
            ctx.beginPath();
            ctx.arc(node.x, node.y, radius(node), 0, Math.PI * 2);
            ctx.fillStyle = node.color_hex;
            ctx.fill();
            if (node.pinned || node === this.selected || node === this.hover) {
                ctx.strokeStyle = ink;
                ctx.lineWidth = 1.7 / scale;
                ctx.stroke();
            }
        }
        ctx.fillStyle = ink;
        ctx.font = (11.5 / scale) + "px system-ui";
        for (const node of this.nodes) {
            if (node !== this.hover && node !== this.selected && (scale < 1.18 || near || this.nodes.length > 120)) continue;
            ctx.globalAlpha = 1;
            const label = node.title.length > 45 ? node.title.slice(0, 43) + "…" : node.title;
            ctx.fillText(label, node.x + radius(node) + 4 / scale, node.y + 4 / scale);
        }
        ctx.globalAlpha = 1;
    }

    locate(key) {
        const node = this.positions.get(key);
        if (!node || !this.nodes.includes(node)) return false;
        this.selected = node;
        this.hover = null;
        const scale = Math.max(.95, this.view.scale);
        // Freeze the layout at its current positions so the fly-to endpoint
        // remains attached to the selected node while the camera eases in.
        this.alpha = 0;
        this.destination = {x: -node.x * scale, y: -node.y * scale, scale};
        this.spotlight();
        return true;
    }

    togglePin(node = this.selected) {
        if (!node) return;
        node.pinned = !node.pinned;
        if (!node.pinned) this.alpha = .35;
        this.spotlight();
    }

    bind() {
        const canvas = this.canvas;
        const on = (type, listener, options = {}) => canvas.addEventListener(
            type, listener, {...options, signal: this.events.signal},
        );
        const point = event => {
            const bounds = canvas.getBoundingClientRect();
            return {x: event.clientX - bounds.left - this.width / 2, y: event.clientY - bounds.top - this.height / 2};
        };
        const world = ({x, y}) => ({x: (x - this.view.x) / this.view.scale, y: (y - this.view.y) / this.view.scale});
        const hit = position => {
            const {x, y} = world(position);
            let closest = null;
            let distance = Infinity;
            for (const node of this.nodes) {
                const d = Math.hypot(node.x - x, node.y - y);
                if (d < distance && d < radius(node) + 5 / this.view.scale) {
                    distance = d;
                    closest = node;
                }
            }
            return closest;
        };
        on("wheel", event => {
            event.preventDefault();
            this.destination = null;
            const cursor = point(event);
            const target = world(cursor);
            const scale = Math.max(.1, Math.min(5, this.view.scale * Math.exp(-event.deltaY * .0015)));
            this.view = {scale, x: cursor.x - target.x * scale, y: cursor.y - target.y * scale};
            this.drawSoon();
        }, {passive: false});
        on("pointerdown", event => {
            if (event.button !== 0 || this.drag) return;
            this.destination = null;
            const position = point(event);
            const node = hit(position);
            const target = world(position);
            this.drag = {node, position, pointer: event.pointerId, moved: false,
                offsetX: node ? node.x - target.x : this.view.x,
                offsetY: node ? node.y - target.y : this.view.y};
            canvas.setPointerCapture(event.pointerId);
        });
        on("pointermove", event => {
            const position = point(event);
            const drag = this.drag;
            if (!drag) {
                const node = hit(position);
                if (node !== this.hover) {
                    this.hover = node;
                    this.spotlight();
                }
                return;
            }
            if (event.pointerId !== drag.pointer) return;
            const x = position.x - drag.position.x;
            const y = position.y - drag.position.y;
            drag.moved ||= Math.hypot(x, y) > 3;
            if (!drag.moved) return;
            if (drag.node) {
                const target = world(position);
                drag.node.x = target.x + drag.offsetX;
                drag.node.y = target.y + drag.offsetY;
                drag.node.pinned = true;
                this.selected = drag.node;
                this.alpha = .4;
                this.spotlight();
            } else {
                this.view.x = drag.offsetX + x;
                this.view.y = drag.offsetY + y;
                this.drawSoon();
            }
        });
        on("pointerup", event => {
            if (this.drag?.pointer !== event.pointerId) return;
            const {node, moved} = this.drag;
            this.drag = null;
            if (!moved) {
                this.selected = node;
                if (node) this.options.inspect(node);
                this.spotlight();
            }
        });
        on("lostpointercapture", () => { this.drag = null; });
        on("pointerleave", () => { this.hover = null; this.spotlight(); });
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
        });
    }

    destroy() {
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
    const controls = el("div", "", "toolbar");
    const filters = el("div", "", "stack");
    const searchResults = el("div", "", "actions");
    const body = el("div");
    parent.append(controls, filters, searchResults, body);
    let canvasGraph;
    let focus = state.focus;
    let mode = state.mode ?? "network";
    let hops = state.hops ?? 2;
    const selected = state.filters ??= {
        colors: new Set(Object.keys(graph.color_legend)), types: new Set(Object.keys(EDGE_NAMES)),
    };
    const search = input("search", state.search ?? "");
    const project = select([...new Set(graph.nodes.map(node => node.project).filter(Boolean))].sort(), state.project ?? "",
        t("全部项目", "All projects"));
    const levels = select([...new Set(graph.nodes.map(node => node.sensitivity).filter(Boolean))], state.sensitivity ?? "",
        t("全部敏感度", "All sensitivity levels"));
    const hop = select(["1", "2", "3"], String(hops));
    const forceButton = button(t("力导向图谱", "Force-directed"), () => changeMode("network"));
    const lineageButton = button(t("多跳血缘", "Lineage"), () => changeMode("lineage"));
    controls.append(forceButton, lineageButton, field(t("查找节点", "Find node"), search, "search"),
        field(t("项目", "Project"), project), field(t("敏感度", "Sensitivity"), levels),
        field(t("聚焦跳数", "Spotlight hops"), hop));

    function chips(values, set, names, swatches = {}) {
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
                chip.prepend(dot);
            }
            row.append(chip);
        }
        return row;
    }

    filters.append(chips(Object.keys(graph.color_legend), selected.colors, COLOR_NAMES, graph.color_legend),
        chips(Object.keys(EDGE_NAMES), selected.types, EDGE_NAMES, EDGE_COLORS));

    function graphSelection() {
        return filterGraph(graph, {...selected, project: project.value, sensitivity: levels.value});
    }

    function setFocus(key, open = false) {
        focus = state.focus = key;
        if (mode === "network") canvasGraph.locate(key);
        else drawLineage();
        const node = byKey.get(key);
        if (open && node) inspect(node);
    }

    function searchNodes() {
        searchResults.replaceChildren();
        const query = search.value.trim().toLocaleLowerCase();
        state.search = search.value;
        if (!query) return [];
        const matches = graphSelection().nodes.filter(node => [node.title, node.id, node.path]
            .some(value => String(value ?? "").toLocaleLowerCase().includes(query))).slice(0, 8);
        for (const node of matches) searchResults.append(button(node.title, () => setFocus(node.key)));
        if (!matches.length) empty(searchResults, t("当前筛选内没有匹配节点。", "No matching nodes in the current filters."));
        return matches;
    }

    function drawLineage() {
        body.replaceChildren();
        const view = graphSelection();
        const visible = new Set(view.nodes.map(node => node.key));
        const allowed = edge => visible.has(edge.from) && visible.has(edge.to);
        const typed = {slice: "evidence", evidence: "evidence", supersede: "supersedes",
            cite: "wikilink", target: "wikilink"};
        const edges = data.lineage.edges.filter(edge => allowed(edge)
            && (!typed[edge.kind] || selected.types.has(typed[edge.kind])));
        const pairs = new Set(edges.filter(edge => ["evidence", "slice"].includes(edge.kind))
            .map(edge => JSON.stringify([edge.to, edge.from])));
        for (const edge of view.edges) {
            if (edge.type === "evidence" && !pairs.has(JSON.stringify([edge.from, edge.to]))) {
                edges.push({from: edge.to, to: edge.from, label: "提供依据", label_en: "Evidence for"});
            }
        }
        if (!visible.has(focus)) {
            const withEdges = edges[0]?.to;
            focus = withEdges ?? view.nodes[0]?.key;
        }
        if (!focus) return empty(body, t("没有可见节点。", "No visible nodes."));
        const panel = el("section", "", "section stack");
        panel.append(el("h2", byKey.get(focus).title), button(t("打开检查器", "Open Inspector"), () => inspect(byKey.get(focus))));
        const picker = select(view.nodes.map(node => [node.key, node.title]), focus);
        picker.addEventListener("change", () => setFocus(picker.value));
        panel.append(field(t("查看节点", "Center node"), picker));
        const columns = el("div", "", "grid");
        for (const [direction, label] of [["in", t("上游来源与前代", "Upstream sources & predecessors")],
            ["out", t("下游引用与后代", "Downstream references & successors")]]) {
            const column = el("div", "", "card");
            column.append(el("h3", label));
            const branches = lineageBranches(edges, focus, hops, direction);
            function branchList(items) {
                const list = el("ul", "", "tree-list");
                for (const branch of items) {
                    const node = byKey.get(branch.key);
                    const row = el("li");
                    row.append(el("small", t(branch.edge.label, branch.edge.label_en) + " · ", "muted"),
                        button(node.title, () => inspect(node), "note-link"));
                    if (branch.children.length) row.append(branchList(branch.children));
                    list.append(row);
                }
                return list;
            }
            if (branches.length) column.append(branchList(branches));
            else empty(column);
            columns.append(column);
        }
        panel.append(columns);
        body.append(panel);
    }

    function refresh() {
        searchNodes();
        if (mode === "network") canvasGraph.setGraph(graphSelection());
        else drawLineage();
    }

    function changeMode(next) {
        mode = state.mode = next;
        canvasGraph?.destroy();
        canvasGraph = null;
        body.replaceChildren();
        forceButton.setAttribute("aria-pressed", String(mode === "network"));
        lineageButton.setAttribute("aria-pressed", String(mode === "lineage"));
        forceButton.classList.toggle("selected", mode === "network");
        lineageButton.classList.toggle("selected", mode === "lineage");
        if (mode === "network") {
            const toolbar = el("div", "", "actions");
            toolbar.append(button(t("居中全图", "Reset view"), () => {
                canvasGraph.selected = null;
                focus = state.focus = null;
                canvasGraph.destination = {x: 0, y: 0, scale: Math.max(.24, Math.min(1, 15 / Math.sqrt(canvasGraph.nodes.length)))};
                canvasGraph.spotlight();
            }), button(t("固定 / 解除选中节点", "Pin / unpin selection"), () => canvasGraph.togglePin()),
            button(t("检查选中节点", "Inspect selection"), () => {
                if (canvasGraph.selected) inspect(canvasGraph.selected);
            }));
            const stage = el("div", "", "graph-stage");
            const canvas = el("canvas");
            canvas.tabIndex = 0;
            canvas.setAttribute("aria-label", t("知识图谱。键入搜索可定位节点。", "Knowledge graph. Find a node using search."));
            const status = el("span", "", "graph-status badge");
            stage.append(canvas, status);
            body.append(toolbar, stage);
            canvasGraph = new CanvasGraph(canvas, graph, status, {
                positions: state.positions,
                hops: () => hops, pinned: t("已固定", "Pinned"), reduceMotion: matchMedia("(prefers-reduced-motion: reduce)").matches,
                counts: (nodes, edges) => t(nodes + " 个节点 · " + edges + " 条关系", nodes + " nodes · " + edges + " edges"),
                connections: count => t(count + " 个邻居", count + " neighbors"),
                inspect: node => { focus = state.focus = node.key; inspect(node); },
            });
            state.positions = canvasGraph.positions;
            canvasGraph.setGraph(graphSelection());
            if (focus) canvasGraph.locate(focus);
        } else drawLineage();
    }

    search.addEventListener("input", () => {
        const first = searchNodes()[0];
        if (first) setFocus(first.key);
        else if (mode === "network") {
            canvasGraph.selected = null;
            canvasGraph.spotlight();
        }
    });
    search.addEventListener("keydown", event => {
        if (event.key === "Enter" && focus && search.value.trim()) setFocus(focus, true);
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
        if (mode === "network") canvasGraph.spotlight();
        else drawLineage();
    });
    changeMode(mode);
    searchNodes();
    const theme = new MutationObserver(() => canvasGraph?.drawSoon());
    theme.observe(document.documentElement, {attributeFilter: ["data-theme"]});
    return () => { canvasGraph?.destroy(); theme.disconnect(); };
}
