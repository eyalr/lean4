# IO.Process.exit (used by the file worker) seems to be incompatible with LSAN
# TODO: investigate or work around
export ASAN_OPTIONS=detect_leaks=0

source_init "$1"

# these tests don't have to succeed
if [[ -n "${LEAN_TEST_SERVER_DRIVER:-}" ]]; then
  if [[ "$LEAN_TEST_SERVER_DRIVER" != /* || ! -f "$LEAN_TEST_SERVER_DRIVER" || ! -x "$LEAN_TEST_SERVER_DRIVER" ]]; then
    fail "LEAN_TEST_SERVER_DRIVER must name an executable by absolute path"
  fi
  capture_only "$1" "$LEAN_TEST_SERVER_DRIVER" "$1"
else
  capture_only "$1" \
    lean "${LEAN_LINTER_ARGS[@]}" --run run_test.lean "$1"
fi
normalize_mvar_suffixes
normalize_reference_urls
check_out_file
check_exit_is "${TEST_EXIT:-0}"
