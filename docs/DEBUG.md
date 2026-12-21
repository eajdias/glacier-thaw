# Debug e diagnóstico

## Primeiro: leia o veredito, depois o exit code

Quase todo comando termina com uma linha de veredito (`OK`, `BLOQUEADO`,
`INCONCLUSIVO`, `DIVERGENTE`, `NAO ENVIAR`). O exit code resume:

| Código | Significado |
| --- | --- |
| `0` | sucesso (ou nada a fazer) |
| `1` | erro: falhas por objeto, listagem falhou, fase do `auto` falhou |
| `2` | bloqueado/inconclusivo: censo truncado, restore incompleto, destino vazio, divergência |

Cada run grava uma trilha estruturada e um relatório:

- `logs/<run_id>.jsonl` — fonte auditável
- `reports/<serial>-<run_id>.md` — resumo legível

O `run_id` aparece no console (`Trilha: logs/....jsonl`).

## Onde investigar a trilha

```powershell
# falhas do run
Get-Content logs\<run_id>.jsonl | Select-String '"result":"fail"'

# só eventos de restore
Get-Content logs\<run_id>.jsonl | Select-String '"step":"restore"'

# contagem por resultado (se tiver jq)
Get-Content logs\<run_id>.jsonl | jq -r '.result' | Group-Object
```

Campos úteis: `action`, `resource`, `result`, `error_code`, `error_msg`,
`duration_ms`, `extra`.

## Erros comuns

| Sintoma / mensagem | Causa | Solução |
| --- | --- | --- |
| `Storage class does not support synchronous retrieval` | objeto em `DEEP_ARCHIVE`/`GLACIER` sem restore | rode `restore`, aguarde e tente de novo |
| `InvalidObjectState` no download | objeto do destino ainda arquivado | `copy` de novo com `--storage-class STANDARD` |
| `AccessDenied` em `RestoreObject`/`PutObject`/`CopyObject` | falta Allow na policy da identidade | ver `perms` e anexar a permissão |
| `Deny` explícito em `RestoreObject` | policy tem `Deny` | remova o Deny antes de qualquer Allow |
| `ProfileNotFound` | perfil não existe em `~/.aws/credentials` | `aws configure --profile <nome>` ou corrija o campo Perfil |
| `NoCredentialsError` / `ExpiredToken` | sem credencial ou sessão expirada | refaça o login/perfil |
| `NoSuchBucket` / `PermanentRedirect` | bucket ou região errados | confira o nome e use `--region sa-east-1` |
| `BLOQUEADO - censo cortado em --max-list N` | prefixo maior que o teto | suba `--max-list` (ou `0` = sem teto) |
| `BLOQUEADO - destino vazio` no `verify` | a cópia não produziu objetos | revise `status`/`copy` |
| `NAO ENVIAR - N objeto(s) ainda arquivados` | destino recebeu cópia arquivada | copie de novo como STANDARD |
| `INCONCLUSIVO` no `parity` | listagem cortada | aumente `--max-list` |
| `DIVERGENTE` no `parity` | faltam/sobram/divergem objetos | restore/status/copy de novo e repita |
| `restore ainda em andamento apos N checagens` | gate não passou em `--max-polls` | rode `auto` de novo (retoma em `wait`) ou aumente `--max-polls` |
| `SlowDown`/`503`/`Throttling` | limite do S3 | o boto3 tenta de novo; se persistir, reduza `--workers` |
| restore expirou antes da cópia | cópia temporária vale `--days` | solicite restore de novo |

## `auto`: retomar, forçar, checar

```bash
# retoma do checkpoint (padrão)
uv run python -m s3_glacier_restore auto --src ... --dst ...

# reinicia do zero
uv run python -m s3_glacier_restore auto --src ... --dst ... --force
```

Checkpoint: `state/<label>-<profile>.json` (`phase`, `status`, `last_status`,
`error`). No split, há um checkpoint por subprefixo e um índice em
`handoff/<label>-index.txt`.

- `status: failed` → reexecutar repete a fase que falhou.
- `phase: wait` após esgotar as checagens → reexecutar continua de `wait`,
  sem repetir a espera inicial.
- `status: done` → reexecutar não faz nada (use `--force` para refazer).

> **Cuidado com `--dry-run`:** o checkpoint também avança de fase. Depois de um
> dry-run, use `--force` no run real ou apague o checkpoint, senão o `auto` pode
> pular a solicitação real do restore e ficar preso em `wait`.

## `status` não fica 100%

`restaurados=N em_andamento=0 nao_solicitados=0 falhas=0` exige `N > 0`.
Se `nao_solicitados` aparecer, o restore não cobriu tudo (rode `restore` de
novo). Se `falhas` aparecer, veja os HEADs com erro na trilha. Se o censo
truncar, o `status` retorna `INCONCLUSIVO` (exit 2).

## UI / exe

| Sintoma | Solução |
| --- | --- |
| Exe não abre ou abre numa UI antiga | feche instâncias antigas; o exe reutiliza a instância saudável de `ui.port` |
| Porta ocupada / reservada pelo Windows | leia `%LOCALAPPDATA%\s3-glacier-restore\ui.port` (o exe cai para porta efêmera) |
| Nada abre | veja `%LOCALAPPDATA%\s3-glacier-restore\ui-error.log` |
| SmartScreen bloqueia | exe não assinado; confirme a origem e execute |
| Senha admin não funciona | senha do build ou o digest local em `admin-auth.json`; apague o arquivo para voltar à do build |
| Comando parece não executar | confira os argumentos extras no modo Avançado |

O painel cliente grava trilha/relatório em
`%LOCALAPPDATA%\s3-glacier-restore\logs\` e `reports\`. O painel admin grava em
`logs\`/`reports\` relativos ao diretório de trabalho do exe.

## Diagnóstico read-only antes de mexer

```bash
uv run python -m s3_glacier_restore perms --src ... --dst ... --profile <p>
uv run python -m s3_glacier_restore plan  --src ... --dst ... --profile <p>
uv run python -m s3_glacier_restore parity --src ... --dst ... --profile <p>
```

`perms` testa cada permissão pela API, `plan` mostra o censo e os bloqueios, e
`parity` mostra exatamente o que falta/sobra no destino.

## Para reportar um bug

Reúna:

1. o comando completo (sem credenciais) e o exit code;
2. o veredito do console;
3. as linhas `fail` do JSONL (`error_code`, `error_msg`, `resource`);
4. o relatório `.md` do run;
5. versão do exe ou commit usado.

Nunca anexe credenciais, tokens ou o bloco do cliente.
