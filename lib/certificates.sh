#!/usr/bin/env bash
# Linux-managed trust propagation. Windows discovery belongs to the PowerShell installer.
ca_directory() { printf '%s\n' /var/lib/crowsl/ca; }

ca_refresh() (
  local source=/etc/ssl/certs/ca-certificates.crt destination tmp
  destination=$(ca_directory)
  [[ -s "$source" ]] || fail 'Ubuntu CA bundle missing; repair system certificate trust first'
  if [[ -r "$destination/ca-certificates.crt" ]] && cmp -s "$source" "$destination/ca-certificates.crt"; then
    return 0
  fi
  tmp=$(mktemp)
  trap 'rm -f -- "$tmp"' EXIT
  cp -- "$source" "$tmp"
  sudo install -d -m 755 "$destination"
  sudo install -m 644 "$tmp" "$destination/.ca-certificates.crt.new"
  sudo mv -f -- "$destination/.ca-certificates.crt.new" "$destination/ca-certificates.crt"
  notice 'Refreshed agent CA bundle; restart agents that cache certificate trust'
)
