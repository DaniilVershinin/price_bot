#!/bin/bash
# ================================================
#  Установка бота мониторинга цен WB + Ozon
#  Запуск: bash setup.sh
# ================================================

set -e  # остановить скрипт при любой ошибке

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m' # без цвета

echo ""
echo -e "${CYAN}================================================${NC}"
echo -e "${CYAN}   Установка бота мониторинга цен WB + Ozon${NC}"
echo -e "${CYAN}================================================${NC}"
echo ""

# ── 1. Обновление системы и установка Python ──
echo -e "${YELLOW}[1/5] Обновляю систему и устанавливаю Python...${NC}"
apt-get update -qq
apt-get install -y -qq python3 python3-pip python3-venv unzip curl

PYTHON=$(which python3)
echo -e "${GREEN}✅ Python: $($PYTHON --version)${NC}"

# ── 2. Создание папки и виртуального окружения ──
echo -e "${YELLOW}[2/5] Создаю виртуальное окружение...${NC}"
INSTALL_DIR="/opt/price_bot"
mkdir -p "$INSTALL_DIR"

# Копируем файлы из текущей папки (если запускаем из папки с ботом)
cp -r ./* "$INSTALL_DIR/" 2>/dev/null || true
cd "$INSTALL_DIR"

$PYTHON -m venv venv
source venv/bin/activate
echo -e "${GREEN}✅ Виртуальное окружение создано${NC}"

# ── 3. Установка зависимостей ──
echo -e "${YELLOW}[3/5] Устанавливаю библиотеки...${NC}"
pip install -q --upgrade pip
pip install -q -r requirements.txt
echo -e "${GREEN}✅ Библиотеки установлены${NC}"

# ── 4. Настройка .env ──
echo -e "${YELLOW}[4/5] Настройка токена...${NC}"
if [ ! -f "$INSTALL_DIR/.env" ]; then
    cp "$INSTALL_DIR/.env.example" "$INSTALL_DIR/.env"
fi

echo ""
echo -e "${CYAN}Введите токен вашего бота от @BotFather:${NC}"
read -r TOKEN

if [ -z "$TOKEN" ]; then
    echo -e "${RED}❌ Токен не введён! Отредактируйте /opt/price_bot/.env вручную.${NC}"
else
    sed -i "s/вставьте_токен_сюда/$TOKEN/" "$INSTALL_DIR/.env"
    echo -e "${GREEN}✅ Токен сохранён${NC}"
fi

# ── 5. Создание systemd-сервиса (автозапуск) ──
echo -e "${YELLOW}[5/5] Создаю сервис автозапуска...${NC}"

cat > /etc/systemd/system/price-bot.service << EOF
[Unit]
Description=Price Monitor Bot (WB + Ozon)
After=network.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
User=root
WorkingDirectory=/opt/price_bot
ExecStart=/opt/price_bot/venv/bin/python bot.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable price-bot
systemctl start price-bot

sleep 3

echo ""
echo -e "${CYAN}================================================${NC}"

STATUS=$(systemctl is-active price-bot)
if [ "$STATUS" = "active" ]; then
    echo -e "${GREEN}✅ Бот успешно запущен и добавлен в автозапуск!${NC}"
else
    echo -e "${RED}⚠️  Бот не запустился. Проверьте токен:${NC}"
    echo -e "   journalctl -u price-bot -n 20"
fi

echo ""
echo -e "${CYAN}Полезные команды:${NC}"
echo -e "  Статус бота:   ${YELLOW}systemctl status price-bot${NC}"
echo -e "  Логи бота:     ${YELLOW}journalctl -u price-bot -f${NC}"
echo -e "  Остановить:    ${YELLOW}systemctl stop price-bot${NC}"
echo -e "  Перезапустить: ${YELLOW}systemctl restart price-bot${NC}"
echo -e "  Изменить токен: ${YELLOW}nano /opt/price_bot/.env${NC}"
echo -e "${CYAN}================================================${NC}"
echo ""
