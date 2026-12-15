## What changed

<!-- One or two sentences. Link the issue if there is one. -->

## Why

<!-- The user-facing problem or maintenance reason. -->

## Verification

<!-- Paste the commands you ran and their result. GUI changes need a screenshot. -->

- [ ] `python -m compileall scripts`
- [ ] `python -m unittest discover -s tests -v`
- [ ] `python scripts/verify_brand.py`
- [ ] Console built (`cd console && npm ci && npm run build`) when `console/src` changed
- [ ] No secrets, tokens, `config.json`, or `data/` included

## Safety / compatibility

- [ ] Touches the safety gate (`task_executor`) or an entry point
- [ ] Changes an executor driver or `agent_registry.json`
- [ ] Changes install/uninstall/update behavior
- [ ] Needs a migration note in `CHANGELOG.md`
