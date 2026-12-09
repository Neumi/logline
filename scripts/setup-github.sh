#!/usr/bin/env bash
# Creates the issue labels used by triage (CONTRIBUTING.md → Triage). Run once, from
# the repository, with the GitHub CLI logged in: scripts/setup-github.sh [owner/repo]
set -euo pipefail
REPO=${1:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}

label() { gh label create "$1" --repo "$REPO" --color "$2" --description "$3" --force; }

label bug             d73a4a "Something does not work"
label enhancement     a2eeef "A new feature or an improvement"
label question        d876e3 "A question rather than a problem"
label documentation   0075ca "Docs and guides"
label needs-info      fbca04 "Waiting for details from the reporter"
label safety          b60205 "Position, depth, routes, AIS or alarms: needs careful human review"
label "good first issue" 7057ff "Good for newcomers"
label "help wanted"   008672 "Extra attention is wanted"
for a in chart instruments sources history sonar demo install; do
  label "area:$a" c5def5 "Area: $a"
done
echo "labels ready in $REPO"
