# Migração da 0.5.2 para a 0.6.0

1. Guarda uma cópia da base de dados, dos ficheiros de configuração e do diretório de credenciais. Valida o restauro numa instância de teste.
2. Suspende o worker da instalação que vais atualizar e mantém `simulate=True`. Instala a wheel 0.6.0 e executa as migrações no ambiente de teste primeiro.
3. Revê o catálogo e os canais convertidos, incluindo as opções de instalação e atualização automáticas, antes de reativar a reconciliação.
4. Cria ou escolhe as Data Sources nativas e configura a autenticação no NetBox. Sincroniza. Se o repositório já tiver o novo manifesto, liga a respetiva entrada à aplicação migrada no catálogo. As origens incompatíveis com o backend Git nativo exigem configuração administrativa.
5. Revê as associações equipamento–canal e as revisões autorizadas. Os scripts migrados ficam suspensos para alterações automáticas até validação e remoção explícita da suspensão.

Cada script antigo origina uma aplicação de um componente. O catálogo antigo, os repositórios, os mapeamentos, as versões, as associações, as aprovações e o histórico permanecem nas tabelas da 0.5.2. Os históricos antigos continuam consultáveis nas páginas de Instalações e Promoções. Os conteúdos importados são copiados para revisões. São preservados os parâmetros e referências de credenciais de cada associação, as instalações por equipamento e os últimos slots confirmados. O histórico antigo conserva a política fixa ou automática por script. O canal da 0.6.0 autoriza uma revisão comum por aplicação, pelo que versões fixas que diferiam por equipamento exigem revisão administrativa antes de retomar. Associar um equipamento a um canal com várias aplicações pode dar-lhe novas aplicações pretendidas. As políticas automáticas estão desativadas por defeito e os equipamentos migrados ficam em espera.

A migração é exclusivamente de base de dados e não efetua chamadas aos equipamentos. As credenciais Git e caminhos de cache antigos não são convertidos em configurações de Data Sources. A migração não produz manifestos no Git nem altera repositórios externos. Uma aplicação migrada continua disponível mesmo que a origem antiga não exista.

Para regressar à 0.5.2, para os serviços, restaura a cópia anterior e reinstala a wheel anterior com a configuração preservada. A migração de dados não é reversível por `migrate`. O restauro da base de dados não reverte operações físicas que tenham ocorrido depois da atualização. Verifica o equipamento separadamente se já tiver sido usado fora da simulação.
