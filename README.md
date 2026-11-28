# Igor Santiago Imóveis

Site do corretor Igor Santiago (CRECI-BA 28.140), Feira de Santana, BA.
Gerador estático em Python (stdlib), sem framework, sem dependência.

**Painel de negócio, decisões e roadmap:** vivem no repositório privado `igris-os`,
em `clientes/is-imoveis/`. Este repositório é só o código do site — link único de
verdade para as decisões é o BOARD.md de lá, não aqui.

## Estrutura

```
build_site.py     gerador (lê dados/, escreve publico/)
dados/
  corretor.json   dados do corretor (CRECI, WhatsApp, Instagram, bio)
  imoveis/        uma pasta por imóvel, ficha.md com front-matter + descrição
assets/           CSS, JS, favicon
publico/          saída gerada (não versionada — Netlify gera a cada deploy)
```

## Duas portas (28/11/2026)

O site tem duas entradas, e a capa é só a escolha entre elas:

```
/                    entrada: Comprar ou Alugar, cada palavra em meia tela, foto real atrás
/comprar/            a vitrine: uma casa por tela, só imóvel à venda a partir de R$ 500 mil
/alugar/             a segunda pergunta: para morar ou para o seu negócio
/alugar/morar/       lista de aluguel residencial (o aluguel que também aceita compra fica aqui)
/alugar/comercial/   lista de aluguel comercial
/imovel/<slug>.html  ficha do imóvel (endereço não mudou)
```

- Cada seção é uma pasta com `index.html`. Os endereços ficam em `ROTAS`, no `build_site.py`.
- Os endereços antigos (`comprar.html`, `alugar-residencial.html`, `alugar-sala-comercial.html`)
  redirecionam pelo `netlify.toml`; a lista é `REDIRECIONAMENTOS` e o teste confere os dois.
- O valor mínimo da vitrine é `VITRINE_MINIMO`. Venda abaixo dele não entra em lista nenhuma e
  aparece no `--check`.
- O topo de toda página interna (`cabecalho`) repete Comprar e Alugar, com risco laranja na
  porta atual; dentro de Alugar, a segunda linha marca morar ou negócio.
- A pele (serifa Fraunces, fio de 1px, botão reto, fundo escuro) mora em
  `assets/duas-portas.css`, carregado depois de `styles.css`. O `styles.css` não foi alterado
  e no `script.js` mudou só o observador do preço na ficha (ele mede a linha do preço
  inteira, entre o topo preso e a barra do pé): o que era da
  capa antiga e do cartaz ficou lá sem uso, para uma limpeza posterior, de propósito (menos
  conflito enquanto dois lados mexem no mesmo arquivo).
- Cada imóvel mora numa porta só. Anúncio de venda vai para Comprar; aluguel que também
  aceita compra fica em Alugar, com a marca "também à venda", qualquer que seja o valor.
- O texto de prazo é `resposta_prometida` em `dados/corretor.json` ("Atendimento imediato").
  Nenhuma página diz por quem ou por qual meio o atendimento é feito além do WhatsApp.

Fotos reais: use `importar_fotos.py` para converter um ZIP ou pasta exportados do Google
Fotos. O script reduz as imagens, remove metadados e grava em
`dados/imoveis/<slug>/fotos-tratadas/`, em ordem pelo nome original. Para uma pasta/ZIP:
`python importar_fotos.py caminho/para/album.zip --imovel <slug>`; para processar tudo em
`entrada-fotos/`, use `python importar_fotos.py --entrada`. Originais em
`entrada-fotos/` são ignorados pelo Git. O build mantém o contrato de leitura existente e
copia as fotos para `publico/assets/imoveis/<slug>/`. Sem arquivos, não há bloco de foto
nem carrossel. Sem `ficha.md`, o importador cria uma ficha rascunho a partir de
`dados/_modelo/ficha.md`.
Os testes do importador com ZIP e GPS real de fixture rodam junto da suíte:
`python -m unittest -v test_site.py test_visual.py test_importar.py`.
O retrato usa o caminho local em `corretor.json` → `foto`, dentro de `assets/`.
Não inserir imagens de demonstração para preencher espaços vazios.

Verificação local: `python -m unittest -v test_site.py test_visual.py`.

## Rodar local

```
python build_site.py            # build normal
python build_site.py --check    # lista o que falta preencher
python build_site.py --publicar # build de publicação — recusa se houver imóvel demo
python -m http.server 8000 --directory publico
```

## Deploy

Netlify, ligado a este repositório GitHub. Toda vez que a branch principal
recebe um push, o Netlify roda `python3 build_site.py` e publica `publico/`.
Configuração em `netlify.toml`.

Padrão aprovado para os cartões: mostrar “Você paga por mês: R$ X” com espaço
entre o rótulo e o preço; não repetir “conta detalhada” abaixo das parcelas. O selo
“Powered by Netlify” fica desativado nas configurações do projeto Netlify.

**Enquanto o catálogo tiver imóvel com `demo: true`**, toda página carrega uma barra
vermelha de aviso e leva `noindex`. Isso é intencional — nenhum destes imóveis existe.
