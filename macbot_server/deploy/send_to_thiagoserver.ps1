param(
    [string]$LinuxUser = "thiagoac",
    [string]$ServerHost = "192.168.0.62",
    [string]$RemoteDir = "~/macbot_server",
    [switch]$IncludeDatabase
)

$ErrorActionPreference = "Stop"
$SourceDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$StageZip  = Join-Path $env:TEMP "macbot_server_deploy.tar.gz"

Write-Host "=== [1/3] Empacotando macbot_server (preservando banco de producao no Linux) ===" -ForegroundColor Cyan
if (Test-Path $StageZip) { Remove-Item $StageZip -Force }

$excludes = @(
    "--exclude=.venv",
    "--exclude=__pycache__",
    "--exclude=voices/voices-v1.0.bin",
    "--exclude=data/teste_voz_*.wav"
)
if (-not $IncludeDatabase) {
    $excludes += "--exclude=data/macbot.db"
    $excludes += "--exclude=data/macbot.db-wal"
    $excludes += "--exclude=data/macbot.db-shm"
    $excludes += "--exclude=data/studies"
}

& tar -czf $StageZip @excludes -C $SourceDir .

Write-Host "Pacote criado: $StageZip"

Write-Host "=== [2/3] Enviando pacote para ${LinuxUser}@${ServerHost}:${RemoteDir} ===" -ForegroundColor Cyan
ssh "${LinuxUser}@${ServerHost}" "mkdir -p ${RemoteDir}"
scp $StageZip "${LinuxUser}@${ServerHost}:/tmp/macbot_server_deploy.tar.gz"

Write-Host "=== [3/3] Extraindo e instalando servico systemd no thiagoserver ===" -ForegroundColor Cyan
ssh -t "${LinuxUser}@${ServerHost}" "tar -xzf /tmp/macbot_server_deploy.tar.gz -C ${RemoteDir} && rm -f /tmp/macbot_server_deploy.tar.gz && chmod +x ${RemoteDir}/deploy/setup_linux.sh && bash ${RemoteDir}/deploy/setup_linux.sh"

Remove-Item $StageZip -Force -ErrorAction SilentlyContinue
Write-Host "=== Migracao concluida! Teste no navegador: http://${ServerHost}:8765 ===" -ForegroundColor Green
