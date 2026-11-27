#!/usr/bin/env ruby
# frozen_string_literal: true

require "json"
require "open3"
require "yaml"

ROOT = File.expand_path("..", __dir__)
GATEWAY = File.join(ROOT, "bin", "agent-memory-message-gateway")
CLI = File.join(ROOT, "bin", "agent-memory-cli")
SCANNER = File.join(ROOT, "scripts", "secret_scan.py")
REFS = File.join(ROOT, "secrets", "refs.yaml")
DEVICES = File.join(ROOT, "secrets", "devices.yaml")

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

# Run a command, return [stdout, stderr, status]; never raises on non-zero.
def run_soft(*cmd)
  Open3.capture3(*cmd)
end

check("secrets registry and device file exist") do
  assert(File.file?(REFS), "missing secrets/refs.yaml")
  assert(File.file?(DEVICES), "missing secrets/devices.yaml")
end

check("refs.yaml schema is complete") do
  data = YAML.load_file(REFS)
  assert(data.is_a?(Hash) && data["secrets"].is_a?(Hash), "refs.yaml missing 'secrets' map")
  required_fields = %w[provider service account purpose migration_policy]
  valid_providers = %w[macos-keychain linux-libsecret 1password-cli isolated-env auto]
  valid_policies = %w[allow approval_required deny]
  data["secrets"].each do |id, ref|
    required_fields.each do |f|
      assert(!ref[f].nil? && ref[f].to_s != "", "#{id} missing field #{f}")
    end
    assert(valid_providers.include?(ref["provider"]),
           "#{id} provider must be one of #{valid_providers.join('/')}")
    assert(valid_policies.include?(ref["migration_policy"]),
           "#{id} migration_policy must be one of #{valid_policies.join('/')}")
  end
end

check("age migration identity is migration_policy: deny") do
  data = YAML.load_file(REFS)
  age = data["secrets"]["age_migration_identity"]
  assert(!age.nil?, "age_migration_identity not registered")
  assert(age["migration_policy"] == "deny",
         "age identity must never be exportable (migration_policy: deny)")
end

check("refs.yaml contains no secret values") do
  out, _err, status = run_soft("python3", SCANNER, "--quiet", REFS)
  assert(status.success?, "secret_scan found secret-like content in refs.yaml: #{out}")
end

check("agent-memory-cli secrets check returns structured report") do
  out, _err, _status = run_soft("python3", CLI, "secrets", "check")
  report = JSON.parse(out)
  assert(report.key?("secrets") && report["secrets"].is_a?(Array), "check report missing secrets array")
  assert(report.key?("missing_required"), "check report missing 'missing_required'")
  # Each row must classify status, never crash on a missing Keychain item.
  report["secrets"].each do |row|
    assert(row.key?("status"), "secret row missing status: #{row.inspect}")
  end
end

check("missing secret is fail-closed across backends (absent, not crash)") do
  # On macOS exercises live Keychain lookup; on Linux/other platforms exercises
  # the isolated-env fail-closed path so CI runs cleanly cross-platform.
  script = if RUBY_PLATFORM.include?("darwin")
    <<~PY
      import sys; sys.path.insert(0, #{File.join(ROOT, 'scripts').inspect})
      import secret_backend as sb
      print(sb.keychain_present("agent-memory.definitely-absent", "nope"))
    PY
  else
    <<~PY
      import os, sys; sys.path.insert(0, #{File.join(ROOT, 'scripts').inspect})
      import secret_backend as sb
      os.environ["AGENT_MEMORY_ALLOW_ENV_SECRETS"] = "1"
      print(sb.get_backend("isolated-env").present("agent-memory.definitely-absent", "nope"))
    PY
  end
  out, err, status = run_soft("python3", "-c", script)
  assert(status.success?, "fail-closed probe crashed: #{err}")
  assert(out.strip == "False", "absent secret should report False, got #{out.strip}")
end

check("gateway resolves token via Keychain backend, not bare env") do
  src = File.read(GATEWAY)
  assert(src.include?("get_telegram_token"), "gateway must route token through get_telegram_token")
  assert(src.include?("secret_backend"), "gateway must import secret_backend")
  # The old unconditional os.environ["TELEGRAM_BOT_TOKEN"] direct index in the
  # send path must be gone (env only allowed behind the dev flag helper).
  assert(!src.include?('os.environ["TELEGRAM_BOT_TOKEN"]'),
         "gateway still hard-reads os.environ[\"TELEGRAM_BOT_TOKEN\"]")
end

check("secret scanner rejects .age bundles by path rule") do
  require "tempfile"
  bundle = File.join(ROOT, "secrets", "_probe.age")
  File.write(bundle, "binary-ish")
  begin
    out, err, status = run_soft("python3", SCANNER, bundle)
    assert(!status.success?, ".age bundle should be flagged")
    combined = "#{out}#{err}"
    assert(combined.include?("age_bundle") || combined.include?(".age"), "expected age_bundle finding")
  ensure
    File.delete(bundle) if File.exist?(bundle)
  end
end

check(".age bundles are gitignored") do
  probe = File.join(ROOT, "secrets", "_probe2.age")
  File.write(probe, "x")
  begin
    out, _err, _status = run_soft("git", "-C", ROOT, "check-ignore", probe)
    assert(out.strip != "", ".age files must be gitignored")
  ensure
    File.delete(probe) if File.exist?(probe)
  end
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
  puts "\nPhase 1.5 secrets validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 1.5 secrets validation failed (#{failures.size} failures)."
  exit 1
end
