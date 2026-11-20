#!/bin/sh
# Create or update a unified sign-in account and set its workbench roles.
#
#   docker/identity-user.sh <username> <显示名> <ROLE> [ROLE ...]
#
# Roles: ADMIN OPERATOR REVIEWER BUSINESS_USER READER BUILDER
# A new account gets a random one-time password (printed once); the user must
# change it at first sign-in. Running it again for an existing account replaces
# its workbench roles (other Keycloak roles are left alone) and keeps the password.
#
# Environment: COMPOSE (default: docker compose -f docker/compose.yaml --env-file docker/.env)
set -eu
[ $# -ge 3 ] || { sed -n '2,10p' "$0"; exit 2; }
user=$1; name=$2; shift 2
for role in "$@"; do
  case $role in ADMIN|OPERATOR|REVIEWER|BUSINESS_USER|READER|BUILDER) ;; *) echo "unknown role: $role" >&2; exit 2;; esac
done
case $user in *[!A-Za-z0-9._@-]*|'') echo "username: letters, digits, . _ @ - only" >&2; exit 2;; esac
COMPOSE=${COMPOSE:-docker compose -f docker/compose.yaml --env-file docker/.env}
password=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 16)

# shellcheck disable=SC2086
$COMPOSE exec -T -e U="$user" -e N="$name" -e P="$password" -e R="$*" -e TEMPORARY="${TEMPORARY:-1}" keycloak bash -s <<'SCRIPT'
set -eu
kc=/opt/keycloak/bin/kcadm.sh
cfg="--config /tmp/kcadm-$$.config"
trap 'rm -f /tmp/kcadm-$$.config' EXIT
$kc config credentials $cfg --server http://127.0.0.1:8080/auth --realm master \
  --user "${KC_BOOTSTRAP_ADMIN_USERNAME:-kcadmin}" --password "$(cat /run/secrets/kc_admin_password)" >/dev/null
id=$($kc get users $cfg -r erp -q exact=true -q username="$U" --fields id --format csv --noquotes | head -n1)
if [ -z "$id" ]; then
  id=$($kc create users $cfg -r erp -s username="$U" -s enabled=true -s firstName="$N" -i)
  if [ "$TEMPORARY" = 1 ]; then
    $kc set-password $cfg -r erp --userid "$id" --new-password "$P" --temporary
  else
    $kc set-password $cfg -r erp --userid "$id" --new-password "$P"
  fi
  echo "created $U; one-time password: $P"
else
  $kc update users/"$id" $cfg -r erp -s firstName="$N" -s enabled=true
  echo "updated $U (password unchanged)"
fi
for old in ADMIN OPERATOR REVIEWER BUSINESS_USER READER BUILDER; do
  $kc remove-roles $cfg -r erp --uid "$id" --rolename "$old" >/dev/null 2>&1 || true
done
for role in $R; do $kc add-roles $cfg -r erp --uid "$id" --rolename "$role"; done
echo "roles: $R"
SCRIPT
