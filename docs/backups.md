# Backups de la base

Echo guarda actas de entrevistas con familias y menores. Perder la base no
tiene vuelta, así que el stack de producción trae un servicio `backup`
(`ops/backup/`) que hace un `pg_dump` por día.

## Qué hace

- Todos los días a las **3:00 de Buenos Aires** (`BACKUP_HOUR`).
- `pg_dump -Fc` de la base entera (comprimido).
- Si hay `BACKUP_PASSPHRASE`, lo cifra con gpg (AES256) **antes** de que salga
  del contenedor.
- Deja los **últimos 7** en el volumen `echo_backups` de la VM.
- Si R2 está configurado, lo sube a `R2_BUCKET/echo/` y allá borra los de más
  de **30 días** (`BACKUP_RETENTION_DAYS`).
- Si falla, lo dice en el log del servicio (`backup: ERROR`) y vuelve a
  intentar al día siguiente. Sin R2 configurado avisa en cada corrida que el
  backup quedó sólo en la VM, que no protege de perder la VM.
- El contenedor tiene healthcheck (`backup.sh health`): en Coolify aparece
  **unhealthy** si el último backup falló o si el más nuevo tiene más de 26 h.

## Configurarlo (una vez)

1. En Cloudflare → R2, creá un bucket privado (por ejemplo `echo-backups`).
2. R2 → *Manage R2 API Tokens* → token con **Object Read & Write** sólo sobre
   ese bucket. Anotá el *Access Key ID*, el *Secret Access Key* y el
   *Account ID*.
3. En Coolify, variables del stack:
   `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` y
   `BACKUP_PASSPHRASE` (una frase larga; **guardala también fuera de la VM**,
   en un gestor de contraseñas: sin ella los backups no se pueden abrir).
4. Deploy. En el log del servicio `backup` tiene que aparecer
   `programado todos los días a las 3:00`.
5. Forzá uno para probar: `docker compose exec backup backup.sh once`. Tiene
   que terminar con `subido a R2`.

## Restaurar

Se restaura siempre en una base **nueva** (`echo_restore`), nunca encima de
producción. Desde la VM:

```bash
docker compose exec backup restore.sh list                       # qué hay
docker compose exec backup restore.sh echo_2026-12-15_0300.dump.gpg
docker compose exec backup psql -d echo_restore -c 'select count(*) from meetings'
```

Si los números cierran, para pasar a usarla: parar la API, renombrar las bases
(`ALTER DATABASE echo RENAME TO echo_vieja; ALTER DATABASE echo_restore RENAME
TO echo;`) y volver a levantar la API.

## Probarlo cada tanto

Un backup que nunca se restauró es una suposición. Una vez por mes conviene
restaurar el último en `echo_restore`, mirar que haya reuniones y actas
recientes y borrarla (`dropdb echo_restore`).
