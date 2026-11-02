#!/usr/bin/env python
"""Deploy de CÓDIGO al VPS (mismo patrón que licitaciones.provea.cl: zip + SFTP + SSH).

Uso:  python scripts/deploy.py test      (siempre primero)
      python scripts/deploy.py prod      (pide confirmación escrita)

Qué hace:
  1. Corre las pruebas locales (pytest). Si fallan, no despliega.
  2. Empaqueta solo las carpetas de código (nunca data/, venv/, .env, lab/ ni tests).
  3. Sube el zip por SFTP y en el VPS: reemplaza el código, instala dependencias,
     respalda la BD, aplica migraciones, reinicia el servicio y verifica /salud.
Requisito previo (una vez por entorno): deploy/instalar_vps.sh.
"""
import io
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import paramiko

VPS_HOST = os.environ.get("PROVEA_VPS_HOST", "147.93.84.249")
VPS_USER = os.environ.get("PROVEA_VPS_USER", "root")
SSH_KEY = os.path.expanduser(os.environ.get("PROVEA_SSH_KEY", "~/.ssh/id_rsa"))

ENTORNOS = {
    # Cada entorno con su usuario de sistema: el código de test no puede tocar los datos de prod.
    "test": {"dir": "/var/www/provea-api-test", "servicio": "provea-api-test",
             "envfile": "/etc/provea/api.test.env", "puerto": 8041, "usuario": "provea-api-test"},
    "prod": {"dir": "/var/www/provea-api", "servicio": "provea-api",
             "envfile": "/etc/provea/api.env", "puerto": 8040, "usuario": "provea-api"},
}

RAIZ = Path(__file__).resolve().parent.parent
CARPETAS_CODIGO = ["app", "services", "migrations", "scripts", "deploy"]
ARCHIVOS_RAIZ = ["requirements.txt", "CLAUDE.md"]
_EXCLUIR = {"__pycache__", ".git", "venv", "data", "tests", "lab"}


def empaquetar() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for carpeta in CARPETAS_CODIGO:
            for p in (RAIZ / carpeta).rglob("*"):
                rel = p.relative_to(RAIZ)
                if p.is_dir() or set(rel.parts) & _EXCLUIR:
                    continue
                if p.suffix in (".pyc", ".db") or p.name.endswith(".env"):
                    continue
                z.write(p, rel.as_posix())
        for nombre in ARCHIVOS_RAIZ:
            z.write(RAIZ / nombre, nombre)
    return buf.getvalue()


def ssh(cli: paramiko.SSHClient, cmd: str) -> str:
    _in, out, err = cli.exec_command(cmd, get_pty=False)
    codigo = out.channel.recv_exit_status()
    salida = out.read().decode(errors="replace") + err.read().decode(errors="replace")
    if codigo != 0:
        raise RuntimeError(f"Falló en el VPS (código {codigo}):\n$ {cmd}\n{salida}")
    return salida


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ENTORNOS:
        print(__doc__)
        return 2
    env = sys.argv[1]
    cfg = ENTORNOS[env]

    if env == "prod":
        print("Vas a desplegar a PRODUCCIÓN. ¿Ya verificaste en test? Escribe 'prod' para seguir:")
        if input("> ").strip() != "prod":
            print("Cancelado.")
            return 1

    print("[1/4] Pruebas locales…")
    if subprocess.call([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings"], cwd=RAIZ):
        print("Las pruebas fallaron: no se despliega.")
        return 1

    print("[2/4] Empaquetando…")
    zip_bytes = empaquetar()
    print(f"      {len(zip_bytes) / 1024:.0f} KB")

    print(f"[3/4] Subiendo a {VPS_USER}@{VPS_HOST}:{cfg['dir']}…")
    cli = paramiko.SSHClient()
    cli.load_system_host_keys()
    cli.set_missing_host_key_policy(paramiko.RejectPolicy())   # el host debe estar en known_hosts
    cli.connect(VPS_HOST, username=VPS_USER, key_filename=SSH_KEY, timeout=20)
    try:
        remoto_zip = f"/tmp/provea-api-{env}-{int(time.time())}.zip"
        with cli.open_sftp() as sftp:
            sftp.putfo(io.BytesIO(zip_bytes), remoto_zip)

        d = cfg["dir"]
        carpetas = " ".join(CARPETAS_CODIGO)
        cargar_env = f"export TZ=America/Santiago && set -a && . {cfg['envfile']} && set +a"
        print("[4/4] Instalando en el VPS…")
        pasos = [
            f"test -f {cfg['envfile']}",                       # secretos ya provisionados
            f"mkdir -p {d}/data/backups",
            f"cd {d} && rm -rf {carpetas} && python3 -m zipfile -e {remoto_zip} . && rm -f {remoto_zip}",
            f"test -x {d}/venv/bin/python || python3 -m venv {d}/venv",
            f"{d}/venv/bin/pip install -q -r {d}/requirements.txt",
            f"cd {d} && {cargar_env} && venv/bin/python scripts/backup_db.py --env {env}",
            f"cd {d} && {cargar_env} && venv/bin/python scripts/apply_migrations.py --env {env}",
            f"chown -R {cfg['usuario']}:{cfg['usuario']} {d}/data && chmod -R o-rwx {d}/data",
            f"systemctl restart {cfg['servicio']}",
        ]
        for paso in pasos:
            print(ssh(cli, paso).rstrip() or "      ok")

        time.sleep(3)
        salud = ssh(cli, f"curl -fsS http://127.0.0.1:{cfg['puerto']}/salud")
        print(f"      /salud -> {salud.strip()}")
        if f'"env":"{env}"' not in salud.replace(" ", ""):
            raise SystemExit(f"El servicio no responde como '{env}': revisar PROVEA_ENV del entorno.")
    finally:
        cli.close()
    print(f"Deploy a {env} OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
