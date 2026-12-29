# NetBox Shelly

O NetBox Shelly 0.6.0 gere aplicações Shelly de um ou vários scripts. O Git fornece o código através das **Data Sources** nativas. O NetBox guarda revisões imutáveis, autoriza a distribuição por canal e regista as operações em cada equipamento.

O plugin requer NetBox 4.7.x e uma versão do Python suportada pelo NetBox. A matriz do repositório inclui o Branching 1.2.0 e 1.2.5 em 4.7.x e a pré-release 4.8.0-beta1 com Branching 1.3.0b1. O Branching é opcional. A validação de novas versões continua através da [matriz de compatibilidade](.github/workflows/compatibility.yml).

- [Instalar e atualizar](docs/installation.md)
- [Migrar da 0.5.2](docs/migration.md)
- [Utilizar o plugin](docs/usage.md)
- [Especificação do manifesto](docs/manifest.md)
- [Manifestos e scripts de exemplo](examples/)
- [Alterações por versão](CHANGELOG.md)

## Demonstração em simulação

```sh
make up
make user
make demo
```

O comando carrega duas aplicações e cinco equipamentos fictícios. Em **Shelly → Instalações**, consulta as operações simuladas. **Operations → Data Sources** mostra a origem Git local criada para a demonstração. O modo global de simulação vem ativo por defeito.
