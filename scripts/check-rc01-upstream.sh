#!/bin/sh
set -eu

usage() {
	cat <<'EOF'
Usage: sh scripts/check-rc01-upstream.sh [BASE_REF] [TARGET_REF]

Preview upstream changes using local Git refs. BASE_REF defaults to HEAD.
TARGET_REF defaults to upstream/owrt, with upstream/main as a fallback.
Reports divergence, RC01 override collisions and up to 80 candidate commits.
EOF
}

case ${1-} in
	-h|--help) usage; exit 0 ;;
esac
if [ "$#" -gt 2 ]; then
	usage >&2
	exit 2
fi

repo_root=$(git rev-parse --show-toplevel)
cd "$repo_root"
base_ref=${1-HEAD}
if ! base=$(git rev-parse --verify --quiet --end-of-options "$base_ref^{commit}"); then
	printf 'Unknown base ref: %s\n' "$base_ref" >&2
	exit 2
fi

target_ref=${2-upstream/owrt}
if [ "$#" -lt 2 ] && ! git rev-parse --verify --quiet 'upstream/owrt^{commit}' >/dev/null; then
	target_ref=upstream/main
fi
if ! target=$(git rev-parse --verify --quiet --end-of-options "$target_ref^{commit}"); then
	printf 'Unknown target ref: %s. Run git fetch upstream and retry.\n' "$target_ref" >&2
	exit 2
fi

range=$base..$target
divergence=$base...$target
counts=$(git rev-list --left-right --count "$divergence")
ahead=${counts%%[[:space:]]*}
behind=${counts##*[[:space:]]}
printf '== Divergence (%s relative to %s) ==\nAhead: %s  Behind: %s\n' \
	"$base_ref" "$target_ref" "$ahead" "$behind"

printf '\n== Override Collisions ==\n'
overrides=$(python3 -B - <<'PYTHON'
import json
from pathlib import Path

sources = json.loads(Path("scripts/rc01-platform-sources.json").read_text())
for override in sources["local_overrides"]:
    for path in override["paths"]:
        print(path)
PYTHON
)
set --
while IFS= read -r path; do
	set -- "$@" "$path"
done <<EOF
$overrides
EOF
collisions=$(git diff --name-only --no-renames "$base...$target" -- "$@")
if [ -z "$collisions" ]; then
	printf 'none\n'
else
	printf 'Commits marked < are on the base side, > on the target side.\n'
	while IFS= read -r path; do
		printf '[COLLISION] %s\n' "$path"
		git --no-pager log --full-history --no-decorate --no-color \
			--left-right --format='  %m %h %s' "$divergence" -- "$path"
	done <<EOF
$collisions
EOF
fi

printf '\n== Candidate Commits ==\n'
# A leading tab marks each commit header. Git quotes paths containing tabs.
# Use a merge commit's first-parent diff and retain mixed or unknown paths for review.
history=$(git --no-pager log --no-color --format=format:'%x09%h %s' \
	--name-only --no-renames --diff-merges=first-parent "$range" --)
printf '%s\n' "$history" | awk '
	function report_commit() {
		if (subject == "") return
		if (has_other_platform && !has_review_path) {
			filtered++
			return
		}
		candidates++
		if (candidates <= 80) print subject
	}
	/^\t/ {
		report_commit()
		subject = substr($0, 2)
		has_other_platform = has_review_path = 0
		next
	}
	/^target\/linux\/(mediatek|rockchip|x86|ramips|bcm27xx|sunxi|ath79|kirkwood|armsr)\// {
		has_other_platform = 1
		next
	}
	NF { has_review_path = 1 }
	END {
		report_commit()
		if (!candidates) print "none"
		if (candidates > 80) printf "Showing 80 of %d candidates.\n", candidates
		printf "Candidates: %d. Filtered other-platform-only commits: %d.\n", candidates, filtered
	}
'
