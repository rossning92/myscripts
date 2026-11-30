#!/usr/bin/env bash
exec "$(dirname "$(readlink -f "$0")")/browser_view.py" --open "$@"
