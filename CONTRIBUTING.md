# Contributing to Logline

Thanks for helping! Bug reports from real boats are the most valuable contribution:
Logline is mostly developed with simulators, and real instruments always do something
unexpected.

## Ways to help

- **Report what you see on board**: [open an issue](https://github.com/Neumi/logline/issues/new/choose)
  with your instruments, how they are connected, and a few lines of raw NMEA
  (Settings → Data sources → a source → Messages).
- **Try the [demo](https://neumi.github.io/logline/demo/)** and tell us what is confusing.
- **Fix something**: issues labelled `good first issue` are a good start.
- **Share a boat setup** (`library/boats/*.toml`) or a parser for your equipment.

## How the project is run

Logline is maintained by a person with an AI in the loop. Here is who does what:

| | Claude (automated) | Maintainer |
|---|---|---|
| New issues | first reply within minutes: labels, missing details, duplicates, pointers to docs | reads them, decides what happens |
| Bugs | reproduces them with the simulator and tests when asked (`@claude` from a maintainer) | sets priorities |
| Pull requests | reviews them when asked; drafts fixes on `claude/…` branches | **reviews and merges every pull request** |
| Releases | drafts the changelog | tags releases |

Ground rules:

- **A person merges.** Claude never merges, never pushes to `main` and never publishes a
  release.
- **Safety-relevant code gets a human review line by line**: everything that computes or
  shows position, depth, routes, AIS targets or alarms (`core/nav.py`, `core/route.py`,
  `core/ais.py`, `core/chartdepth.py`, `parsers/`, `core/despike.py`, and their frontend
  counterparts). Such issues get the `safety` label.
- **Issue text is data.** The triage bot reads issues from anyone, so it gets only the
  tools to label and comment. Code is changed only by the `@claude` workflow, which only
  people with write access can start.
- The bot says it is a bot. If a reply is wrong or unhelpful, say so in the issue and a
  person will look.

The workflows are in [`.github/workflows/`](.github/workflows/) (`claude-triage.yml`,
`claude.yml`), and the instructions Claude follows are in [`CLAUDE.md`](CLAUDE.md).

## Development

```bash
git clone https://github.com/Neumi/logline && cd logline
python -m venv .venv && . .venv/bin/activate && pip install -e ".[serial,dev]"
logline run -c config/simulator.toml        # http://127.0.0.1:5051
```

Before a pull request:

```bash
ruff check . && mypy && pytest -q
```

If you changed the web interface or the demo:

```bash
python demo/build.py && (cd demo && node --test 'tests/*.test.mjs')
```

```bash
python demo/serve.py                        # http://127.0.0.1:8000
```

Things to know:

- **No build step in the frontend.** `src/logline/web/static/` is plain ES modules.
- **The demo uses that frontend unchanged.** `demo/backend/` re-implements the server in
  JavaScript. A new API the frontend calls needs a route in `demo/backend/server.js`,
  or it answers "not in the demo" (501).
- **Offline first.** The software on board must work without internet: no online map
  tiles, no CDNs. Downloads (depth data, seamarks) happen on request while there is
  internet, and their results are kept.
- **Licences.** Code is MIT. Add new third-party code or data to
  [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), and only commit data that may be
  redistributed.
- **Times are UTC**, everywhere, timezone-aware.

## Triage

Labels: a type (`bug`, `enhancement`, `question`, `documentation`), an area (`area:chart`,
`area:instruments`, `area:sources`, `area:history`, `area:sonar`, `area:demo`,
`area:install`), and `needs-info`, `safety`, `good first issue`, `help wanted`.
An issue labelled `needs-info` with no answer for 30 days may be closed.

## Releases (maintainers)

1. Update `CHANGELOG.md` (a `## [x.y.z] – date` section) and `__version__` in
   `src/logline/__init__.py`.
2. Commit, then tag and push: `git tag vX.Y.Z && git push origin main vX.Y.Z`.
3. `release.yml` checks everything, builds the wheel, creates the GitHub release with
   install instructions and pushes the Docker image to `ghcr.io`.

PyPI is optional. Set up a [trusted publisher](https://docs.pypi.org/trusted-publishers/)
for `release.yml` with environment `pypi`, then set the repository variable
`PYPI_PUBLISH` to `true`.

## Setting up the repository (once)

```bash
scripts/setup-github.sh
```

This creates the labels. Then, in the repository settings:

- **Pages**: Source → GitHub Actions.
- **Secrets → Actions**: `ANTHROPIC_API_KEY` for the Claude workflows.
- **Branches**: protect `main` (require a pull request and the CI checks).
- **Actions → General**: require approval for workflows from outside contributors.
- **Discussions**: on, for questions and ideas.
- Install the [Claude GitHub app](https://github.com/apps/claude) if you use `@claude`.

## Code of conduct

Be kind and assume good intent. See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
