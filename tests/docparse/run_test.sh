# IO.Process.exit (used by the file worker) seems to be incompatible with LSAN
# TODO: investigate or work around
export ASAN_OPTIONS=detect_leaks=0

if [[ -n "${LEAN_TEST_DOCPARSE_BATCH:-}" ]]; then
  [[ "$1" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*[.]txt$ ]] ||
    fail "Invalid docparse batch test name: $1"
  batch_dir="$LEAN_TEST_DOCPARSE_BATCH"
  [[ "$batch_dir" == /* && -d "$batch_dir" && ! -L "$batch_dir" && -O "$batch_dir" ]] ||
    fail "LEAN_TEST_DOCPARSE_BATCH must point to an absolute batch directory"
  output="$batch_dir/$1.out.produced"
  status_file="$batch_dir/$1.exit"
  [[ -f "$output" && ! -L "$output" && -f "$status_file" && ! -L "$status_file" ]] ||
    fail "Missing docparse batch result for $1"
  EXIT="$(<"$status_file")"
  [[ "$EXIT" =~ ^[0-9]{1,3}$ ]] || fail "Invalid docparse batch status for $1"

  CAPTURED="$1"
  cat -- "$output" > "$CAPTURED.out.produced"
  cat -- "$CAPTURED.out.produced"
  check_out_file
  check_exit_is_success
  return
fi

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
