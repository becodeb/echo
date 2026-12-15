#!/bin/sh
# Backup diario de la base de Echo.
#
#   backup.sh loop   espera hasta BACKUP_HOUR (hora local de TZ) y hace un
#                    backup por día, para siempre. Es lo que corre el servicio.
#   backup.sh once   hace un backup ahora y sale (para probar o forzar uno).
#   backup.sh health sale con error si el último backup falló o si el más
#                    nuevo tiene más de 26 h (lo usa el healthcheck).
#
# Cada backup es un `pg_dump -Fc` (comprimido). Si hay BACKUP_PASSPHRASE se
# cifra con gpg (AES256) antes de salir del contenedor. Se guarda en el volumen
# local (/backups, últimos BACKUP_KEEP_LOCAL) y, si R2 está configurado, se
# sube al bucket y allá se borran los de más de BACKUP_RETENTION_DAYS días.
#
# Variables: PGHOST PGUSER PGPASSWORD PGDATABASE, R2_ACCOUNT_ID
# R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY R2_BUCKET, BACKUP_PASSPHRASE,
# BACKUP_HOUR (3), BACKUP_RETENTION_DAYS (30), BACKUP_KEEP_LOCAL (7).
set -eu

BACKUP_DIR=/backups
BACKUP_HOUR="${BACKUP_HOUR:-3}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
BACKUP_KEEP_LOCAL="${BACKUP_KEEP_LOCAL:-7}"

STATUS_OK="$BACKUP_DIR/.last_ok"
STATUS_FAILED="$BACKUP_DIR/.last_failed"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') backup: $*"; }

r2_enabled() {
  [ -n "${R2_ACCOUNT_ID:-}" ] && [ -n "${R2_ACCESS_KEY_ID:-}" ] && \
    [ -n "${R2_SECRET_ACCESS_KEY:-}" ] && [ -n "${R2_BUCKET:-}" ]
}

r2_env() {
  export RCLONE_CONFIG_R2_TYPE=s3
  export RCLONE_CONFIG_R2_PROVIDER=Cloudflare
  export RCLONE_CONFIG_R2_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID"
  export RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY"
  export RCLONE_CONFIG_R2_ENDPOINT="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
  export RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true
}

run_once() {
  mkdir -p "$BACKUP_DIR"
  stamp="$(date '+%Y-%m-%d_%H%M')"
  file="$BACKUP_DIR/echo_${stamp}.dump"
  log "pg_dump de ${PGDATABASE} en ${PGHOST}"
  pg_dump -Fc --no-owner --no-privileges -f "$file.tmp"
  mv "$file.tmp" "$file"
  if [ -n "${BACKUP_PASSPHRASE:-}" ]; then
    printf '%s' "$BACKUP_PASSPHRASE" | gpg --batch --yes --quiet --pinentry-mode loopback \
      --passphrase-fd 0 --symmetric --cipher-algo AES256 -o "$file.gpg" "$file"
    rm -f "$file"
    file="$file.gpg"
  fi
  log "listo: $(basename "$file") ($(du -h "$file" | cut -f1))"

  # Locales: sólo los últimos BACKUP_KEEP_LOCAL.
  ls -1t "$BACKUP_DIR"/echo_*.dump* 2>/dev/null | tail -n +"$((BACKUP_KEEP_LOCAL + 1))" | xargs -r rm -f

  if r2_enabled; then
    r2_env
    rclone copy --s3-no-check-bucket "$file" "r2:${R2_BUCKET}/echo/"
    rclone delete --min-age "${BACKUP_RETENTION_DAYS}d" "r2:${R2_BUCKET}/echo/"
    log "subido a R2 (${R2_BUCKET}/echo/), retención ${BACKUP_RETENTION_DAYS} días"
  else
    log "AVISO: R2 sin configurar; el backup quedó sólo en el volumen local de la VM"
  fi
  date '+%s' > "$STATUS_OK"
  rm -f "$STATUS_FAILED"
}

health() {
  if [ -f "$STATUS_FAILED" ]; then
    echo "el último backup falló: $(cat "$STATUS_FAILED")"
    return 1
  fi
  newest=$(ls -1t "$BACKUP_DIR"/echo_*.dump* 2>/dev/null | head -n 1)
  # Volumen nuevo sin ningún backup todavía: el primero sale a BACKUP_HOUR.
  [ -z "$newest" ] && return 0
  age=$(( $(date '+%s') - $(stat -c '%Y' "$newest") ))
  if [ "$age" -gt $(( 26 * 3600 )) ]; then
    echo "el backup más nuevo ($(basename "$newest")) tiene más de 26 h"
    return 1
  fi
}

seconds_until_next_run() {
  now_h=$(date '+%H' | sed 's/^0//'); now_m=$(date '+%M' | sed 's/^0//'); now_s=$(date '+%S' | sed 's/^0//')
  now=$(( ${now_h:-0} * 3600 + ${now_m:-0} * 60 + ${now_s:-0} ))
  target=$(( BACKUP_HOUR * 3600 ))
  if [ "$now" -lt "$target" ]; then echo $(( target - now )); else echo $(( 86400 - now + target )); fi
}

case "${1:-loop}" in
  once)
    run_once
    ;;
  health)
    health
    ;;
  loop)
    log "programado todos los días a las ${BACKUP_HOUR}:00 (${TZ:-UTC})"
    while true; do
      sleep "$(seconds_until_next_run)"
      # Un backup fallido no mata el servicio: se loguea y se intenta mañana.
      # Va en un proceso aparte a propósito: dentro de `run_once || ...` el
      # shell ignora `set -e`, así que un pg_dump fallido seguía de largo y
      # terminaba logueando "subido a R2" sin haber subido nada.
      if ! sh "$0" once; then
        log "ERROR: falló el backup"
        date '+%Y-%m-%d %H:%M' > "$STATUS_FAILED"
      fi
      sleep 60
    done
    ;;
  *)
    echo "uso: backup.sh [loop|once|health]" >&2
    exit 2
    ;;
esac
