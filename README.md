# NetBox Shelly

Plugin independente para gerir a distribuição de scripts para dispositivos Shelly através do NetBox.

O MVP usa **NetBox 4.7.8** e **NetBox Branching 1.2.5**. Com a configuração inicial, todas as instalações são simuladas. Só uma configuração explícita de laboratório permite comunicação RPC em DEV/TST. PRD funciona sempre em simulação neste MVP.

## Iniciar a demonstração

Num computador com Docker, Docker Compose, Git e Python 3, corre:

```sh
make up
make user
make demo
```

O primeiro arranque aplica as migrações do NetBox e pode demorar alguns minutos. Se a tua rede exigir um certificado adicional para aceder ao GitHub ou ao PyPI durante a construção da imagem, usa `make up BUILD_CA_FILE=/caminho/para/ca-certificates.crt`.

Abre [o NetBox local](http://127.0.0.1:8000/plugins/shelly/). O menu **Shelly** dá acesso às associações, ao catálogo e ao histórico. Cada dispositivo tem também um separador **Shelly**. Para testar com outro utilizador, atribui permissões de leitura dos dispositivos, do catálogo e do histórico, e permissões de adição e alteração das associações. Retomar uma instalação exige permissão de alteração do histórico e do dispositivo.

1. Confirma que os cinco dispositivos `shelly-demo-01` a `shelly-demo-05` têm `ha_watchdog` 1.0.0 marcado como simulado.
2. Em **Branching**, cria e activa uma branch. Selecciona três associações para o `ha_watchdog` em **Shelly → Associações → Editar selecção**. Mantém PRD e versão fixa e escolhe 1.1.0. Guarda.
3. Consulta a main. As versões das três associações continuam em 1.0.0 e o histórico mantém as cinco simulações iniciais.
4. Faz merge da branch. No ciclo seguinte do worker devem aparecer três simulações para 1.1.0. A edição directa e a edição em massa de PRD na main apresentam uma página de confirmação.
5. Corre `make test` e `make check`. O primeiro comando executa os testes de interface, Git, RPC simulado e merge. O segundo valida a configuração Compose e as migrações.

O ciclo automático tem um intervalo de cinco minutos. Para colocar uma reconciliação imediata na fila, corre `make sync`. O estado e os registos do job **Sincronizar e reconciliar scripts Shelly** estão em **Operations → Background Jobs**. `make down` termina o ambiente e preserva os volumes. Define `NETBOX_PORT` no ficheiro `.env` para alterar a porta. O Compose usa credenciais locais de desenvolvimento e publica a porta apenas em loopback. Para experimentar sem Branching, define `SHELLY_BRANCHING=0` antes de iniciar um ambiente novo.

## Catálogo Git

Define `SHELLY_GIT_URL` no `.env` para usar outro repositório, e recria os contentores. O padrão é o repositório de demonstração em `development/demo-repo`. Um repositório remoto requer acesso de leitura a partir do worker. Usa um gestor de credenciais ou configura uma chave de leitura no worker se o repositório for privado.

Cada branch `dev`, `tst` e `prd` tem um manifesto `shelly.json` na raiz. Por exemplo:

```json
{
  "scripts": [
    {"name": "diagnostico", "path": "diagnostico.js", "version": "1.1.0"}
  ]
}
```

- O caminho aponta para JavaScript UTF-8 no mesmo commit. O código de laboratório deve ser autónomo e sem segredos.
- Em DEV/TST, a identidade da versão deriva do conteúdo. Um commit apenas de documentação não gera instalações. Por defeito, a associação segue a versão actual do canal.
- Em PRD, publica uma versão explícita `MAJOR.MINOR.PATCH` por script. O importador conserva a primeira versão registada e rejeita alterações ao seu conteúdo. Por defeito, selecciona-se uma versão fixa. A política automática segue a versão publicada na branch PRD, incluindo a que está disponível ao activá-la.
- Cada associação aceita a opção de arranque no boot e pode ser suspensa. Suspender uma associação, retirar um script do manifesto ou remover um dispositivo impede novas instalações. O plugin só remove um slot que acabou de criar, durante a recuperação de uma primeira instalação falhada.

## Ensaio com um Shelly de laboratório

1. Coloca o NetBox numa máquina com acesso ao Shelly de teste e regista o dispositivo com o seu **Primary IPv4**. Consulta a identidade exacta em `/rpc/Shelly.GetDeviceInfo`.
2. Cria o ficheiro local `development/lab.json`, legível pelo utilizador do worker. Mantém este ficheiro fora do Git. O exemplo sem autenticação é:

   ```json
   {
     "address": "192.0.2.10",
     "hardware_id": "shellyplus1-001122334455",
     "scripts": ["diagnostico"]
   }
   ```

   Ajusta os dois valores ao teu dispositivo. Se a autenticação local estiver activa, inclui `user` e `password`. O worker lê as credenciais do ficheiro de laboratório. Em instalações partilhadas, monta-o como segredo de leitura restrita.
3. Define `SHELLY_LAB_FILE=/development/lab.json` no `.env` e corre `make up`. Adiciona o script `diagnostico` ao dispositivo em DEV ou TST. Este script só imprime uma mensagem. Para uma actualização, altera o seu conteúdo na branch correspondente do Git.
4. Verifica no histórico que a instalação correu em modo **Laboratório** e que apresenta a versão confirmada. O nome reservado no Shelly é `nbs-diagnostico`. O worker verifica a identidade antes de escrever e confirma o código e o estado de execução após o envio. Se houver uma colisão com um slot manual, o worker bloqueia a operação.
5. Se o equipamento estiver indisponível antes da escrita, a tentativa fica pendente. Se falhar durante a actualização, o worker tenta restaurar o estado anterior e suspende novas escritas para a associação. Para retomar, verifica primeiro o slot e a configuração no Shelly e usa **Retomar** na tentativa. Após uma interrupção a meio da escrita, pode ser necessário repor o último código confirmado ou remover manualmente o slot que ficou incompleto, dependendo do estado indicado.

O resultado confirmado corresponde à última leitura efectuada numa instalação. A simulação aparece numa coluna separada. O motor de laboratório reutiliza a parte de transporte e envio segmentado de `shelly_scripts/scripts/shelly_cli.py` (revisão `4573eab`), adaptada para o plugin. O projecto original continua com a sua própria CLI.

O MVP usa um worker e serializa a reconciliação. O processamento lê apenas a main e consulta a configuração activa imediatamente antes de iniciar uma escrita. Para suspender todos os jobs Shelly, define `SHELLY_RECONCILE=0` e recria o worker. A configuração de laboratório só admite um endereço IPv4 e uma identidade Shelly. A parametrização do `ha_watchdog` com credenciais, as escritas em PRD, a política «só correcções», os webhooks e a distribuição por lotes ficam para versões seguintes.
