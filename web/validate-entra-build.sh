#!/bin/sh
set -eu

require_nonblank() {
  case "$2" in
    *[![:space:]]*) ;;
    *) printf '%s must not be blank\n' "$1" >&2; exit 1 ;;
  esac
}

require_nonblank NEXT_PUBLIC_ENTRA_CLIENT_ID "${NEXT_PUBLIC_ENTRA_CLIENT_ID-}"
require_nonblank NEXT_PUBLIC_ENTRA_TENANT_ID "${NEXT_PUBLIC_ENTRA_TENANT_ID-}"
require_nonblank NEXT_PUBLIC_ENTRA_API_SCOPE "${NEXT_PUBLIC_ENTRA_API_SCOPE-}"
