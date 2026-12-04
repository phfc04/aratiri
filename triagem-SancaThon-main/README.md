# Triagem

Agente de diagnóstico para valorização de resíduos de TI: roda numa máquina descartada (Linux live USB), lê o hardware, avalia a saúde de cada componente e emite um passaporte da máquina (reusar / revender / reciclar) com estimativa de valor (R$) e massa desviada (kg).

> SancaThon 2026 — EESC-USP. MVP demonstrável; decisões em `docs/DECISIONS.md`.

## Estrutura

- `/agent` — coletor Python (somente leitura)
- `/engine` — regras de veredito (YAML)
- `/api` — API FastAPI (ingestão + consulta + stream)
- `/site` — site existente (sobe depois)
- `/data` — banco e dados do projeto
- `/docs` — BMC, pitch, decisões

## Como rodar

(será preenchido ao longo do MVP; meta: agente → API → dashboard em < 2 min)
