#!/usr/bin/env bash
# Everything CI would check, one step after another, then a summary.
#
#   scripts/check.sh            every step
#   scripts/check.sh --fast     no engine containers, no tox, no docs build
#
# The engine suites run one engine at a time: several containers at once can
# hang a Podman VM. CI=1 makes a missing container runtime fail those steps
# instead of skipping them.
set -u

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
fast=false
[ "${1:-}" = "--fast" ] && fast=true

passed=0
failed=""
log_dir=$(mktemp -d)

step() {
    local name=$1
    shift
    local log="$log_dir/${name//[^a-zA-Z0-9]/_}.log"
    printf '%-28s' "$name"
    local start=$SECONDS
    if "$@" >"$log" 2>&1; then
        printf 'ok    %4ss\n' $((SECONDS - start))
        passed=$((passed + 1))
    else
        printf 'FAIL  %4ss  %s\n' $((SECONDS - start)) "$log"
        tail -n 15 "$log" | sed 's/^/    /'
        failed="$failed${failed:+, }$name"
    fi
}

in_dir() {
    local dir=$1
    shift
    (cd "$root/$dir" && "$@")
}

step "ruff check" uv run ruff check .
step "ruff format" uv run ruff format --check .
step "ty" uv run ty check
step "python-sift" in_dir packages/python-sift uv run pytest -q -m "not containers"
step "django-sift" in_dir packages/django-sift uv run pytest -q -m "not containers and not browser"
step "django-sift browser" in_dir packages/django-sift uv run pytest -q -m browser
step "django-sift-modelsearch" in_dir packages/django-sift-modelsearch uv run pytest -q
step "django-sift-wagtail" in_dir packages/django-sift-wagtail uv run pytest -q

if ! $fast; then
    export CI=1
    core=packages/python-sift
    step "postgres" in_dir "$core" uv run pytest -q -m containers tests/test_sql.py tests/test_postgres_typos.py tests/test_postgres_analysis.py tests/test_services.py
    step "django postgres" in_dir packages/django-sift uv run pytest -q -m containers tests/test_postgres.py
    step "elasticsearch" in_dir "$core" uv run pytest -q -m containers tests/test_esfamily.py -k elasticsearch
    step "opensearch" in_dir "$core" uv run pytest -q -m containers tests/test_esfamily.py -k opensearch
    step "meilisearch" in_dir "$core" uv run pytest -q -m containers tests/test_meilisearch.py
    step "typesense" in_dir "$core" uv run pytest -q -m containers tests/test_typesense.py
    step "solr" in_dir "$core" uv run pytest -q -m containers tests/test_solr.py
    step "request limits" in_dir "$core" uv run pytest -q -m containers tests/test_requests.py
    step "phonetic fields" in_dir "$core" uv run pytest -q -m containers tests/test_phonetics.py
    unset CI
    step "tox django52" uv run tox -e django52
    step "tox siftwagtail74" uv run tox -e siftwagtail74
    node="$HOME/.local/share/mise/installs/node/24/bin"
    [ -d "$node" ] && export PATH="$node:$PATH"
    step "docs" in_dir docs sh -c "npm ci --silent && npm run build"
fi

echo
echo "$passed passed${failed:+; failed: $failed}"
echo "logs: $log_dir"
[ -z "$failed" ]
