#!/usr/bin/env bash
# ./gtm.sh <command>   (= .venv/bin/python -m gtm <command>); `./gtm.sh --help` lists the commands
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python -m gtm "$@"
