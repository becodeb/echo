# Backups de la base de Echo: pg_dump diario → (cifrado opcional) → Cloudflare R2.
# La versión de pg_dump tiene que ser >= la del servidor (pgvector/pgvector:pg17).
FROM postgres:17-alpine

RUN apk add --no-cache rclone gnupg tzdata

COPY backup.sh restore.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/backup.sh /usr/local/bin/restore.sh

ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["loop"]
