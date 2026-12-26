#!/usr/bin/env bash
set -euo pipefail

if [[ "$#" != 3 ]]; then
  echo "Usage: $0 {docparse|server_interactive} STAGE_DIR OUTPUT" >&2
  exit 2
fi

suite="$1"
compile_args=()
case "$suite" in
  docparse) compile_args+=(-Dcompiler.postponeCompile=false) ;;
  server_interactive) ;;
  *) echo "Unknown test suite: $suite" >&2; exit 2 ;;
esac

stage_dir="$(cd -- "$2" && pwd -P)"
output_dir="$(cd -- "$(dirname -- "$3")" && pwd -P)"
output_name="$(basename -- "$3")"
output="$output_dir/$output_name"
tests_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

if [[ ! -x "$stage_dir/bin/lean" || ! -x "$stage_dir/bin/leanc" ]]; then
  echo "Expected built lean and leanc executables under $stage_dir/bin" >&2
  exit 2
fi

if [[ -d "$output" ]]; then
  echo "Expected an output file, got a directory: $output" >&2
  exit 2
fi

# Build beside the destination so a failed build leaves any existing driver
# intact and a successful build can install it with a rename.
build_dir="$(mktemp -d "$output_dir/.$suite-driver.XXXXXXXX")"
trap 'rm -rf -- "$build_dir"' EXIT
export LEAN_SYSROOT="$stage_dir"
(
  cd -- "$tests_dir/$suite"
  source "$tests_dir/util.sh"
  "$stage_dir/bin/lean" --c="$build_dir/driver.c" "${compile_args[@]}" \
    "${LEAN_LINTER_ARGS[@]}" run_test.lean
)

shared_args=(-leanshared -lleanshared)
if [[ "$OSTYPE" != cygwin && "$OSTYPE" != msys ]]; then
  shared_args+=(-Wl,-rpath,"$stage_dir/lib/lean")
fi

"$stage_dir/bin/leanc" ${LEANC_OPTS-} -O3 -DNDEBUG -o "$build_dir/$output_name" \
  "$build_dir/driver.c" "${shared_args[@]}"
mv -f -- "$build_dir/$output_name" "$output"
