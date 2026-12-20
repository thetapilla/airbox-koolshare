#!/bin/sh
# The software center runs this when the firmware has rebuilt its firewall.
exec "${AIRBOX_ROOT:-/koolshare}/scripts/airbox_service" start_nat
