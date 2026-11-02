-- Clientes de la API (el portal, ContaBach, el dueño por túnel...).
-- Del token solo se guarda su HMAC: si la BD se filtra, no sirve para entrar.
CREATE TABLE tb_cliente_api (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre      TEXT NOT NULL UNIQUE,
    token_hash  TEXT NOT NULL UNIQUE,
    activo      INTEGER NOT NULL DEFAULT 1,
    creado_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ultimo_uso  TEXT
);

-- Bitácora de llamadas a /v1 (quién, qué ruta, resultado y duración).
-- Nunca guarda cuerpos de petición: ahí viajan RUT y claves del SII.
CREATE TABLE tb_auditoria (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id  INTEGER REFERENCES tb_cliente_api(id),
    metodo      TEXT NOT NULL,
    ruta        TEXT NOT NULL,
    codigo      INTEGER NOT NULL,
    ms          INTEGER NOT NULL,
    ip          TEXT,
    at          TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX ix_auditoria_at ON tb_auditoria(at);
