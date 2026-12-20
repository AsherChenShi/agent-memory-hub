"""Per-view delivery. Persist only opaque identifiers in client state, never the text."""
import hashlib
import json
import os


def fingerprint(*fields):
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def delivery_key(item):
    return item["layer"] + ":" + hashlib.sha256(item["id"].encode()).hexdigest()


class Delivery:
    def __init__(self, agent, project, cwd, policy, db, team, authorize, enabled, matches):
        self.enabled = enabled
        self.items = []
        self.used = []
        self.scope = fingerprint(agent, project, cwd, policy)
        previous = json.loads(os.environ.get("AMH_DELIVERY", "{}")) if enabled else {}
        self.reset = bool(previous and previous.get("scope") != self.scope)
        self.seen = {} if self.reset else previous.get("seen", {})
        if not self.reset:
            self.used = previous.get("used", [])[-7:]
        self.versions = {}
        self.authority = {}
        for result in matches:
            for item in result["items"]:
                key = delivery_key(item)
                raw = item["path"].startswith("sources/") or item["type"] == "source"
                self.versions[key] = "" if raw else result["source_hashes"][item["id"]]["hash"]
        if not self.seen:
            return
        for layer, conn in (("personal", db), ("team", team)):
            if conn is None:
                continue
            # Revalidate only prior deliveries, including those absent from today's hits.
            keys = [key.split(":", 1)[1] for key in self.seen if key.startswith(layer + ":")][-80:]
            if not keys:
                continue
            placeholders = ",".join("?" for _ in keys)
            rows = conn.execute(f"""
                SELECT m.*, f.file_hash FROM memories m JOIN files f USING(path)
                WHERE m.delivery_key IN ({placeholders})
                AND (m.status='active' OR (m.status='proposed' AND m.path LIKE 'sources/%'))
                AND (m.project=? OR (m.scope='global' AND coalesce(m.project,'')=''))
            """, [*keys, project or ""])
            for row in rows:
                key = layer + ":" + row["delivery_key"]
                access = authorize(row, agent)
                if access != "deny":
                    raw = row["path"].startswith("sources/") or row["type"] == "source"
                    revision = row["file_hash"] if access == "allow" and not raw else ""
                    self.authority[key] = fingerprint(access, revision)
        if any(self.authority.get(k) != v[0] for k, v in self.seen.items()):
            self.reset = True
            self.seen = {}

    def stamp(self, item, lines, nonce):
        key = delivery_key(item)
        access = item["access"]
        revision = fingerprint(access, self.versions.get(key) if access == "allow" else "")
        body = "\n".join(lines)
        return key, [revision, fingerprint(self.scope, revision, body.replace(nonce, "") if nonce else body)]

    def unchanged(self, stamp):
        key, digest = stamp
        return self.seen.get(key) == digest

    def include(self, item, stamp, lines, rule, kind):
        key, digest = stamp
        if key in self.versions:
            self.seen.pop(key, None)
            self.seen[key] = digest
        full = kind in {"summary", "rule", "brief"} and item["access"] == "allow" and self.versions.get(key) != ""
        self.items.append(dict(id=item["id"], sensitivity=item.get("sensitivity"), revision=digest[1], access=item["access"],
                               render_kind=kind, level="L1" if full else "L0",
                               source_revision=self.versions.get(key) if item["access"] == "allow" else None,
                               rule=rule, bytes=len("\n".join(lines).encode())))

    def remaining(self, limit, window):
        return min(limit, max(0, window - sum(self.used)))

    def result(self, cost, window):
        data = dict(items=self.items, reset_required=self.reset)
        data["cost"] = dict(unit="utf8_bytes", turn=cost, window=sum(self.used) + cost, limit=window)
        if self.enabled and os.environ.get("AMH_DELIVERY"):
            data["delivery"] = dict(scope=self.scope, used=self.used + [cost], seen=dict(list(self.seen.items())[-80:]))
        return data
