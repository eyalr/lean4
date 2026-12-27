worker_client=${LEAN_TEST_WORKER_CLIENT:-}
worker_fd=${LEAN_TEST_WORKER_FD:-}
worker_lean=${LEAN_TEST_WORKER_LEAN:-}
unset LEAN_TEST_WORKER_CLIENT LEAN_TEST_WORKER_FD LEAN_TEST_WORKER_LEAN
lean_command=(lean)
# These tests observe the normal Lean process, its environment, or its search path.
case "$1" in
  11389.lean|2137.lean|closedStdio.lean|docstringRewrites.lean|emptyEnvVar.lean|findOLeanCache.lean|\
  getenv_name_with_equals.lean|importStructure.lean|interpreterCacheThreadExit.lean|issue16267.lean|\
  printAxiomsModule.lean|Process.lean|ProcessSpawn*.lean|process_kill.lean|processOutput.lean)
    worker_client= ;;
esac
if [[ -n "$worker_client" && "$worker_fd" =~ ^[0-9]+$ && -n "$worker_lean" &&
      -n "${TEST_DIR:-}" && "$PWD" == "$TEST_DIR/elab" && -z "${TEST_LEAN_ARGS[@]+set}" &&
      ! -e "$1.init.sh" && ! -L "$1.init.sh" &&
      ! -e "$1.before.sh" && ! -L "$1.before.sh" &&
      ! -e "$1.after.sh" && ! -L "$1.after.sh" &&
      "$(type -t lean)" == file && "$(type -P lean)" -ef "$worker_lean" ]]; then
  lean_command=("$worker_client" --client-fd "$worker_fd")
elif [[ "$worker_fd" =~ ^[1-9][0-9]*$ ]] && ((worker_fd >= 3)); then
  exec {worker_fd}<&-
fi
source_init "$1"
run_before "$1"
maybe_use_lean_header_snapshot "$1"

# `--root` to infer same private names as in the server
# Elab.inServer to allow for arbitrary `#eval`
# compiler.postponeCompile for immediate trace output
capture_only "$1" \
  "${lean_command[@]}" --root=.. -DprintMessageEndPos=true "${LEAN_LINTER_ARGS[@]}" -DElab.inServer=true -Dcompiler.postponeCompile=false "${TEST_LEAN_ARGS[@]}" "$1"
if [[ "${lean_command[0]}" != lean && "$EXIT" == 125 ]]; then
  fail "Lean worker infrastructure failed"
fi
normalize_mvar_suffixes
normalize_reference_urls
normalize_measurements
check_out_file
check_exit_is_success

run_after "$1"
