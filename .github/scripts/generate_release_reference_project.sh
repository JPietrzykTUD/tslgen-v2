#!/usr/bin/env bash
set -euo pipefail

if (( $# != 1 )); then
  echo "usage: $0 OUTPUT_ROOT" >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
output_root="$1"
machine_profiles="supplementary/buildsystem/machine_profiles.json"

cd "$repo_root"

release_contract="$(
  PYTHONPATH=tslc/src python -m tslc release contract --format json
)"
cpp_profiles="$(
  jq -er '
    [.backends[] | select(.id == "cpp") | .profiles[].name]
    | if length > 0 then join(",") else error("C++ release profiles are empty") end
  ' <<<"$release_contract"
)"
rust_profiles="$(
  jq -er '
    [.backends[] | select(.id == "rust") | .profiles[].name]
    | if length > 0 then join(",") else error("Rust release profiles are empty") end
  ' <<<"$release_contract"
)"
all_profiles="$(
  jq -er '
    [.backends[].profiles[].name] | unique
    | if length > 0 then join(",") else error("release profiles are empty") end
  ' <<<"$release_contract"
)"

# One process holds every profile, so log how close each step gets to the runner's memory.
report_peak_memory='
import resource, subprocess, sys
status = subprocess.call(sys.argv[2:])
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
print(f"peak memory of the {sys.argv[1]}: {peak} MiB", flush=True)
sys.exit(status if status >= 0 else 128 - status)
'
export PYTHONUNBUFFERED=1
python -c "$report_peak_memory" generator ./dev.sh generate \
  --machine-profiles "$machine_profiles" \
  --profiles "$all_profiles" \
  --backend-profiles "cpp=$cpp_profiles" \
  --backend-profiles "rust=$rust_profiles" \
  --backends cpp,rust \
  --no-format \
  --output-root "$output_root"

# rustfmt needs about as much memory as the generator for the combined Rust crate, so it runs
# only after the generator has ended.
format_output='
import sys
from tslc.api import refresh_artifact_manifest
from tslc.diagnostics import format_diagnostic, has_errors
from tslc.output.format import format_generated
report = format_generated(sys.argv[1], ("cpp", "rust"))
for note in report.notes:
    print(f"[format-skip] {note}")
print("formatted " + ", ".join(report.formatted))
diagnostics = refresh_artifact_manifest(sys.argv[1]).diagnostics
for diagnostic in diagnostics:
    print(format_diagnostic(diagnostic))
sys.exit(1 if has_errors(diagnostics) else 0)
'
PYTHONPATH=tslc/src python -c "$report_peak_memory" formatters \
  python -c "$format_output" "$output_root"
