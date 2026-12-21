# Desenvolvimento

## Requisitos

- Python 3.11+ (o código precisa rodar em 3.11; o `ruff` está configurado para
  `py311`)
- [uv](https://docs.astral.sh/uv/)
- Windows para gerar/testar o exe

## Setup

```bash
uv sync
```

O `uv sync` cria `.venv` a partir do `uv.lock` e instala o projeto em modo
editável. O grupo `build` (PyInstaller) só é instalado sob demanda:

```bash
uv sync --group build   # ou use `uv run --group build ...`
```

## Comandos do dia a dia

```bash
uv run python -m s3_glacier_restore --help
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
```

- `uv run ruff format src tests` aplica a formatação.
- A suíte é toda mockada: nenhum teste chama AWS de verdade.
- Gate de merge: `pytest` + `ruff check` + `ruff format --check` verdes.

## Estrutura do repositório

```
├── src/s3_glacier_restore/     código do produto
│   └── ui/index.html          UI inteira (HTML/CSS/JS, sem frameworks)
├── tests/                     pytest mockado
├── scripts/
│   ├── build_client.py        gera o exe
│   └── exe_entry.py           entry point do PyInstaller
├── docs/                      esta documentação
├── spec-agent/                specs locais de trabalho (gitignored; apagar ao concluir)
├── s3-download-client.spec    spec do PyInstaller
├── pyproject.toml / uv.lock
└── AGENTS.md                  guia de convenções para agentes
```

## Rodando a UI localmente

Sem exe, o servidor local pode ser iniciado direto:

```bash
uv run python -m s3_glacier_restore.ui.entry
```

Ele abre a interface no navegador e grava a porta em
`%LOCALAPPDATA%\s3-glacier-restore\ui.port`. Para reutilizar uma instância já
aberta, o entry detecta a porta saudável e só abre o navegador.

O backend da UI fica em `ui/server.py` (rotas), `ui/runner.py` (processos
filhos e progresso), `ui/child.py` (comandos internos `__child`) e
`ui/auth.py` (senha/token). A página é `ui/index.html`.

## Build do exe

```bash
# senha padrão do build (eajdias)
uv run --group build python scripts/build_client.py

# senha própria
uv run --group build python scripts/build_client.py --admin-password <SENHA>
# ou
$env:S3_RESTORE_ADMIN_PASSWORD = "<SENHA>"
uv run --group build python scripts/build_client.py
```

Saída: `dist/s3-download-client.exe` (gitignored).

- A senha vira `ADMIN_SALT` + `ADMIN_PASSWORD_SHA256` em
  `src/s3_glacier_restore/ui/_build_config.py` (gitignored); o texto puro nunca
  é gravado.
- Sem certificado, o exe sai não assinado e o SmartScreen pode bloquear. Para
  assinar:

  ```powershell
  $env:S3_RESTORE_SIGNTOOL = "<caminho do signtool>"
  $env:S3_RESTORE_CERT_SUBJ = "<subject do certificado>"
  uv run --group build python scripts/build_client.py
  ```

- A senha embutida pode ser trocada depois no painel admin; o digest local fica
  em `%LOCALAPPDATA%\s3-glacier-restore\admin-auth.json`.

## Adicionando comandos ou flags

O caminho cruza vários arquivos; mantenha todos alinhados:

1. `cli.py`: parser (`_common`/`_auto_common`/subparser), handler em `main`.
2. `auto.py`: se faz parte do `auto`, atualize `_sub_args`, `_cfg`,
   `AutoOptions` e `_options_from_args` (e o split, se o escopo mudar).
3. `ui/child.py`: se o painel cliente precisa do comando.
4. `ui/runner.py`: se o painel admin expõe o comando (`_ADMIN_COMMANDS`,
   assinatura de argv).
5. `ui/index.html`: campo/cartão e a chamada em `runAdminCommand`.
6. Testes: parser, argv exato, comportamento mockado.
7. `AGENTS.md`/docs: se introduzir um invariante ou armadilha.

O `test_ui_runner` parseia o argv exato gerado pela UI; flags novas precisam
existir dos dois lados (UI e parser do child).

## Convenções

- Código, comentários e commits em inglês; saída de console para o usuário em
  pt-BR.
- Tipagem estrita (`from __future__ import annotations`), sem `Any` em
  assinaturas públicas.
- Runtime: stdlib + boto3 apenas.
- Nunca chame o AWS CLI via subprocess: use boto3.
- Nunca logue segredo; ator é o ARN, não a chave.
- Cada run mutante grava trilha JSONL e relatório MD.

## Specs

Mudanças maiores podem ser planejadas em `spec-agent/<data>-<nome>/index.md`
(problema, decisão, arquivos, verificação). É material de trabalho, não
histórico: a pasta é ignorada pelo git e deve ser **apagada assim que a mudança
for concluída**.
