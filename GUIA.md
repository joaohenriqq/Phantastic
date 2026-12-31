# Guia rápido

O phone-harness deixa o Claude (ou outro agente) usar o seu celular de verdade: abrir apps, tocar, digitar e ler a tela. Tudo roda no seu computador.

## Instalar esta versão

No Terminal do computador:

```bash
uv tool install --force --python 3.12 git+https://github.com/joaohenriqq/Phantastic
```

Depois, `phone-harness doctor` confere se está tudo certo com o celular e diz o que falta.

- **iPhone no Mac:** abra o app Espelhamento do iPhone e conecte o celular.
- **Android:** ligue a Depuração USB e conecte o cabo.

## O painel

```bash
phone-harness panel
```

Abre uma página no navegador com três partes:

- **Rotinas:** ligar, desligar, rodar agora, mudar o horário, excluir.
- **O celular ao vivo:** clique para tocar, arraste para rolar, segure para pressionar. Quando o agente toca em algo, um círculo rosa mostra onde.
- **O que rodou:** cada tarefa, os passos dela e o botão Parar.

O link do painel é particular: quem tiver o link controla o celular enquanto o painel estiver aberto. Ele só funciona no seu computador.

## Rotinas

Você não precisa escrever nada. Depois que o agente fizer uma tarefa no celular, diga a ele:

> Salve isso como uma rotina chamada Relatório da manhã, de segunda a sexta às 9h.

As rotinas só rodam **enquanto o painel estiver aberto e o computador ligado**. Se o horário passou há mais de 15 minutos, a rotina espera o próximo, para não mandar às 15h uma mensagem das 9h.

## O vigia

Quando aparece um captcha, um código de acesso, um pedido de senha ou um aviso de conta limitada, o phone-harness não tenta responder. A rotina pausa, o computador avisa, e ela continua sozinha quando você resolver no celular. Se ninguém resolver em 10 minutos, ela para.

## Usar direto no Claude

- **Claude Code:** `claude mcp add phone -- phone-harness mcp`
- **Claude no computador:** rode `phone-harness mcp --print-config` e cole o resultado no arquivo que o app abre em Settings > Developer > Edit Config.

## Dois ou mais celulares

`phone-harness android` mostra o nome de cada Android. Peça ao agente para usar um deles pelo nome. Tarefas em celulares diferentes podem rodar ao mesmo tempo.

## Privacidade

- O envio de dados de uso para os autores do phone-harness vem **desligado**. Para ligar: `phone-harness config set telemetry true`.
- O histórico fica só no seu computador, e o que foi digitado aparece apenas como quantidade de letras. Para apagar: `phone-harness history clear`.

## Acentos no Android

O Android só aceita acentos e emojis vindos do computador com o app gratuito [ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard) instalado no celular. Com ele instalado, o phone-harness usa e depois volta para o seu teclado.
