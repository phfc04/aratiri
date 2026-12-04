# DECISIONS.md

Registro de decisões e suposições (hackathon — velocidade > completude).

## 2026-10-17 — scaffold inicial

- Workspace estava vazio (sem site/banco local); site real será subido depois em `/site`. Decisão: seguir com banco SQLite novo em `/data/triagem.db`; integrar ao site quando ele chegar. (assunção)
- Banco SQLite pequeno (poucos MB) fica versionado em `/data`, sem segredos. (do briefing)
- Preços em `data/prices.csv`, editável, com `price_source` + `collected_at`; arquivo vazio → UI mostra "sem preço", nunca número inventado. (do briefing)
- Todo registro de máquina tem `source: "real" | "simulated"`, com marca visível no dashboard. (do briefing)
- Agente somente leitura; único teste ativo `smartctl -t short` atrás de `--active-tests`; `--anonymize` (hash de série/hostname) e `--mock` (fixtures de saídas reais). (do briefing)
- Fora do escopo: wipe de dados, IPMI/Redfish, CO₂. (do briefing)
- Conta GitHub de estudante isolada no WSL (`gh` + identidade git só neste repo); nada global para não misturar com a conta do trabalho no Windows. (decisão)

## 2026-10-17 — etapa 2 (agente coletor)

- Agente em arquivo único (`agent/collect.py`), só stdlib, sem `pip` — copia 1 arquivo pro live USB. (decisão)
- JSON montado por allowlist; nada de blob cru. MACs, UUIDs/labels de filesystem e mountpoints nem são coletados; `--anonymize` faz SHA-256 de hostname + séries (disco/placa-mãe). (requisito)
- `lshw` sempre com `-sanitize` (+`-notime`), com retry automático sem as flags se a versão não suportar; JSON registra `sanitized_lshw`. (requisito)
- Exit code do smartctl é bitmask (smartctl(8)): stdout é parseado mesmo com rc≠0; `exit_status` + `exit_meanings` guardados por disco. (requisito)
- Discos = `lsblk` ∪ `smartctl --scan -j`; `-d` do scan é repassado (NVMe/SAS/USB) com 1 retry sem `-d`. Flags SMART explícitas (`-H -i -A -l error -l selftest`), sem depender do que `-a` inclui. (requisito)
- Boot media via fonte do `/` em `/proc/self/mountinfo` + flag `--boot-device` de override; método registrado em `boot_media_detection`. (requisito)
- Timeout por subprocesso: 15 s (30 s smartctl); timeout vira erro no JSON, nunca hang. (requisito)
- Saúde normalizada por disco (tipo/capacidade/horas/realocados/pendentes/passed; NVMe: % uso + erros de mídia) + último self-test lido (só leitura). `--active-tests` só inicia `-t short` em background e avisa, sem esperar. (requisito)
- RAM por módulo via `dmidecode -t memory` (tipo/velocidade/ECC por heurística largura total > dados, sinalizada); fallback de total via lshw. (requisito)
- `--mock` replays capturas literais + `meta.json` (formato nosso); `source: "simulated"`. Fixture `wsl-partial` redigida (sem séries/hostname). Nenhuma fixture fabricada: SMART real pendente de captura em HW. (requisito)
- Não usamos `smartctl -q noserial`: hash em código é independente de versão, e o stdout cru nunca sai da máquina. (decisão)
- Leituras extras fora da lista do briefing: `/proc/cpuinfo` (cores/threads) e `/proc/self/mountinfo` (boot) — metadados só-leitura, sem root, sem conteúdo de arquivos. (assunção)
- Forma do `nvme_self_test_log.table` ainda não validada em HW real: parseado em best-effort com `note` no JSON até chegar captura NVMe. (risco registrado)
- `data/prices.csv` só com header; nenhum preço inventado. (requisito)

## 2026-10-17 — etapa 3 (API + SQLite + envio)

- API FastAPI + SQLite (WAL, 1 conexão por request): tabelas `machines` + `components`; coluna `manual_time_s` anulável já criada pra etapa 6. (decisão)
- Stream = SSE via `StreamingResponse` (zero deps extras, não WebSocket); broadcast thread-safe via `call_soon_threadsafe`; heartbeat 15 s. (decisão)
- Ingestão valida `schema_version == 1` + `source` (422 senão); cada POST = nova linha, sem dedup no MVP. (decisão)
- Sem auth + CORS aberto = demo em LAN confiável; endurecer (auth, CORS, rate limit) antes de qualquer exposição. (risco registrado)
- Agente ganhou `--send URL` (urllib stdlib, exit 3 se coleta OK mas POST falha). Achado real: `http_proxy` de firma engolia o POST pro IP local — bypass com `ProxyHandler({})`. (decisão)
- Probes SMART agora em paralelo (threads, ordem preservada): pior caso ~1 timeout em vez de 1 por disco; `lsblk` com probe único. (decisão)
- Deps observadas: fastapi 0.143.3, uvicorn 0.54.0, httpx 0.28.1 (só testes); env em `.venv` no projeto. (fato)
- Testes mantidos: `api/test_api.py` (TestClient, banco em tmp) + `--send` no `agent/test_collect.py`; e2e ao vivo (uvicorn+SSE de verdade) roda em `/tmp`, não commitado. (decisão)

## 2026-10-17 — etapa 4 (motor de veredito)

- Engine = mini-DSL em YAML: first-match por alvo, ops (comparações, exists/missing, contains, bit_set p/ exit smartctl), `$thresholds`, reasons com `{placeholders}` (dados, depois thresholds). Cada veredito cita regra+motivo; `caveats[]` explicita ressalvas (ex.: RAM sem memtest). (decisão)
- Destinos peça: reusar/revender/reciclar/testar; máquina: reusar_inteira/desmontar/pendente. Boot media excluído e listado em `excluded_boot_media`. CPU/placa: boot = funcional (smoke test honesto). (decisão)
- R$: `prices.csv` (component,match,min,max,unit,source,data,note); match = AND de substrings, primeira linha vence; unit `gb`×tamanho. Sem match → "sem preço". Tudo `estimate:true`. Ainda zerado (DDR4 do amigo pendente de OK). (decisão)
- kg: `data/mass.csv` com 7 linhas TODAS com fonte (HDD 3.5 0.57, HDD 2.5 0.09, SSD 2.5 0.045, M.2 0.008, NVMe→M.2 suposto, SSD→2.5 suposto, DIMM 0.025); sem genérico p/ HDD (3.5 vs 2.5 ambíguo = lacuna honesta). `diverted_kg` soma tudo diagnosticado, inclusive reciclar. (decisão)
- Agente captura `form_factor` do smartctl (ditado p/ massa). API julga no ingest (falha do engine nunca quebra ingest), guarda `passports`, serve no detalhe e manda `fate` no 201 + SSE. (decisão)

## 2026-10-17 — scan no Windows, sem pendrive (`site/triagem.py`)

- Pedido do usuário: rodar no PC de um amigo pelo PowerShell, sem pendrive, com o painel FINAL. Conflita com o MUSE (MVP = Linux live USB; `/site` "manter como está"): o pedido pontual vence, conflito avisado. O caminho Linux segue igual. (decisão)
- Leitura no Windows = uma chamada ao PowerShell (CIM/WMI, somente leitura): Win32_ComputerSystem/BIOS/Processor/PhysicalMemory/BaseBoard/VideoController, Get-PhysicalDisk (HealthStatus) + Get-StorageReliabilityCounter (horas, desgaste, temperatura, erros; só como administrador), bateria em root\wmi. Sem smartctl no Windows. (decisão)
- Saúde do disco no Windows é mais fraca que o SMART completo: HealthStatus é o "falha prevista" do Windows; erros não corrigidos > 0 viram "atenção" (semântica varia por driver, por isso não "falha"). O passaporte leva um aviso dizendo isso. (risco registrado)
- `sanitizar` recusa rodar no Windows (o disco do sistema está em uso). (requisito)
- `scan --painel` sobe o painel na própria máquina (serve `HTML - Sankathon FINAL.html`) e abre o navegador; o painel lê a mesma pasta em que o scan grava. Porta ocupada → tenta as 10 seguintes; no Windows sem SO_REUSEADDR (com ele, dois servidores abriam a mesma porta). Gravação do passaporte tenta de novo se o painel estiver lendo o arquivo (PermissionError no Windows). (decisão)
- Cronometragem: o terminal mostra barra + relógio por etapa e o passaporte ganha `duracao_scan_s`. Medido neste notebook (Dell Inspiron 15 3520, sem admin): 33,4 s, ~11 s de leitura pelo PowerShell e ~14 s de teste de CPU. (fato)
- `site/dados/` no .gitignore: passaportes têm números de série de máquinas reais. (requisito)
