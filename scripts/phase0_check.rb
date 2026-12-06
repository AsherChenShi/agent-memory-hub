#!/usr/bin/env ruby
# frozen_string_literal: true

require "yaml"
require "date"
require "open3"

ROOT = File.expand_path("..", __dir__)
HOME_DIR = Dir.home

CHECKS = []
# GitHub Actions (and most CI) export CI=true. Checks that assert this one
# maintainer's machine (installed Codex CLI, ~/.codex & ~/.claude startup files,
# private file permissions, the SSH origin) cannot hold on a fresh runner, so
# they skip under CI instead of failing. Everything env-agnostic still runs.
CI = ENV["CI"] == "true" || ENV["GITHUB_ACTIONS"] == "true"

def check(name, skip_in_ci: false)
  if skip_in_ci && CI
    CHECKS << [name, :skip, "machine-specific; skipped under CI"]
    return
  end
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
    # Skip developer files, uninstalled pack templates, and local runtime artifacts.
    next if rel.start_with?("docs/", "scripts/", "packs/", "reports/sessions/", ".obsidian/", ".trash/", "obsidian/", "integrations/", "evals/datasets/")
    yield path
  end
end

required_dirs = %w[
  profile
  agents
  projects/example-project
  wiki/decisions
  wiki/runbooks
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
  exports/antigravity
  exports/workbuddy
  exports/gemini
  exports/hermes
  exports/openclaw
  indexes/vectors
  evals
  logs
]

required_files = %w[
  README.md
  README.zh-CN.md
  GEMINI.md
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
  exports/antigravity/AGENTS.md
  exports/workbuddy/AGENTS.md
  exports/gemini/GEMINI.md
  exports/hermes/HERMES.md
  exports/openclaw/MEMORY.md
  evals/recall-tests.yaml
  evals/security-tests.yaml
]

check("portable vault initializes runtime directories") do
  run("python3", File.join(ROOT, "scripts", "initialize_layout.py"))
end if CI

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

check("agent permissions are least-privilege for ChatGPT and Gemini App/Web") do
  policy = YAML.safe_load(read(File.join(ROOT, "policies/agent-permissions.yaml")), aliases: true)
  agents = policy.fetch("agents")
  %w[chatgpt gemini].each do |name|
    entry = agents.fetch(name)
    assert(entry["max_sensitivity"] == "public", "#{name} max_sensitivity must be public")
    assert(entry["write_mode"] == "none", "#{name} write_mode must be none")
    assert(entry["export_targets"].empty?, "#{name} export_targets must be empty")
  end
  %w[antigravity gemini_cli workbuddy].each do |name|
    entry = agents.fetch(name)
    assert(entry["max_sensitivity"] == "local-private", "#{name} max_sensitivity must be local-private")
    assert(entry["write_mode"] == "proposal_only", "#{name} write_mode must be proposal_only")
    assert(entry["cloud_processing"] == false, "#{name} cloud_processing must stay false")
  end
end

check("export rules block private content from repo exports") do
  rules = YAML.safe_load(read(File.join(ROOT, "policies/export-rules.yaml")), aliases: true)
  repo = rules.fetch("targets").fetch("repo_agents_md")
  assert(repo.fetch("deny").include?("confidential"), "repo_agents_md must deny confidential")
  assert(repo.fetch("deny").include?("secret"), "repo_agents_md must deny secret")
  assert(!repo.fetch("allow").include?("local-private"), "repo_agents_md must not allow local-private")
  targets = rules.fetch("targets")
  assert(targets.fetch("workbuddy_rules_md").reject { |key, _| key == "description" } ==
         targets.fetch("antigravity_rules_md").reject { |key, _| key == "description" },
         "WorkBuddy rules must match Antigravity sensitivity filtering")
end

check("WorkBuddy startup export and skill have valid frontmatter") do
  export = read(File.join(ROOT, "exports/workbuddy/AGENTS.md"))
  source = read(File.join(ROOT, "docs/startup/workbuddy.md"))
  expected = "---\nenabled: true\nalwaysApply: true\n---\n" \
             "<!-- agent-memory:workbuddy:start -->\n#{source.rstrip}\n<!-- agent-memory:workbuddy:end -->\n"
  assert(export == expected, "WorkBuddy export differs from the canonical startup rule")
  skill = read(File.join(ROOT, "docs/startup/workbuddy-skill.md"))
  frontmatter = YAML.safe_load(skill.split(/^---\s*$/, 3).fetch(1))
  assert(frontmatter.fetch("name") == "agent-memory", "WorkBuddy skill name must be agent-memory")
  assert(frontmatter.fetch("description").is_a?(String), "WorkBuddy skill description must be a string")
end

check("doctor script runs clean and prints MCP registration") do
  output = run("bash", File.join(ROOT, "scripts", "doctor.sh"))
  assert(output.include?("Register the MCP server"), "doctor should print MCP registration snippets")
  assert(output.include?("[mcp_servers.agent_memory]"), "doctor should print the Codex registration block")
  assert(output.include?("Gemini CLI"), "doctor should print the Gemini CLI registration block")
  assert(output.include?("Antigravity"), "doctor should print the Antigravity registration block")
  assert(output.include?("AGENT_MEMORY_BOUND_AGENT"), "doctor should print the WorkBuddy identity binding")
end

check("Codex startup file installed", skip_in_ci: true) do
  codex = File.join(HOME_DIR, ".codex/AGENTS.md")
  content = read(codex)
  assert(content.include?("memory.context_pack"), "Codex AGENTS.md missing memory.context_pack")
  assert(content.include?('agent = "codex"'), "Codex AGENTS.md missing agent marker")
  assert(content.include?("Do not store secrets"), "Codex AGENTS.md missing secret rule")
end

check("Codex CLI is available locally", skip_in_ci: true) do
  path = run("which", "codex").strip
  assert(!path.empty?, "codex binary not found")
  version = run("codex", "--version")
  assert(version.include?("codex-cli"), "unexpected codex version output: #{version}")
end

check("Codex managed startup section matches canonical source", skip_in_ci: true) do
  output = run("python3", File.join(ROOT, "bin/agent-memory-cli"), "startup", "check",
               "--target", File.join(HOME_DIR, ".codex/AGENTS.md"))
  assert(output.include?('"ok": true'), "managed Memory Hub startup check did not pass")
end

check("Claude Code startup file installed", skip_in_ci: true) do
  claude = File.join(HOME_DIR, ".claude/CLAUDE.md")
  content = read(claude)
  assert(content.include?("memory.context_pack"), "Claude CLAUDE.md missing memory.context_pack")
  assert(content.include?('agent = "claude-code"'), "Claude CLAUDE.md missing agent marker")
  assert(content.include?("memory proposals"), "Claude CLAUDE.md missing proposal rule")
end

check("private file permissions are constrained", skip_in_ci: true) do
  paths = [
    ROOT,
    File.join(ROOT, ".git"),
    File.join(HOME_DIR, ".codex/AGENTS.md"),
    File.join(HOME_DIR, ".claude"),
    File.join(HOME_DIR, ".claude/CLAUDE.md")
  ]
  paths.each do |path|
    mode = File.stat(path).mode & 0o777
    assert((mode & 0o077).zero?, "#{path} should not be group/world accessible, got #{mode.to_s(8)}")
  end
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
    next if %w[README.md README.zh-CN.md].include?(rel)
    content = read(path)
    patterns.each do |pattern|
      findings << "#{path}: #{pattern.source}" if content.match?(pattern)
    end
  end
  assert(findings.empty?, "potential secrets found: #{findings.join('; ')}")
end

check("git remote tracks GitHub origin", skip_in_ci: true) do
  remote = run("git", "-C", ROOT, "remote", "get-url", "origin").strip
  assert(!remote.strip.empty?, "configure an origin for your own repository")
end

failures = CHECKS.select { |(_, ok, _)| ok == false }
skipped = CHECKS.count { |(_, ok, _)| ok == :skip }
CHECKS.each do |name, ok, message|
  case ok
  when :skip then puts "SKIP #{name} (#{message})"
  when true  then puts "PASS #{name}"
  else            puts "FAIL #{name}: #{message}"
  end
end

if failures.empty?
  suffix = skipped.zero? ? "" : ", #{skipped} skipped"
  puts "\nPhase 0 validation passed (#{CHECKS.size - skipped} checks#{suffix})."
else
  warn "\nPhase 0 validation failed (#{failures.size} failures)."
  exit 1
end
