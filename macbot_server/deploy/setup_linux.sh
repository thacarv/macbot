#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${USER:-$(whoami)}"

echo "=== [1/4] Preparando MacBot Server em: ${APP_DIR} (usuario: ${RUN_USER}) ==="
cd "${APP_DIR}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERRO: python3 nao encontrado. Instale com: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
  exit 1
fi

echo "=== [2/4] Criando ambiente virtual Linux (.venv) e instalando dependencias ==="
if [ ! -x ".venv/bin/pip" ]; then
  rm -rf .venv
  if ! python3 -m venv .venv; then
    echo "Instalando python3-venv..."
    sudo apt-get update && sudo apt-get install -y python3-venv python3-pip
    rm -rf .venv
    python3 -m venv .venv
  fi
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "=== [3/4] Configurando servico systemd (macbot.service) ==="
SERVICE_TMP="/tmp/macbot.service"
sed \
  -e "s|__MACBOT_USER__|${RUN_USER}|g" \
  -e "s|__MACBOT_DIR__|${APP_DIR}|g" \
  "${APP_DIR}/deploy/macbot.service" > "${SERVICE_TMP}"

sudo cp "${SERVICE_TMP}" /etc/systemd/system/macbot.service
sudo systemctl daemon-reload
sudo systemctl enable macbot.service
sudo systemctl restart macbot.service

echo "=== [4/4] Aguardando servidor subir e testando /api/health ==="
sleep 4
curl -fsS http://127.0.0.1:8765/api/health && echo ""
echo "=== PRONTO! MacBot Hub rodando 24h em http://192.168.0.62:8765 ==="
echo "Logs ao vivo: sudo journalctl -u macbot.service -f"
