# Triagem API (FastAPI + SQLite)

Recebe o JSON do agente, grava no banco e serve consultas + stream ao vivo.

## Run (da raiz do repo)

```
source .venv/bin/activate
uvicorn api.app:app --port 8000                 # só localhost
uvicorn api.app:app --host 0.0.0.0 --port 8000  # LAN: agentes no live USB
```

Banco: `data/triagem.db` (WAL) por padrão; override com
`DATABASE_URL=sqlite:////tmp/x.db`. Docs interativos em `/docs`.

## Endpoints

- `POST /api/v1/machines` → 201 `{id, source, received_at}`. Valida
  `schema_version == 1` e `source: real|simulated` (422 senão).
- `GET /api/v1/machines?limit=50` → lista resumida (mais novas primeiro).
- `GET /api/v1/machines/{id}` → máquina + componentes + report original.
- `GET /api/v1/events` → SSE; cada ingestão emite
  `data: {"event": "machine.ingested", "id": N, ...}`.
- `GET /health`, `GET /` → checagem rápida.

## Fluxo demo (2 máquinas → dashboard)

No PC descartado (live USB, mesma rede do laptop):

```
sudo python3 collect.py --anonymize --send http://<IP-DO-LAPTOP>:8000/api/v1/machines
```

Cada POST aparece no banco e no SSE na hora.

## Tests

```
source .venv/bin/activate
python -m unittest api.test_api -v
```

## MVP notes

Sem autenticação (demo em LAN confiável), CORS aberto, SQLite de arquivo.
Endurecer antes de qualquer exposição: auth, CORS restrito, rate limit.
