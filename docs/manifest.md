# Manifesto de aplicações NetBox Shelly

O ficheiro obrigatório para descobrir aplicações é `shelly-applications-manifest.json`, na raiz da Data Source. É uma especificação do NetBox Shelly. O [JSON Schema v1](../netbox_shelly/schemas/shelly-applications-manifest-v1.json) é a referência de campos e tipos. Os [exemplos](../examples/) incluem duas aplicações, uma com um componente e outra com três.

| Âmbito | Campos obrigatórios | Campos opcionais |
|---|---|---|
| Manifesto | `schema_version` igual a 1, `applications` | — |
| Aplicação | `id`, `title`, `version`, `components` | `description`, `tags`, `doc`, `compatibility`, `parameters` |
| Componente | `id`, `fname` | `depends_on`, `start_on_boot` |
| Compatibilidade | — | `models`, `generations`, `min_firmware` |
| Parâmetro | `type` | `required`, `secret`, `default`, `description` |

Os ficheiros referenciados são relativos à raiz e têm de existir nos Data Files sincronizados. Os scripts usam UTF-8 e a extensão `.js`. Os identificadores são estáveis e únicos no seu âmbito. Cada dependência aponta para um componente da mesma aplicação. O plugin rejeita ciclos e inicia primeiro as dependências. A ordem declarada desempata componentes independentes. Todos os componentes instalam no mesmo equipamento.

Para compatibilidade, especifica o código `model` reportado pelo RPC Shelly, as gerações permitidas ou uma versão mínima de firmware `X.Y.Z`. O worker confirma estes dados antes da escrita real. Para parâmetros, usa os tipos `string`, `integer`, `number` e `boolean`. Uma referência de credencial corresponde a um parâmetro `string` com `secret: true`, sem valor predefinido. Os scripts acedem aos valores através de `SHELLY_PARAMS`. A política de parâmetro obrigatório aplica-se a cada equipamento.

Recomenda-se SemVer para a versão declarada. A mesma versão pode ter várias revisões, por exemplo `2.4.0-dev r1` e `2.4.0-dev r2`. A revisão guarda uma definição JSON em ASCII, com chaves ordenadas e separadores compactos. O SHA-256 cobre a versão declarada, a ordem de instalação, os identificadores e caminhos dos componentes, o código integral, as dependências, o arranque, a compatibilidade e as definições distribuíveis dos parâmetros. Título, descrição, documentação, descrições de parâmetros, tags, datas, credenciais e valores por equipamento ficam fora do hash.

Uma revisão já conhecida é reutilizada se o conteúdo regressar. As observações guardam a origem, a data sincronizada e a referência configurada quando disponível. O backend nativo do NetBox entrega ficheiros e pode não expor o SHA do commit ao plugin. A identidade inicial é a combinação da Data Source e do identificador no manifesto. Para usar outras branches ou tags da mesma aplicação, associa expressamente outra Data Source com o mesmo identificador à aplicação existente no catálogo.

O catálogo valida o manifesto inteiro antes de importar. Ficheiros desaparecidos, manifestos inválidos e sincronizações incompletas preservam as revisões anteriores. Uma aplicação nunca é autorizada num canal apenas por ser encontrada ou importada.
