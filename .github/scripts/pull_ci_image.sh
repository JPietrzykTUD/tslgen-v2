#!/usr/bin/env bash
# Download the CI image, and try again when the connection breaks.
set -euo pipefail

image="${1:?usage: pull_ci_image.sh IMAGE}"
attempts=4
wait_seconds="${TSLC_PULL_WAIT_SECONDS:-20}"

for (( attempt = 1; attempt <= attempts; attempt++ )); do
  if timeout 900 docker pull "${image}"; then
    exit 0
  fi
  if (( attempt < attempts )); then
    echo "::warning::download of the CI image failed (attempt ${attempt} of ${attempts}), next try in ${wait_seconds} s"
    sleep "${wait_seconds}"
    wait_seconds=$(( wait_seconds * 2 ))
  fi
done

echo "::error::download of the CI image failed ${attempts} times" >&2
exit 1
