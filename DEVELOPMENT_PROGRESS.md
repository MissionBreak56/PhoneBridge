# Acompanhamento do desenvolvimento

Arquivo interno: tarefas, decisões e pendências.

## Concluído na 3.0.0
- Protocolo v3 (pareamento por QR, autenticação mútua HMAC-SHA256, AES-256-GCM com contador, heartbeat, expiração, limites, bloqueio).
- Engine do PC reescrita (sessões, um celular por modo, substituição ao reconectar, shutdown que acorda threads, medição RMS/pico/clipping, gravação WAV).
- Android: SecureChannel, JitterQueue, PairingStore (Keystore), serviço com fila por duração (sem available()), pareamento por QR v3, lista de PCs pareados, permissões corrigidas.
- Atualizador assinado (Ed25519) com SHA-256; VB-Cable com hash e Zip Slip; firewall por nome exato e rede privada opcional.
- CI: testes, ruff, pip-audit, APK release assinado, SHA256SUMS assinado, verificação antes de publicar.
- Documentação: README, PROTOCOL, SECURITY, CONTRIBUTING, CHANGELOG.

## Correção local do Opus para Windows — 10/12/2026
- Substituído o passo de compilação vcpkg (dependia de Visual Studio C++ Build Tools) por download controlado do pacote MSYS2 Opus 1.6.1-2 para x64.
- O pacote é verificado por SHA-256 antes da extração; a DLL libopus-0.dll e a licença BSD-3-Clause são incluídas no executável PyInstaller.
- O carregador procura a biblioteca no diretório do módulo ou no diretório temporário _MEIPASS do PyInstaller.
- Incluído --check-opus, um teste de inicialização que codifica e decodifica um quadro Opus dentro do EXE já empacotado.
- Validação local: 67 testes Python aprovados, sem testes ignorados; Opus mono e estéreo em ida e volta; self-test do EXE empacotado aprovado.
- Samsung Galaxy SDM439: fluxo de microfone e inicialização de reprodução Android a 48 kHz verificados com o novo servidor; áudio físico do alto-falante não foi medido acusticamente.

## Decisões
- **Sem TLS:** celular e PC não têm certificados e o Android só tem X25519 a partir da API 33 (o app suporta API 24). Optou-se por chave compartilhada de 256 bits trocada por QR + HKDF + AES-GCM (API 24+ sem bibliotecas extras). Custo: sem sigilo futuro.
- **Legado desligado por padrão** nos dois lados; ligar é sempre explícito.
- **Oboe não adotado:** exigiria código nativo (NDK/CMake) e não há medição que comprove ganho sobre AudioTrack em modo de baixa latência.
- **Compose/MVVM não migrados:** sem aparelho/emulador para validar a interface, a reescrita traria risco alto sem teste; ficou como trabalho futuro.
- **Opus em Java puro (Concentus)** para não depender de código nativo no Android.

## Pendências
- Migração da UI para Compose/Material 3, DataStore, histórico de conexões e favoritos.
- Gravação em FLAC/OGG/MP3; reamostragem para Opus em 44,1 kHz.
- Testes instrumentados no Android (serviço, QR, permissões) em emulador.
- Proteção do devices.json no Windows com DPAPI.
- Bluetooth e dispositivo de áudio virtual próprio (sem driver de kernel).

## Atualizador PC e Android — candidato 3.1.1 (10/12/2026)
- Corrigido o HTTP 415 do Windows separando os cabeçalhos da GitHub REST API JSON e os assets binários.
- Atualização Android integrada ao menu principal: consulta releases/latest, compara versões, baixa APK com progresso, valida hash, tamanho, pacote, versionCode e certificado oficial, e chama o instalador do Android via FileProvider.
- O Android continua a exigir a confirmação de instalação do sistema. Em Android 8+, a permissão de instalação por fonte desconhecida é pedida apenas quando falta.
- Foram adicionados testes de cabeçalhos ao atualizador Python e 3 testes unitários para o Android updater.
- Teste físico Samsung Android 12: consulta dentro do app completou sem 415 ou crash; a release pública no momento era v3.1.0, portanto não havia APK mais novo para instalar.
- Versão local preparada: 3.1.1, Android versionCode 9. A release v3.1.1 não foi publicada.
- Testes Android: 14 unit tests passaram; clean testDebugUnitTest assembleDebug assembleRelease concluído. APK release local ficou unsigned por não haver keystore privado no PC.
- Testes updater/sysutil: 17 passaram; testes Python sem teste de descoberta UDP (porta 5801 ocupada pelo servidor ativo): 68 passaram, 1 deselected. Ruff e pip-audit aprovados.
- EXE Windows 3.1.1 recompilado com Opus: 36.411.767 bytes; SHA-256 7470A8A585AC4BAC4BADE92C8B6779E9E942DAEB647B8FF939898098C45AB741. Autotestes --check-opus e --check-updater passaram; servidor reaberto na porta 5800.
- Samsung ficou em estado Parado e o PC permanece ouvindo na porta 5800. Nenhum push ou release foi feito.
