# MacBot Server (Ollama + Faster-Whisper + Piper TTS BMO + Feynman)

## Rodando neste PC Windows (para testes)
```powershell
D:\Documentos\Projetos\macbot\macbot_server\.venv\Scripts\python.exe D:\Documentos\Projetos\macbot\macbot_server\server.py
```
Depois abra no navegador: `http://127.0.0.1:8765`

## Levando para o servidor Linux (`thiagoserver` - `192.168.0.62`)
1. Copie esta pasta `macbot_server` para o Linux (sem copiar `.venv` e `data/`):
   ```bash
   scp -r D:\Documentos\Projetos\macbot\macbot_server usuario@192.168.0.62:~/macbot_server
   ```
2. No Linux, crie o ambiente virtual e instale as dependências:
   ```bash
   cd ~/macbot_server
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   OLLAMA_URL=http://127.0.0.1:11434 python server.py
   ```
