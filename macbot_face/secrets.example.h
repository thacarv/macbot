#pragma once

// ============================================================================
// CREDENCIAIS WI-FI E SERVIDOR DO MACBOT (MODELO)
// Copie para secrets.h e preencha os dados da sua rede Wi-Fi 2.4 GHz.
// ============================================================================

#define WIFI_SSID   "NOME_DO_SEU_WIFI_2_4GHZ"
#define WIFI_PASS   "SENHA_DO_SEU_WIFI"

// IP do servidor rodando macbot_server/server.py:
// - PC Windows atual na sua rede: "192.168.0.111"
// - Quando migrar para o thiagoserver (Linux): "192.168.0.62"
#define SERVER_HOST "192.168.0.111"
#define SERVER_PORT 8765
#define SERVER_PATH "/ws"
