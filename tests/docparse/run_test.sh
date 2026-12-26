# IO.Process.exit (used by the file worker) seems to be incompatible with LSAN
# TODO: investigate or work around
export ASAN_OPTIONS=detect_leaks=0

if [[ -n "${LEAN_TEST_DOCPARSE_DRIVER:-}" ]]; then
  if [[ "$LEAN_TEST_DOCPARSE_DRIVER" != /* || ! -f "$LEAN_TEST_DOCPARSE_DRIVER" ||
        ! -x "$LEAN_TEST_DOCPARSE_DRIVER" ]]; then
    fail "LEAN_TEST_DOCPARSE_DRIVER must point to an absolute executable file"
  fi
  capture_only "$1" "$LEAN_TEST_DOCPARSE_DRIVER" "$1"
else
  capture_only "$1" \
    lean "${LEAN_LINTER_ARGS[@]}" --run run_test.lean "$1"
fi
check_out_file
check_exit_is_success
