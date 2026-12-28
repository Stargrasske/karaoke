#!/usr/bin/env bash
# DEPRECATED shim -> flight-control's `wikibuild` (the canonical, config-driven build/publish tool).
# Kept only for manual/muscle-memory use; automated callers (fleet-hub-split) now call wikibuild
# directly. Registry + per-site quartz configs live in flight-control: deploy/wiki-sites.yaml,
# deploy/docs-sites/. Prefer:  wikibuild <karaoke|violetina|meemoo|flight-control|all>
exec wikibuild "${1:-all}"
