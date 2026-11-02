-- Logins rechazados por el SII: alimentan el freno que evita que el SII bloquee
-- la clave del cliente por intentos repetidos. Se guarda el HMAC de (rut, clave),
-- nunca la clave.
CREATE TABLE tb_login_fallido (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    rut    TEXT NOT NULL,
    llave  TEXT NOT NULL,
    at     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX ix_login_fallido_rut ON tb_login_fallido(rut, at);
CREATE INDEX ix_login_fallido_llave ON tb_login_fallido(llave, at);

-- Bitácora: código de error de la API y si la sesión del SII se reutilizó.
ALTER TABLE tb_auditoria ADD COLUMN error TEXT;
ALTER TABLE tb_auditoria ADD COLUMN sesion_reusada INTEGER;

-- Estado de los chequeos del vigía (para avisar al fallar y al recuperarse, una vez).
CREATE TABLE tb_vigia (
    chequeo      TEXT PRIMARY KEY,
    estado       TEXT NOT NULL,
    detalle      TEXT,
    desde        TEXT NOT NULL,
    revisado_at  TEXT NOT NULL,
    avisado_at   TEXT
);
