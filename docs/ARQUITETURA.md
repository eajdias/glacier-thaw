# Arquitetura

```
s3://<origem>/<prefixo>/  --restore-->  cópia temporária legível
        |
        +--status gate--> copy STANDARD --> s3://<destino>/<prefixo>/ --> verify --> handoff
```

O objetivo do pipeline é produzir no destino uma cópia `STANDARD` completa e
conferida, pronta para o cliente baixar. O restore em si é só o desbloqueio
temporário da origem.

## Stack

| Camada | Tecnologia |
| --- | --- |
| Linguagem | Python 3.11+ via `uv` |
| AWS | boto3 (S3: list/head/restore/copy/download) |
| CLI | argparse da stdlib |
| UI | servidor HTTP local + HTML/CSS/JS em `ui/index.html` |
| Exe | PyInstaller onefile |
| Logs | JSONL auditável |
| Testes | pytest mockado |
| Lint | ruff, zero warnings |

## Módulos

```
src/s3_glacier_restore/
├── cli.py          argparse + comandos (perms/plan/restore/status/copy/verify/parity/download)
├── auto.py         orquestração: checkpoint, wait, gate, copy, verify, handoff, split, batch
├── config.py       RestoreConfig (sem segredos): buckets, prefixos, tier, dias, max-list
├── aws_factory.py  sessão boto3 por perfil, retries, identidade STS
├── s3ops.py        operações S3 puras: listagem em páginas, censo, status, cópia
├── audit.py        AuditLogger: JSONL + console, run_id, sem segredos
├── report.py       relatório .md por run
├── parity.py       comparação origem x destino (chaves, tamanhos, idades)
├── prefixes.py     listagem de pastas para o painel cliente
├── locations.py    parsing de s3://bucket/prefixo e inferência de etiqueta
├── credentials.py  parser do bloco de credenciais do painel cliente
└── ui/             entry, server, runner, child, auth, picker, resources, index.html
```

A UI é um servidor HTTP local (loopback) + uma única página HTML embutida no
exe (`ui/index.html`). O painel cliente executa o download como processo filho
(`__child download`), com as credenciais apenas no `env` desse processo.

## Censo em streaming

`iter_object_pages` pagina `ListObjectsV2` manualmente e entrega **uma página
por vez** (até 1000 chaves). `Census` guarda somente contadores
(`scanned`, `bytes_total`, `by_class`, `archived`) e sinais
(`ok`, `truncated`, erro) — nunca a lista de chaves.

Quem consome:

- `plan`/`verify` → só contadores;
- `status` → HEAD dos arquivados de cada página e agrega contagens;
- `restore`/`copy` → primeiro uma **passada-sonda** (contadores) para manter o
  contrato "bloqueia antes de mutar"; depois uma passada de mutação página a
  página com o pool de workers;
- `download` → escopos disjuntos processados página a página; com teto, uma
  sonda bloqueia antes de baixar um subconjunto (`0` = sem teto).

Assim a memória fica O(página + workers), independente de o prefixo ter milhares
ou milhões de objetos.

## Split do `auto`

`auto` é uma máquina de fases por alvo:

```
restore -> wait -> copy -> verify -> handoff
```

Antes de rodar, `run_split` decide o escopo:

1. **Sonda** o prefixo até `--split-max-objects` (250k). Se couber, é um alvo só.
2. Se passar, descobre os subprefixos imediatos (`Delimiter="/"`).
3. Objetos soltos na raiz do prefixo viram um alvo próprio com os subprefixos
   excluídos (`--exclude-prefix`), para não sumirem na divisão.
4. Cada subprefixo é sondado de novo, recursivamente, até caber (ou até
   `--split-depth`).
5. Folha que não pode ser dividida roda em streaming sem teto (`--max-list 0`).
6. Cada folha roda `run_auto` com estado, log e handoff próprios; até
   `--max-parallel` folhas ao mesmo tempo.

Etiquetas das folhas são determinísticas (`<base>-<caminho-sanitizado>`, com
hash em caso de colisão ou estouro de 128 caracteres), o que torna a retomada
idempotente: rodar de novo pula folhas concluídas e continua as pendentes.

O índice agregado fica em `handoff/<base>-index.txt`; ao final sem falhas, é
gravado `state/<base>.done`.

## Conceitos S3 que o código respeita

- **Restore não muda `StorageClass`.** O objeto continua `DEEP_ARCHIVE`; só o
  header `Restore` vira `ongoing-request="false"`. Por isso o gate de `status`
  antes do `copy` é obrigatório.
- **Classes arquivadas:** `DEEP_ARCHIVE` e `GLACIER`. `GLACIER_IR` é acesso
  instantâneo e não precisa de restore.
- **Marcadores de pasta** (0 byte, sem `StorageClass`) são `FOLDER_MARKER`:
  fora do censo de classes e pulados no restore/copy.
- **HEAD em Deep Archive retorna 200** mesmo quando o objeto não é legível; só
  o GET valida de fato.
- **Censo truncado nunca aprova** restore/copy/verify/parity/download.

## Artefatos

### `logs/<run_id>.jsonl`

Uma linha JSON por evento:

```json
{"ts":"2026-11-24T15:00:00.123Z","level":"INFO","run_id":"...","serial":"...","profile":"verificar","account":"<ACCOUNT_ID>","actor":"arn:aws:iam::...:user/...","step":"copy","action":"s3:CopyObject","resource":"s3://bucket/key","result":"ok","error_code":null,"error_msg":null,"duration_ms":123,"extra":{"storage_class":"STANDARD"}}
```

| Campo | Regra |
| --- | --- |
| `ts` | ISO-8601 UTC com milissegundos |
| `level` | `INFO` ok/skip, `WARN` recuperável, `ERROR` falha |
| `result` | `ok` \| `fail` \| `skip` \| `blocked` \| `dry_run` |
| `error_code` | código AWS (`AccessDenied`, `InvalidObjectState`...) ou `null` |
| `resource` | `s3://bucket/key` ou `serial:<SERIAL>`/ARN/perfil em eventos de run |
| segredos | proibidos: nenhuma access key, secret, token ou senha |

### `reports/<serial>-<run_id>.md`

Resumo humano com o mesmo conteúdo da trilha, pronto para encaminhar.

### `state/`

- `<label>-<profile>.json` — checkpoint do `auto`: `phase`, `status`
  (`running`/`done`/`failed`), `attempts`, `run_ids`, `last_status`, `error`,
  `handoff_file`.
- `<label>.done` — marcador para observadores externos.

### `handoff/`

- `<label>-download.txt` — comando de download pronto (com `--max-list`).
- `<label>-index.txt` — índice do split (status por subprefixo).

## Fluxo de dados do painel cliente

1. `credentials.py` valida o bloco colado e extrai as chaves.
2. `prefixes.py` lista as pastas do destino via `ListObjectsV2` com delimitador.
3. A UI faz HEAD amostral e calcula o espaço necessário.
4. `__child download` roda como processo filho com as credenciais no `env`;
   o bloco é limpo da tela e nunca vai para log.

## UI local

- Porta em `%LOCALAPPDATA%\s3-glacier-restore\ui.port` (faixa 8765–8775 ou
  efêmera se o Windows reservar a faixa).
- Rotas administrativas exigem `X-Admin-Token` obtido em `/api/admin/unlock`.
- Se uma instância saudável já existe, o exe reutiliza em vez de subir outra.
- Falha total de bind grava `ui-error.log` e mostra um aviso (o exe é windowed,
  sem console).
