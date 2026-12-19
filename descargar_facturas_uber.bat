@echo off
chcp 65001 >nul
title Facturas de Uber
cd /d "%~dp0"

echo.
echo    FACTURAS DE UBER  -  Viaticos
echo    Dias a bajar, separados por comas. Ej: 7,9,11
echo    (la app te los dice bajo el boton Facturas)
echo.

set "DIAS=%*"
if not defined DIAS set /p DIAS=   Dias: 

if "%DIAS%"=="" (
  echo.
  echo    No escribiste nada.
  pause
  exit /b 1
)

echo.
python tools\uber_download.py --dias "%DIAS%"

echo.
pause
