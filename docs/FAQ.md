# Perguntas frequentes

## O "auto" remove os arquivos do Glacier de vez?

Não. O `restore` cria uma **cópia temporária legível** da origem por `--days`
dias (default 7). O objeto original continua em `DEEP_ARCHIVE`/`GLACIER`.
O que vira `STANDARD` é a **cópia no bucket de destino**, feita pelo `copy`.
É essa cópia que o cliente baixa.

## Preciso deixar o exe aberto por 48h?

Não necessariamente.

- O restore em si roda **na AWS**. Desligar o PC não cancela os pedidos já enviados.
- O processo local é necessário para enviar os pedidos, consultar o `status` e
  executar `copy`/`verify`.
- O `auto` é retomável: fechou, rode o mesmo comando de novo (sem `--force`) e
  ele continua da fase registrada.
- O que você não pode perder é a janela do restore (default 7 dias): volte e
  copie antes de expirar.

## Fechar a janela faz a AWS terminar tudo sozinha?

Só o processo de restore já solicitado. A AWS **não** copia nada para o destino
sozinha: `copy` e `verify` rodam no seu computador. Se você fechar no meio, os
restores continuam, mas a cópia só acontece quando você reabrir e retomar.

## Preciso saber quantos arquivos existem no serial?

Não. O censo é em streaming (memória constante) e o `auto` se divide por
subprefixo quando um prefixo passa de 250k objetos. O `--max-list` é só uma
guarda; `0` significa sem teto.

## Por que o `copy` "pulou" arquivos?

Dois casos normais:

- objeto arquivado cujo restore ainda não terminou (o header `Restore` é checado
  por HEAD) — aparece como `skip` com motivo;
- marcador de pasta (0 byte).

Se houver `skip` inesperado, rode `status` e confira `em andamento`/`falhas`.

## Posso interromper no meio da cópia?

Sim. `copy` é idempotente (mesma chave é sobrescrita). Rode de novo e confirme
com `verify`/`parity`.

## Já existe restore em andamento. Rodar de novo duplica custo?

Não. Objetos já em andamento viram `ja_em_andamento` (o S3 responde
`RestoreAlreadyInProgress`) e nenhum novo pedido é cobrado.

## Quanto tempo demora?

O Deep Archive é assíncrono: ~12h no tier `Standard` e ~48h no `Bulk`
(estimativas da AWS). A cópia depende do número de objetos, tamanho e rede.
O `status` mostra o progresso real.

## O restore expira?

Sim. A cópia restaurada vale `--days` dias (default 7). Se expirar antes da
cópia, é preciso solicitar o restore de novo.

## O destino é permanente?

Não. O bucket de destino tem lifecycle de **exclusão em 30 dias**. O cliente deve
baixar e guardar o arquivo localmente dentro dessa janela.

## Preciso do AWS CLI?

Só para configurar credenciais (`aws configure`). O projeto fala direto com o S3
via boto3; nada internamente chama o `aws`.

## Qual perfil usar?

Sem `--profile` (ou com o campo Perfil vazio no exe), o boto3 usa `default`.
Perfis nomeados (`verificar`, `emmanuel`...) precisam ser indicados.

## O exe abre numa interface antiga?

Há uma instância anterior rodando; o exe reutiliza a instância saudável de
`%LOCALAPPDATA%\s3-glacier-restore\ui.port`. Feche a antiga e abra de novo.

## Onde ficam logs e relatórios?

- Admin/CLI: `logs\` e `reports\` no diretório de trabalho.
- `auto`: também `state\` e `handoff\`.
- Cliente (exe): `%LOCALAPPDATA%\s3-glacier-restore\logs\` e `reports\`.

## Rodei um dry-run e depois o run real "pulou" o restore. Por quê?

O checkpoint do `auto` também avança no `--dry-run`. Use `--force` no run real
(ou apague `state/<label>-<profile>.json`) depois de simular.
