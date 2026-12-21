# Referência de comandos

A CLI é `s3-glacier-restore` (console script) ou
`python -m s3_glacier_restore`. Todos os comandos rodam com `uv run` no
repositório.

```bash
uv run python -m s3_glacier_restore --help
uv run python -m s3_glacier_restore <comando> --help
```

## Opções comuns

Praticamente todos os comandos aceitam:

| Flag | Default | Observação |
| --- | --- | --- |
| `--serial` / `--label` | inferida do prefixo | obrigatória só quando o prefixo é vazio |
| `--src`, `--dst` | — | `s3://bucket/prefixo/` (os dois juntos) |
| `--src-bucket`, `--dst-bucket` | env `S3_RESTORE_SRC_BUCKET`/`S3_RESTORE_DST_BUCKET` | sem bucket default embutido |
| `--profile` | `default` | perfil de `~/.aws/credentials` |
| `--region` | `sa-east-1` | região do cliente S3 |
| `--max-list` | `20000` (isolados) / `700000` (`auto`,`batch`) | `0` = sem teto (streaming) |
| `--log-dir` | `logs` | trilha JSONL |
| `--report-dir` | `reports` | relatório Markdown |

`--src`/`--dst` têm precedência sobre `--serial` e overridam `--src-bucket`/`--dst-bucket`.
Não existe bucket de cliente embutido no código.

## Comandos

| Comando | O que faz | Flags específicas |
| --- | --- | --- |
| `perms` | Matriz real de permissões da credencial (leitura + probes) | — |
| `plan` | Preflight read-only: censo e bloqueios antes de copiar | — |
| `restore` | Solicita o restore dos objetos arquivados | `--tier Standard\|Bulk` (Standard), `--days` (7), `--workers` (8), `--dry-run`, `--exclude-prefix` |
| `status` | Progresso dos restores (HEAD em cada arquivado) | `--workers` (8), `--exclude-prefix` |
| `copy` | Copia os objetos legíveis para o destino | `--storage-class` (STANDARD), `--workers` (8), `--dry-run`, `--exclude-prefix` |
| `verify` | Gate do download: recusa destino vazio ou ainda arquivado | — |
| `parity` | Compara origem x destino chave a chave | — |
| `download` | Baixa do destino para disco local | `--dest`, `--key` (repetível), `--prefix` (repetível), `--skip-head`, `--dry-run` |
| `auto` | Cadeia completa retomável: restore → wait → status → copy → verify → handoff | seção abaixo |
| `batch` | Vários alvos do `auto` em paralelo, cada um com estado próprio | `serials...`, `--max-parallel` |

`parity` compara dois conjuntos de chaves e ainda materializa a listagem em
memória; para milhões de objetos, prefira o fluxo de restore e baixe por pastas
no painel cliente. O `download` já lista em streaming (por escopo, página a
página): com `--max-list` ele sonda antes de baixar e bloqueia se o teto for
atingido; com `0` não há teto.

### `restore`, `status` e `copy`: censo em streaming

O censo lista a origem página a página (memória constante), mas `restore` e
`copy` **bloqueiam** (exit 2) se o prefixo passar de `--max-list`, para nunca
mutar um subconjunto silencioso. Suba o valor ou use `0` (sem teto).

`restore` é idempotente: objetos já em andamento/restaurados viram
`ja_em_andamento`. `copy` pula objetos arquivados cujo restore ainda não
terminou (o `Restore` header é checado por HEAD).

### `auto`

Além das opções comuns:

| Flag | Default | O que faz |
| --- | --- | --- |
| `--workers` | 20 | paralelismo S3 dentro de cada fase |
| `--tier` | Standard | tier do restore (`Bulk` é mais lento/barato) |
| `--days` | 7 | validade da cópia restaurada |
| `--storage-class` | STANDARD | classe do destino |
| `--wait-seconds` | 1800 | espera inicial antes do primeiro `status` |
| `--poll-seconds` | 3600 | intervalo entre checagens |
| `--max-polls` | 60 | checagens antes de pausar (~60h) |
| `--state-dir` | `state` | checkpoints e marcadores |
| `--handoff-dir` | `handoff` | comandos de download e índice |
| `--no-split` | desligado | força um único alvo |
| `--split-max-objects` | 250000 | teto antes de dividir um subprefixo |
| `--split-depth` | 4 | profundidade máxima da divisão |
| `--max-parallel` | 2 | subprefixos rodando ao mesmo tempo |
| `--force` | desligado | reinicia mesmo se concluído/falhou |
| `--force-copy` | desligado | copia mesmo sem o gate de status (só diagnóstico) |
| `--dry-run` | desligado | simula restore/copy; `status`, `verify` e handoff são reais |

`--exclude-prefix` existe em `restore`/`status`/`copy` para uso interno do split
(objetos na raiz do prefixo que não estão em nenhuma subpasta).

### `batch`

```bash
uv run python -m s3_glacier_restore batch 1234-5678-90 1234-5678-91 \
  --src s3://origem/ --dst s3://destino/ --max-parallel 2
# pares com URIs próprias:
uv run python -m s3_glacier_restore batch \
  "s3://origem/a/=s3://destino/a/" "s3://origem/b/=s3://destino/b/"
```

Cada alvo tem `state/<label>-<profile>.json`, logs e handoff separados. Etiquetas
simples são resolvidas sob os prefixos base.

## Variáveis de ambiente

| Variável | Usada por |
| --- | --- |
| `S3_RESTORE_SRC_BUCKET`, `S3_RESTORE_DST_BUCKET` | buckets da origem/destino |
| `AWS_PROFILE`, `AWS_DEFAULT_REGION` | cadeia padrão do boto3 |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` | credenciais (o painel cliente injeta no processo filho; nunca em arquivo) |
| `S3_RESTORE_ADMIN_PASSWORD` | senha do painel admin no build |
| `S3_RESTORE_SIGNTOOL`, `S3_RESTORE_CERT_SUBJ` | assinatura do exe no build |

## Exit codes

| Código | Significado |
| --- | --- |
| `0` | Sucesso (ou nada a fazer) |
| `1` | Erro: falhas por objeto, listagem falhou, fase do `auto` falhou |
| `2` | Bloqueado/inconclusivo: censo truncado, restore incompleto, destino vazio, divergência, validação |

Alguns comandos retornam `0` mesmo com veredito não final:
`status` retorna `0` quando ainda há objetos em restauração (o veredito manda
aguardar) e só retorna `2` se o censo truncar. Leia sempre a linha final do
veredito, além do exit code.

## Comandos internos

`__child` é uso interno do exe (`ui/child.py`) e não aparece no `--help`.
Não o invoque manualmente.
