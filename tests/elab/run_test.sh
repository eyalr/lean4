source_init "$1"
run_before "$1"
maybe_use_lean_header_snapshot "$1"

lean_command=(lean)
if [[ -n "${LEAN_TEST_WORKER_CLIENT:-}" && -x "$LEAN_TEST_WORKER_CLIENT" &&
      -n "${LEAN_TEST_WORKER_FD:-}" &&
      ! -e "$1.init.sh" && ! -e "$1.before.sh" && ! -e "$1.after.sh" &&
      "$(type -t lean)" == file ]]; then
  lean_command=("$LEAN_TEST_WORKER_CLIENT" "$(type -P lean)")
fi

# `--root` to infer same private names as in the server
# Elab.inServer to allow for arbitrary `#eval`
# compiler.postponeCompile for immediate trace output
capture_only "$1" \
  "${lean_command[@]}" --root=.. -DprintMessageEndPos=true "${LEAN_LINTER_ARGS[@]}" -DElab.inServer=true -Dcompiler.postponeCompile=false "${TEST_LEAN_ARGS[@]}" "$1"
normalize_mvar_suffixes
normalize_reference_urls
normalize_measurements
check_out_file
check_exit_is_success

run_after "$1"
