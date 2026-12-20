#!/bin/sh
# The software center runs this when the WAN has connected.
exec "${AIRBOX_ROOT:-/koolshare}/scripts/airbox_service" "${1:-start}"
