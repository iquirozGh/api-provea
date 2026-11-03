-- Indicadores económicos (UF, dólar, UTM, IPC): caché de lo que entregan el Banco Central o findic.cl.
-- Solo se guardan valores del día/mes pedido exacto (no el "último publicado" de una fecha futura).
CREATE TABLE tb_indicador (
    codigo      TEXT NOT NULL,          -- uf | dolar | utm | ipc
    fecha       TEXT NOT NULL,          -- AAAA-MM-DD (mensuales: día 1)
    valor       REAL NOT NULL,
    fuente      TEXT NOT NULL,          -- bcentral | findic
    obtenido_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (codigo, fecha)
);
