@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo === Своя игра ===
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo Python не найден. Установите Python 3.10 или новее.
    pause
    exit /b 1
)

if not exist "venv\Scripts\python.exe" (
    echo Создание виртуального окружения...
    python -m venv venv
    if errorlevel 1 (
        echo Не удалось создать виртуальное окружение.
        pause
        exit /b 1
    )
)

echo Установка зависимостей...
"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Не удалось установить зависимости.
    pause
    exit /b 1
)

echo Подготовка базы данных...
"venv\Scripts\python.exe" manage.py migrate
if errorlevel 1 (
    echo Не удалось подготовить базу данных.
    pause
    exit /b 1
)

echo.
echo Если ведущий ещё не создан, введите Y.
echo Имя пользователя будет host. Вы зададите его пароль.
set "CREATE_HOST="
set /p CREATE_HOST="Создать ведущего? [Y/N]: "

if /I "%CREATE_HOST%"=="Y" (
    "venv\Scripts\python.exe" manage.py createsuperuser --username host
)

echo.
echo Сайт доступен по адресу http://127.0.0.1:8000/
echo Для остановки нажмите Ctrl+C.
echo.

"venv\Scripts\python.exe" manage.py runserver 0.0.0.0:8000

pause
