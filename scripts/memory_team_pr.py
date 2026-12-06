"""Export reviewable team memories and validate a team vault without indexing it."""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import memory_runtime_lock as fcntl
import html
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from memory_conflicts import topic_conflicts, topic_metadata
from memory_episodes import identifier
from memory_overlay import local_path
from memory_review import rank_candidates, validate_scope
from memory_tiers import TYPE_TARGET_DIR
from secret_scan import scan_text

LEVELS = ("public", "project-public")
POLICY = "policies/team-vault.yaml"
WORKFLOW = ".github/workflows/team-memory-gate.yml"
UPSTREAM = "AsherChenShi/agent-memory-hub"
SECTIONS = ("wiki", "projects")
SHARED_FIELDS = (
    "title", "type", "scope", "project", "sensitivity", "authority_level", "source_trust",
    "confidence", "verification_kind", "applicability", "tags", "agent_visibility", "review_scope",
)
LOCAL_REFERENCE = re.compile(r"file://|(?<![\w./])(?:/(?:Users|home|private|tmp|Volumes)/|~[/\\])", re.I)
ACCESS_URL = re.compile(r"https?://[^\s]*[?&](?:token|key|password|secret|signature|auth|access_token)=", re.I)


class TeamError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class Note:
    path: str
    raw: str
    meta: dict
    body: str

    @property
    def id(self):
        return self.meta.get("id", Path(self.path).stem)

    def candidate(self, mcp):
        return {
            "id": self.id, "path": self.path, "type": self.meta.get("type", "knowledge_node"),
            "project": self.meta.get("project") or "", "scope": self.meta.get("scope") or "global",
            "title": self.meta.get("title") or self.id, "topic_key": self.meta.get("topic_key"),
            "review_scope": self.meta.get("review_scope"), "summary": mcp.build_summary(self.body, 900),
        }


def git(vault, *args, check=True):
    # A caller can run from a hook or another worktree with Git routing variables set.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(["git", "-C", str(vault), *args], env=env,
                            capture_output=True, text=True, encoding="utf-8", check=False)
    if check and result.returncode:
        raise TeamError("GIT_FAILED", "Git operation failed: " + result.stderr.strip())
    return result


def team_path(root, value):
    path = Path(value).expanduser().resolve()
    if path.is_relative_to(root) or root.is_relative_to(path):
        raise TeamError("INVALID_TARGET", "Team and personal vaults must be separate directories")
    return path


def init_vault(root, target, project, git_init):
    vault = team_path(root, target)
    if project is not None:
        identifier(project)
    if vault.exists() and (not vault.is_dir() or any(vault.iterdir())):
        raise TeamError("INVALID_TARGET", "Team vault target must be empty")
    if any((parent / ".git").exists() for parent in vault.parents):
        raise TeamError("INVALID_TARGET", "Team vault must not be created inside another Git worktree")
    policy = "version: 1\nenabled: true\nallowed_sensitivities: " + json.dumps(LEVELS) + "\n"
    files = {
        POLICY: policy,
        WORKFLOW: (
            "name: Team memory gate\n\non: [push, pull_request]\n\npermissions:\n  contents: read\n"
            "\njobs:\n  gate:\n"
            f"    uses: {UPSTREAM}/{WORKFLOW}@main\n"
            "    with:\n      strict: true\n      require_enabled: true\n"
        ),
        ".gitignore": "/config\n/.obsidian/\n/.trash/\n/obsidian/\n/logs/\n/reports/\n"
                      "/indexes/\n/inbox/\n/sources/\n*.sqlite*\n",
        "README.md": "# Team Memory Vault\n\n"
                     "Review changes under `wiki/` and `projects/` through pull requests. "
                     "The team gate checks every memory before merge.\n\n"
                     f"[Team onboarding](https://github.com/{UPSTREAM}/blob/main/docs/team-onboarding-1h.md)\n",
    }
    directories = ("wiki/decisions", "wiki/pitfalls", "wiki/nodes", "wiki/runbooks")
    files.update({f"{directory}/.gitkeep": "" for directory in directories})
    if project:
        files[f"projects/{project}/.gitkeep"] = ""
    for relative, content in files.items():
        path = vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as handle:
            handle.write(content)
    result = {"ok": True, "team_vault_path": str(vault), "project": project}
    if git_init:
        git(vault, "init", "-q", "--initial-branch=main", "--template=")
        git(vault, "add", "--", *files)
        git(vault, "-c", "user.name=Team Memory", "-c", "user.email=team-memory@example.com",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Initialize team memory vault")
        result["commit_sha"] = git(vault, "rev-parse", "HEAD").stdout.strip()
    return result


def parse_yaml(mcp, text):
    """Validate the supported vault YAML subset before handing it to the shared parser."""
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x84\x86-\x9f\ufffe\uffff]", text):
        raise ValueError("invalid control character in YAML")
    for raw in text.split("\n"):
        clean = mcp.strip_comment(raw)
        if clean and raw[len(clean):].startswith("#"):
            raise ValueError("YAML comments must follow whitespace")
        line = clean.strip()
        if not line:
            continue
        if line == "-":
            continue
        if line.startswith("- "):
            line = line[2:].strip()
            if not re.match(r"[A-Za-z_][\w-]*:(?:\s|$)", line):
                value = line
            else:
                value = line.split(":", 1)[1].strip()
        else:
            if not re.match(r"[A-Za-z_][\w-]*:(?:\s|$)", line):
                raise ValueError("expected a plain YAML mapping key")
            value = line.split(":", 1)[1].strip()
        if value.startswith(("[", "{", '"')):
            json.loads(value)
        elif value.startswith("'"):
            if not re.fullmatch(r"'(?:[^']|'')*'", value):
                raise ValueError("invalid YAML quoted string")
        elif (value[:1] in ("@", "`", ",", "]", "}", "%", "|", ">", "&", "*", "!")
                or value in ("-", "?", ":") or value.startswith(("- ", "? ", ": "))):
            raise ValueError("unsupported YAML scalar")
    result = mcp.yaml_like_load(text, strict=True)
    if not isinstance(result, dict):
        raise ValueError("expected a YAML mapping")
    return result


def frontmatter(mcp, raw):
    match = re.match(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", raw, re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError("missing or unterminated YAML frontmatter")
    return parse_yaml(mcp, match[1]), raw[match.end():].lstrip("\n")


def note_paths(vault, sections):
    def fail(error):
        raise error

    for section in sections:
        base = local_path(vault, section)
        if not base.exists():
            continue
        if not base.is_dir():
            raise ValueError(f"{section} must be a directory")
        for directory, subdirs, files in os.walk(base, onerror=fail):
            for name in sorted(subdirs + files):
                path = Path(directory) / name
                if path.is_symlink():
                    raise ValueError("symbolic links are forbidden in memory directories")
                if name in files and path.suffix.lower() == ".md":
                    if not stat.S_ISREG(path.stat().st_mode):
                        raise ValueError("memory Markdown must be a regular file")
                    yield path


def resolve_source(root, mcp, item_id):
    identifier(item_id)
    matches = []
    for path in note_paths(root, ("inbox/proposals", *SECTIONS)):
        raw = path.read_text(encoding="utf-8")
        try:
            meta, body = frontmatter(mcp, raw)
        except (ValueError, RecursionError) as exc:
            if path.stem == item_id:
                if not raw.startswith("---"):
                    raise TeamError("SENSITIVITY_DENIED", "Export requires explicit sensitivity") from exc
                raise TeamError("INVALID_FRONTMATTER", str(exc)) from exc
            continue
        note = Note(path.relative_to(root).as_posix(), raw, meta, body)
        if note.id == item_id:
            matches.append(note)
    if len(matches) != 1:
        code = "AMBIGUOUS_ID" if matches else "NOT_FOUND"
        raise TeamError(code, "Expected exactly one proposal or canonical memory with that ID")
    return matches[0]


def load_policy(vault, mcp):
    path = local_path(vault, POLICY)
    if not path.is_file():
        raise ValueError("team vault policy is required")
    policy = parse_yaml(mcp, path.read_text(encoding="utf-8"))
    levels = policy.get("allowed_sensitivities")
    if (type(policy.get("version")) is not int or policy["version"] != 1
            or type(policy.get("enabled")) is not bool
            or not isinstance(levels, list) or not levels or any(level not in LEVELS for level in levels)):
        raise ValueError("team vault policy must use version 1 and the public sensitivity ceiling")
    return policy


def validate_note(note):
    identifier(note.id)
    note.meta.update(topic_metadata(note.meta))
    for field in ("title", "type", "scope", "project", "status"):
        if field in note.meta and not isinstance(note.meta[field], str):
            raise ValueError(f"{field} must be a string")
    visibility = note.meta.get("agent_visibility")
    if visibility is not None and (
        not isinstance(visibility, dict) or any(not isinstance(value, bool) for value in visibility.values())
        or any(not re.fullmatch(r"[A-Za-z_][\w-]*", key) for key in visibility)
    ):
        raise ValueError("agent_visibility must map agent names to booleans")
    if "review_scope" in note.meta:
        validate_scope(note.meta["review_scope"])


def read_team(vault, mcp, allowed):
    violations, notes = [], []
    try:
        for path in note_paths(vault, SECTIONS):
            relative = path.relative_to(vault).as_posix()
            if scan_text(relative):
                violations.append({"code": "SECRET_DETECTED", "location": "note path"})
                continue
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                violations.append({"path": relative, "code": "UNREADABLE_NOTE"})
                continue
            violations.extend({"path": relative, "code": "SECRET_DETECTED", "rule": hit["rule"],
                               "line": hit["line"]} for hit in scan_text(raw))
            try:
                meta, body = frontmatter(mcp, raw)
                note = Note(relative, raw, meta, body)
                validate_note(note)
            except (ValueError, RecursionError):
                violations.append({"path": relative, "code": "INVALID_FRONTMATTER"})
                continue
            if meta.get("sensitivity") not in allowed:
                violations.append({"path": relative, "code": "SENSITIVITY_DENIED"})
                continue
            if meta.get("status", "active") in {"active", "proposed"}:
                notes.append(note)
    except (OSError, ValueError):
        violations.append({"code": "UNSAFE_MEMORY_TREE"})
    return notes, violations


def compare(mcp, note, peers, limit=5):
    source = note.candidate(mcp)
    pool = [peer for peer in peers if peer["id"] != note.id]
    conflicts = [dict(id=peer["id"], path=peer["path"], topic_key=peer["topic_key"])
                 for peer in topic_conflicts(source, pool)]
    scoped = [peer for peer in pool if not source["project"] or not peer["project"]
              or source["project"] == peer["project"]]
    ranked = rank_candidates(None, mcp, scoped, [source["title"], source["summary"]], source=source,
                             limit=limit, expand=False, min_score=0.8)
    return ranked, conflicts


def check_gate(vault, mcp):
    try:
        policy = load_policy(vault, mcp)
    except (OSError, ValueError, RecursionError):
        return {"ok": False, "violations": [{"path": POLICY, "code": "INVALID_POLICY"}], "warnings": []}
    notes, violations = read_team(vault, mcp, policy["allowed_sensitivities"])
    warnings = []
    candidates = []
    seen_ids = {}
    for note in sorted(notes, key=lambda item: item.path):
        if note.id in seen_ids:
            warnings.append({"code": "DUPLICATE_ID", "paths": [seen_ids[note.id], note.path]})
        seen_ids[note.id] = note.path
        similar, conflicts = compare(mcp, note, candidates)
        for code, matches in (("SIMILAR_MEMORY", similar), ("TOPIC_CONFLICT", conflicts)):
            warnings.extend({"code": code, "paths": [match["path"], note.path],
                             **({"topic_key": match["topic_key"]} if code == "TOPIC_CONFLICT" else {})}
                            for match in matches)
        candidates.append(note.candidate(mcp))
    return {"ok": not violations, "enabled": policy["enabled"], "violations": violations, "warnings": warnings}


def safe_markdown_cell(value):
    value = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\|`*_[\]~@!])", r"\\\1", value)


def pr_description(note, relative, similar, conflicts):
    refs = note.meta.get("evidence_refs")
    count = len(refs) if isinstance(refs, list) else 0
    lines = [
        f"## Team memory · {safe_markdown_cell(note.meta.get('title') or note.id)}", "",
        f"- Note: `{relative}`",
        f"- Evidence: {count} source reference(s) declared in the personal note. "
        f"Verification: {safe_markdown_cell(note.meta.get('verification_kind') or 'legacy_unchecked')}. "
        "Review the shared note for supporting evidence.",
        f"- Sensitivity check: PASS (`{note.meta['sensitivity']}`)",
        "- Secret scan: PASS", "",
        "| Review hint | Team note | Detail |", "| --- | --- | --- |",
    ]
    for label, matches in (("Similar memory", similar), ("Topic conflict", conflicts)):
        for match in matches:
            detail = match.get("topic_key") or ", ".join(match.get("signals", []))
            lines.append(f"| {label} | {safe_markdown_cell(match['path'])} | {safe_markdown_cell(detail)} |")
        if not matches:
            lines.append(f"| {label} | — | None found |")
    return "\n".join(lines) + "\n"


def shared_text(mcp, note):
    if note.meta.get("sensitivity") not in LEVELS:
        raise TeamError("SENSITIVITY_DENIED", "Export requires explicit public or project-public sensitivity")
    if scan_text(note.raw):
        raise TeamError("SECRET_DETECTED", "Secret scan blocked the source note")
    if note.meta.get("status", "active") not in {"active", "proposed"}:
        raise TeamError("INVALID_STATUS", "Export requires an active memory or pending proposal")
    if "change_plan" in note.meta:
        plan = json.loads(note.meta["change_plan"])
        if not isinstance(plan, dict) or plan.get("operation") != "create" or plan.get("targets"):
            raise TeamError("UNSUPPORTED_CHANGE", "Prepare a team pull request for changes to existing notes")
    validate_note(note)
    meta = {key: note.meta[key] for key in SHARED_FIELDS if key in note.meta}
    meta.update(topic_metadata(note.meta), id=note.id, status="active")
    if "review_scope" in meta:
        meta["review_scope"] = validate_scope(meta["review_scope"])
    body = note.body
    if note.path.startswith("inbox/proposals/") and "\n## Review\n- Proposed durable memory;" in body:
        before, found, _ = body.rpartition("\n## Provenance\n")
        if found and "\n## Detail\n" in before:
            body = before.split("\n## Detail\n", 1)[1].strip()
    rendered = mcp.markdown_with_frontmatter(meta, body)
    if LOCAL_REFERENCE.search(rendered) or ACCESS_URL.search(rendered):
        raise TeamError("LOCAL_REFERENCE", "Shared content contains a local path or an access-bearing URL")
    return rendered


def pr_path(root, vault, value):
    if value is None:
        return None
    requested = Path(value).expanduser()
    path = requested.parent.resolve() / requested.name
    if path.is_symlink() or path.is_relative_to(root) or path.exists() or not path.parent.is_dir():
        raise TeamError("INVALID_PR_PATH", "PR output must be a new file outside the personal vault")
    if ".git" in path.parts or (path.is_relative_to(vault) and path.relative_to(vault).parts[0] in
                                {*SECTIONS, "policies", ".github", "config"}):
        raise TeamError("INVALID_PR_PATH", "PR output cannot be written into team memory, policy or Git internals")
    return path


@contextmanager
def commit_lock(vault):
    git_dir = local_path(vault, ".git")
    if not git_dir.is_dir():
        raise TeamError("INVALID_TARGET", "Use a separate team Git repository or clone")
    top = git(vault, "rev-parse", "--show-toplevel").stdout.strip()
    common = git(vault, "rev-parse", "--git-common-dir").stdout.strip()
    if Path(top).resolve() != vault or (vault / common).resolve() != git_dir:
        raise TeamError("INVALID_TARGET", "Git metadata must belong to the destination repository")
    lock = local_path(vault, ".git/team-memory-export.lock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def prepare_branch(vault, branch):
    if git(vault, "status", "--porcelain", "--untracked-files=all").stdout:
        raise TeamError("DIRTY_TEAM_VAULT", "Commit or move existing team-vault changes before exporting")
    checked = git(vault, "check-ref-format", f"refs/heads/{branch}", check=False)
    if checked.returncode or branch.startswith("-") or branch == "HEAD":
        raise TeamError("INVALID_BRANCH", "Invalid team branch name")
    current = git(vault, "symbolic-ref", "--quiet", "HEAD", check=False).stdout.strip()
    if current == f"refs/heads/{branch}" or git(vault, "show-ref", "--verify", "--quiet",
                                               f"refs/heads/{branch}", check=False).returncode == 0:
        raise TeamError("BRANCH_EXISTS", "Choose a new team PR branch")
    if current:
        return current.removeprefix("refs/heads/"), False
    return git(vault, "rev-parse", "HEAD").stdout.strip(), True


def export_pr(root, mcp, args):
    note = resolve_source(root, mcp, args.id)
    rendered = shared_text(mcp, note)
    vault = team_path(root, args.team_vault)
    policy = load_policy(vault, mcp)
    if not policy["enabled"]:
        raise TeamError("INVALID_POLICY", "Enable the destination team vault policy before exporting")
    if note.meta["sensitivity"] not in policy["allowed_sensitivities"]:
        raise TeamError("SENSITIVITY_DENIED", "Destination policy does not allow the note's sensitivity")
    with commit_lock(vault) if args.commit else nullcontext():
        return write_export(root, vault, mcp, args, note, rendered, policy["allowed_sensitivities"])


def write_export(root, vault, mcp, args, note, rendered, allowed):
    notes, violations = read_team(vault, mcp, allowed)
    if violations:
        raise TeamError("TARGET_GATE_FAILED", "Run team check-gate and fix destination violations before exporting")
    directory = TYPE_TARGET_DIR.get(note.meta.get("type"), "wiki/nodes")
    if note.path.startswith("projects/"):
        directory = Path(note.path).parent.as_posix()
    relative = f"{directory}/{note.id}.md"
    path = local_path(vault, relative)
    if path.exists() or any(peer.id == note.id for peer in notes):
        raise TeamError("ID_EXISTS", "A destination memory already uses that ID or path")
    similar, conflicts = compare(mcp, note, [peer.candidate(mcp) for peer in notes])
    description = pr_description(note, relative, similar, conflicts)
    if scan_text(rendered) or scan_text(description):
        raise TeamError("SECRET_DETECTED", "Secret scan blocked generated export content")
    description_path = pr_path(root, vault, args.out_pr)
    branch = args.branch or f"memory-proposal/{note.id}"
    original, detached = prepare_branch(vault, branch) if args.commit else (None, False)
    result = {"ok": True, "path": relative, "branch": branch if args.commit else None,
              "commit_sha": None, "pr_markdown": description,
              "pr_path": str(description_path) if description_path else None,
              "similar": similar, "topic_conflicts": conflicts}
    created = []
    if original:
        git(vault, "switch", "-c", branch)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        outputs = [(path, rendered)]
        if description_path:
            outputs.append((description_path, description))
        for destination, content in outputs:
            with destination.open("x", encoding="utf-8") as handle:
                created.append(destination)
                handle.write(content)
        if original:
            git(vault, "--literal-pathspecs", "add", "--", relative)
            git(vault, "--literal-pathspecs", "commit", "--only", "-qm",
                f"Review team memory {note.id}", "--", relative)
            result["commit_sha"] = git(vault, "rev-parse", "HEAD").stdout.strip()
    except (OSError, TeamError):
        for destination in reversed(created):
            destination.unlink()
        if original:
            git(vault, "--literal-pathspecs", "reset", "-q", "HEAD", "--", relative)
            git(vault, "switch", "--quiet", *(("--detach",) if detached else ()), original)
            git(vault, "branch", "-D", branch)
        raise
    return result


def add_parser(groups):
    team = groups.add_parser("team", help="Manage proposals as team pull requests")
    actions = team.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init-vault", help="Create a separate team vault")
    init.add_argument("target_dir")
    init.add_argument("--project")
    init.add_argument("--git-init", action="store_true")
    export = actions.add_parser("export-pr", help="Export a shareable proposal or active memory")
    export.add_argument("id")
    export.add_argument("--team-vault", required=True)
    export.add_argument("--branch")
    export.add_argument("--commit", action="store_true")
    export.add_argument("--out-pr")
    gate = actions.add_parser("check-gate", help="Check a team vault before merging")
    gate.add_argument("--vault", type=Path)
    gate.add_argument("--strict", action="store_true")
    for action in (init, export, gate):
        action.add_argument("--json", action="store_true")


def command(root, mcp, args):
    code = 0
    try:
        if args.action == "init-vault":
            result = init_vault(root, args.target_dir, args.project, args.git_init)
        elif args.action == "export-pr":
            result = export_pr(root, mcp, args)
        else:
            result = check_gate((args.vault or root).resolve(), mcp)
            code = int(args.strict and not result["ok"])
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        result = {"ok": False, "error": getattr(exc, "code", "INVALID_ARGUMENT"), "message": str(exc)}
        code = 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif "error" in result:
        print(f"{result['error']}: {result['message']}", file=sys.stderr)
    elif args.action == "export-pr":
        print(result["pr_markdown"], end="")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return code
