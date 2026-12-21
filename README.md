# glacier-thaw

Pipeline S3 para tirar objetos do Glacier e entregá-los ao cliente.

```
s3://<origem>/<prefixo>/  ->  restore  ->  s3://<destino>/<prefixo>/ (STANDARD)  ->  cliente baixa
```

O projeto restaura objetos arquivados (Glacier / Deep Archive), copia tudo para o
bucket de destino em `STANDARD`, confere o destino e deixa o comando de download
pronto. O download é feito pelo cliente, **nunca** pelo restore.

Também vem com um exe único (`s3-download-client.exe`) que serve todos os clientes:

- **painel admin** — operar o restore (padrão: origem, destino e um botão);
- **painel cliente** — baixar os arquivos liberados para o disco local.

## Começando em 3 passos

1. Dependências:

   ```bash
   uv sync
   ```

2. Credenciais AWS (perfil `default` ou nomeado):

   ```bash
   aws configure
   ```

3. Pipeline completo (restore → espera → copy → verify):

   ```powershell
   uv run python -m s3_glacier_restore auto `
     --src s3://bucket-origem/1234-5678-90/ `
     --dst s3://bucket-destino/1234-5678-90/
   ```

   Ou abra o exe, entre em **Administrador**, informe origem/destino e clique em
   **Iniciar / Retomar**.

O `auto` é retomável: fechou a janela? Rode o mesmo comando de novo e ele
continua de onde parou (sem `--force`). Prefixos grandes são divididos
automaticamente por subprefixo, cada um com checkpoint e handoff próprios.

## Requisitos

| Item | Para quê |
| --- | --- |
| Python 3.11+ e [uv](https://docs.astral.sh/uv/) | CLI e desenvolvimento |
| Credenciais AWS com acesso a S3 | Restore, cópia e download |
| Windows | Exe com a UI local |

## Documentação

| Documento | Conteúdo |
| --- | --- |
| [`docs/README.md`](docs/README.md) | Índice e trilhas de leitura |
| [`docs/FAQ.md`](docs/FAQ.md) | Dúvidas rápidas do dia a dia |
| [`docs/INTERFACE.md`](docs/INTERFACE.md) | Tutorial do exe: painel admin e cliente |
| [`docs/USO.md`](docs/USO.md) | Passo a passo: CLI, exe admin e exe cliente |
| [`docs/COMANDOS.md`](docs/COMANDOS.md) | Referência dos comandos e flags |
| [`docs/ARQUITETURA.md`](docs/ARQUITETURA.md) | Módulos, fluxo de dados e artefatos |
| [`docs/DESENVOLVIMENTO.md`](docs/DESENVOLVIMENTO.md) | Ambiente, testes, lint e build do exe |
| [`docs/CONTRIBUINDO.md`](docs/CONTRIBUINDO.md) | Gates, commits e o que não commitar |
| [`docs/DEBUG.md`](docs/DEBUG.md) | Diagnóstico de falhas e retomada |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Procedimento operacional de restore |
| [`AGENTS.md`](AGENTS.md) | Guia para agentes de IA |

## Licença

MIT — veja [`LICENSE`](LICENSE).
