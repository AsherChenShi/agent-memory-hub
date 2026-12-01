# Contributing to Agent Memory Hub

## Before opening a pull request

Explain the change, how to reproduce it, and which checks you ran. Use synthetic
fixtures for tests and examples. Keep credentials, personal vault memories, and
raw captures out of commits, patches, and pull requests.

Run these checks from the repository root:

```bash
python3 scripts/check_public_release.py
ruby scripts/phase0_check.rb
ruby scripts/phase1_check.rb
ruby scripts/phase1_5_check.rb
ruby scripts/phase1_5_secrets_check.rb
ruby scripts/phase2_5_check.rb
ruby scripts/phase2_safety_check.rb
ruby scripts/phase3_check.rb
python3 -m unittest discover -s tests
node --test tests/test_openclaw_wechat.mjs tests/test_obsidian_plugin.cjs
git ls-files -z | xargs -0 python3 scripts/secret_scan.py --quiet
```

Stage any new files you intend to contribute before running the tracked-file
secret scan so it includes them.

## Contributor License Agreement (CLA)

By submitting a pull request, patch, or other contribution for inclusion in
this repository, you agree to this CLA on behalf of yourself or the legal
entity you are authorized to represent. You represent that you have the legal
right to submit the contribution and grant the rights below.

You grant Asher Chen, the project's copyright holder and maintainer, a
perpetual, worldwide, non-exclusive, no-charge, royalty-free, irrevocable
copyright license to reproduce, modify, prepare derivative works of, publicly
display and perform, sublicense, and distribute your contribution and its
derivatives. You also grant Asher Chen a perpetual, worldwide, non-exclusive,
no-charge, royalty-free, irrevocable patent license to make, have made, use,
offer to sell, sell, import, otherwise transfer, and sublicense the contribution
under patent claims you can license that are necessarily infringed by your
contribution alone or by its combination with the project as submitted.

Both grants allow Asher Chen to use and sublicense the contribution under
the repository's [AGPL-3.0-only license](LICENSE) and under any
[commercial or proprietary license](LICENSE-COMMERCIAL.md) Asher Chen offers.
You retain ownership of your contribution.
