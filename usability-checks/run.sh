#!/usr/bin/env bash
# Daily usability sweep of the OpenMS web apps.
#
# For every app in apps.json: shallow-clone its default branch, install its
# requirements into a cached venv, start it with Streamlit, and let check.mjs
# walk every page in a fresh workspace and in the app's demo workspace.
# Apps with a live deployment are also checked at their public URL.
#
# usage: usability-checks/run.sh [OUT_DIR] [APP ...]
# env:   WORK_DIR (default /tmp/usability-checks), VENV_DIR (default /tmp/venvs),
#        SKIP_LIVE=1, SKIP_LOCAL=1
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
STAMP="$(date -u +%Y-%m-%d_%H%M)"
OUT="${1:-/mnt/project-files/usability-checks/$STAMP}"
shift || true
WORK="${WORK_DIR:-/tmp/usability-checks}"
VENVS="${VENV_DIR:-/tmp/venvs}"
mkdir -p "$OUT" "$WORK/src" "$VENVS"
OUT="$(cd "$OUT" && pwd)"

APPS=("$@")
if [ ${#APPS[@]} -eq 0 ]; then
  mapfile -t APPS < <(python3 -c "import json;print('\n'.join(json.load(open('$HERE/apps.json'))))")
fi

cfg() { python3 -c "import json,sys;v=json.load(open('$HERE/apps.json'))['$1'].get('$2');print('' if v is None else ('1' if v is True else v))"; }

# The live deployments' captcha is read by captcha/solve.py (see check.mjs).
if [ -z "${SKIP_LIVE:-}" ] && [ ! -x "$VENVS/solver/bin/python" ]; then
  uv venv -q -p 3.11 "$VENVS/solver" >>"$OUT/solver-setup.log" 2>&1 &&
    UV_HTTP_TIMEOUT=600 VIRTUAL_ENV="$VENVS/solver" uv pip install -q tensorflow-cpu captcha==0.7.1 pillow numpy >>"$OUT/solver-setup.log" 2>&1
fi

port=8601
for app in "${APPS[@]}"; do
  repo="$(cfg "$app" repo)"; demo="$(cfg "$app" demo)"; live="$(cfg "$app" live)"; exwf="$(cfg "$app" exampleWorkflow)"
  liveauth="$(cfg "$app" liveAuth)"
  # Extra environment for the local app, paths relative to the clone (for
  # example the dashboard's DASHBOARD_DATA fixture).
  mapfile -t appenv < <(python3 -c "import json;[print(f'{k}={v}') for k,v in (json.load(open('$HERE/apps.json'))['$app'].get('env') or {}).items()]")
  appout="$OUT/$app"; mkdir -p "$appout"
  log="$appout/setup.log"
  local_failed=""
  echo "=== $app"

  if [ -z "${SKIP_LOCAL:-}" ]; then
    src="$WORK/src/$app"
    rm -rf "$src"
    if ! git clone -q --depth 1 "https://github.com/$repo.git" "$src" >>"$log" 2>&1; then
      echo '{"app":"'"$app"'","setupError":"git clone failed","pages":[],"scenarios":[],"failed":1}' >"$appout/results.json"
      local_failed=1
    fi
  fi
  # A local setup failure does not skip the live check below.
  if [ -z "${SKIP_LOCAL:-}" ] && [ -z "$local_failed" ]; then
    git -C "$src" log -1 --format='%H %cs %s' >"$appout/commit.txt"
    venv="$VENVS/$app"
    # The app's Python, as its Dockerfiles take it: .python-version, else 3.11.
    pyver=$(tr -d '[:space:]' <"$src/.python-version" 2>/dev/null); pyver=${pyver:-3.11}
    if [ -x "$venv/bin/python" ] && [ "$("$venv/bin/python" -c 'import sys;print("%d.%d"%sys.version_info[:2])')" != "$pyver" ]; then
      rm -rf "$venv"
    fi
    [ -x "$venv/bin/python" ] || uv venv -q -p "$pyver" "$venv" >>"$log" 2>&1
    # The apps' images install with pip, which takes each package from whichever
    # index has the pinned version; uv's default stops at the first index that
    # lists the package (quantms-web adds the pytorch CPU index).
    # From the clone, as the Dockerfiles do: requirements.txt may name a local
    # wheel by a relative path (./dev-wheels/...).
    if ! (cd "$src" && UV_HTTP_TIMEOUT=600 UV_INDEX_STRATEGY=unsafe-best-match VIRTUAL_ENV="$venv" uv pip install -q -r requirements.txt $([ -f requirements-app.txt ] && echo -r requirements-app.txt) &&
        if [ -f requirements-nodeps.txt ]; then UV_HTTP_TIMEOUT=600 UV_INDEX_STRATEGY=unsafe-best-match VIRTUAL_ENV="$venv" uv pip install -q --no-deps -r requirements-nodeps.txt; fi) >>"$log" 2>&1; then
      echo '{"app":"'"$app"'","setupError":"installing the requirements failed (see setup.log)","pages":[],"scenarios":[],"failed":1}' >"$appout/results.json"
      local_failed=1
    fi
  fi
  if [ -z "${SKIP_LOCAL:-}" ] && [ -z "$local_failed" ]; then

    # Workspaces live in ../workspaces-<repository-name>; names carry the app
    # because quantms-web and the template share a repository-name.
    wsroot="$WORK/src/workspaces-$(python3 -c "import json;print(json.load(open('$src/settings.json'))['repository-name'])")"
    fresh="ux-fresh-$app"; wsargs=(--workspace "$fresh")
    rm -rf "$wsroot/$fresh"
    if [ -n "$demo" ] && [ -d "$src/example-data/workspaces/$demo" ]; then
      rm -rf "$wsroot/ux-demo-$app"; mkdir -p "$wsroot"
      cp -r "$src/example-data/workspaces/$demo" "$wsroot/ux-demo-$app"
      wsargs+=(--workspace "ux-demo-$app")
    fi

    envargs=(); for kv in "${appenv[@]}"; do
      v="${kv#*=}"; [ "${v#/}" = "$v" ] && [ -e "$src/$v" ] && v="$src/$v"
      envargs+=("${kv%%=*}=$v")
    done
    (cd "$src" && exec env "${envargs[@]}" "$venv/bin/streamlit" run app.py --server.headless true --server.port "$port" \
      --browser.gatherUsageStats false >"$appout/streamlit.log" 2>&1) &
    spid=$!
    up=""
    for _ in $(seq 1 90); do
      curl -sf "http://localhost:$port/_stcore/health" >/dev/null && { up=1; break; }
      kill -0 $spid 2>/dev/null || break
      sleep 2
    done
    if [ -n "$up" ]; then
      extra=(); [ -n "$exwf" ] && extra+=(--example-workflow)
      node "$HERE/check.mjs" --app "$app" --url "http://localhost:$port" --out "$appout" "${wsargs[@]}" "${extra[@]}"
    else
      echo '{"app":"'"$app"'","setupError":"streamlit did not start (see streamlit.log)","pages":[],"scenarios":[],"failed":1}' >"$appout/results.json"
    fi
    pkill -P $spid 2>/dev/null; kill $spid 2>/dev/null; wait $spid 2>/dev/null
    port=$((port + 1))
  fi

  if [ -n "$live" ] && [ -z "${SKIP_LIVE:-}" ]; then
    liveout="$OUT/$app-live"; mkdir -p "$liveout"
    # A deployment behind a password: liveAuth names a file holding user:password.
    authargs=(); curlauth=()
    if [ -n "$liveauth" ] && [ -s "$liveauth" ]; then
      authargs=(--auth-file "$liveauth"); curlauth=(-u "$(head -1 "$liveauth")")
    fi
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "${curlauth[@]}" "$live/")"
    if [ "$code" = "401" ]; then
      echo '{"app":"'"$app"' (live)","url":"'"$live"'","loginRequired":true,"detail":"'"${liveauth:-no liveAuth}"'","pages":[],"scenarios":[],"failed":0}' >"$liveout/results.json"
    elif [ "$code" = "000" ]; then
      detail="$(curl -sS -o /dev/null --max-time 30 "$live/" 2>&1 | head -1 | tr -d '"\\')"
      echo '{"app":"'"$app"' (live)","url":"'"$live"'","unreachable":true,"detail":"'"$detail"'","pages":[],"scenarios":[],"failed":0}' >"$liveout/results.json"
    else
      node "$HERE/check.mjs" --app "$app (live)" --url "$live" --out "$liveout" --live "${authargs[@]}"
    fi
  fi
done

python3 "$HERE/report.py" "$OUT"
