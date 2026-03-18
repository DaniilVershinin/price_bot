@echo off
chcp 65001 >nul
title Бот мониторинга цен

echo ================================================
echo    Бот мониторинга цен WB + Ozon
echo ================================================
echo.

:: Проверяем Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ОШИБКА] Python не установлен!
    echo.
    echo Скачайте Python с сайта: https://www.python.org/downloads/
    echo ВАЖНО: при установке поставьте галочку "Add Python to PATH"
    echo.
    pause
    exit /b 1
)

:: Проверяем наличие .env
if not exist ".env" (
    echo [ПЕРВЫЙ ЗАПУСК] Создаю файл настроек...
    copy ".env.example" ".env" >nul
    echo.
    echo ┌─────────────────────────────────────────────┐
    echo │  НУЖНО НАСТРОИТЬ ТОКЕН!                     │
    echo │                                             │
    echo │  1. Откройте Telegram                       │
    echo │  2. Напишите @BotFather                     │
    echo │  3. Отправьте /newbot и следуйте инструкции │
    echo │  4. Скопируйте полученный токен             │
    echo │  5. Откройте файл .env (в этой папке)       │
    echo │  6. Замените "вставьте_токен_сюда" на токен │
    echo │  7. Сохраните файл и запустите бот снова    │
    echo └─────────────────────────────────────────────┘
    echo.
    echo Открываю файл .env для редактирования...
    timeout /t 2 >nul
    notepad ".env"
    echo.
    echo После сохранения токена запустите этот файл снова.
    pause
    exit /b 0
)

:: Создаём виртуальное окружение при первом запуске
if not exist "venv\" (
    echo [ПЕРВЫЙ ЗАПУСК] Создаю виртуальное окружение...
    python -m venv venv
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось создать виртуальное окружение.
        pause
        exit /b 1
    )
)

:: Активируем виртуальное окружение
call venv\Scripts\activate.bat

:: Устанавливаем зависимости
echo Проверяю зависимости...
pip install -r requirements.txt -q --disable-pip-version-check
if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось установить зависимости.
    echo Проверьте подключение к интернету.
    pause
    exit /b 1
)

echo.
echo ✅ Всё готово! Запускаю бота...
echo    Чтобы остановить — нажмите Ctrl+C
echo.

python bot.py

echo.
echo Бот остановлен.
pause
