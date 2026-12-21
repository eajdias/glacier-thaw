# Contribuindo

## Antes de começar

- Leia [`DESENVOLVIMENTO.md`](DESENVOLVIMENTO.md) (setup, testes, build) e
  [`ARQUITETURA.md`](ARQUITETURA.md) (módulos e invariantes).
- Mudanças de comportamento que tocam S3/Glacier devem respeitar os
  invariantes de [`ARQUITETURA.md`](ARQUITETURA.md#conceitos-s3-que-o-código-respeita)
  e as armadilhas de [`../AGENTS.md`](../AGENTS.md).
- Segredos nunca entram no repositório, logs, relatórios ou commits.

## Fluxo sugerido

1. **Problema** — descreva o caso real (o que falhou, comando, veredito, trilha).
2. **Spec** (mudanças médias/grandes) — crie
   `spec-agent/<AAAA-MM-DD>-<nome>/index.md` com problema, decisão, arquivos,
   interfaces e verificação. A pasta é gitignored e deve ser apagada assim que
   a mudança for concluída (não vira histórico).
3. **Teste primeiro** — escreva o teste que reproduz o problema (RED) e colete
   evidência real quando houver AWS disponível.
4. **Implemente** até o teste passar (GREEN), sem ampliar o escopo.
5. **Gates** (abaixo) e a documentação afetada.
6. **Commit** e PR.

## Gates obrigatórios

```bash
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
```

Os três precisam passar. Para mudanças em dependências, rode também
`uv lock --check`.

## Commits

- [Conventional Commits](https://www.conventionalcommits.org/): `feat:`,
  `fix:`, `docs:`, `refactor:`, `test:`, `chore:`.
- Um assunto por commit; mensagem em inglês.
- Adicione **caminhos explícitos** (`git add src/... tests/...`); nunca
  `git add -A` nem `git add .`.
- Antes de commitar, confira segredos:

  ```bash
  git diff --cached | grep -E "AKIA|Secret|password"
  ```

  (O resultado esperado é nada de credencial real; `password` pode aparecer em
  nomes de campo e textos de documentação.)

## O que não commitar

Já coberto pelo `.gitignore`, mas fique atento:

| Caminho | Motivo |
| --- | --- |
| `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/` | gerados |
| `dist/`, `build/`, `build_assets/` | artefatos do exe |
| `src/s3_glacier_restore/ui/_build_config.py` | digest da senha do build |
| `logs/*.jsonl`, `reports/*.md`, `state/`, `handoff/` | execução local |
| `.aws/`, `.env`, `*.pem`, `*.key`, `ui.port` | credenciais/estado |

## Checklist do PR

- [ ] Problema descrito com evidência (saída, trilha ou teste que falha)
- [ ] Testes cobrindo o caso novo (mockado; sem AWS nos testes)
- [ ] `pytest`, `ruff check` e `ruff format --check` verdes
- [ ] Docs atualizadas (`README`, `docs/`, `AGENTS.md` se houver invariante novo)
- [ ] Spec de trabalho removida ao concluir (`spec-agent/` é gitignored)
- [ ] Sem segredos no diff, logs ou relatórios
- [ ] Commits convencionais e com caminhos explícitos
- [ ] Compatibilidade com Python 3.11 preservada

## Revisão

O review olha primeiro para o comportamento observável (comandos, gates,
vereditos e exit codes) e depois para o estilo. Mudança que altera um veredito
ou um default precisa de teste e de nota na documentação.
