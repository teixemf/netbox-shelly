# Instalação e atualização

## Pré-requisitos

Usa um NetBox 4.7.x com PostgreSQL e o worker configurado. O Python tem de cumprir os requisitos do NetBox. Para fontes Git nativas, instala Dulwich no mesmo ambiente Python. Para Branching, escolhe a versão compatível com o NetBox instalado. Usa uma base dedicada para ensaios e verifica a compatibilidade das pré-releases através do workflow do repositório.

## Instalar

Instala a wheel no ambiente Python do NetBox. O exemplo assume uma instalação em `/opt/netbox`.

```sh
/opt/netbox/venv/bin/python -m pip install dulwich ./netbox_shelly-0.6.1-py3-none-any.whl
```

Acrescenta `netbox_shelly` à lista `PLUGINS` do NetBox. Aplica as migrações e recolhe os recursos estáticos antes de reiniciar o serviço web e o worker.

```sh
/opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py migrate --noinput
/opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py collectstatic --noinput
```

O idioma segue a opção nativa de idioma do NetBox. O plugin disponibiliza inglês e português de Portugal. Nas instalações que guardam o idioma `pt`, o catálogo de português usa a variante europeia.

## Configuração do worker

| Opção em `PLUGINS_CONFIG["netbox_shelly"]` | Comportamento |
|---|---|
| `simulate` | `True` força simulação global |
| `reconcile_enabled` | `False` suspende a reconciliação |
| `secret_directory` | Caminho para o diretório de credenciais legível pelo worker |
| `lab_file` | Ficheiro de configuração de um equipamento de laboratório autorizado |

O worker reconcilia a main. Para executar uma reconciliação fora da calendarização periódica, usa `manage.py shelly_reconcile`. A importação usa exclusivamente instantâneos de Data Files entregues por sincronizações nativas concluídas. Configura a frequência da sincronização na própria Data Source.

## Atualizar da 0.5.2

Faz backup e valida um restauro numa base de teste. Consulta o [procedimento de migração](migration.md), instala a wheel e aplica as migrações antes de reiniciar os serviços. Mantém a simulação ativa durante a revisão das associações convertidas.
