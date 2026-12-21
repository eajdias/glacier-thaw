# Documentação do glacier-thaw

Este diretório concentra os guias. O `README.md` da raiz é só a porta de entrada.

## Trilhas de leitura

Escolha pelo seu objetivo:

| Eu quero... | Comece por | Depois |
| --- | --- | --- |
| Tirar uma dúvida rápida | [`FAQ.md`](FAQ.md) | [`USO.md`](USO.md) |
| Validar a interface do exe | [`INTERFACE.md`](INTERFACE.md) | [`DEBUG.md`](DEBUG.md) |
| Rodar um restore no dia a dia | [`USO.md`](USO.md) | [`RUNBOOK.md`](RUNBOOK.md) → [`DEBUG.md`](DEBUG.md) |
| Só baixar arquivos já liberados | [`USO.md`](USO.md) → seção "Painel cliente" | [`DEBUG.md`](DEBUG.md) |
| Entender todos os comandos e flags | [`COMANDOS.md`](COMANDOS.md) | [`USO.md`](USO.md) |
| Mexer no código | [`DESENVOLVIMENTO.md`](DESENVOLVIMENTO.md) | [`ARQUITETURA.md`](ARQUITETURA.md) → [`CONTRIBUINDO.md`](CONTRIBUINDO.md) |
| Resolver um erro | [`DEBUG.md`](DEBUG.md) | [`RUNBOOK.md`](RUNBOOK.md) |
| Entender a divisão por subprefixo e o streaming | [`ARQUITETURA.md`](ARQUITETURA.md) | [`COMANDOS.md`](COMANDOS.md) |
| Orientar um agente de IA | [`../AGENTS.md`](../AGENTS.md) | [`ARQUITETURA.md`](ARQUITETURA.md) |

## Arquivos

| Arquivo | Papel |
| --- | --- |
| [`FAQ.md`](FAQ.md) | dúvidas rápidas: restore, janela de tempo, retomada, expiração |
| [`INTERFACE.md`](INTERFACE.md) | tutorial do exe: painel admin, painel cliente e mensagens |
| [`USO.md`](USO.md) | passo a passo da CLI, do painel admin e do painel cliente |
| [`COMANDOS.md`](COMANDOS.md) | referência: comandos, flags, variáveis de ambiente e exit codes |
| [`ARQUITETURA.md`](ARQUITETURA.md) | módulos, streaming, split, estado e artefatos |
| [`DESENVOLVIMENTO.md`](DESENVOLVIMENTO.md) | setup local, testes, lint, UI e build do exe |
| [`CONTRIBUINDO.md`](CONTRIBUINDO.md) | gates, convenções de commit e checklist de PR |
| [`DEBUG.md`](DEBUG.md) | erros comuns, logs, como retomar e onde os arquivos ficam |
| [`RUNBOOK.md`](RUNBOOK.md) | procedimento operacional completo de restore de um cliente |

Documentos fora deste diretório:

- [`../README.md`](../README.md) — visão geral e quickstart
- [`../AGENTS.md`](../AGENTS.md) — convenções e armadilhas para agentes de IA
