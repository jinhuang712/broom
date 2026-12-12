#!/bin/sh
# broom's hook after a Bash command that exited 0 (PostToolUse): it notes a test run again with the content as the command
# left it, so a command that rewrites code and then runs the tests counts that code as tested, and it notes the commits a
# command made, so another session's turn leaves them out. A command that can be neither a commit nor a test run leaves
# here, before Python starts, as in commit.sh.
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
printf '%s' "$input" | exec "$here/../bin/broom" hook test-ran
