#!/bin/sh
# docs/quality.md#pushes-to-main
#
# Print the pull-request head whose named checks already passed on exactly the tree that
# SHA, a push to BRANCH, carries. Exit 1, giving the reason, when no such head exists; any
# other failure exits non-zero too, so the caller runs every job.
#
# Usage: tested-tree.sh REPO BRANCH SHA CHECK...
set -eu
[ $# -ge 4 ] || {
    echo "usage: $0 REPO BRANCH SHA CHECK..." >&2
    exit 2
}
repo=$1
branch=$2
sha=$3
shift 3
case "$sha" in
    *[!0-9a-f]* | "") echo "Not a commit SHA: $sha" >&2; exit 2 ;;
esac
case "$branch" in
    *[!A-Za-z0-9._/-]* | "") echo "Not a branch name: $branch" >&2; exit 2 ;;
esac

untested() {
    echo "Run every job: $*." >&2
    exit 1
}

pulls=$(gh api "repos/$repo/commits/$sha/pulls" --jq ".[]
    | select(.merged_at != null and .merge_commit_sha == \"$sha\" and .base.ref == \"$branch\")
    | \"\(.number) \(.head.sha)\"")
[ -n "$pulls" ] || untested "$sha is not the merge of a pull request into $branch"
number=${pulls%% *}
head=$(printf '%s\n' "$pulls" | sed -n '1s/^[0-9]* //p')

tree=$(gh api "repos/$repo/git/commits/$sha" --jq .tree.sha)
head_tree=$(gh api "repos/$repo/git/commits/$head" --jq .tree.sha)
[ "$tree" = "$head_tree" ] ||
    untested "$sha has tree $tree, but #$number was tested at $head with tree $head_tree"

runs=$(gh api --paginate "repos/$repo/commits/$head/check-runs?per_page=100" \
    --jq '.check_runs[] | "\(.conclusion)\t\(.name)"')
for check; do
    conclusions=$(printf '%s\n' "$runs" | awk -F '\t' -v name="$check" '$2 == name { print $1 }' | sort -u)
    [ -n "$conclusions" ] || untested "$check did not run on #$number's head $head"
    [ "$conclusions" = success ] ||
        untested "$check on #$number's head $head concluded $(printf '%s' "$conclusions" | tr '\n' ' ')"
done

echo "Already tested: $sha has the tree of #$number's head $head, where $* passed." >&2
echo "$head"
