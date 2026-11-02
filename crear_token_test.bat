@echo off
rem Crea (o renueva) tu token personal para probar la API de TEST desde Swagger.
rem El token se muestra solo aqui, una vez: copialo y pegalo en el boton "Authorize" de /docs.
rem Volver a ejecutarlo genera un token nuevo y el anterior deja de servir.
set NOMBRE=swagger-ignacio
ssh root@147.93.84.249 "systemd-run --wait --pipe --quiet -p User=provea-api-test -p WorkingDirectory=/var/www/provea-api-test -p Environment=PROVEA_ENV=test -p EnvironmentFile=/etc/provea/api.test.env /var/www/provea-api-test/venv/bin/python scripts/crear_cliente.py --env test --nombre %NOMBRE%"
echo.
pause
