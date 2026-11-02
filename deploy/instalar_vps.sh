#!/bin/sh
# Instalación inicial de un entorno de api.provea.cl en el VPS (una sola vez).
# Uso (como root):  sh instalar_vps.sh test   |   sh instalar_vps.sh prod
# Después: python scripts/deploy.py <entorno> desde el PC.
#
# Crea el usuario de sistema (sin shell ni login), la carpeta y el archivo de
# secretos con una SECRET_KEY aleatoria. No toca nada de los otros sitios.
set -eu

ENV="${1:-}"
case "$ENV" in
  test) USUARIO=provea-api-test; DIR=/var/www/provea-api-test; ENVFILE=/etc/provea/api.test.env; SERVICIO=provea-api-test ;;
  prod) USUARIO=provea-api;      DIR=/var/www/provea-api;      ENVFILE=/etc/provea/api.env;      SERVICIO=provea-api ;;
  *) echo "Uso: sh instalar_vps.sh test|prod"; exit 2 ;;
esac

id "$USUARIO" >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin "$USUARIO"

mkdir -p "$DIR/data/backups"
chown -R "$USUARIO:$USUARIO" "$DIR/data"
chmod 750 "$DIR/data"

mkdir -p /etc/provea
if [ ! -f "$ENVFILE" ]; then
  umask 077
  printf 'SECRET_KEY=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" > "$ENVFILE"
  echo "Secretos creados en $ENVFILE"
else
  echo "Ya existe $ENVFILE: no se toca"
fi
chown root:root "$ENVFILE"
chmod 600 "$ENVFILE"   # lo lee systemd (root) al arrancar

cp "$(dirname "$0")/$SERVICIO.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable "$SERVICIO"
echo "Listo: $SERVICIO habilitado (arranca con el primer deploy)."
