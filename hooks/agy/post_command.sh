#!/bin/sh
# AGY PostToolUse prefilter on run_command: record completed/failed test runs and the commits a command made; exit 0
# immediately for anything else.
here=${0%/*}
[ "$here" = "$0" ] && here=.
input=$(cat)
case $input in
  *git*commit* | *commit*git*) ;;  # a commit: the session notes the commits its command made
  *)
    . "$here/../maytest.sh"
    may_test "$input" || exit 0
    ;;
esac
printf '%s' "$input" | BROOM_HOST=agy exec "$here/../../bin/broom" hook post-command
