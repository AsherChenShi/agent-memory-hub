// Camera-space +z points toward the viewer. Distances and forces are in world units.
export const identity = [0, 0, 0, 1];
export const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
export const mix = (a, b, t) => a + (b - a) * t;
export const blend = (a, b, t) => a.map((value, index) => mix(value, b[index], t));
export const subtract = (a, b) => a.map((value, index) => value - b[index]);
export const dot = (a, b) => a.reduce((sum, value, index) => sum + value * b[index], 0);
const TAU = 2 * Math.PI;

export function axisAngle([x, y, z], angle) {
    const s = Math.sin(angle / 2);
    return [x * s, y * s, z * s, Math.cos(angle / 2)];
}

export function compose([x, y, z, w], [a, b, c, d]) {
    const rotation = [w * a + x * d + y * c - z * b, w * b - x * c + y * d + z * a,
        w * c + x * b - y * a + z * d, w * d - x * a - y * b - z * c];
    const norm = Math.hypot(...rotation);
    return rotation.map(value => value / norm);
}

export function rotate([x, y, z, w], [a, b, c]) {
    const i = 2 * (y * c - z * b);
    const j = 2 * (z * a - x * c);
    const k = 2 * (x * b - y * a);
    return [a + w * i + y * k - z * j, b + w * j + z * i - x * k, c + w * k + x * j - y * i];
}

export function unrotate([x, y, z, w], point) {
    return rotate([-x, -y, -z, w], point);
}

// Integrate relative motion in the current camera frame, even after crossing a pole.
export function orbit(rotation, dx, dy, diameter) {
    const length = Math.hypot(dx, dy);
    if (!length) return rotation;
    return compose(axisAngle([-dy / length, dx / length, 0], TAU * length / diameter), rotation);
}

export function interpolateRotation(a, b, t) {
    const cosine = dot(a, b);
    const target = cosine < 0 ? b.map(value => -value) : b;
    const angle = Math.acos(clamp(Math.abs(cosine), 0, 1));
    if (angle < 0.002) {
        const result = blend(a, target, t);
        const norm = Math.hypot(...result);
        return result.map(value => value / norm);
    }
    const weight = Math.sin(angle);
    return a.map((value, i) => (value * Math.sin((1 - t) * angle) + target[i] * Math.sin(t * angle)) / weight);
}

export function project(point, camera, focal, width, height) {
    const [x, y, z] = rotate(camera.rotation, subtract(point, camera.center));
    const depth = camera.distance - z;
    if (depth < 12) return null;
    const scale = focal / depth;
    return {x: width / 2 + x * scale, y: height / 2 + y * scale, depth, scale};
}

export function zoomCamera(camera, distance, x, y, focal) {
    const delta = camera.distance - distance;
    const offset = unrotate(camera.rotation, [x * delta / focal, y * delta / focal, 0]);
    return {...camera, distance, center: camera.center.map((value, i) => value + offset[i])};
}

export function fitDistance(points, center, rotation, focal, width, height, margin = 28) {
    const horizontal = focal / Math.max(18, width * 0.43 - margin);
    const vertical = focal / Math.max(18, height * 0.43 - margin);
    let distance = focal * 0.66;
    for (const point of points) {
        const [x, y, z] = rotate(rotation, subtract(point, center));
        distance = Math.max(distance, z + Math.max(Math.abs(x) * horizontal, Math.abs(y) * vertical) + 32);
    }
    return distance;
}

export function bloomProgress(t) {
    if (t >= 1) return 1;
    return 1 - Math.exp(-6 * t) * (Math.cos(8 * t) + 0.75 * Math.sin(8 * t));
}

function hash(text) {
    let value = 2166136261;
    for (let i = 0; i < text.length; i++) value = Math.imul(value ^ text.charCodeAt(i), 16777619);
    return (value >>> 0) / 2 ** 32;
}

export function sphere(index, count) {
    const z = 1 - 2 * (index + 0.5) / count;
    const angle = index * Math.PI * (3 - Math.sqrt(5));
    const radius = Math.sqrt(1 - z * z);
    return [radius * Math.cos(angle), radius * Math.sin(angle), z];
}

export function seedPosition(node, index, count) {
    const group = hash(node.project || node.color_group || node.layer || node.key);
    const extent = Math.max(88, Math.cbrt(count) * 58);
    const radius = extent * (node.color_group === "hub" ? 0.34 : node.layer === "entity" ? 0.58 : 1);
    const offset = sphere(index, count);
    const z = 2 * group - 1;
    const planar = Math.sqrt(1 - z * z);
    const axis = [planar * Math.cos(group * 173), planar * Math.sin(group * 173), z];
    return axis.map((value, i) => radius * (0.62 * value + 0.49 * offset[i]));
}

function octree(nodes, min, size, depth = 0) {
    let x = 0, y = 0, z = 0;
    for (const node of nodes) {
        x += node.x;
        y += node.y;
        z += node.z;
    }
    const mass = nodes.length;
    const cell = {x: x / mass, y: y / mass, z: z / mass, size, mass, nodes};
    if (mass <= 6 || depth >= 14) return cell;
    const half = size / 2;
    const mid = min.map(value => value + half);
    const bins = Array.from({length: 8}, () => []);
    for (const node of nodes) {
        const index = Number(node.x >= mid[0]) | (Number(node.y >= mid[1]) << 1)
            | (Number(node.z >= mid[2]) << 2);
        bins[index].push(node);
    }
    cell.children = bins.flatMap((bin, index) => bin.length
        ? [octree(bin, min.map((value, axis) => value + (index & (1 << axis) ? half : 0)), half, depth + 1)] : []);
    cell.min = min;
    return cell;
}

function push(node, x, y, z, mass, charge) {
    const dx = node.x - x, dy = node.y - y, dz = node.z - z;
    const squared = dx * dx + dy * dy + dz * dz + 144;
    const force = charge * mass / (squared * Math.sqrt(squared));
    node.vx += dx * force;
    node.vy += dy * force;
    node.vz += dz * force;
}

function repel(node, cell, charge) {
    if (!cell.children) {
        for (const peer of cell.nodes) {
            if (peer !== node) push(node, peer.x, peer.y, peer.z, 1, charge);
        }
        return;
    }
    const [x, y, z] = cell.min;
    const outside = node.x < x || node.x > x + cell.size || node.y < y || node.y > y + cell.size
        || node.z < z || node.z > z + cell.size;
    const dx = node.x - cell.x, dy = node.y - cell.y, dz = node.z - cell.z;
    if (outside && cell.size ** 2 < 0.75 * (dx * dx + dy * dy + dz * dz)) {
        push(node, cell.x, cell.y, cell.z, cell.mass, charge);
    } else {
        for (const child of cell.children) repel(node, child, charge);
    }
}

export function stepForces(nodes, edges, {repulsion, linkDistance, gravity}, heat, focus) {
    if (!nodes.length) return;
    let extent = 1;
    for (const n of nodes) extent = Math.max(extent, Math.abs(n.x), Math.abs(n.y), Math.abs(n.z));
    const tree = octree(nodes, [-extent, -extent, -extent], 2 * extent);
    for (const n of nodes) {
        repel(n, tree, repulsion * heat);
        n.vx -= (n.x * gravity + (n.x - n.seed[0]) * 0.003) * heat;
        n.vy -= (n.y * gravity + (n.y - n.seed[1]) * 0.003) * heat;
        n.vz -= (n.z * gravity + (n.z - n.seed[2]) * 0.003) * heat;
    }
    for (const {a, b, edge_layer} of edges) {
        const dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z;
        const length = Math.hypot(dx, dy, dz) || 1;
        const spring = (length - linkDistance * (edge_layer === "concept" ? 0.9 : 1.1))
            * 0.034 * heat / length;
        a.vx += dx * spring;
        a.vy += dy * spring;
        a.vz += dz * spring;
        b.vx -= dx * spring;
        b.vy -= dy * spring;
        b.vz -= dz * spring;
    }
    for (const n of nodes) {
        if (n.pinned || n === focus) {
            n.vx = n.vy = n.vz = 0;
            continue;
        }
        n.x += n.vx = clamp(n.vx * 0.78, -22, 22);
        n.y += n.vy = clamp(n.vy * 0.78, -22, 22);
        n.z += n.vz = clamp(n.vz * 0.78, -22, 22);
    }
}

export function expandedGraph(base, branches, anchor) {
    const keys = new Map(base.nodes.map(node => [node.key, node]));
    const owners = new Map();
    const edges = new Map();
    const add = edge => edges.set(JSON.stringify([edge.from, edge.to, edge.type, edge.relation_type,
        edge.edge_layer]), edge);
    if (anchor) keys.set(anchor.key, anchor);
    for (const edge of base.edges) add(edge);
    // Map iteration also visits newly revealed nodes. Unreachable branches can't keep descendants alive.
    for (const key of keys.keys()) {
        const branch = branches.get(key);
        if (!branch) continue;
        for (const node of branch.nodes) {
            if (keys.has(node.key)) continue;
            keys.set(node.key, node);
            owners.set(node.key, key);
        }
        for (const edge of branch.edges) add(edge);
    }
    return {nodes: [...keys.values()], edges: [...edges.values()], owners};
}

// Fixed celestial coordinates keep the backdrop continuous through a full orbit.
export function observatoryStars(count = 600) {
    return Array.from({length: count}, (_, index) => {
        const phase = ((index * 1277) % 997) / 997;
        const shell = index % 3;
        const direction = sphere(index, count);
        const radius = [1550, 3600, 8500][shell] * (0.9 + phase * 0.22);
        return {point: direction.map(value => value * radius), shell, phase,
            size: 0.65 + phase ** 5 * 1.6};
    });
}

export function starProjection(star, camera, width, height) {
    // Compress dolly and pan at astronomical distances, preserving the near/far ratio.
    const view = {...camera, distance: Math.min(1200, Math.sqrt(camera.distance) * 30),
        center: camera.center.map(value => value * 0.55)};
    return project(star.point, view, Math.min(width, height) * 0.69, width, height);
}

export function photonPosition(a, b, control, progress) {
    const t = progress * b.depth / mix(a.depth, b.depth, progress);
    return {x: mix(mix(a.x, control.x, t), mix(control.x, b.x, t), t),
        y: mix(mix(a.y, control.y, t), mix(control.y, b.y, t), t)};
}

export const NODE_RADIUS_FACTOR = 0.64;

export function graphNodeRadius(node, size, scale) {
    const entity = node.layer === "entity";
    const base = entity ? Math.min(21, 6 + Math.sqrt(node.evidence_count || 0) * 2.1)
        : Math.min(15, 4.5 + Math.sqrt(node.degree || 0) * 1.55);
    return clamp(base * size * scale, 2.2, 37) * NODE_RADIUS_FACTOR;
}

export function graphEdgeWidth(fromScale, toScale, active) {
    const scale = (fromScale + toScale) / 2;
    return active ? clamp(scale * 1.12, 1, 1.35) : clamp(scale * 0.67, 0.55, 0.85);
}
