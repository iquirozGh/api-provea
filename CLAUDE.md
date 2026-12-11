# CLAUDE.md — api.provea.cl

APIs privadas de Provea. Primera meta: extraer datos del SII (RCV, F29, honorarios…)
por HTTP puro (sin navegador) y entregarlos como JSON. Uso exclusivo del dueño y de
sus sistemas (el futuro portal y ContaBach); no se vende a terceros.

## Reglas inviolables

1. **La API no guarda claves tributarias.** Las claves del SII viven cifradas en el
   portal; llegan por petición, se usan en memoria y se descartan.
2. **Nunca registrar** claves, cuerpos de petición ni cookies del SII (ni en logs, ni en
   `tb_auditoria`, ni en mensajes de error).
3. **Solo dentro del VPS.** Escucha en 127.0.0.1 (8040 prod / 8041 test). Fuera de dev,
   la app responde 404 a toda conexión que no nazca en el VPS, salvo `/salud`.
   Acceso humano: túnel SSH (`ssh -L 8041:127.0.0.1:8041 root@147.93.84.249` y abrir
   http://localhost:8041/docs).
4. Tokens: solo su HMAC (con `SECRET_KEY`) en la BD. Se crean con
   `scripts/crear_cliente.py` y se muestran una sola vez. En el VPS correrlo como el
   usuario del servicio (si no, los archivos de la BD quedan de root y el servicio no escribe):
   `cd /var/www/provea-api-test && set -a && . /etc/provea/api.test.env && set +a &&
   runuser -u provea-api-test -- env PROVEA_ENV=test SECRET_KEY="$SECRET_KEY" venv/bin/python scripts/crear_cliente.py --env test --nombre portal`
5. Secretos solo en `/etc/provea/api*.env` (VPS) o `.env` (PC). Nunca en el repo.
6. **Prod lo publica el dueño.** La IA despliega a test; a prod solo si se lo piden.

## Endpoints

| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/salud` | Estado del servicio (única ruta visible desde afuera) |
| GET | `/v1/yo` | Quién soy según mi token |
| GET | `/v1/estado` | Tablero: sesiones en caché, vigía, uso 24 h por ruta (sin RUT) |
| POST | `/v1/sii/rcv/resumen` | RCV del período `{rut_login, clave, rut?, periodo:"AAAAMM"}` → ventas/compras: detalle tal cual el SII (+`signo`) y totales netos (NC 60/61/112 restan), + `compras_pendientes` (pestaña Pendientes: compras sin aceptar; `null` si el SII no la entrega, nunca hace fallar el resumen) |
| POST | `/v1/sii/f29/estado` | F29 del período → `declarado`, `vigente` (Vigente manda; si no, la más reciente) e `historial` |
| POST | `/v1/sii/honorarios/emitidas` | BHE emitidas del mes (contraparte = receptor) + totales sin anuladas; `retencion_emisor` = retención que paga el propio emisor (la que obliga al F29) |
| POST | `/v1/sii/honorarios/recibidas` | BHE recibidas del mes (contraparte = emisor) + totales sin anuladas |
| POST | `/v1/sii/honorarios/terceros` | BTE de terceros emitidas en el mes (prestador + retención) + totales sin anuladas; solo RUT de login |
| POST | `/v1/sii/f29/propuesta` | Códigos que el SII propone para el F29 `[{codigo, valor}]` + `tipo_propuesta` |
| POST | `/v1/sii/rcv/detalle` | `+operacion: compras\|ventas` → documento por documento con `otros_impuestos`; `solo_resumen` = tipos sin detalle (boletas); totales netos |
| POST | `/v1/sii/ventas-diarias` | Boletas (35/38/39/41) y comprobantes de pago (48) por día, por tipo y del mes |
| POST | `/v1/sii/giros/multas` | Giros de multas vigentes (sin período); solo RUT de login |
| POST | `/v1/sii/peticiones` | Peticiones Administrativas (GWT v5 `sispadinternet`): folio, materia, texto, estado, funcionario, historial + catálogo de estados; solo RUT de login; SOLO LECTURA |
| POST | `/v1/sii/termino-giro/estado` | Término de giro (GWT v7 `sistgiInternet`): declaración (fechas, código E01-E15), etapa, texto oficial del estado, funcionario/unidad, observaciones; `declaracion` null = sin término de giro; solo RUT de login; SOLO LECTURA |
| POST | `/v1/sii/giros/impuestos` | `{anio?, anios=7}` → giros de impuestos F29/F50 (GWT `rfiInternet`, una llamada por año): período, folio, formulario/asociado, emisión, vencimiento, estado, `saldo`, montos (giro, reajustes, intereses y multas, total con recargo), conceptos, eventos y detalle con glosas; `con_saldo`, `total_saldo`. Solo RUT de login |
| POST | `/v1/sii/f29/integral` | `{hasta?, anios=7}` → Consulta Integral del F29 (GWT `sifmConsultaInternet`): por mes, declaración vigente (folio, fecha, con/sin pago) y estado de fiscalización (`O` sin observaciones, `Y`/`I`/`J`/`NFP`/`NFPG` con observaciones, `ND`/`-` debe declarar…) con el texto del SII; `con_observaciones`, `sin_declaracion` (hasta el período vigente). Solo RUT de login |
| POST | `/v1/sii/f29/declaracion` | `{periodo, folio?, con_html?}` → F29 declarado (vigente o el folio pedido): folio, `cod_int`, estado, tipo de ingreso, fechas de presentación y envío a Tesorería y TODOS los códigos declarados (también internos 8xxx/9xxx) desde el XML de `findDeclaracionesByFolio` (GWT rfi); `con_html` = «Formulario Completo» del SII. 404 `sii_sin_declaracion`. Solo RUT de login |
| POST | `/v1/sii/f29/pdf` | `{periodo, folio?}` → PDF oficial («Formulario Compacto», timbre «Recibida y pagada por internet»): GET `rfiInternet/formCompacto?folio&rut&form=029&codInt`; el codInt viene en el estado del F29 (`codigo`), si no, de la declaración completa. 404 si no hay declaración. Solo RUT de login |
| POST | `/v1/sii/dj/presentadas` | `{anio?}` (año tributario; por defecto el vigente) → DJ de renta presentadas y su estado por AT (`anio` y 2 anteriores), app JSON `djconsultarentaui` `getDjIntegralAnual`. Solo RUT de login |
| POST | `/v1/sii/dj/terceros` | `{anio?}` → información de terceros para el F22 (`getAgenteRetenedor`, periodo `AAAA00`): por código (1879, 1887, 1890, 1948, 29 PPM anual, 39, 303…) título, `columnas` (cabeceras de varios niveles unidas con « · »), `filas` y `valores` {columna: monto}. Solo RUT de login |
| POST | `/v1/sii/contribuyente/perfil` | Ficha Mi SII (sin período): datos, domicilios, actividades con código, régimen/atributos, representantes, socios (%), documentos autorizados, participaciones en otras sociedades, historial (actividades terminadas con motivo, domicilios eliminados) y trámites; solo RUT de login |
| POST | `/v1/sii/contribuyente/situacion` | Semáforo verde/amarillo/rojo + motivos: cumplimiento (opc 118), anotaciones vigentes (opc 28), situaciones (OPT 8), contribuciones con cuotas (opc 34); solo RUT de login |
| POST | `/v1/sii/f29/anual` | `{anio}` → F29 del año (Mi SII OPT 10): folio, fecha, estado, plazo (día 20) y `dias_atraso`; `meses_sin_declaracion` entre inicio y término de giro, solo si tiene actividad de 1ª categoría |
| POST | `/v1/sii/contribuyente/accesos` | `{pagina, por_pagina≤500}` → ingresos con la clave (fecha, origen SII/TGR/eBoleta, IP), más recientes primero |
| POST | `/v1/sii/bhe/borrador` | Borrador REAL de una boleta de honorarios (NO emite): `modalidad` autorizado (TMBEUS, a nombre del autorizador) o normal (TMBECN, a nombre de quien entra) → emisor, receptor, ítems, bruto/retención/líquido |
| POST | `/v1/sii/bhe/emitir` | EMITE (irreversible) solo si el borrador trae el receptor y `bruto_esperado`; exige `confirmo_emision: true`; nunca reintenta tras el envío final (falla → `bhe_resultado_incierto`). El formulario final se arma con los `CampoOculto` del propio borrador |
| POST | `/v1/sii/bhe/pdf` | PDF de una boleta por `codigo_barras`, con la sesión del EMISOR |
| POST | `/v1/sii/rcv/tipo-compra` | **ESCRIBE**: cambia el tipo de compra `{periodo, documentos:[{tipo_doc, folio, rut_contraparte}]≤50, tipo_compra 1-7, confirmo_cambio: true}` (1 Del Giro · 2 Supermercados · 3 Bienes Raíces · 4 Activo Fijo · 5 IVA Uso Común · 6 IVA no Recuperable · 7 No Corresp. Incluir). App `complementoscvui` (`obtieneDetalleDocumento` → `cambiaTipoCompra`, `conversationId` = cookie TOKEN); relee cada documento antes (idempotente) → `cambiado`/`sin_cambio`/`rechazado`/`no_encontrado`/`incierto` por documento. Lista cerrada de métodos en `services/sii/rcv_acciones.py` |
| POST | `/v1/sii/rcv/aceptar` | **ESCRIBE, IRREVERSIBLE**: acepta compras pendientes `{periodo, documentos≤25, evento:"ERM", confirmo_aceptacion: true}` (acuse de recibo Ley 19.983: factura cedible/mérito ejecutivo, ya no se puede reclamar). `ingresarAceptacionReclamoDocs` del RCV (`dteAcuRe` + `rutAutenticado`); lee «Pendientes» antes (solo envía lo que está ahí) y después (lo que ya no está = aceptado) → `aceptado`/`no_pendiente`/`rechazado`/`incierto` |
| POST | `/v1/previred/empresas` | Previred: empleadores del usuario `{rut_login, clave}` → RUT, división, razón social, `ve_dnp` |
| POST | `/v1/previred/deudas` | Previred, módulo Deudas: `deudas`, `pagos` (de deudas/regularizaciones) y `dnpa` (declaradas y no pagadas) → RUT, razón social, n.º empleados |
| POST | `/v1/previred/remuneraciones` | `{periodo, empresas?}` → por empleador, en UN ingreso: `periodo_vigente`, `por_pagar` (nóminas del período vigente con total) y `pagadas` de `periodo` (nómina → planillas: tipo, institución, folio, total pagado), `total_pagado`; `error` por empresa sin cortar las demás |
| POST | `/v1/previred/planillas/pdf` | `{empresa, division?, periodo, folios?}` → PDF oficial de las planillas pagadas del período (comprobantes de pago), unidas en un archivo; `X-Planillas`. 404 `previred_sin_planillas` / `previred_sin_empresa` |

Cuerpo: `{rut_login, clave, rut?, periodo}` (giros y perfil sin `periodo`). La sesión del SII la
administra `services/sii/gestor.py` (ver "Operación").

Errores del SII (`{"error": código, "mensaje"}`): `sii_login_rechazado` 422 ·
`sii_sin_autorizacion` 403 · `sii_no_disponible` 502 · `sii_freno_login` 423 (no se
intenta para no bloquear la clave) · `limite_sii` 429 + `Retry-After` · `sii_consulta_diferida` 422 (el SII exige descarga diferida
del detalle RCV por volumen). Pedido mal formado: 422
`pedido_invalido` (sin repetir lo recibido: ahí viene la clave).

## Estructura

- `app/` — FastAPI: `config.py` (entornos), `database.py` (SQLite + migraciones),
  `security.py` (tokens), `main.py` (filtro solo-local, bitácora, `/salud`, manejo de
  errores), `routes/v1.py`, `routes/sii.py`.
- `services/sii/` — extractores puros (reciben una sesión y devuelven un dict; no guardan
  nada): `sesion.py` (login HTTP + errores), `rut.py` (módulo 11), `rcv.py`, `f29.py`,
  `honorarios.py`, `bte.py`, `ventas_diarias.py`, `giros.py`, `misii.py` (puertas de Mi SII: portada,
  `CViewCarta` JSON, `client001` HTML), `perfil.py`, `situacion.py` (situación + accesos), `gwt.py` (cliente
  GWT-RPC genérico) e `integral.py` (Consulta Integral F29 y giros de impuestos). Las pruebas
  reemplazan `sesion.TRANSPORTE` por un SII simulado: nunca se llama al SII real en tests.
- `migrations/` — SQL numerado, se aplica en cada deploy.
- `scripts/` — `deploy.py`, `apply_migrations.py`, `crear_cliente.py`, `backup_db.py`.
- `deploy/` — servicios systemd e `instalar_vps.sh` (instalación inicial por entorno).
- `lab/` — pruebas de concepto (no se despliegan). `poc_login_sii.py`: login SII por HTTP.
- `tests/` — pytest; el deploy no avanza si fallan.

## Operación (Fase 4)

- **Caché de sesión** por (RUT, clave) 10 min (`TTL`), llave = HMAC (la clave no se guarda;
  otra clave nunca reutiliza la sesión). Una credencial a la vez (candado por llave).
- **Sesión vencida**: APIs JSON del SII responden **401**; loa redirige a su `/AUT2000/`;
  zeus (BTE) responde 200 con "no se encuentra autenticado"
  → `SesionExpirada` → el gestor hace login de nuevo y reintenta una vez.
- **Freno de clave** (`tb_login_fallido`, HMAC): clave ya rechazada → no se reintenta 24 h;
  2 rechazos de un RUT en 1 h → pausa 1 h. El SII bloquea claves por intentos fallidos.
- **Cupo**: 10 logins/minuto global; pausa mínima 0,25 s entre peticiones al SII.
- **Vigía** (`scripts/vigia.py`, timer :03/:33): sondas sin claves (formulario de login,
  APIs www4/www2 responden 401, páginas de loa redirigen a login, zeus BTE avisa "no autenticado",
  ficha Mi SII responde codigoResp -2, tablas Mi SII cargan el login, apps GWT: cargador + permutación + //EX
  con aviso de login, API DJ de renta 401; 14 chequeos) + tráfico 24 h (≥3 fallas y ≥50%
  por errores del SII, no del cliente). Avisa por Telegram al fallar (repite cada 6 h) y
  al recuperarse. Solo un entorno avisa: instalar prod apaga el vigía de test.
  Telegram: `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en `/etc/provea/api*.env`;
  probar con `scripts/vigia.py --prueba`.

## Comandos

```bash
venv\Scripts\activate
python -m pytest -q                         # pruebas
uvicorn app.main:app --reload --port 8040   # local (dev, /docs abierto)
python scripts/deploy.py test               # deploy a test
```

## Patrón de referencia

Copiado de `licitaciones.provea.cl` (mismo VPS): usuario de sistema por entorno,
systemd endurecido (`ProtectSystem=strict`), deploy zip+SFTP con pruebas, respaldo
y migraciones. Mapa de puertos del VPS: portal 8001/8011 · licitaciones 8020/8021 ·
vecinos 8030/8031 · **api 8040/8041**.

## Hallazgos del SII (Fase 1)

- Login: GET página de login → POST `https://zeusr.sii.cl/cgi_AUT2000/CAutInicio.cgi`
  con `rut` (sin ceros a la izquierda), `dv`, `referencia`, `411`="", `rutcntr`, `clave`.
  Éxito = cookie `CSESSIONID` (más `TOKEN`, `NETSCAPE_LIVEWIRE.*`).
- Funciona desde la IP del VPS (sin bloqueo de datacenter).
- RCV `getResumen`: `conversationId` = CSESSIONID; exige encabezados de Chrome.
  Código 99 "Autenticado no esta autorizado…" = el RUT consultado no corresponde.
- F29 estado (`getDeclaracionConEstados`): `mes`/`anno` numéricos. Sin declaración =
  `data: []`. Sin permiso = `data: null` + `metaData.errors[].descripcion` con
  "no esta autorizado". (La propuesta F29, otra API, exige mes/año como string "09".)
- Honorarios (loa.sii.cl `TMBCOC_InformeMensualBhe[Rec].cgi`): la sesión HTTP sirve.
  HTML iso-8859-1 con `arr_informe_mensual['campo_N']` y encabezado `xml_values[...]`;
  100 por página (`pagina_solicitada` desde 0). Sin permiso = página sin encabezado con
  "No ha sido posible completar su solicitud… I082". **Anulada** = estado 'A' **o**
  `fechaanulacion` con valor (el SII deja estado 'S').
- BTE de terceros (zeus.sii.cl `bte_indiv_cons2?DIA=1&MESM=MM&ANOM=AAAA&TIPO=mensual&AUTEN=RUTCLAVE&CNTR=1&PAGINA=n`):
  tabla HTML iso-8859-1, filas de 12 celdas (Ver, N°, Estado VIG/…, Fecha, RUT/nombre emisor,
  fecha emisión, RUT/nombre "Receptor" = prestador, bruto, retenido, pagado); "Página X de Y"
  (desde 1). **No recibe RUT**: entrega las del RUT de login (encabezado "RUT: …"); otro RUT
  → 403. zeus corta ~1 de cada 5 conexiones (medido desde el VPS) → 4 intentos;
  sin los parámetros del informe responde 500 (la sonda del vigía los lleva).
- F29 propuesta (`getDeclaracionConCondicionesYTipoPropuesta`): `mes`/`anno` como STRING ("09");
  con números responde OK pero sin códigos. Errores como el estado F29.
- Ventas diarias (`complementoscvui/.../obtieneListaBoletasMes`): una llamada por tipo
  (35/38/39/41/48), montos como string; sin permiso = `metaData.errors` "no esta autorizado".
  Cuadra con el resumen RCV de ventas (Ricopán oct-2026: 3001 docs, $13.800.940).
- RCV detalle (`getDetalleCompra/Venta`, `getOtrosImpuestos` por documento con
  `totalDtoiMontoImp`): `tokenRecaptcha` constante "t-o-k-e-n-web". Código 99 = sin permiso
  **o** "debe ser de forma diferida" (por volumen) → se distingue por el mensaje.
- Giros de multas (www2 `pagogiro-ms/api/listar-ctacte`, GET): sin RUT (el de login);
  `{contribuyente, listCuentaCorriente}`. Aún sin caso real con multas: se devuelve cada giro
  también tal cual (`sii`).
- Perfil: portada `misiir.sii.cl/cgi_misii/siihome.cgi` trae `DatosCntrNow = {...}` (página
  ISO-8859-1 con JSON en **UTF-8**): contribuyente, direcciones, atributos (régimen 14TT…).
  POST `CViewCarta.cgi` `opc=112` → `actEcos`, `representantes`, `socios`, `timbrajes`; listas
  vacías = fila con `codigoError "1"`. Solo el RUT de login. Otras opciones del JS de Mi SII
  (`client001.cgi` OPT=N, `CViewCarta.cgi` opc=19/20/21/31…) quedan por explorar.

## Aplicaciones GWT del SII (Consulta Integral F29, Giros) — 2026-11-13

ContaBach las leía con Selenium porque hablan **GWT-RPC** (no JSON). Ahora van por HTTP puro (`services/sii/gwt.py`):
- `Modulo.cargar(base, nombre)`: `<nombre>.nocache.js` (público, sin sesión) → permutación `<hash>.cache.html` (1-2 MB,
  caché 1 h; si una llamada falla se recarga una vez). De ese JS salen **solos**: la política de cada servicio
  (`.call(this,base(),'formularioFacade','<32 hex>',…)`, cambia con cada versión del SII), la estructura de cada clase
  (tabla `a[tipo]=[instanciar,leer,escribir]`; hay una tabla por servicio y en algunas la clase es `undefined`: se
  ignora), los lectores (int/long/bool/double/texto/objeto; sus nombres ofuscados cambian por app) y los **nombres Java**
  de los campos desde el `toString()` de cada clase (si lo tiene; las DTO de la integral no).
- Respuesta `//OK[...]` se lee de atrás hacia adelante; largos en base64 propio (`'EiRcA'` = 76093184). Campos en orden
  alfabético del nombre Java, padre primero. Sin sesión: `//EX[…"302|https://zeusr…/AUT2000/…"]` → `SesionExpirada`.
- **Integral**: `SvcConsulta.getInfoIntegral("IVAEXP", hasta, años, RutDto{dv(char), rut(long)}, "DPS", null,
  LogAuditoriaDTO{12 campos de auditoría; IP/unidad/token pueden ir vacíos}, "")`. Estado de la celda = **prefijo del
  código** de la declaración (`OPVPHHA` → `O`); los textos están en el fragmento diferido `deferredjs/<perm>/51.cache.js`
  (`cWc.Pg(código, texto)`), copiados en `integral.ESTADOS`. Mes sin DTO hasta el período vigente = `-`.
- **Giros**: `FormularioFacade.findGiros(Integer año, null, null, Integer rut, String dv, false)`; saldo =
  `efrmSaldoDeudor`, vencimiento = detalle código 15, montos = códigos 91-94 del `mapaCodigosDetalle`.
- Verificado 13-nov contra ContaBach (EIRL con 13 giros y 28 períodos observados): 13/13 giros idénticos + 1 nuevo;
  integral igual salvo meses posteriores a la última descarga de ContaBach. ~3 s la integral; ~1,3 s por año de giros.
- Pruebas: `tests/test_gwt.py` con el JS público real (`tests/fixtures/sii_gwt/*.gz`) y respuestas inventadas
  serializadas por un escritor GWT de prueba.
- **F29 declarado** (13-nov): pantalla «Consulta de declaraciones» (`rfiInternet/consulta`, misma app GWT `rfi`).
  `findDeclaracionesByFolio(Long folio, Integer 29)` → FormularioInterno con `declaracionCnEstado.declXmldata` (XML de
  códigos) y `declaracionHtml` (formulario completo). El PDF es un GET a `formCompacto` con `codInt` (= `codigo` del estado
  del F29); sin codInt, página de error. `imprimirF29PDF` es el F29 EN BLANCO (no sirve). El conversor de respuestas GWT
  (`gwt._a_json`) une textos partidos `"…"+"…"` y respeta comillas simples dentro de textos (HTML).
- Por explorar en la misma app: `ConsultarDDJJService` («Consulta Integral DDJJ») → declaraciones juradas.

## Peticiones Administrativas (`sispadinternet`, GWT versión 5) — 2026-11-14

`POST /v1/sii/peticiones` (`services/sii/peticiones.py` sobre `services/sii/gwt5.py`): las peticiones del RUT de login
(folio, materia, texto, estado actual, funcionario, historial) + catálogo de 21 estados. App GWT ANTIGUA, distinta de
las de `gwt.py`: **protocolo «5|0|…»** (con «7» todo responde IncompatibleRemoteServiceException); **hasta el
nocache.js y las permutaciones `.cache.html` exigen sesión** (sin ella, 302 a AUT2000); los proxies no usan
`.call(this,…)` sino `zl(a,$moduleBase,<política>,<serializador>)` → se conocen 5 políticas pero no a qué servicio
va cada una: `Modulo5.llamar` las prueba con la primera llamada de LECTURA y recuerda la que sirve (una ajena responde
Incompatible o 500, sin efecto). Clases: tabla `m5[firma]=[crear,leer,escribir]`, lecturas EN LÍNEA
(`U1b(a,a.b[--a.a])` texto, `MIb(G1b(a),N)` objeto, `[a.b[--a.a],a.b[--a.a]]` largo, `!!a.b[--a.a]` bool) y nombres
reales desde el toString (`"PeticionTo [petcId=" + this.g + …`); las clases de funcionario (siger2) no tienen toString:
posiciones fijas en `_funcionario`. `decodificar` exige consumir la respuesta entera (si sobra algo, ErrorGWT5).
Trampas: la última instrucción de cada función minificada NO lleva «;» (se perdía el último campo), y una clase sin
campos propios solo llama al padre (`X(a,b)` sin «;»). **SOLO LECTURA**: `LECTURA` = peticionesUsuario y allEstados;
NUNCA agregarPeticion, retirarPeticion, generaPeticionAtravesBorrador, borrarBorrador, borrarArchivosServidor,
updateBorradorInternet, updateCompletarAntecedentesInternet (las pruebas fallan si se llaman). Fixtures:
`tests/fixtures/sii_gwt5` = JS real de la app + respuestas reales ANONIMIZADAS. Validado con 77.797.991-4 (test).

## DJ de renta (`djconsultarentaui`) — 2026-11-13

- La «Consulta Integral DDJJ» de la app GWT de la integral F29 es solo de DJ de IVA/mensuales (3500, 3561-3563, 3601-3603,
  3324, 3325, IECV): NO sirve para renta.
- Las DJ de renta: Angular con API JSON en `/djconsultarentaui/services/data/facadeService/<metodo>`, sobre como el RCV
  (respuesta `{metaData:{errors}, data}`); antes, un GET a `/djconsultarentaui/internet/`. `obtenerPeriodo` (POST vacío) →
  AT vigente. Respuestas a veces con mojibake y guiones invisibles (U+00AD): `dj._texto`.
- Escritura que NUNCA se llama: `anularDJ`, `createMessage`, `updateMessage` (`dj._PERMITIDOS`). Por explorar:
  `getDjHistorial`, `getDjObservacion`, `getObsInconsistencia`, `getCertificado`.
- **Contenido** (`POST /v1/sii/dj/detalle` {anio, formularios?}, 27-nov): `getDjIntegralAnualDetalle` {periodo:"AAAA", rut, dv} →
  DJ del AT con sus presentaciones (key, folio, estado, fecha, mes); se toma la vigente (última aceptada) y `getDjDetalle`
  {periodo: AT + mes ("00" si es anual), rut, dv, dj, key, page:1, seccion:"", tipoConsulta:1} → `listDetalle[«SECCIÓN B»]`
  (tabla normal, `dj._aplanar`; el RUT viene en 3 celdas y `_registros` lo une). `getDjResumen` trae los totales DENTRO de
  filas «cabecera» (no se usa). Exploración: `lab/explorar_dj_detalle.py` (baja el código de la app o llama un método de
  lectura; clave por keyring de ContaBach). Validado con 77.797.991-4 (DJ 1947 AT 2024-2026).

## Mi SII: secciones exploradas (2026-11-02)

Construidas: perfil (112, 20, 21, 31, 115), situación (118, 28, OPT 8, 34), F29 anual (OPT 10),
accesos (117). Barrido con 12 contribuyentes (personas 1ª y 2ª categoría, SpA, Ltda, EIRL).
Hallazgos: puede haber anotación 4310 ("no ha presentado F29") con cumplimiento "Cumple";
`tipoTermino` Z = reclasificación CIIU4 del 01-11-2018, T = término; propiedades traen cada
cuota de contribuciones (VENCIDA/PORVENCER). Accesos (117) viene ordenado desc y acepta
size=500; **los logins de esta API (HTTP) no aparecieron el mismo día** (¿demora o no los
registra?): por confirmar. Mapa completo:

POST a `misiir.sii.cl/cgi_misii/CViewCarta.cgi` (form) — JSON:
- `opc=118` cumplimiento: `estado` ("Cumple sus obligaciones tributarias") + `atributos[]`
  {atrCodigo, cumple SI/NO, titulo, descripcion} (atrasos IVA/Renta, denuncias, docs por justificar).
- `opc=28` observaciones/alertas vigentes (codigo 97 = no posee).
- `opc=115&VIEW=1` trámites (RIAC): `vigentes`/`noVigentes[]` {triacFolio, tiposTramite, estadoTramite,
  triacFechaCreacion, comentario}.
- `opc=117&VIEW=1&page=N&size=M` eventos: historial de accesos (AUT_LOGIN, fechaHora, ipOrigen).
- `year=&opc=20&VIEW=1` direcciones eliminadas; `year=&opc=21&VIEW=1` actividades terminadas
  (`listHistoricoGiros`, con fechaTermino); `year=&opc=31&VIEW=1` sociedades donde participa.
- `year=&opc=19&VIEW=1` representantes autorizados (otro concepto que los legales).
- `opc=29` reportes de renta por año (solo links); `opc=119` carpetas tributarias generadas;
  `opc=34&VIEW=1` propiedades (API bbrr, vacío en Ricopán); `opc=27` elegir actividad principal (no leer).
POST a `client001.cgi` — HTML:
- `OPT=10&FORM=29&VIEW=2&PERIODO=AAAA` lista F29 del año (periodo, folio, fecha presentación, estado):
  un año en 1 llamada. `OPT=11&FORM=50…` F50 igual.
- `OPT=8&VIEW=1` situación tributaria (tabla fecha/situación/descripción/acción sugerida).
- `OPT=9&VIEW=1` bienes raíces (rol, comuna, cuotas contribuciones); `OPT=17` características.
- NO sirven: `OPT=13&FORM=22…` (F22: "no se encontraron" incluso con F22 presentado) y
  `OPT=18` (DJ: error -4). F22 habría que buscarlo en otra app del SII.
- GET a `client001.cgi?opc=N` devuelve un PDF de error: siempre POST.


## Indicadores económicos (`/v1/indicadores`)

`services/indicadores.py`: UF y dólar observado (diarios), UTM e IPC variación mensual (mensuales).
Fuente principal **Banco Central** (SieteRestWS; series F073.UFF.PRE.Z.D, F073.TCO.PRE.Z.D, F073.UTR.PRE.Z.M,
F074.IPC.VAR.Z.2023.C.M; responde en latin-1), credencial `BCCH_USER`/`BCCH_PASS` en `/etc/provea/api.test.env`
(copiada del keyring `conta_ai_bcentral` del PC con autorización del usuario, nov-2026; falta en prod). Respaldo
**findic.cl**. **mindicador.cl NO**: rechaza conexiones del VPS. Diario sin dato (fin de semana) → último hábil;
fecha futura no publicada → último publicado con `exacto=false` (el BCCh publica la UF hasta el día 9 del mes
siguiente). Caché `tb_indicador` (migración 003) solo de valores exactos. Rutas: `GET /v1/indicadores/{uf|dolar|utm|ipc}?fecha=`
y `GET /v1/indicadores?fecha=` (los cuatro). Lo usa el portal para la UF de los cobros.


## Estado del término de giro (`services/sii/termino_giro.py`, 1-dic-2026)
App «Consulta de Término de Giro» `https://www4.sii.cl/sistgiInternet/?opc=con`: GWT **2.5.1** (protocolo v7,
`gwt.modulo(cliente, "https://www4.sii.cl/sistgiInternet/", "sistgi")`; abrir antes `?opc=con`). `LECTURA` =
getDeclaracionByRut(Integer rut, String dv), getMensajeSituacion(String id, String MTGxxxx),
obtieneFuncionarioAsignado(String TOKEN-cookie, Integer id, Integer rut), getObservacionesPostValidacion(String id).
TgiDeclarTo sin toString: se lee por posición (c4 creada, c5 término, c6 inicio ejercicio, c7 presentación, c9 id, c12 rut,
c19 estado) y se valida. Estado → mensaje (`MENSAJES`, tabla de la app) → etapa (`ETAPAS`). Sin término de giro → null.
Escritura (guardarEnviarTramite, finalizarTramite, insertarDeclaracionTgi, insertTgiEvento, anularAlerta…) PROHIBIDA.

## Previred (`services/previred/`, 11-dic-2026)

**Trampas de navegación (11-dic, vistas en prod):** (1) Previred a veces devuelve OTRA página (el listado) al pedir las
nóminas, sin error: se leía como «sin nóminas» y el portal guardaba vacíos. Toda pantalla de empresa lleva su RUT en
`web_rut_pagador`: `_entrar` lo verifica, reintenta una vez desde el listado y si no → `PreviredSesionPerdida` (error
de esa empresa, el portal no pisa lo guardado). (2) Empresas con «Actualización Datos de Empresa» pendiente: Previred
no muestra sus nóminas hasta confirmar los datos (pantalla de ESCRITURA, prohibida) y seguir de largo deja la sesión
en «En estos momentos no lo podemos atender» para las siguientes → se detecta tras `prgseleccionmodalidad` y se
informa `PreviredDatosEmpresa` (409) sin reintentar.

Sin API oficial: HTTP puro, explorado con `lab/explorar_previred*.py` (clave del usuario en el keyring de Windows
`provea_previred`, solo para explorar; en producción la clave vive en la bóveda del portal, credencial del estudio
`previred`). **Solo lectura**: nunca `prgmaletinpagoatrasado` (arma pago), `prgactualizadatospagador` (modifica),
`prgenviocorreoverificacion` (envía correo), eliminar/liberar empresa (las pruebas fallan si se piden).
- Login: GET `/wPortal/login/login.jsp` (`token` oculto) → POST `/wPortal/CtrlFce` `reqName=prgloginvalidaexpiracion`,
  `web_rut`/`web_dv`/`web_rut2`/`web_password`, destino `prgroles`. Éxito = página con `web_id_context`. Sin captcha.
- Módulos (roles_new.js): `prglogoff` al portal + `prglogin` con `web_id_context` a `/wEmpresas/CtrlFce`
  (`web_rol=TE`, destino `prgloginempresas`) o `/wDeudas/CtrlFce` (destino `prglistadopagadores`). Una sesión = un
  módulo; al terminar, `prglogoff` al módulo. Sin caché entre llamadas (pantalla «actual» por sesión).
- Navegación = POST a CtrlFce con `reqName` y TODOS los `<input>` de la página (armaParam usa el id). Empresa:
  `prgseleccionmodalidad` (+`web_rut_pagador`, `web_cod_division`) → `prglistadonominasremuneraciones` (nóminas por
  pagar del período vigente `web_periodo`) → volver con `prglistadoempresas`.
- **Trampa planillas pagadas**: `prgconsultaplanillaspagadas` → `prgnominaspagadasperiodorem` (`periodo_busqueda`)
  devuelve la lista VACÍA si no van los campos del menú lateral, que la página carga por AJAX desde
  `/wEmpresas/include/barra_menu_empresa.jsp` (`web_funcionalidad=REMUNERACIONES`, `web_opcion_item`…).
- PDF: POST `/wEmpresas/CtrlPdf?pdf_redireccionar=si&pdf_tipoPdf=PLANILLA_NORMAL&pdf_folio=<cifrado>&pdf_pdfValido=1&pdf_modo=0`
  (+`pdf_conGravamenes=1`) y luego GET `/wEmpresas/CtrlPdf` = el PDF («Comprobante de pago de cotizaciones»).
- Deudas: GET JSON `/wDeudas/rest/Deudas/ListadoEmpresas/{verDeudas,verPagos,verDNPA}/`.
- Freno propio (misma `tb_login_fallido`, rut con prefijo `previred:`): rechazada/bloqueada 24 h, incierta 50 min,
  2 fallos/h pausan, 4 logins/min. Previred respondió normal desde el VPS (página de login).
- Validado 11-dic con datos reales: Ricopán oct-2026 pagado 610.016 = cobro Previred del portal; nov por pagar 729.006.
