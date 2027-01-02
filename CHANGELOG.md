# Changelog

## 0.6.1

- Corrige a abertura da página nativa de uma Data Source no NetBox.
- Simplifica a consulta do seletor de origens e evita ler o catálogo duas vezes ao importar.
- A importação avisa quando a origem está ocupada. A reconciliação volta a verificá-la no ciclo seguinte.

## 0.6.0

- Catálogo de aplicações a partir de Data Sources e Data Files nativos e de um manifesto versionado.
- Revisões imutáveis com proveniência, reutilização por hash e dependências entre componentes.
- Canais de distribuição com subscrições explícitas de equipamentos e seleção em massa com filtros do NetBox.
- Promoções em lote, política de origem explícita e aprovação por outro operador.
- Instalação coordenada em laboratório, reconciliação, registo de conflitos e reposição verificada.
- Migração dos scripts individuais para aplicações de um componente e preservação do histórico anterior.
- Interface de aplicações em inglês e português de Portugal.
