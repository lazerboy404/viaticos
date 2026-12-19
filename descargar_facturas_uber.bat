@echo off
chcp 65001 >nul
title Descargar facturas de Uber
cd /d "%~dp0"

echo ============================================================
echo   Facturas de Uber - Viaticos
echo.
echo   Escribe los dias que tienes que bajar, separados
echo   por comas. Ejemplo:  7,9,11
echo.
echo   (son los dias de ESTE mes y anio; si necesitas otro
echo    mes, escribe dia/mes, ej. 20/12,3/1)
echo.
echo   Tip: la app te los dice bajo el boton
echo   "Importar facturas Uber".
echo ============================================================
echo.

set "DIAS=%*"
if not defined DIAS set /p DIAS=Dias (ej. 7,9,11): 

if "%DIAS%"=="" (
  echo No escribiste nada. Saliendo.
  pause
  exit /b 1
)

echo.
echo Descargando facturas de los dias: %DIAS%
echo (se abre una ventana de Chrome de Uber; si no has entrado,
echo  inicia sesion ahi la primera vez)
echo.

python tools\uber_download.py --dias "%DIAS%"

echo.
if %errorlevel% neq 0 (
  echo Algo salio mal. Revisa los mensajes de arriba.
) else (
  echo Listo. El ZIP quedo en la carpeta uber_recibos.
  echo En la app: boton "Importar facturas Uber" y eliges ese ZIP.
)
echo.
pause
