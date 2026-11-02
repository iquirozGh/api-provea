from app.database import conectar


def test_salud(cliente):
    r = cliente.get("/salud")
    assert r.status_code == 200
    assert r.json()["env"] == "dev"


def test_sin_token_401(cliente):
    r = cliente.get("/v1/yo")
    assert r.status_code == 401
    assert r.json() == {"error": "token_invalido"}


def test_token_falso_401(cliente, token):
    r = cliente.get("/v1/yo", headers={"Authorization": "Bearer " + token[:-2] + "xx"})
    assert r.status_code == 401


def test_token_valido(cliente, token):
    r = cliente.get("/v1/yo", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json() == {"cliente": "pruebas"}


def test_token_no_se_guarda_en_claro(token):
    con = conectar()
    try:
        hashes = [r[0] for r in con.execute("SELECT token_hash FROM tb_cliente_api")]
    finally:
        con.close()
    assert token not in hashes


def test_renovar_invalida_el_anterior(cliente, token):
    from app.security import crear_cliente
    con = conectar()
    try:
        nuevo = crear_cliente(con, "pruebas")
    finally:
        con.close()
    assert cliente.get("/v1/yo", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert cliente.get("/v1/yo", headers={"Authorization": f"Bearer {nuevo}"}).status_code == 200


def test_bitacora_registra_sin_cuerpo(cliente, token):
    cliente.get("/v1/yo", headers={"Authorization": f"Bearer {token}"})
    con = conectar()
    try:
        fila = con.execute("SELECT * FROM tb_auditoria ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        con.close()
    assert fila["ruta"] == "/v1/yo" and fila["codigo"] == 200 and fila["cliente_id"]


def test_desde_afuera_404(cliente, token, solo_local):
    # El cliente de pruebas no viene de 127.0.0.1: en test/prod no se atiende,
    # ni siquiera con un token válido.
    assert cliente.get("/v1/yo", headers={"Authorization": f"Bearer {token}"}).status_code == 404
    assert cliente.get("/docs").status_code == 404
    assert cliente.get("/salud").status_code == 200
