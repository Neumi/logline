## What and why

<!-- What changes, and the problem it solves. "Fixes #123" if there is an issue. -->

## Checks

- [ ] `ruff check . && mypy && pytest -q`
- [ ] `python demo/build.py && (cd demo && node --test 'tests/*.test.mjs')` if the web interface or the demo changed
- [ ] a new API the frontend calls has a route in `demo/backend/server.js` (or answers 501 there)
- [ ] new third-party code or data is in `THIRD_PARTY_NOTICES.md`
- [ ] tried on real instruments (say which), or only with the simulator
