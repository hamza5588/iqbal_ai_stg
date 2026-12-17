#!/bin/sh
# Shows whether a commit on one organization's branch is also present in, or
# would apply to, the other organizations' branches. Read-only.
# Usage: sh .githooks/branch-check.sh [commit]   (default: HEAD)
# Keep this list in step with the branch map in AGENTS.md.
ORG_BRANCHES="DIL=feature/subtopic-learning-system
Modernage=modernage
IqbalAI=feature/chat-workspace-lessons"

commit=$(git rev-parse --verify --quiet "${1:-HEAD}^{commit}") || { echo "Unknown commit: $1" >&2; exit 1; }
parent=$(git rev-parse --verify --quiet "$commit^1") || { echo "Commit has no parent." >&2; exit 1; }
# When this commit is itself a port, the original's id is in its message.
origins=$(git log -1 --format=%B "$commit" | sed -n 's/^(cherry picked from commit \([0-9a-f]*\))$/\1/p')

echo "Commit $(git log -1 --format='%h %s' "$commit")"
echo "$ORG_BRANCHES" | while IFS='=' read -r org branch; do
    if ! git rev-parse --verify --quiet "refs/heads/$branch" >/dev/null; then
        echo "  $org ($branch): no local branch, not checked"
        continue
    fi
    if git merge-base --is-ancestor "$commit" "$branch"; then
        echo "  $org ($branch): has this commit"
        continue
    fi
    ported=""
    for id in $commit $origins; do
        if git merge-base --is-ancestor "$id" "$branch" 2>/dev/null ||
           [ -n "$(git log -1 --format=%h --fixed-strings --grep="cherry picked from commit $id" "$branch")" ]; then
            ported=1
        fi
    done
    if [ -n "$ported" ]; then
        echo "  $org ($branch): already ported"
        continue
    fi
    git merge-tree --write-tree --name-only --no-messages --merge-base="$parent" "$branch" "$commit" >/dev/null 2>&1
    case $? in
        0) echo "  $org ($branch): NOT there, would apply cleanly" ;;
        1) echo "  $org ($branch): NOT there, would conflict" ;;
        *) echo "  $org ($branch): NOT there, could not test (needs git 2.40+)" ;;
    esac
done
