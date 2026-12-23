#!/usr/bin/env bash
# Download the Helm charts that the given kustomize roots inflate, with
# retries, into the `charts/` directory beside each root's kustomization.yaml.
#
#   .github/scripts/fetch-helm-charts.sh k8s/ci-storage k8s/storage-s3
#
# `kubectl kustomize --enable-helm` fetches each chart itself, once and with no
# retry, so one failed download (GitHub release assets answer runners with an
# error now and then) turned whole CI jobs red. Kustomize uses a chart that is
# already in `<root>/charts/<name>-<version>/<name>` instead of downloading it,
# so fetching it here first, with retries, leaves the render nothing to fetch.
# `charts/` stays gitignored: the version pins in kustomization.yaml remain the
# only source of truth, and nothing is vendored into the repository.
#
# Needs helm and yq (mikefarah) on PATH. Exits non-zero when a chart could not
# be fetched after every attempt.
set -euo pipefail

ATTEMPTS="${FETCH_CHART_ATTEMPTS:-5}"

for root in "$@"; do
    kfile="$root/kustomization.yaml"
    count=$(yq '.helmCharts // [] | length' "$kfile")
    for ((i = 0; i < count; i++)); do
        name=$(yq ".helmCharts[$i].name" "$kfile")
        repo=$(yq ".helmCharts[$i].repo" "$kfile")
        version=$(yq ".helmCharts[$i].version" "$kfile")
        home=$(yq ".helmCharts[$i].chartHome // \"charts\"" "$kfile")
        dest="$root/$home/$name-$version"
        if [ -f "$dest/$name/Chart.yaml" ]; then
            echo "$name $version: already in $dest"
            continue
        fi
        fetched=0
        for ((n = 1; n <= ATTEMPTS; n++)); do
            rm -rf "$dest"
            mkdir -p "$dest"
            if helm pull "$name" --repo "$repo" --version "$version" \
                --untar --untardir "$dest"; then
                fetched=1
                break
            fi
            echo "$name $version: attempt $n of $ATTEMPTS failed, retrying in $((n * 10))s"
            sleep $((n * 10))
        done
        if [ "$fetched" -ne 1 ]; then
            rm -rf "$dest"
            echo "::error::could not fetch Helm chart $name $version from $repo after $ATTEMPTS attempts"
            exit 1
        fi
        echo "$name $version: fetched into $dest"
    done
done
