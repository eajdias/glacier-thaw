# Guia de uso

Passo a passo para operar o projeto pela CLI ou pelo exe. Para o procedimento
operacional completo (com gates e interpretação de cada veredito), veja
[`RUNBOOK.md`](RUNBOOK.md). Para a lista de todas as flags, veja
[`COMANDOS.md`](COMANDOS.md).

## 1. Pré-requisitos

- Python 3.11+ e `uv` (CLI/desenvolvimento).
- Credenciais AWS com acesso ao S3 de origem e destino.
- Windows para o exe com a interface local.

Instale as dependências:

```bash
uv sync
```

## 2. Credenciais AWS

O projeto **nunca** recebe chave ou segredo: ele apenas usa um perfil local.

```bash
aws configure                      # perfil default
aws configure --profile verificar  # ou um perfil nomeado
aws sts get-caller-identity --profile verificar
```

- Sem `--profile`, o boto3 usa o perfil `default`.
- No exe, o campo **Perfil AWS** vazio também significa `default`.
- A região default do projeto é `sa-east-1`; use `--region` para outra.

## 3. Buckets

Não existe bucket embutido. Informe por flag ou variável de ambiente:

```powershell
$env:S3_RESTORE_SRC_BUCKET = "<SRC_BUCKET>"
$env:S3_RESTORE_DST_BUCKET = "<DST_BUCKET>"
```

Ou use `--src-bucket`/`--dst-bucket`. Com URIs completas (`--src`/`--dst`) os
buckets vêm da própria URI.

## 4. Fluxo pela CLI (passo a passo)

O exemplo usa o layout legado `<SERIAL>/`, mas qualquer prefixo funciona.

### 4.1 Preflight (somente leitura)

```bash
uv run python -m s3_glacier_restore plan \
  --src s3://<SRC_BUCKET>/1234-5678-90/ \
  --dst s3://<DST_BUCKET>/1234-5678-90/ \
  --profile verificar
```

- `OK - pode copiar`: nada arquivado, siga para 4.4.
- `BLOQUEADO - restore necessario`: siga para 4.2.
- `BLOQUEADO - prefixo vazio`: confira o caminho/etiqueta.

### 4.2 Restore

```bash
# simulação
uv run python -m s3_glacier_restore restore --src ... --dst ... --profile verificar --dry-run

# real (Deep Archive: ~12h Standard / ~48h Bulk)
uv run python -m s3_glacier_restore restore --src ... --dst ... --profile verificar
```

Objetos já em andamento são pulados (`ja_em_andamento`), então rodar de novo é
seguro. O restore **não** muda a `StorageClass`: ele cria uma cópia temporária
legível por `--days` dias (default 7).

### 4.3 Acompanhar o restore

```bash
uv run python -m s3_glacier_restore status --src ... --dst ... --profile verificar
```

Repita até:

```
restaurados=N em_andamento=0 nao_solicitados=0 falhas=0 de N
```

`N > 0` e `nao_solicitados=0` são obrigatórios para o próximo passo.

### 4.4 Copiar para o destino em STANDARD

```bash
uv run python -m s3_glacier_restore copy --src ... --dst ... --profile verificar --dry-run
uv run python -m s3_glacier_restore copy --src ... --dst ... --profile verificar --workers 20
```

### 4.5 Conferir antes de entregar

```bash
uv run python -m s3_glacier_restore verify --src ... --dst ... --profile verificar
uv run python -m s3_glacier_restore parity --src ... --dst ... --profile verificar   # opcional
```

- `verify`: `OK - destino liberado` ou um veredito de bloqueio.
- `parity`: `OK` quando o destino espelha a origem; `DIVERGENTE`/`INCONCLUSIVO`
  pedem ação.

### 4.6 Baixar localmente

```bash
# tudo sob o prefixo
uv run python -m s3_glacier_restore download --src ... --dst ... \
  --profile verificar --dest ./restored-1234-5678-90

# só chaves específicas
uv run python -m s3_glacier_restore download --src ... --dst ... \
  --profile verificar --dest ./caso \
  --key 1234-5678-90/Images/foto.png --key 1234-5678-90/Database/dump.sql
```

O `download` só lê do **destino**, processa a listagem em streaming e pula
objetos ainda arquivados. Na interface não há teto; na CLI, `--max-list` é
opcional (0 = sem teto) e, quando definido, o comando bloqueia em vez de baixar
um subconjunto.

## 5. Atalho: `auto` (a cadeia completa)

```bash
uv run python -m s3_glacier_restore auto \
  --src s3://<SRC_BUCKET>/1234-5678-90/ \
  --dst s3://<DST_BUCKET>/1234-5678-90/ \
  --profile verificar
```

O `auto` executa `restore` → espera → `status` até 100% → `copy` → `verify` →
handoff, e **nunca** faz download. Ele é retomável: o mesmo comando continua do
checkpoint (`--force` reinicia).

Com prefixos grandes ele se divide sozinho:

- sonda até 250k objetos (`--split-max-objects`);
- se passar, desce pelos subprefixos (até 4 níveis, `--split-depth`);
- cada folha tem checkpoint, log e handoff próprios (`handoff/<label>-download.txt`);
- objetos soltos na raiz entram como alvo próprio;
- 2 folhas rodam em paralelo (`--max-parallel`);
- `handoff/<SERIAL>-index.txt` agrega o resultado.

Desligar: `--no-split`. Processar sem teto: `--max-list 0`.

## 6. Vários seriais: `batch`

```bash
uv run python -m s3_glacier_restore batch 1234-5678-90 1234-5678-91 \
  --src s3://<SRC_BUCKET>/ --dst s3://<DST_BUCKET>/ \
  --profile verificar --max-parallel 2
```

Cada alvo aceita etiqueta ou par `SRC=DST` e mantém estado/log/handoff separados.

## 7. Exe: painel admin (restore)

> Tutorial detalhado de cada tela: [`INTERFACE.md`](INTERFACE.md).

1. Abra `s3-download-client.exe`.
2. **Administrador** → senha (padrão de build `eajdias`, ou a definida no build).
3. No modo **Padrão**:
   - **Origem**: `s3://bucket-origem/prefixo/`
   - **Destino**: `s3://bucket-destino/prefixo/`
   - **Perfil AWS**: vazio = `default`
   - clique em **Iniciar / Retomar**.
4. A tela de progresso mostra a saída do run. Ao voltar ao painel, o mesmo botão
   retoma se o run tiver ficado pendente.
5. O toggle **Avançado** libera etiqueta, batch, argumentos extras, max-list,
   dry-run, os comandos isolados (`plan`, `status`, `copy`, `verify`, `parity`,
   `perms`, `restore`, `batch`) e a troca de senha.

O painel admin não baixa arquivos. Logs e relatórios vão para `logs\` e
`reports\` relativos ao diretório de trabalho do exe (ou `--log-dir`/`--report-dir`
nos argumentos extras).

## 8. Exe: painel cliente (download)

> Tutorial detalhado de cada tela: [`INTERFACE.md`](INTERFACE.md).

1. **Cliente** → cole o bloco fornecido (access key, secret, região, output e,
   se houver, session token). Ele só vive no processo local e o campo é limpo ao
   iniciar o download.
2. Informe o **Destino** (`s3://bucket/prefixo/`); a etiqueta é inferida do
   prefixo → **Validar** (lista as pastas direto do S3).
3. Selecione **tudo** ou pastas específicas → **Continuar** (HEAD amostral).
4. Escolha a pasta local → **Verificar espaço** → **Iniciar download**.

Mesclagem: pastas iguais são unidas, arquivos iguais sobrescritos, nada é
apagado. Trilha e relatório ficam em `%LOCALAPPDATA%\s3-glacier-restore\`.

## 9. Retomada e idempotência

- `restore` e `copy` são idempotentes: repetir não duplica pedidos nem corrompe o destino.
- `auto` guarda a fase em `state/<label>-<profile>.json` e retoma sem `--force`.
- Após um `--dry-run`, prefira `--force` no run real: o checkpoint do dry-run
  também avança de fase e pode pular a solicitação real do restore.

## 10. Onde tudo é gravado

| Artefato | Caminho |
| --- | --- |
| Trilha auditável | `logs/<run_id>.jsonl` |
| Relatório do run | `reports/<serial>-<run_id>.md` |
| Checkpoint do `auto` | `state/<label>-<profile>.json` |
| Sinal de concluído | `state/<label>.done` |
| Comando de download | `handoff/<label>-download.txt` |
| Índice do split | `handoff/<label>-index.txt` |
| Porta da UI do exe | `%LOCALAPPDATA%\s3-glacier-restore\ui.port` |
| Logs/relatórios do cliente | `%LOCALAPPDATA%\s3-glacier-restore\logs\` e `reports\` |
