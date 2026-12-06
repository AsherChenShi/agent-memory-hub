# Public distribution boundary

The public repository is maintained independently from the private memory vault.
Only framework code, generic policies, tests, documentation and existing public
examples are synchronized. Private Git history is never merged or pushed here.

Excluded from synchronization:

- Personal profiles, preferences, career/project records and approved memories.
- Conversations, imported events, captured articles, proposals and drafts.
- Client configuration, automation state, machine paths, gateway account IDs,
  audit logs, indexes, Keychain values and local secret/device configuration.
- Runtime acceptance reports and recovery journals.

The supplied profiles and `projects/example-project` are editable templates.
The trial starts with an empty wiki, inbox and sources. The installer creates
the runtime directories locally. Root paths use `/work/` or `/path/to/` examples. Replace placeholders
with your checkout path during installation. The source is released under
[AGPL-3.0-only](../LICENSE), with separate [commercial licensing](../LICENSE-COMMERCIAL.md).
Contributions use the [CLA](../CONTRIBUTING.md#contributor-license-agreement-cla).

## Release checks

1. Synchronize only selected code/policy/document files in an independent clone.
2. Inspect differences and templates; do not copy the entire private checkout.
3. Run `python3 scripts/check_public_release.py`. For a private extra deny list,
   pass `--deny-file` pointing to a local JSON array outside this repository.
   Findings show rule names and file names, never matched private values.
4. Run `python3 scripts/validate_upgrade.py --portable` and the tracked-file
   secret scanner. Public-data checks and all tests must pass before commit.
5. Use a public no-reply commit identity. Commit only reviewed release files,
   push to the public remote, and verify the remote head and CI result.

Checks cover known patterns and distribution paths; they do not prove that
arbitrary free text is anonymous. New personal memories should stay in your
own private vault. Local runtime files remain ignored by Git.

`public-templates.json` pins the reviewed public profile, project, registry,
startup exports, gateway and device examples. Unrecognized edits to those templates fail
the release check, even if they contain no obvious identifiers. Intentionally
updating a generic example requires reviewing its diff and updating the manifest.
