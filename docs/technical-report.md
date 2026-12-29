# Relatório técnico da versão 0.6.0

## 1. Resumo

A unidade de distribuição passou de script individual para aplicação. O catálogo lê Data Files nativos e guarda revisões distribuíveis imutáveis. A autorização no canal, a subscrição do equipamento e a operação observada são registadas separadamente.

## 2. Arquitetura

O catálogo recebe instantâneos sincronizados pelo NetBox. O reconciliador periódico, executado na main, importa mudanças das aplicações já geridas, avalia os canais e atualiza o estado pretendido de cada instalação. Um bloqueio consultivo do PostgreSQL serializa reconciliações e alterações à configuração do plugin. Os jobs respetivos à sincronização Git continuam a pertencer ao NetBox.

## 3. Modelo de dados

| Modelo | Responsabilidade |
|---|---|
| DataSource e DataFile | Origem e dados sincronizados pelo NetBox |
| Application | Identidade permanente e metadados |
| ApplicationOrigin e Observation | Ligação explícita à fonte e proveniência por sincronização |
| Revision | Definição distribuível, código imutável, versão declarada, número e SHA-256 |
| Channel e ChannelApplication | Políticas e revisão autorizada por aplicação |
| Membership | Associação explícita entre equipamento e canal |
| ApplicationPromotion | Pedido, autorização, decisão e trilho de auditoria |
| Deployment | Revisões pretendida e confirmada, configuração por equipamento e slots geridos |
| Operation | Resultado e fases de uma instalação, atualização, reposição ou desinstalação |

Os componentes são identificadores estáveis dentro de cada aplicação e integram a definição imutável da revisão. Os slots confirmados são registados por identificador de componente. Isto permite comparar revisões sem criar tabelas paralelas para versões de scripts e builds.

## 4. Decisões técnicas

Uma aplicação começa com uma origem e um identificador do manifesto. Outras fontes com branches ou tags do mesmo repositório são vinculadas explicitamente. A observação regista a referência configurada e a data da sincronização. Os Data Files não disponibilizam necessariamente o SHA do commit. O conteúdo da revisão permite verificação e instalação mesmo quando esse SHA é desconhecido.

A leitura do catálogo verifica o estado e a data da origem antes de aceitar o conjunto de ficheiros. Um erro de manifesto impede alterações daquela observação. O SHA-256 abrange apenas a definição distribuível, com serialização canónica documentada.

As operações da 0.6 são submetidas na main. A API publicada é de leitura. As autorizações e revisões de pedidos passam pelas operações da interface e pelos serviços do plugin.

## 5. Funcionalidades reaproveitadas

A implementação conserva o cliente Shelly RPC, o upload segmentado verificado, a gestão de parâmetros, as referências para credenciais, a simulação global, as permissões do NetBox e o bloqueio de reconciliação. As verificações de identidade e o restauro verificado foram adaptados à gestão de vários componentes.

## 6. Funcionalidades retiradas do fluxo normal

Os menus independentes de Repositórios, Mapeamentos e Associações foram substituídos pelas páginas de Data Sources, Canais de distribuição e equipamento. A importação corrente não usa a cache Git própria nem a descoberta de scripts soltos. As tabelas e as páginas de histórico anteriores são mantidas para auditoria e recuperação.

## 7. Funcionalidades implementadas

O percurso inclui descoberta e importação em lote, acompanhamento de uma origem selecionada, canais fixos e manuais, pré-visualização de subscrições filtradas e de promoções em lote, segunda aprovação, identificação de conflitos, parametrização por equipamento, instalação coordenada, verificação de estado e reposição. A interface da gestão de aplicações usa os catálogos de tradução EN e PT. O inglês é o idioma base e a opção portuguesa do NetBox usa a tradução de Portugal.

## 8. Backend Git nativo

O teste cria um repositório com dois commits, uma branch adicional e uma tag. Os Data Files obtidos por sincronizações independentes corresponderam às revisões da branch principal, da branch explícita e da tag introduzida no campo Branch. A autenticação fica a cargo do NetBox. O ambiente de validação usou Dulwich 1.2.22 e um repositório local.

## 9. Migração

As migrações 0006–0008 criam o modelo de aplicações, convertem cada script antigo numa aplicação de um componente e preservam as opções de arranque. Os dois scripts do ambiente 0.5.2 foram convertidos. Os oito registos antigos de instalações ficaram disponíveis e a migração gerou zero operações novas. As instalações convertidas ficam em espera e as políticas automáticas começam desativadas. A intervenção sobre Data Sources, quando necessária, é administrativa.

## 10. Limites conhecidos

- O executor físico requer o equipamento explicitamente autorizado na configuração de laboratório existente. O modo global de simulação vem ativo.
- O NetBox verifica código, presença, execução e configuração de arranque. Esses sinais podem não detetar uma falha funcional da aplicação.
- O Shelly não oferece uma transação multi-script. A reposição após falha preserva e verifica o inventário e os componentes anteriores quando possível. Se a verificação falhar, a instalação fica em intervenção.
- A desinstalação é explícita. Uma associação removida só altera a intenção. Revisões e objetos referenciados pelo histórico são protegidos contra eliminação.
- A interface de histórico da 0.5.2 conserva os textos históricos já guardados, incluindo mensagens no idioma original. Os catálogos de tradução abrangem o fluxo novo.
- A resolução de pedidos 0.6 na main é deliberada. A preparação e ativação de promoções 0.6 dentro de uma branch do NetBox não foi implementada.

## 11. Riscos e mitigação

Os ficheiros vêm da Data Source nativa. O plugin valida caminhos relativos e só lê Data Files da fonte selecionada. O modelo Data File não expõe o modo do ficheiro ou a proveniência de uma ligação simbólica. A seleção de origens deve ficar com administradores de confiança e o processo do NetBox deve ter acesso restrito ao sistema de ficheiros. O plugin não executa JavaScript no servidor. As credenciais são resolvidas no worker e só entram no código que o próprio Shelly recebe. O histórico regista metadados e impressões dos conteúdos. A recuperação física após uma operação interrompida requer validação de slots antes de levantar a suspensão.

## 12. Validação executada

- NetBox 4.7.8 e Branching 1.2.5. Suite completa com 37 testes, incluindo regressões da 0.5.2.
- NetBox 4.7.0 e Branching 1.2.0. Suite de aplicações com 11 testes, executada a partir da wheel instalada.
- NetBox 4.8.0-beta1 e Branching 1.3.0b1. Suite de aplicações com 11 testes numa base atualizada.
- A demonstração a partir da wheel instalada sincronizou Git nativo, importou duas aplicações e produziu dez operações simuladas em cinco equipamentos.
- A suite verificou manifestos, isolamento e reutilização das revisões, fontes falhadas, associação explícita, conflitos, aprovação, API só de leitura, migração representativa e recuperação num Shelly fictício.

## 13. Validação por completar

A matriz completa de todos os patches 4.7 e versões finais 4.8 e 5.0 não foi executada neste ambiente. A configuração de CI permite testar essas combinações. Não foram efetuadas operações físicas nem foi verificada a autenticação de um repositório remoto privado.

## 14. Issues GitHub

- [#1 · Support locally defined applications without a repository manifest](https://github.com/teixemf/netbox-shelly/issues/1)
- [#2 · Add support for additional languages](https://github.com/teixemf/netbox-shelly/issues/2)

## 15. Pacote

`dist/netbox_shelly-0.6.0-py3-none-any.whl`

## 16. Instalação e atualização

Consulta o [guia de instalação](installation.md), o [procedimento de migração](migration.md), o [manual de utilização](usage.md) e a [especificação do manifesto](manifest.md). A wheel foi construída localmente.

## 17. Decisões administrativas

Antes de permitir operações físicas, confirma quais Data Sources pertencem à mesma aplicação, quais instalações migradas podem sair da suspensão e quais canais autorizam a instalação inicial, a atualização e a desinstalação. Para avaliar o comportamento em equipamento real, escolhe um Shelly de laboratório e confirma o procedimento de recuperação e a ordem de arranque exigida pela aplicação.
