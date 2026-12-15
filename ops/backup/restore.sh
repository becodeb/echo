#!/bin/sh
# Restaura un backup de Echo en la base indicada por PGHOST/PGUSER/PGDATABASE.
#
#   restore.sh list                     lista los backups de R2 (o locales)
#   restore.sh <archivo> [base_destino] baja el archivo de R2 si no está en
#                                       /backups, lo descifra y lo restaura.
#
# Por seguridad restaura en una base NUEVA (por defecto echo_restore) y no
# pisa la de producción: se revisa, y recién después se cambia a mano.
set -eu

BACKUP_DIR=/backups
log() { echo "restore: $*"; }

r2_env() {
  export RCLONE_CONFIG_R2_TYPE=s3
  export RCLONE_CONFIG_R2_PROVIDER=Cloudflare
  export RCLONE_CONFIG_R2_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID"
  export RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
  export RCLONE_CONFIG_R2_ENDPOINT="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
}

if [ "${1:-}" = "list" ]; then
  if [ -n "${R2_BUCKET:-}" ]; then r2_env; rclone lsl "r2:${R2_BUCKET}/echo/"; else ls -lh "$BACKUP_DIR"; fi
  exit 0
fi

name="${1:?uso: restore.sh <archivo> [base_destino]}"
target="${2:-echo_restore}"
mkdir -p "$BACKUP_DIR"
path="$BACKUP_DIR/$(basename "$name")"
if [ ! -f "$path" ]; then
  r2_env
  log "bajando $name de R2"
  rclone copy "r2:${R2_BUCKET}/echo/$(basename "$name")" "$BACKUP_DIR/"
fi
case "$path" in
  *.gpg)
    printf '%s' "${BACKUP_PASSPHRASE:?falta BACKUP_PASSPHRASE para descifrar}" | gpg --batch --yes --quiet \
      --pinentry-mode loopback --passphrase-fd 0 -o "${path%.gpg}" -d "$path"
    path="${path%.gpg}"
    ;;
esac
log "creando la base $target"
createdb "$target"
psql -d "$target" -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
pg_restore --no-owner --no-privileges -d "$target" "$path"
log "listo. Revisá con: psql -d $target -c 'select count(*) from meetings'"
