@echo off
rem Создаёт виртуальное окружение .venv и ставит зависимости из requirements.txt.
rem Повторный запуск обновляет зависимости.
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Не найден Python 3. Установите Python 3.10 или новее с https://www.python.org/downloads/
    echo и при установке отметьте "Add python.exe to PATH".
    exit /b 1
)
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))"
if errorlevel 1 (
    echo Нужен Python 3.10 или новее.
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Создаю виртуальное окружение .venv ...
    %PY% -m venv .venv
    if errorlevel 1 exit /b 1
)
echo Устанавливаю зависимости ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt
if errorlevel 1 exit /b 1
echo.
echo Готово. Запуск: download.bat "ссылка на выпуск"
