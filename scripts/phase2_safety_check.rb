#!/usr/bin/env ruby
# frozen_string_literal: true

# Covers the review-driven safety hardening (implementation plan items 7/8/9):
#   - Policy Engine fail-closed startup (lint_policies / POLICY_LOAD_FAILED)
#   - authorize() fail-closed on exception
#   - task-type-aware context_pack budgets
#   - last_validated_at staleness detection

require "json"
require "open3"
require "fileutils"
require "tmpdir"

ROOT = File.expand_path("..", __dir__)
MCP = File.join(ROOT, "bin", "agent-memory-mcp")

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

def run_soft(*cmd)
  Open3.capture3(*cmd)
end

# Load the MCP module in a Python subprocess and eval a snippet against it.
def py_eval(snippet)
  prelude = <<~PY
    import importlib.machinery, importlib.util
    loader = importlib.machinery.SourceFileLoader('amm', #{MCP.inspect})
    spec = importlib.util.spec_from_loader('amm', loader)
    amm = importlib.util.module_from_spec(spec)
    loader.exec_module(amm)
  PY
  out, err, status = run_soft("python3", "-c", prelude + snippet)
  raise "python failed: #{err}" unless status.success?
  out.strip
end

check("lint-policies passes on valid policies") do
  out, _err, status = run_soft("python3", MCP, "lint-policies")
  data = JSON.parse(out)
  assert(status.success?, "lint-policies exited non-zero")
  assert(data["ok"] == true, "lint-policies not ok: #{out}")
end

check("broken policy is fail-closed (POLICY_LOAD_FAILED)") do
  # Other readers can run at the same time. Corrupt only the disposable copy.
  source = File.join(ROOT, "policies", "agent-permissions.yaml")
  before = File.stat(source)
  Dir.mktmpdir("amh-policy-check") do |root|
    %w[bin scripts policies].each { |sub| Dir.mkdir(File.join(root, sub)) }
    probe = File.join(root, "bin", "agent-memory-mcp")
    FileUtils.cp(MCP, probe)
    %w[scripts/*.py policies/*.yaml].each do |pattern|
      Dir.glob(File.join(ROOT, pattern)).each do |path|
        FileUtils.cp(path, File.join(root, File.basename(File.dirname(path))))
      end
    end
    valid, _err, status = run_soft("python3", "-B", probe, "lint-policies")
    assert(status.success? && JSON.parse(valid)["ok"], "isolated valid policies failed")
    File.write(File.join(root, "policies", "agent-permissions.yaml"), ": : not valid yaml : [\n  unbalanced")
    out, _err, status = run_soft("python3", "-B", probe, "lint-policies")
    data = JSON.parse(out) rescue { "ok" => nil }
    assert(!status.success?, "broken policy should exit non-zero")
    assert(data["code"] == "POLICY_LOAD_FAILED" || data["ok"] == false,
           "expected POLICY_LOAD_FAILED, got #{out}")
  end
  after = File.stat(source)
  assert(before.ino == after.ino && before.ctime == after.ctime, "shared policy changed during fault injection")
end

check("authorize() is fail-closed on exception") do
  result = py_eval(<<~PY)
    class BadRow:
        def __getitem__(self, k): raise RuntimeError('boom')
        def keys(self): return []
    print(amm.authorize(BadRow(), 'codex'))
  PY
  assert(result == "deny", "authorize should deny on exception, got #{result}")
end

check("context_pack debug_production weights pitfalls highest") do
  out, _err, _status = run_soft("python3", MCP, "context-pack",
                                "--task", "fix production auth bug incident",
                                "--project", "example-project")
  data = JSON.parse(out)
  assert(data["task_type"] == "debug_production", "task_type=#{data['task_type']}")
  pitfalls = data.dig("budget", "known_pitfalls").to_i
  assert(pitfalls >= 35, "debug_production pitfalls should be >=35, got #{pitfalls}")
end

check("context_pack write_doc weights project context highest") do
  out, _err, _status = run_soft("python3", MCP, "context-pack",
                                "--task", "update the readme documentation guide",
                                "--project", "example-project")
  data = JSON.parse(out)
  assert(data["task_type"] == "write_doc", "task_type=#{data['task_type']}")
  pc = data.dig("budget", "project_context").to_i
  assert(pc >= 30, "write_doc project_context should be >=30, got #{pc}")
end

check("context_pack falls back to unknown for unmatched task") do
  out, _err, _status = run_soft("python3", MCP, "context-pack",
                                "--task", "qqzz nonsense xyzzy",
                                "--project", "example-project")
  data = JSON.parse(out)
  assert(data["task_type"] == "unknown", "expected unknown, got #{data['task_type']}")
end

check("MCP context_pack schema exposes task_type enum") do
  out = py_eval(<<~PY)
    import json
    schema = next(t for t in amm.tool_schemas() if t["name"] == "memory.context_pack")
    print(json.dumps(schema["inputSchema"]["properties"].get("task_type", {})))
  PY
  task_type = JSON.parse(out)
  values = task_type.fetch("enum")
  expected = %w[
    unknown debug_production design_new_feature refactor write_doc
    code_review research security_review writing_synthesis
  ]
  assert(task_type["type"] == "string", "task_type must be a string schema")
  missing = expected - values
  assert(missing.empty?, "task_type enum missing: #{missing.join(', ')}")
end

check("sensitivity secret does not bypass secret scanner") do
  out = py_eval(<<~PY)
    import json
    fake_key = "sk-proj-" + "aZ9qLm2P" + "vR7tKx4N" + "hY8sWd5B" + "cE6uJp3M"
    text = f"---\\nsensitivity: secret\\n---\\n# Bad Secret Reference\\napi_key: \\"{fake_key}\\"\\n"
    print(json.dumps(amm.secret_scan_text(text, source="probe.md")))
  PY
  findings = JSON.parse(out)
  rules = findings.map { |finding| finding.fetch("rule") }
  assert(rules.any? { |rule| rule.start_with?("prefix:openai_api_key") },
         "secret scanner should catch OpenAI key even with sensitivity: secret")
  assert(rules.include?("assignment"),
         "secret scanner should catch assignment even with sensitivity: secret")
end

check("stale_warning fires past threshold, silent when fresh") do
  # authority_level inferred => 30-day threshold. 2000-day-old = stale.
  stale = py_eval("print(amm.compute_stale_warning('decision','inferred','2020-01-01',''))")
  assert(stale != "None", "old inferred memory should be stale, got #{stale}")
  assert(stale.include?("days_since"), "stale warning missing days_since")

  fresh = py_eval("import datetime as d; print(amm.compute_stale_warning('decision','inferred', d.date.today().isoformat(), ''))")
  assert(fresh == "None", "fresh memory should not be stale, got #{fresh}")

  # All-abstain (type=decision null + authority=hard_rule null) => never stale,
  # even when ancient. This matches the "min of numeric votes; all-abstain =
  # never" resolution rule (design §7.1).
  never = py_eval("print(amm.compute_stale_warning('decision','hard_rule','2000-01-01',''))")
  assert(never == "None", "all-abstain memory should never be stale, got #{never}")
end

failures = CHECKS.reject { |(_, ok, _)| ok }
CHECKS.each do |name, ok, message|
  puts(ok ? "PASS #{name}" : "FAIL #{name}: #{message}")
end

if failures.empty?
  puts "\nPhase 2 safety validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 2 safety validation failed (#{failures.size} failures)."
  exit 1
end
