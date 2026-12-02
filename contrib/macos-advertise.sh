#!/bin/bash
# Advertise the emulator as a LabelWriter Wireless through macOS's own mDNSResponder.
# Needed when dymo-ghost runs in OrbStack/Docker on a Mac: multicast from the container
# never reaches the LAN, but TCP 9100 is forwarded to the Mac's LAN IP.
#
#   contrib/macos-advertise.sh [SERIAL] [IP]      (Ctrl-C stops the advertisement)
# SERIAL = 6 hex digits of the DYMOLWWxxxxxx name, default: from the LAN interface's MAC.
set -euo pipefail

IFACE="$(route -n get 224.0.0.251 2>/dev/null | awk '/interface:/{print $2}')"
MAC_SUFFIX="$(ifconfig "${IFACE:-en0}" ether | awk '/ether/{print toupper($2)}' | tr -d ':' | tail -c 7)"
SERIAL="${1:-${DYMOGHOST_SERIAL:-$MAC_SUFFIX}}"
IP="${2:-$(ipconfig getifaddr "${IFACE:-en0}")}"
HOST="DYMOLWW${SERIAL}"
INSTANCE="DYMO LabelWriter Wireless on ${HOST}"

echo "Advertising \"${INSTANCE}\" -> ${HOST}.local (${IP}:9100) via ${IFACE:-en0}"
exec dns-sd -P "${INSTANCE}" _pdl-datastream._tcp local 9100 "${HOST}.local" "${IP}" \
  txtvers=1 qtotal=1 \
  "ty=DYMO LabelWriter Wireless" \
  "product=(DYMO LabelWriter Wireless)" \
  usb_MFG=DYMO \
  "usb_MDL=LabelWriter Wireless"
