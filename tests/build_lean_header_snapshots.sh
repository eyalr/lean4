set -euo pipefail

lean_bin=${LEAN_HEADER_SNAPSHOT_BIN:-$(command -v lean)}

case "${1:-}" in
  "") snapshots=("$LEAN_HEADER_SNAPSHOT_LEAN" "$LEAN_HEADER_SNAPSHOT_INIT") ;;
  --init-only) snapshots=("$LEAN_HEADER_SNAPSHOT_INIT") ;;
  --lean-only) snapshots=("$LEAN_HEADER_SNAPSHOT_LEAN") ;;
  *) echo "Unknown snapshot option: $1" >&2; exit 2 ;;
esac

# Rebuild only when a snapshot is missing or older than the `lean` binary, to
# avoid unnecessary recomputation.
for snap in "${snapshots[@]}"; do
  if [[ ! -f "$snap" || "$lean_bin" -nt "$snap" ]]; then
    needs_rebuild=1
  fi
done
[[ -z "${needs_rebuild:-}" ]] && exit 0

# These options must match those passed by the elab* runners so the saved
# `cmdState` is consistent with what tests will see.
if [[ "${1:-}" != --init-only ]]; then
  echo 'import Lean' | "$lean_bin" --stdin --incr-header-save="$LEAN_HEADER_SNAPSHOT_LEAN" -DprintMessageEndPos=true "${LEAN_LINTER_ARGS[@]}" -DElab.inServer=true
fi
if [[ "${1:-}" != --lean-only ]]; then
  echo -n '' | "$lean_bin" --stdin --incr-header-save="$LEAN_HEADER_SNAPSHOT_INIT" -DprintMessageEndPos=true "${LEAN_LINTER_ARGS[@]}" -DElab.inServer=true
fi
