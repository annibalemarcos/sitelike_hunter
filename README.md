# SiteLike Link Hunter

Ferramenta de linha de comando para descobrir sites relacionados a um domínio. Ela consulta o [SiteLike](https://www.sitelike.org/) e o [AlternativeTo](https://alternativeto.net/), reúne links oficiais encontrados e salva os resultados em arquivos de texto.

![Tela inicial e menu do SiteLike Link Hunter](docs/images/menu.svg)

## O que faz

- Pesquisa um domínio ou nome de site, uma lista colada ou um arquivo `.txt` com domínios.
- Consulta SiteLike e AlternativeTo e combina os links encontrados, removendo duplicatas por domínio.
- Para lotes, salva arquivos individuais e relatórios consolidados, com versões completas, limpas e filtradas por domínios comerciais.
- Abre o Chromium visível para acompanhar as páginas. Se detectar CAPTCHA, pode pausar para que a pessoa resolva manualmente; não tenta resolver nem contornar desafios.
- Oferece configurações de pausas, navegador, perfil persistente e espera assistida.

## Capturas de tela

Menu de configurações:

![Menu de configurações](docs/images/configuracoes.svg)

Exemplo ilustrativo da tela de resultados (domínios fictícios):

![Exemplo de resultados](docs/images/resultados.svg)

## Requisitos

- Windows 10 ou 11
- Python 3.10 ou superior
- Acesso à internet para consultar os sites de origem

## Instalação e execução

Na primeira execução, dê duplo clique em `instalar_e_executar.bat`. O script instala as dependências Python e o Chromium do Playwright, se ainda não estiverem instalados, e inicia o app.

Nas próximas vezes, use `executar.bat`.

Também é possível instalar e iniciar pelo terminal:

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
python main.py
```

## Como usar

1. Ao iniciar, revise as opções de configuração. Use as setas para navegar, espaço para marcar ou desmarcar e Enter para continuar. As configurações ficam em `config.json`, criado localmente.
2. Escolha uma opção no menu:
   - **1**: pesquisar um domínio;
   - **2**: colar um lote de domínios ou URLs;
   - **3**: carregar um arquivo `.txt`, com uma entrada por linha ou separada por vírgulas;
   - **4**: abrir as configurações.
3. Acompanhe o Chromium e o terminal durante a consulta. O app pergunta se você quer fazer outra busca ao terminar.

Um nome sem TLD recebe `.io` automaticamente; por exemplo, `Godex` vira `godex.io`. Para outro TLD, informe o domínio completo, como `godex.com`.

## Arquivos gerados

Cada inicialização cria `projetos/run_DD-MM-AAAA_HH-MM-SS/`. Os resultados individuais ficam em `gerais/` e os relatórios de lote em `lotes/`. Os relatórios incluem listas originais, limpas e filtradas por domínios considerados não comerciais.

O filtro comercial é heurístico: pode remover um negócio hospedado em uma plataforma como GitHub ou deixar passar um projeto não comercial com domínio próprio. Confira os resultados antes de usá-los.

Com `export_all_links` ativo, o app também reúne links dos projetos em `todos_links/`. Os dados de busca e o perfil persistente do Chromium são locais e estão excluídos do Git por padrão.

## Configurações

O menu permite alterar a pausa assistida para desafios, reutilizar o perfil do Chromium, reduzir o volume de requisições, ajustar parâmetros avançados e restaurar os valores originais. As mudanças são gravadas em `config.json` imediatamente. Se o arquivo não existir, o app usa os valores padrão definidos no código.

Para restaurar os valores originais sem abrir o menu:

```powershell
python main.py --restaurar-backup
```

## Limitações

- O app depende das páginas públicas e da estrutura atual do SiteLike e do AlternativeTo. Mudanças nesses sites, bloqueios, indisponibilidade ou CAPTCHAs podem reduzir ou impedir os resultados.
- O modo promíscuo pode tentar novamente a busca pelo nome sem o TLD quando a consulta pelo domínio não encontra resultados.
- Os resultados são sugestões de sites relacionados, não uma validação de vínculo comercial ou de propriedade.

## Dependências

- [Playwright](https://playwright.dev/python/)
- [Rich](https://github.com/Textualize/rich)

