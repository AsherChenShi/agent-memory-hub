// Render the review subset as DOM nodes. Authored HTML stays literal text.
export function safeMarkupUrl(value) {
    if (!/^(?:https?:\/\/|file:\/\/\/)/i.test(value) || /[\u0000-\u0020\\]/.test(value)) return null;
    try {
        const url = new URL(value);
        return url.username || url.password || (url.protocol === "file:" && url.host) ? null : url.href;
    } catch {
        return null;
    }
}

const INLINE = /\\([\\`*_\[\]])|(`+)([^\n]*?)\2(?!`)|\[([^\]\n]+)\]\((<?(?:[^()\s<>]|\([^()\s<>]*\))+>?)\)|(\*\*|__)(?=\S)(.+?\S|\S)\6(?![*_])|([*_])(?=\S)(.+?\S|\S)\8(?![*_])/g;

function inline(parent, source, el, depth = 0) {
    if (depth > 5) {
        parent.append(document.createTextNode(source));
        return;
    }
    let end = 0;
    for (const match of source.matchAll(INLINE)) {
        const [raw, escaped, fence, code, label, destination, strong, bold, emphasis, italic] = match;
        if (match.index > end) parent.append(document.createTextNode(source.slice(end, match.index)));
        end = match.index + raw.length;
        if (escaped) parent.append(document.createTextNode(escaped));
        else if (fence) parent.append(el("code", code));
        else if (label) {
            const href = safeMarkupUrl(destination.replace(/^<|>$/g, ""));
            // Avoid parsing nested links into anchors.
            if (href) {
                const anchor = el("a");
                inline(anchor, label, el, depth + 1);
                anchor.href = href;
                anchor.target = "_blank";
                anchor.rel = "noopener noreferrer";
                parent.append(anchor);
            } else parent.append(document.createTextNode(raw));
        } else if (strong || emphasis) {
            const node = el(strong ? "strong" : "em");
            inline(node, bold ?? italic, el, depth + 1);
            parent.append(node);
        }
    }
    if (end < source.length) parent.append(document.createTextNode(source.slice(end)));
}

const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const HEADING = /^ {0,3}(#{1,6})\s+(.+?)\s*#*$/;
const LIST = /^( *)([-*+]|\d{1,9}[.)])\s+(.+)$/;
const QUOTE = /^ {0,3}> ?(.*)$/;
const RULE = /^ {0,3}(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$/;

function addBlocks(root, lines, el, depth = 0) {
    for (let pos = 0; pos < lines.length;) {
        const line = lines[pos++];
        if (!line.trim()) continue;
        const fence = line.match(FENCE);
        const heading = line.match(HEADING);
        const bullet = line.match(LIST);
        if (fence) {
            const code = [];
            while (pos < lines.length) {
                const next = lines[pos++], close = next.match(FENCE);
                if (close?.[1].startsWith(fence[1]) && !close[2].trim()) break;
                code.push(next);
            }
            const pre = el("pre");
            pre.append(el("code", code.join("\n")));
            root.append(pre);
        } else if (heading) {
            const node = el("h" + Math.min(6, heading[1].length + 2));
            inline(node, heading[2], el);
            root.append(node);
        } else if (RULE.test(line)) {
            root.append(el("hr"));
        } else if (QUOTE.test(line) && depth < 8) {
            const linesInQuote = [line.match(QUOTE)[1]];
            while (pos < lines.length && QUOTE.test(lines[pos])) linesInQuote.push(lines[pos++].match(QUOTE)[1]);
            const quote = el("blockquote");
            addBlocks(quote, linesInQuote, el, depth + 1);
            root.append(quote);
        } else if (bullet && depth < 8) {
            const ordered = /^\d/.test(bullet[2]);
            const list = el(ordered ? "ol" : "ul");
            if (ordered) list.start = parseInt(bullet[2], 10);
            let entry = bullet;
            while (entry && entry[1] === bullet[1] && /^\d/.test(entry[2]) === ordered) {
                const item = el("li");
                inline(item, entry[3], el);
                const continuation = [];
                while (pos < lines.length && lines[pos].startsWith(entry[1] + "  ")) {
                    continuation.push(lines[pos++].slice(entry[1].length + 2));
                }
                if (continuation.length) addBlocks(item, continuation, el, depth + 1);
                list.append(item);
                entry = lines[pos]?.match(LIST);
                if (entry && entry[1] === bullet[1] && /^\d/.test(entry[2]) === ordered) pos++;
            }
            root.append(list);
        } else {
            const paragraph = [line.trim()];
            while (pos < lines.length && lines[pos].trim() &&
                   ![FENCE, HEADING, LIST, QUOTE, RULE].some(pattern => pattern.test(lines[pos]))) {
                paragraph.push(lines[pos++].trim());
            }
            const node = el("p");
            inline(node, paragraph.join(" "), el);
            root.append(node);
        }
    }
}

export function renderMarkdown(markdown, el) {
    const root = el("div", "", "markdown");
    addBlocks(root, String(markdown ?? "").replace(/\r\n?/g, "\n").split("\n"), el);
    return root;
}

export function plainSummary(markdown) {
    const lines = String(markdown ?? "").split("\n");
    let fence;
    let line = "";
    for (const text of lines) {
        const marker = text.match(FENCE);
        if (marker) {
            if (!fence) fence = marker[1];
            else if (marker[1].startsWith(fence) && !marker[2].trim()) fence = null;
        } else if (!fence && text.trim() && !HEADING.test(text) && !RULE.test(text)) {
            line = text;
            break;
        }
    }
    const plain = line.replace(/^\s*(?:[-+*>]|\d+[.)])\s+/, "")
        .replace(/\[([^\]]+)\]\((?:[^()]|\([^()]*\))*\)/g, "$1")
        .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, target, label) => label ?? target)
        .replace(/[*_`]+/g, (marks, offset, text) => {
            const word = /[\p{L}\p{N}]/u;
            return marks === "_" && word.test(text[offset - 1] ?? "") && word.test(text[offset + 1] ?? "") ? marks : "";
        }).trim();
    const boundary = plain.match(/[。！？]|[.!?](?=\s|$)/);
    const sentence = boundary ? plain.slice(0, boundary.index + 1) : plain;
    return sentence.length > 220 ? sentence.slice(0, 219) + "…" : sentence;
}
