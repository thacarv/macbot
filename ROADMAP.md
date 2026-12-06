# Roadmap — Robozinho Macintosh AIoT (ESP32-S3 + Ollama)

> **Objetivo do projeto:** Construir um robozinho de mesa dentro de uma case de Macintosh clássico. Toda a parte pesada de inteligência artificial (**Ollama**, reconhecimento de voz, síntese de voz e ferramentas/ações) roda no seu servidor local. O **ESP32-S3** funciona como o "rosto, ouvidos, boca e botões" do robô, conversando com o servidor em tempo real via **WebSocket**.

---

## 1. Arquitetura do Sistema (Como tudo conversa)

```text
+--------------------------------------------------+         Wi-Fi (WebSocket)         +---------------------------------------------+
|           ROBOZINHO (ESP32-S3 N16R8)             | <=================================> |            SERVIDOR LOCAL                   |
|                                                  |   - JSON: estados, menus, textos    |                                             |
|  [Tela IPS 1.47" ST7789]  <-- Rostinho e Menus   |   - Binário: áudio PCM em tempo real|  - Servidor WebSocket (ex.: Python FastAPI) |
|  [Encoder Rotativo + Btn] <-- Navegar e Falar    |                                     |  - STT (Voz -> Texto, ex.: Whisper)         |
|  [Microfone]              <-- Captura sua voz    |                                     |  - Ollama (Cérebro / LLM + Tools)           |
|  [Amplificador + Speaker] <-- Fala a resposta    |                                     |  - TTS (Texto -> Voz, ex.: Piper / Kokoro)  |
|  [Interruptor]            <-- Liga / Desliga     |                                     |                                             |
+--------------------------------------------------+                                     +---------------------------------------------+
```

### Por que essa divisão faz sentido?
O **ESP32-S3** é ótimo para controlar telas, ler botões e transmitir som pela rede, mas **não tem poder de processamento** para rodar modelos de linguagem (**Ollama**) ou conversão de voz neural localmente.
Deixar o ESP32-S3 focado apenas em **interface + áudio** e jogar **STT + LLM + Tools + TTS** para o servidor via **WebSocket** (uma conexão que fica aberta o tempo todo nos dois sentidos, como uma ligação telefônica) traz:
- Respostas rápidas em tempo real;
- Facilidade para adicionar novas *Tools* (ferramentas: consultar hora, clima, controlar casa, rodar scripts no servidor) sem precisar regravar o robô a cada mudança;
- Menos uso de memória no microcontrolador.

---

## 2. Glossário Rápido (Siglas e Termos Técnicos)

- **AIoT (*Artificial Intelligence of Things*):** Inteligência Artificial das Coisas — juntar um dispositivo físico com IA.
- **ESP32-S3:** Microcontrolador ("mini-computador em um chip") da Espressif com dois núcleos de processamento, Wi-Fi e Bluetooth.
- **N16R8:** Código de memória do módulo: **16 MB de Flash** (onde fica salvo o programa) + **8 MB de PSRAM** (*Pseudo-Static Random Access Memory*, memória RAM extra rápida para imagens e buffers de áudio).
- **OPI (*Octal Peripheral Interface*):** Modo de comunicação em 8 fios paralelos que o chip usa para acessar a PSRAM de 8 MB.
- **GPIO (*General Purpose Input/Output*):** Pinos de Entrada e Saída de Uso Geral — os terminais físicos onde ligamos botões, tela, som, etc.
- **SPI (*Serial Peripheral Interface*):** Protocolo de comunicação rápido usado pelo ESP32-S3 para mandar desenhos para a tela.
- **I2S (*Inter-IC Sound*):** Protocolo digital feito especificamente para áudio (microfones e amplificadores digitais), evitando chiado e interferência do Wi-Fi.
- **PWM (*Pulse-Width Modulation*):** Técnica de ligar e desligar um pino muito rápido para controlar intensidade (ex.: brilho da luz de fundo da tela).
- **WebSocket:** Protocolo de rede que mantém um túnel aberto em tempo real entre o robô e o servidor (diferente do HTTP comum, onde o cliente precisa ficar perguntando toda hora).
- **JSON (*JavaScript Object Notation*):** Formato de texto organizado (`{"estado": "THINKING"}`) usado para trocar comandos e informações entre robô e servidor.
- **PCM (*Pulse-Code Modulation*):** Formato de áudio digital "cru" (sem compressão, como o arquivo `.wav`). Ideal na rede local porque evita gastar processador do ESP32 comprimindo/descomprimindo som.
- **STT (*Speech-to-Text*):** Transformar a fala captada pelo microfone em texto escrito (ex.: *Whisper*).
- **LLM (*Large Language Model*):** O modelo de IA rodando no **Ollama** que entende o texto, decide se usa alguma ferramenta (*Tool*) e formula a resposta.
- **TTS (*Text-to-Speech*):** Transformar a resposta em texto da IA de volta em voz falada (ex.: *Piper*, *Kokoro*, *Edge TTS*).
- **PTT (*Push-to-Talk*):** Modo "aperte para falar" — usar o clique do botão para começar/terminar a escuta (muito mais confiável para começar do que detecção contínua de palavra de ativação).
- **Strapping Pins:** Pinos especiais que o chip lê no exato milissegundo em que é ligado para decidir como iniciar (*boot*). Ligar componentes errados neles pode impedir a placa de ligar.

---

## 3. Inventário de Hardware & Cuidados Antes de Soldar

### Peças que você já tem:
- [x] **Placa:** **ESP32-S3-LCD-1.47B** (N16R8: ESP32-S3R8 com 16 MB Flash + 8 MB PSRAM, Tela IPS LCD 1,47" 172×320 ST7789 com backlight no `GPIO 46`, carregador LiPo integrado nos pinos `BAT`/`G`, LED RGB, slot microSD e sensor de movimento 6 eixos **QMI8658** no `GPIO 47/48`) — *ainda sem pinos soldados ("not welded")*
- [x] **Controle:** Encoder rotativo **EC11** (5 pinos, eixo 10mm, com botão *push-button* integrado, componente puro sem plaquinha adaptadora)
- [x] **Entrada de áudio:** Microfone digital **INMP441** (protocolo **I2S**)
- [x] **Saída de áudio:** Amplificador digital **MAX98357** (protocolo **I2S**, Classe D, sem pinos soldados) + Speaker **3020 (8 Ω, 2W)** com caixa acústica
- [x] **Interruptor:** Mini chave deslizante **SS12D00** (3 pinos, 1P2T, 2 posições Liga/Desliga)
- [x] **Energia:** Bateria **LiPo 3,7V 1000mAh** *(ligada no pino `BAT`/`G` da placa — que já possui circuito de carga integrado!)*

### Regra de Ouro antes de encostar o ferro de solda:
Na placa **ESP32-S3-LCD-1.47B**, vários pinos **NÃO podem ser usados** porque já têm dono interno:
- **GPIO 26 a 37:** Ocupados internamente pela Flash de 16 MB e PSRAM OPI de 8 MB (usar trava o chip).
- **GPIO 39, 40, 41, 42, 45, 46:** Ocupados pelo display ST7789 (sendo **46 = Backlight**).
- **GPIO 47 e 48:** Ocupados pelo sensor de movimento **QMI8658** (`SDA = 48`, `SCL = 47`).
- **GPIO 14 a 18 e 21:** Ocupados pelo leitor de cartão **microSD**.
- **GPIO 38:** LED RGB embutido na placa.
- **GPIO 19 e 20:** Ocupados pelo USB nativo (`COM4`) — se mexer, perde a conexão com o PC.
- **GPIO 0 e 3:** *Strapping pins* (`GPIO 0` também é o botão físico `BOOT` — melhor evitar para não atrapalhar o boot).

> **Resultado do Scan I2C (`pin_probe.ino`):** Confirmado no hardware real que o sensor **QMI8658 (`0x6B`)** está em `SDA = GPIO 48` e `SCL = GPIO 47`, deixando os **9 GPIOs (`2, 4, 5, 6, 7, 8, 9, 10, 11`)** 100% livres e sem conflito!

### Tabela Oficial de Ligações (ESP32-S3-LCD-1.47B)

| Peça | Pino na Peça | Pino na Placa ESP32-S3 | Observação Física |
| :--- | :--- | :--- | :--- |
| **Microfone `INMP441`** | `SCK` (Clock) | **`GPIO 4`** | Fileira de cima |
| **Microfone `INMP441`** | `WS` (Word Select) | **`GPIO 5`** | Fileira de cima |
| **Microfone `INMP441`** | `SD` (Data Out) | **`GPIO 6`** | Fileira de cima |
| **Microfone `INMP441`** | `VDD` | **`3V3`** | **Estritamente 3,3V** (nunca 5V!) |
| **Microfone `INMP441`** | `GND` e `L/R` | **`G`** (GND) | Ligar `L/R` no `G` fixa o canal Esquerdo |
| **Amplificador `MAX98357`** | `BCLK` (Bit Clock) | **`GPIO 7`** | Fileira de baixo |
| **Amplificador `MAX98357`** | `LRC` (LR Clock) | **`GPIO 8`** | Fileira de baixo |
| **Amplificador `MAX98357`** | `DIN` (Data In) | **`GPIO 9`** | Fileira de baixo |
| **Amplificador `MAX98357`** | `VIN` | **`VBUS`** (bancada) / **`BAT`** (com bateria) | Aceita `2,5V–5,5V` (não ligar no `3V3`!) |
| **Amplificador `MAX98357`** | `GND` | **`G`** (GND) | Fileira de baixo (`GAIN` e `SD` ficam soltos) |
| **Speaker `3020 8Ω 2W`** | `+` e `-` | Saída `+` / `-` do `MAX98357` | Liga direto nos terminais de saída do amp |
| **Encoder `EC11`** | Pino `A` (ponta do trio) | **`GPIO 10`** | Fileira de baixo (giro) |
| **Encoder `EC11`** | Pino `B` (outra ponta do trio) | **`GPIO 11`** | Fileira de baixo (giro) |
| **Encoder `EC11`** | Pino `C` (meio do trio) | **`G`** (GND) | Comum do giro |
| **Encoder `EC11`** | `SW1` (lado de 2 pinos) | **`GPIO 2`** | Fileira de cima (botão de clique) |
| **Encoder `EC11`** | `SW2` (outro pino do par) | **`G`** (GND) | Comum do botão (sem polaridade) |
| **Bateria `LiPo 3,7V` + `SS12D00`** | Fio `+` via interruptor / Fio `-` | **`BAT`** / **`G`** | Interruptor corta o fio vermelho `+` até `BAT` |

---

## 4. Fases do Projeto

### Fase 0 — Fundação & "Hello Display" (Ambiente + Validação da Placa)
- [x] Instalar `arduino-cli` e configurar `C:\Arduino` como sketchbook (`directories.user`)
- [x] Verificar cores (`esp32:esp32` 4.0.0) e porta USB (`COM4`)
- [x] Mapear o FQBN exato para N16R8 (`FlashSize=16M,PSRAM=opi,PartitionScheme=app3M_fat9M_16MB,CDCOnBoot=cdc`)
- [x] Criar um sketch mínimo (`hello_display`) com `sketch.yaml` para:
  - Testar compilação e upload pelo `arduino-cli`;
  - Verificar no Monitor Serial se os 16 MB de Flash e 8 MB de PSRAM aparecem;
  - Validar qual pino acende a luz de fundo (*backlight*) da tela na sua placa (`GPIO 46`);
  - Desenhar texto e formas básicas na tela explicando cada linha de código.

### Fase 1 — Auditoria de Peças, Mapa de Pinos & Bancada
- [x] Identificar o modelo exato do **microfone** (`INMP441` digital I2S).
- [x] Identificar o modelo exato do **amplificador** (`MAX98357` digital I2S) e impedância/potência do **speaker** (`3020 8Ω 2W`).
- [x] Confirmar o pinout completo da placa (`ESP32-S3-LCD-1.47B`) e validar via `pin_probe` que `QMI8658` está em `48/47`, liberando `GPIO 2, 4, 5, 6, 7, 8, 9, 10, 11`.
- [ ] Soldar barras de pinos na placa / `MAX98357` / `INMP441` e montar em protoboard/jumpers para testes na bancada.

### Fase 2 — Interface no Display + Encoder (Rosto e Menus locais)
- [x] Implementar os rostos/expressões do robozinho na tela (`IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `HAPPY`, `ERROR`, + *awawa* hyrax) em `macbot_face` usando `Arduino_Canvas` (buffer na PSRAM para zero piscadas na tela).
- [x] Conectar o **Encoder Rotativo** (`EC11`) com leitura via interrupção (`IRAM_ATTR` + tabela de quadratura) + *debounce* do botão e validar na bancada.
- [x] Criar um sistema simples de **Menu na Tela**:
  - Tela principal: Rostinho animado do robô (girar troca expressão, clique abre menu);
  - Menu interativo + tela de diagnóstico ao vivo do encoder + controle de brilho PWM (`LCD_BL`);
  - *(Na Fase 4/5: adicionar submenu de Wi-Fi/IP do servidor e disparar Push-to-Talk pelo botão.)*

### Fase 3 — Áudio Local no ESP32-S3 (Ouvir e Falar sem Rede)
- [x] Configurar o barramento de áudio (**I2S** via `ESP_I2S` `I2S_NUM_1`) para o **Microfone (`INMP441`)**:
  - Validado na bancada com leitura em 16 kHz / 32-bit Mono (`SLOT_LEFT`), remoção de *DC offset* e barra visual de volume (VU Meter) na tela.
- [x] Configurar a saída (**I2S** via `ESP_I2S` `I2S_NUM_0`) para o **Amplificador (`MAX98357A`) + Speaker (`8Ω 2W`)**:
  - Validado na bancada tocando a vinheta estilo Macintosh sem distorção nem reinicialização pela USB.

### Fase 4 — Servidor Local (WebSocket + STT + Ollama + TTS + Tools)
- [x] Criar o servidor em `C:\Arduino\macbot_server\` (**Python + FastAPI/WebSockets**) pronto para rodar no Windows ou no `thiagoserver` (Linux).
- [x] Definir e validar localmente o **Contrato de Mensagens WebSocket** (`/ws`):
  - Mensagens JSON de controle (`state`, `reply`, `transcript`, `tts_start`, `tts_end`, `feynman_pill`, `set_mode`, `set_language`, `set_voice`, `audio_end`, `error`);
  - Mensagens binárias de áudio (PCM 16 kHz 16-bit mono ida e volta).
- [x] Integrar e testar de ponta a ponta o pipeline no servidor:
  1. **STT (`stt.py`):** `faster-whisper` (`small` CPU `int8`) para não competir com a VRAM da RTX 2060;
  2. **Ollama (`brain.py` + `modes.py` + `tools.py`):** `qwen2.5:7b` com 4 modos dinâmicos (`geral`, `tech`, `idiomas`, `feynman`) e *Tools* nativas;
  3. **Banco Isolado + RAG (`db.py` + `rag.py`):** `SQLite` modo `WAL` (`macbot.db`) com `Contextual Header Chunking` usando `nomic-embed-text`;
  4. **Pesquisador Infinito Feynman (`feynman.py`):** 2 estágios (dossiê técnico + fala 1,5–4 min), exportação `.md`, descoberta infinita via categorias da Wikipedia + *Toca do Coelho* + brainstorm, com escopo configurável (`focus_areas` / `any_topic`);
  5. **Estúdio de Voz & Moduladores (`tts.py`):** 4 vozes offline Piper + 3 vozes online Edge-TTS + moduladores DSP em tempo real (`Pitch`, `Cadência`, `Ring Mod`, `Bitcrush`, `Micro-Eco`, `Bandpass`) salvos no `SQLite`.
- [x] Subir o `macbot_server` no Linux (`thiagoserver` `192.168.0.62:8765`) rodando 24h como serviço `systemd` (`macbot.service`).

### Fase 5 — Integração Ponta a Ponta & Case de Macintosh
- [x] Conectar o ESP32-S3 ao servidor via Wi-Fi + WebSocket (`secrets.h` apontando para `192.168.0.62:8765`) com reconexão automática.
- [x] Implementar **Hold-to-Talk** estilo Siri (Encoder `GPIO 2` e `BOOT` `GPIO 0`), Ring Buffer `3 MB` na PSRAM + reprodução no Core 0 e boca sincronizada ao áudio real + `IDLE` vivo.
- [ ] Testar conversa completa por voz (segurar botão -> falar no `INMP441` -> ouvir resposta no `MAX98357A`) e menus do encoder na bancada.
- [ ] Soldar fios definitivos, refazer junção `BAT+` / interruptor `SS12D00` e fechar tudo dentro da **case de Macintosh** (ventilação passiva).

---

## 5. Próximo Passo Imediato
1. **Validar a primeira conversa por voz no ESP32-S3** conectado direto ao `thiagoserver` (`192.168.0.62:8765`).
2. **Montagem Física Final:** soldas definitivas na placa ESP32-S3 + bateria LiPo / interruptor `SS12D00` + encaixe na case de Macintosh.
3. **Futuro Hub da Casa:** adicionar tabelas e *Tools* para o display da cozinha (`pantry_items`, `shopping_list`, `recipes`) no mesmo `macbot.db`.
