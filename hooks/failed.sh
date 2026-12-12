#!/bin/sh
# broom's hook for a Bash command that failed (PostToolUseFailure): it notes a failed test run, for the turn's end to find,
# and the commits the command made before it failed. A command that can be neither a commit nor a test run leaves here,
# before Python starts, as in commit.sh.
here=${0%/*}
[ "$here" = "$0" ] && here=.
input=$(cat)
case $input in
  *git*commit* | *commit*git*) ;;  # a commit: the session notes the commits its command made
  *)
    . "$here/maytest.sh"
    may_test "$input" || exit 0
    ;;
esac
printf '%s' "$input" | exec "$here/../bin/broom" hook test-failed
