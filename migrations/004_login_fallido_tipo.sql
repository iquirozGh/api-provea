-- Tipo de falla de login: solo la clave incorrecta o bloqueada (dicho por el SII) frena 24 h esa clave; una falla
-- dudosa frena poco (se reintenta más tarde, con moderación).
ALTER TABLE tb_login_fallido ADD COLUMN tipo TEXT NOT NULL DEFAULT 'rechazada';
