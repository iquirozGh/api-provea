@echo off
rem Abre la documentacion (Swagger) de la API de TEST que corre en el VPS.
rem La API no es visible desde internet: se abre un tunel SSH (con la llave del PC)
rem y el navegador entra por http://localhost:8041/docs como si estuviera en el VPS.
rem Cerrar esta ventana corta el tunel.
title Tunel a api.provea.cl (test) - no cerrar mientras uses /docs
echo Abriendo tunel SSH al VPS... (cerrar esta ventana para terminar)
start "" cmd /c "timeout /t 3 >nul & start http://localhost:8041/docs"
ssh -N -L 8041:127.0.0.1:8041 root@147.93.84.249
echo.
echo El tunel se cerro.
pause
