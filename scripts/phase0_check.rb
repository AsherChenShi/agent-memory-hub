#!/usr/bin/env ruby
# frozen_string_literal: true

require "yaml"
require "date"
require "open3"

ROOT = File.expand_path("..", __dir__)
HOME_DIR = Dir.home

CHECKS = []

def check(name)
  yield
  CHECKS << [name, true, nil]
rescue StandardError => e
  CHECKS << [name, false, e.message]
end

def assert(condition, message)
  raise message unless condition
end

def run(*cmd)
  stdout, stderr, status = Open3.capture3(*cmd)
  raise "#{cmd.join(' ')} failed: #{stderr.strip}" unless status.success?

  stdout
end

def read(path)
  File.read(path)
end

def each_memory_file
  # docs/ holds developer documentation (e.g., secret-manager-recipes.md
  # demonstrates env var patterns); scripts/ is implementation code. Neither
  # is "memory content", so they're scanned separately via the pre-commit
  # hook + scripts/secret_scan.py, which has fewer false positives.
  Dir.glob(File.join(ROOT, "**", "*.{md,yaml}")).sort.each do |path|
    rel = path.sub(/^#{Regexp.escape(ROOT)}\//, "")
    # docs/ and scripts/ are developer code/docs; reports/sessions/ is gitignored
    # local operational scratch (session checkpoints). None are memory content.
    next if rel.start_with?("docs/", "scripts/", "reports/sessions/")
    yield path
  end
end

required_dirs = %w[
  profile
  agents
  projects/example-project
  wiki/entities
  wiki/concepts
  wiki/decisions
  wiki/runbooks
  wiki/syntheses
  sources/conversations
  sources/docs
  sources/web
  sources/papers
  inbox/proposals
  inbox/rejected
  inbox/needs-review
  policies
  exports/codex
  exports/claude
  exports/hermes
  exports/openclaw
  indexes/vectors
  evals
  logs
]

required_files = %w[
  README.md
  .gitignore
  profile/user.md
  profile/communication.md
  profile/preferences.md
  agents/registry.md
  projects/example-project/overview.md
  projects/example-project/rules.md
  projects/example-project/decisions.md
  projects/example-project/pitfalls.md
  projects/example-project/context-pack.md
  policies/threat-model.md
  policies/sensitivity-policy.yaml
  policies/agent-permissions.yaml
  policies/export-rules.yaml
  exports/codex/AGENTS.md
  exports/claude/CLAUDE.md
  exports/hermes/HERMES.md
  exports/openclaw/MEMORY.md
  evals/recall-tests.yaml
  evals/security-tests.yaml
]

check("required directories exist") do
  missing = required_dirs.reject { |dir| Dir.exist?(File.join(ROOT, dir)) }
  assert(missing.empty?, "missing dirs: #{missing.join(', ')}")
end

check("required files exist") do
  missing = required_files.reject { |file| File.file?(File.join(ROOT, file)) }
  assert(missing.empty?, "missing files: #{missing.join(', ')}")
end

check("YAML and Markdown frontmatter parse") do
  each_memory_file do |path|
    content = read(path)
    if path.end_with?(".yaml")
      YAML.safe_load(content, permitted_classes: [Date], aliases: true)
    elsif content.start_with?("---\n")
      frontmatter = content.split(/^---\s*$/, 3)[1]
      YAML.safe_load(frontmatter, permitted_classes: [Date], aliases: true) if frontmatter
    end
  end
end

check("sensitivity policy has required levels") do
  policy = YAML.safe_load(read(File.join(ROOT, "policies/sensitivity-policy.yaml")), aliases: true)
  levels = policy.fetch("levels").keys
  required = %w[public project-public local-private confidential secret]
  missing = required - levels
  assert(missing.empty?, "missing sensitivity levels: #{missing.join(', ')}")
end

check("agent permissions are least-privilege for ChatGPT") do
  policy = YAML.safe_load(read(File.join(ROOT, "policies/agent-permissions.yaml")), aliases: true)
  chatgpt = policy.fetch("agents").fetch("chatgpt")
  assert(chatgpt["max_sensitivity"] == "public", "chatgpt max_sensitivity must be public")
  assert(chatgpt["write_mode"] == "none", "chatgpt write_mode must be none")
  assert(chatgpt["export_targets"].empty?, "chatgpt export_targets must be empty")
end

check("export rules block private content from repo exports") do
  rules = YAML.safe_load(read(File.join(ROOT, "policies/export-rules.yaml")), aliases: true)
  repo = rules.fetch("targets").fetch("repo_agents_md")
  assert(repo.fetch("deny").include?("confidential"), "repo_agents_md must deny confidential")
  assert(repo.fetch("deny").include?("secret"), "repo_agents_md must deny secret")
  assert(!repo.fetch("allow").include?("local-private"), "repo_agents_md must not allow local-private")
end

# NOTE: per-machine checks (Codex/Claude home-dir startup files, Codex CLI
# presence, private 600 permissions, GitHub remote) are intentionally omitted
# from this public framework — they assert one maintainer's environment. Re-add
# them locally once you wire the exports into ~/.codex / ~/.claude.

check("doctor script runs clean and prints MCP registration") do
  output = run("bash", File.join(ROOT, "scripts", "doctor.sh"))
  assert(output.include?("Register the MCP server"), "doctor should print MCP registration snippets")
  assert(output.include?("[mcp_servers.agent_memory]"), "doctor should print the Codex registration block")
end

check("derived artifacts are gitignored") do
  ignored = run("git", "-C", ROOT, "check-ignore", "logs/audit.ndjson", "indexes/memory.sqlite", "indexes/source-index.json", "indexes/vectors/example.bin")
  assert(ignored.lines.size == 4, "expected logs and indexes to be ignored")
end

check("no likely secret material committed") do
  patterns = [
    /sk-[A-Za-z0-9_-]{20,}/,
    Regexp.new("BEGIN .*PRIVATE\\sKEY"),
    /(password|token|cookie)\s*[:=]\s*['"]?[^\s]+/i,
    /api[_ -]?key\s*[:=]\s*['"]?[^\s]+/i
  ]
  findings = []
  each_memory_file do |path|
    rel = path.sub(/^#{Regexp.escape(ROOT)}\//, "")
    # Skip documentation and fixtures that intentionally contain secret-shaped
    # example strings (e.g. README security notes, eval task descriptions, the
    # SecretRef registry's `*_token:` keys). These are validated by the
    # purpose-built scripts/secret_scan.py (pre-commit + indexer), which has
    # far fewer false positives. Real memory content is still scanned here.
    next if rel.start_with?("secrets/", "evals/")
    next if rel == "README.md"
    content = read(path)
    patterns.each do |pattern|
      findings << "#{path}: #{pattern.source}" if content.match?(pattern)
    end
  end
  assert(findings.empty?, "potential secrets found: #{findings.join('; ')}")
end

failures = CHECKS.reject { |(_, ok, _)| ok }
CHECKS.each do |name, ok, message|
  if ok
    puts "PASS #{name}"
  else
    puts "FAIL #{name}: #{message}"
  end
end

if failures.empty?
  puts "\nPhase 0 validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 0 validation failed (#{failures.size} failures)."
  exit 1
end
