#!/usr/bin/env bash
# Existing exact-request admission, shared by the artifact resolver.
set -euo pipefail
source_api_get() {
  curl --fail --show-error --silent \
    --retry 4 --retry-all-errors --connect-timeout 10 --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer $GH_TOKEN" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com$1"
}

caller_api_get() {
  curl --fail --show-error --silent \
    --retry 4 --retry-all-errors --connect-timeout 10 --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer $CALLER_TOKEN" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com$1"
}

# Compare only the effective declaration, not unrelated PR prose edits.
validate_declaration() {
  local pr=$1 body lines result expected actual
  body=$(jq -r '.body // ""' <<< "$pr" | tr -d '\r') || return 1
  result=0
  lines=$(awk '
    BEGIN { inside=0; starts=0; ends=0 }
    /kuasar-bms-companions/ { invalid=1; exit 2 }
    /^<!--[[:space:]]*kuasar-ci-companions[[:space:]]*$/ {
      starts++; if (inside) exit 2; inside=1; next
    }
    inside && /^[[:space:]]*-->[[:space:]]*$/ { ends++; inside=0; next }
    inside { print }
    END {
      if (invalid) exit 2
      if (starts == 0) exit 3
      if (starts != 1 || ends != 1 || inside) exit 2
    }
  ' <<< "$body") || result=$?
  case "$result" in
    0)
      actual=$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d' <<< "$lines" | LC_ALL=C sort)
      [ -n "$actual" ] || return 1
      ;;
    3)
      if grep -Fq '<!-- kuasar-ci-companions' <<< "$body"; then return 1; fi
      actual=""
      ;;
    *) return 1 ;;
  esac
  expected=$(jq -er '
    if type == "array" then
      map(.repository + "#" + (.pull_request_number | tostring)) | sort | join("\n")
    else error("companion candidates must be an array") end
  ' <<< "$COMPANION_CANDIDATES") || return 1
  [ "$actual" = "$expected" ]
}

validate_primary() {
  local response pr base_branch
  response=$(source_api_get "/repos/$CANDIDATE_REPOSITORY/git/commits/$CANDIDATE_SHA")
  pr=$(caller_api_get "/repos/$CANDIDATE_REPOSITORY/pulls/$CANDIDATE_PR")
  base_branch=$(source_api_get "/repos/$CANDIDATE_REPOSITORY/git/ref/heads/$CANDIDATE_BASE_REF")
  jq -e \
    --arg candidate "$CANDIDATE_SHA" \
    --arg base "$CANDIDATE_BASE_SHA" \
    --arg head "$CANDIDATE_HEAD_SHA" '
      .sha == $candidate
      and (.parents | length) == 2
      and .parents[0].sha == $base
      and .parents[1].sha == $head
    ' <<< "$response" >/dev/null \
    && jq -e \
      --arg repository "$CANDIDATE_REPOSITORY" \
      --argjson number "$CANDIDATE_PR" \
      --arg candidate "$CANDIDATE_SHA" \
      --arg base "$CANDIDATE_BASE_SHA" \
      --arg base_ref "$CANDIDATE_BASE_REF" \
      --arg head "$CANDIDATE_HEAD_SHA" '
        .number == $number
        and .state == "open"
        and .draft == false
        and .base.ref == $base_ref
        and .base.repo.full_name == $repository
        and .base.sha == $base
        and .head.repo.private == false
        and (.head.repo.full_name | type == "string" and length > 0)
        and .head.sha == $head
        and .merge_commit_sha == $candidate
      ' <<< "$pr" >/dev/null \
    && jq -e --arg base "$CANDIDATE_BASE_SHA" '.object.sha == $base' \
      <<< "$base_branch" >/dev/null \
    && validate_declaration "$pr"
}

validate_companion() {
  local record=$1 repository number candidate base base_ref head
  local merge_ref head_ref commit pr base_branch snapshot
  repository=$(jq -r '.repository' <<< "$record")
  number=$(jq -r '.pull_request_number' <<< "$record")
  candidate=$(jq -r '.candidate_sha' <<< "$record")
  base=$(jq -r '.base_sha' <<< "$record")
  base_ref=$(jq -r '.base_ref' <<< "$record")
  head=$(jq -r '.head_sha' <<< "$record")
  merge_ref=$(source_api_get "/repos/$repository/git/ref/pull/$number/merge") \
    || return 1
  head_ref=$(source_api_get "/repos/$repository/git/ref/pull/$number/head") \
    || return 1
  commit=$(source_api_get "/repos/$repository/git/commits/$candidate") \
    || return 1
  pr=$(source_api_get "/repos/$repository/pulls/$number") \
    || return 1
  base_branch=$(source_api_get "/repos/$repository/git/ref/heads/$base_ref") \
    || return 1
  snapshot=$(jq -cn \
    --argjson merge "$merge_ref" \
    --argjson head_ref "$head_ref" \
    --argjson commit "$commit" \
    --argjson pr "$pr" \
    --argjson base_branch "$base_branch" \
    '{merge: $merge, head_ref: $head_ref, commit: $commit,
      pr: $pr, base_branch: $base_branch}')
  jq -e \
    --arg repository "$repository" \
    --argjson number "$number" \
    --arg merge_ref "refs/pull/$number/merge" \
    --arg head_ref "refs/pull/$number/head" \
    --arg candidate "$candidate" \
    --arg base "$base" \
    --arg base_ref "$base_ref" \
    --arg head "$head" '
      .merge.ref == $merge_ref
      and .merge.object.sha == $candidate
      and .head_ref.ref == $head_ref
      and .head_ref.object.sha == $head
      and .commit.sha == $candidate
      and (.commit.parents | length) == 2
      and .commit.parents[0].sha == $base
      and .commit.parents[1].sha == $head
      and .pr.number == $number
      and .pr.state == "open"
      and .pr.draft == false
      and .pr.base.ref == $base_ref
      and .pr.base.repo.full_name == $repository
      and .pr.base.repo.private == false
      and .pr.base.sha == $base
      and .pr.head.repo.private == false
      and .pr.head.sha == $head
      and .pr.merge_commit_sha == $candidate
      and .base_branch.object.sha == $base
    ' <<< "$snapshot" >/dev/null
}

validate_primary \
  || { echo "candidate no longer matches the exact open pull request" >&2; exit 1; }
while IFS= read -r companion; do
  validate_companion "$companion" \
    || { echo "companion no longer matches the exact open pull request" >&2; exit 1; }
done < <(jq -c '.[]' <<< "$COMPANION_CANDIDATES")
