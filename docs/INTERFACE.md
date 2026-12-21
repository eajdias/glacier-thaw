# Tutorial da interface (exe)

O `s3-download-client.exe` é um servidor local que abre a interface no navegador.
Nada sai da sua máquina além das chamadas ao S3 feitas com o seu perfil/credencial.

```
┌─ tela inicial ──┐
│ Administrador   │  restore, cópia, verificação (usa o perfil AWS local)
│ Cliente         │  download dos arquivos já liberados (usa o bloco do cliente)
└─────────────────┘
```

## 1. Antes de abrir

- O exe é **windowed**: não tem console. Se algo falhar, a mensagem aparece em
  uma caixa ou em `%LOCALAPPDATA%\s3-glacier-restore\ui-error.log`.
- Ele tenta a faixa de portas **8765–8775**; se o Windows reservar a faixa, usa
  uma porta efêmera. A porta real fica em
  `%LOCALAPPDATA%\s3-glacier-restore\ui.port`.
- Se já existe uma instância saudável rodando, o exe **reutiliza** em vez de
  abrir outra. Se a interface parecer antiga, feche a instância anterior.
- Exe não assinado: o SmartScreen pode pedir confirmação na primeira execução.

## 2. Tela inicial

Dois cartões:

- **Administrador** → painel de restore (pede senha).
- **Cliente** → assistente de download.

O botão de tema (canto superior) alterna claro/escuro e a escolha fica salva
localmente.

## 3. Painel Administrador

### 3.1 Login

Senha padrão do build: `eajdias` (ou a definida em `--admin-password`). A senha
pode ser trocada depois no próprio painel; o digest local fica em
`%LOCALAPPDATA%\s3-glacier-restore\admin-auth.json`.

### 3.2 Modo Padrão (o caminho do dia a dia)

| Campo | O que preencher |
| --- | --- |
| **Origem (URI S3)** | `s3://bucket-origem/prefixo/` |
| **Destino (URI S3)** | `s3://bucket-destino/prefixo/` |
| **Perfil AWS** | vazio = `default`; ou o perfil de `~/.aws/credentials` |

Clique em **Iniciar / Retomar**. Ele executa o `auto` completo:

```
restore -> espera -> status até 100% -> copy STANDARD -> verify -> handoff
```

- **Não baixa arquivos**: o download é do cliente.
- Prefixos grandes são divididos por subprefixo automaticamente (250k por
  folha, 2 folhas em paralelo).
- Se você fechar e clicar de novo, ele **retoma** dos checkpoints, sem repetir
  o que já terminou.
- A cópia temporária do restore vale `--days` dias (default 7) **após o restore
  concluir**; se a cópia para o destino não acontecer antes de expirar, será
  preciso restaurar de novo.

### 3.3 Tela de execução

A mesma tela serve admin e cliente:

- **Admin**: mostra a saída do comando (sondagem, contagens, status, vereditos).
- **Cliente**: mostra barra de progresso e os contadores Baixados/Pulados/Falhas.

Botões:

- **Cancelar execução** encerra o processo filho (o progresso parcial fica no disco).
- **Voltar ao painel** aparece ao terminar.

Ao final, o `auto` grava `handoff/<label>-download.txt` (e o índice do split em
`handoff/<label>-index.txt`).

### 3.4 Modo Avançado

O toggle **Avançado** revela os campos e comandos extras:

| Campo / botão | Para quê |
| --- | --- |
| **Etiqueta** | nome do run; normalmente inferida do prefixo |
| **Alvos do batch** | etiquetas separadas por espaço ou pares `SRC=DST` |
| **Argumentos extras** | flags repassadas, ex. `--tier Bulk --days 14`, `--workers 20`, `--dry-run`, `--log-dir` |
| **Listar até 700000 objetos** | adiciona `--max-list 700000` aos comandos que aceitam |
| **Simular restore/copy (dry-run)** | apenas para os comandos `restore`/`copy` |
| Cartões de comando | execução isolada (tabela abaixo) |
| **Senha administrativa** | troca a senha neste computador |
| **Voltar ao início** | encerra a sessão do painel |

Cartões disponíveis:

| Comando | O que faz |
| --- | --- |
| `perms` | confere as permissões reais da credencial no S3 |
| `plan` | censo read-only e bloqueios antes de copiar |
| `restore` | solicita o restore dos arquivados |
| `status` | progresso dos restores (HEAD em cada arquivado) |
| `copy` | copia os legíveis para o destino em `STANDARD` |
| `verify` | recusa o destino se estiver vazio ou arquivado |
| `parity` | compara origem x destino chave a chave |
| `auto` | a cadeia completa |
| `batch` | vários seriais em paralelo |

Dica: use `plan` e `perms` no Avançado para diagnosticar antes de disparar um `restore`.

## 4. Painel Cliente (download)

O cliente recebe um bloco de credenciais e o destino. Ele **não** restaura
nada: só baixa o que já está no bucket de destino.

### Etapa 1 de 3 — Credenciais e destino

1. Cole o **Bloco AWS** (4 ou 5 linhas):

   ```text
   AWS_ACCESS_KEY_ID=<...>
   AWS_SECRET_ACCESS_KEY=<...>
   AWS_DEFAULT_REGION=sa-east-1
   AWS_DEFAULT_OUTPUT=json
   AWS_SESSION_TOKEN=<...>   # opcional
   ```

2. Informe o **Destino**: `s3://bucket-destino/prefixo/`.
3. **Etiqueta** é opcional (só nomeia trilha/relatório; não muda o escopo).
4. Clique em **Validar e listar pastas**.

O bloco vai só para o processo local: não é gravado em arquivo, log ou
relatório, e o campo é limpo ao iniciar o download.

### Etapa 2 de 3 — Pastas no bucket

- A tabela mostra **Pasta**, **Objetos** e **Tamanho** direto do S3.
- Marque as pastas (ou **Selecionar tudo** / **Limpar**).
- O rodapé soma **objetos** e **bytes** selecionados.
- Se aparecer o aviso de listagem cortada, reduza a seleção (ou peça um destino
  mais específico) antes de continuar.
- O bucket de destino mantém os arquivos por **30 dias**.
- **Continuar** faz um HEAD amostral e vai para o destino local.

### Etapa 3 de 3 — Pasta no computador

1. **Selecionar…** escolhe a pasta local (ou digite o caminho).
2. **Verificar espaço** confere o espaço livre (a UI exige 10% de margem).
3. **Iniciar download**.

Regras de mesclagem: pastas com o mesmo nome são unidas, arquivos com o mesmo
nome são sobrescritos e **nada é apagado**.

### Execução e resultado

- A barra e os contadores mostram o andamento; as linhas mostram cada arquivo.
- **Cancelar execução** interrompe; para retomar, faça o mesmo fluxo de novo
  (as chaves já baixadas são sobrescritas).
- No fim, a tela de resultado mostra o veredito, o destino e os caminhos da
  trilha (`logs/<run_id>.jsonl`) e dos relatórios (`reports/`).
- **Novo download** volta ao começo.

## 5. Mensagens comuns e o que fazer

| Mensagem / sintoma | Causa | Ação |
| --- | --- | --- |
| Pede confirmação do Windows | exe não assinado | confirme a execução |
| Interface antiga ao abrir | instância anterior ainda rodando | feche a antiga e abra de novo |
| Nada abre | conflito de portas/falha de bind | veja `ui-error.log` em `%LOCALAPPDATA%\s3-glacier-restore\` |
| Senha incorreta | senha do build ou digest local | use a senha do build ou apague `admin-auth.json` |
| Bloco inválido | faltam linhas/valores | cole as 4 ou 5 linhas completas |
| Acesso negado ao listar | credencial sem `ListBucket` | peça a policy correta |
| Espaço insuficiente | disco livre < total + 10% | libere espaço ou escolha outra pasta |
| Listagem cortada (fallback) | só se um limite for configurado | reduza as pastas ou use um prefixo de destino mais específico |
| "nada baixado" | tudo arquivado/inexistente no destino | confirme o destino e rode `verify`/`parity` no admin |

Mais diagnóstico: [`DEBUG.md`](DEBUG.md). Detalhes do fluxo admin: [`USO.md`](USO.md)
e [`RUNBOOK.md`](RUNBOOK.md).
