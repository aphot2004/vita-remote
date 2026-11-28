#!/bin/bash
# Compatibility wrapper: user-module-only deploy. See tools/deploy.sh (kernel, flags, recovery).
exec "$(dirname "$0")/deploy.sh" --user ${1:+"$1"}
