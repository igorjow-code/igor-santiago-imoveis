#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gerador do site Igor Santiago Imoveis.

Le os dados em dados/ e escreve HTML estatico em publico/.
Python 3.11, stdlib apenas (convencao do repo, ver CLAUDE.md).

Uso:
    python build_site.py            build normal (permite imovel demo)
    python build_site.py --check    so lista o que falta, nao escreve nada
    python build_site.py --publicar build de publicacao: RECUSA se houver imovel demo
"""

from __future__ import annotations

import html
import hashlib
import json
import re
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
DADOS = ROOT / "dados"
ASSETS = ROOT / "assets"
PASSEIOS = ROOT / "passeios"  # cada pasta vira uma página do site: passeios/terra-azul/ -> /terra-azul/
SAIDA = ROOT / "publico"
SITEMAP_STATE = DADOS / "sitemap-state.json"

PENDENTE = "__PENDENTE_IGOR__"

# Centro aproximado de cada bairro (não o endereço exato do imóvel — por
# padrão de privacidade do setor, a localização pública é por bairro).
# Geocodificado uma vez via Nominatim/OpenStreetMap (12/09/2026); bairro sem
# entrada aqui simplesmente não mostra mapa, em vez de adivinhar coordenada.
COORDENADAS_BAIRRO = {
    # Nominatim, 17/09/2026: node 1778006256, Centro (suburb).
    "Centro|Feira de Santana": (-12.2565682, -38.9648737),
    "Santa Mônica|Feira de Santana": (-12.2615379, -38.9385258),
    "Muchila|Feira de Santana": (-12.2705727, -38.9684344),
    "Sim|Feira de Santana": (-12.2512799, -38.9260106),
    "Ponto Central|Feira de Santana": (-12.2526425, -38.9520510),
    "Brasília|Feira de Santana": (-12.2666487, -38.9505934),
    # Nominatim, 26/11/2026: node 1671984061, Capuchinhos (suburb).
    "Capuchinhos|Feira de Santana": (-12.2588706, -38.9468529),
    # Sem entrada, de propósito (26/11/2026): "35º BI" não tem ponto de bairro no
    # Nominatim e "Getúlio Vargas" é avenida, não bairro. Não adivinhar coordenada.
}


def mapa_bairro_arquivo(chave: str) -> Path:
    """Imagem fixa do mapa de um bairro ("Bairro|Cidade"), gerada por gerar_mapas.py."""
    nome = re.sub(r"[^a-z0-9]+", "-", _sem_acento(chave.lower())).strip("-")
    return ASSETS / "mapas" / f"{nome}.webp"

# Campos que toda ficha precisa ter para virar pagina.
OBRIGATORIOS = ("slug", "titulo", "operacao", "finalidade", "tipo", "bairro", "cidade", "preco")
NUMERICOS = ("area", "area_terreno", "quartos", "suites", "vagas",
             "preco", "preco_venda", "condominio", "iptu", "caucao_meses")
# Metragem aceita vírgula decimal ("236,91"); os demais continuam inteiros.
DECIMAIS = ("area", "area_terreno")
BOOLEANOS = ("destaque", "demo", "rascunho")
ALIASES = {"aluguel": "preco", "valor_aluguel": "preco", "taxa_condominio": "condominio"}
DATAS = ("disponivel_a_partir",)
LISTAS = ("garantias", "contas_inclusas", "fotos_cartaz")
ENUMS = {"operacao": {"locacao", "venda"},
         "finalidade": {"residencial", "comercial"},
         "situacao": {"disponivel", "reservado", "alugado", "vendido"},
         "mobiliado": {"sim", "nao", "semi"},
         "aceita_pet": {"sim", "nao", "consultar"}}

# Duas portas (28/11/2026): o site tem duas entradas, Comprar e Alugar, e dentro de
# Alugar uma segunda pergunta (morar ou negócio). Cada seção é uma pasta com index.html:
# o endereço termina em barra e funciona em qualquer hospedagem, sem regra de servidor.
ROTAS = {"comprar": "comprar/", "alugar": "alugar/",
         "residencial": "alugar/morar/", "comercial": "alugar/comercial/"}
# Endereço antigo -> novo. Quem redireciona é o netlify.toml (o teste confere os dois).
REDIRECIONAMENTOS = {"comprar.html": "comprar/",
                     "alugar-residencial.html": "alugar/morar/",
                     "alugar-sala-comercial.html": "alugar/comercial/"}
# A porta Comprar é a vitrine: só entra imóvel à venda a partir deste valor.
VITRINE_MINIMO = 500_000


def prefixo_de(caminho: str) -> str:
    """Caminho de volta à raiz a partir de uma página: 'alugar/morar/' -> '../../'."""
    return "../" * caminho.count("/")


def arquivo_de(caminho: str) -> str:
    """Arquivo que o build grava para um endereço: 'comprar/' -> 'comprar/index.html'."""
    return caminho + "index.html" if caminho.endswith("/") else caminho


# --------------------------------------------------------------------------
# leitura dos dados
# --------------------------------------------------------------------------

def ler_corretor() -> dict:
    with (DADOS / "corretor.json").open(encoding="utf-8") as fh:
        return json.load(fh)


def ler_ficha(caminho: Path) -> dict:
    """Front-matter entre '---' + corpo em secoes '##'."""
    texto = caminho.read_text(encoding="utf-8")
    if not texto.startswith("---"):
        raise ValueError(f"{caminho}: falta o front-matter entre ---")

    _, bruto, corpo = texto.split("---", 2)

    dados: dict = {}
    for linha in bruto.strip().splitlines():
        if not linha.strip() or ":" not in linha:
            continue
        chave, valor = linha.split(":", 1)
        dados[chave.strip()] = valor.strip()

    origens = {}
    for alias, chave in ALIASES.items():
        if alias in dados:
            if chave in dados and dados[chave] != dados[alias]:
                raise ValueError(f"{caminho}: campos '{alias}' e '{chave}' conflitantes")
            dados[chave] = dados.pop(alias)
            origens[chave] = alias
    _coerce(dados, caminho, origens)
    if not dados.get("finalidade"):
        dados["finalidade"] = ("comercial" if dados.get("tipo") in
                               {"Sala comercial", "Loja", "Ponto comercial", "Galpão"}
                               else "residencial")

    dados.update(_secoes(corpo))
    dados["_arquivo"] = caminho
    return dados


def _coerce(dados: dict, caminho: Path, origens: dict | None = None) -> None:
    for chave in NUMERICOS:
        valor = dados.get(chave, "")
        if valor != "":
            try:
                if chave in DECIMAIS and re.fullmatch(r"\d+,\d{1,2}", str(valor)):
                    dados[chave] = float(str(valor).replace(",", "."))
                else:
                    dados[chave] = int(valor)
            except (ValueError, TypeError) as exc:
                nome = (origens or {}).get(chave, chave)
                raise ValueError(f"{caminho}: campo '{nome}' = {valor!r} não é número inteiro") from exc
        elif chave in dados:
            dados.pop(chave)
    for chave in BOOLEANOS:
        dados[chave] = str(dados.get(chave, "false")).lower() == "true"
    for chave in DATAS:
        valor = dados.get(chave)
        if valor:
            try:
                dados[chave] = date.fromisoformat(valor)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{caminho}: campo '{chave}' = {valor!r} não é data ISO válida") from exc
    for chave in LISTAS:
        dados[chave] = [v.strip() for v in dados.get(chave, "").split(",") if v.strip()]


def _secoes(corpo: str) -> dict:
    """Separa '## Descricao', '## Destaques' e '## Duvidas comuns'."""
    saida = {"descricao": "", "destaques": [], "duvidas": []}
    atual = None
    pergunta = None

    for linha in corpo.splitlines():
        cabecalho = re.match(r"^##\s+(.*)$", linha)
        if cabecalho and not linha.startswith("###"):
            nome = _sem_acento(cabecalho.group(1)).lower()
            atual = ("descricao" if "descri" in nome
                     else "destaques" if "destaque" in nome
                     else "duvidas" if "duvida" in nome
                     else None)
            pergunta = None
            continue

        if atual == "descricao":
            saida["descricao"] += linha + "\n"
        elif atual == "destaques" and linha.strip().startswith("- "):
            saida["destaques"].append(linha.strip()[2:].strip())
        elif atual == "duvidas":
            titulo = re.match(r"^###\s+(.*)$", linha)
            if titulo:
                pergunta = {"pergunta": titulo.group(1).strip(), "resposta": ""}
                saida["duvidas"].append(pergunta)
            elif pergunta is not None:
                pergunta["resposta"] += linha + "\n"

    saida["descricao"] = _paragrafos(saida["descricao"])
    for item in saida["duvidas"]:
        item["resposta"] = " ".join(item["resposta"].split())
    return saida


def _sem_acento(texto: str) -> str:
    tabela = str.maketrans("áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ",
                           "aaaaaeeeeiiiiooooouuuucAAAAAEEEEIIIIOOOOOUUUUC")
    return texto.translate(tabela)


def _paragrafos(bruto: str) -> list[str]:
    return [" ".join(bloco.split())
            for bloco in bruto.strip().split("\n\n") if bloco.strip()]


def ler_imoveis(incluir_rascunhos: bool = False) -> list[dict]:
    pasta = DADOS / "imoveis"
    if not pasta.is_dir():
        return []
    imoveis = [ler_ficha(f / "ficha.md")
               for f in sorted(pasta.iterdir())
               if not f.name.startswith("_") and (f / "ficha.md").is_file()]
    if not incluir_rascunhos:
        imoveis = [i for i in imoveis if not i.get("rascunho")]
    imoveis.sort(key=lambda i: (i.get("operacao") != "locacao",
                               i.get("preco", 0) if i.get("operacao") == "locacao"
                               else -i.get("preco", 0)))
    return imoveis


# --------------------------------------------------------------------------
# formatacao
# --------------------------------------------------------------------------

def e(valor) -> str:
    return html.escape(str(valor), quote=True)


def moeda(valor: int) -> str:
    return "R$ " + f"{valor:,}".replace(",", ".")


def metragem(valor) -> str:
    """236.91 -> '236,91'; 200 -> '200'. Nunca arredonda a área informada."""
    if isinstance(valor, float) and not valor.is_integer():
        return f"{valor:.2f}".rstrip("0").replace(".", ",")
    return str(int(valor))


def preco_rotulo(imovel: dict) -> str:
    if imovel.get("operacao") == "locacao":
        return 'Aluguel ' + moeda(imovel["preco"]) + '<span class="por-mes">/mês</span>'
    return moeda(imovel["preco"])


def wa_link(corretor: dict, mensagem: str) -> str:
    return f"https://wa.me/{corretor['whatsapp_e164']}?text={quote(mensagem)}"


def wa_imovel(corretor: dict, imovel: dict) -> str:
    msg = (f"Olá, Igor. Vi no seu site o imóvel \"{imovel['titulo']}\" "
           f"({preco_texto(imovel)}) e gostaria de agendar uma visita.")
    if imovel.get("situacao") == "reservado":
        msg = f'Olá, Igor. Quero ser avisado quando liberar o imóvel "{imovel["titulo"]}".'
    return wa_link(corretor, msg)


def preco_texto(imovel: dict) -> str:
    base = moeda(imovel["preco"])
    return "Aluguel " + base + "/mês" if imovel["operacao"] == "locacao" else base


def custo_mensal(imovel: dict) -> int:
    # Encargos incluídos no aluguel não podem ser cobrados duas vezes.
    inclusas = imovel.get("contas_inclusas", [])
    condominio = 0 if "condominio" in inclusas else imovel.get("condominio", 0)
    iptu = 0 if "iptu" in inclusas else imovel.get("iptu", 0) // 12
    return imovel["preco"] + condominio + iptu


def data_br(d: date) -> str:
    meses = ("janeiro", "fevereiro", "março", "abril", "maio", "junho",
             "julho", "agosto", "setembro", "outubro", "novembro", "dezembro")
    return f"{'1º' if d.day == 1 else d.day} de {meses[d.month - 1]}"


def disponibilidade(imovel: dict, hoje: date | None = None) -> str:
    d = imovel.get("disponivel_a_partir")
    if not d or d < (hoje or date.today()) or imovel.get("situacao") in {"alugado", "vendido"}:
        return ""
    return f"Disponível a partir de {data_br(d)} de {d.year}"


def specs(imovel: dict) -> list[tuple[str, str]]:
    itens: list[tuple[str, str]] = []
    if imovel.get("area"):
        itens.append(("Área construída", f"{metragem(imovel['area'])} m²"))
    elif imovel.get('area_referencia'):
        itens.append(('Área da planta padrão', imovel['area_referencia']))
    if imovel.get("area_terreno"):
        itens.append(("Terreno", f"{metragem(imovel['area_terreno'])} m²"))
    if imovel.get("quartos") and imovel.get("finalidade") != "comercial":
        itens.append(("Quartos", str(imovel["quartos"])))
    if imovel.get("suites") and imovel.get("finalidade") != "comercial":
        itens.append(("Suítes", str(imovel["suites"])))
    if imovel.get("vagas"):
        itens.append(("Vagas", str(imovel["vagas"])))
    if imovel.get("condominio"):
        itens.append(("Condomínio", moeda(imovel["condominio"]) + "/mês"))
    if imovel.get("iptu"):
        itens.append(("IPTU", moeda(imovel["iptu"]) + "/ano"))
    rotulos = {"sim": "Sim", "nao": "Não", "semi": "Semimobiliado", "consultar": "Consultar"}
    for chave, rotulo in (("mobiliado", "Mobiliado"), ("aceita_pet", "Aceita pet")):
        if imovel.get(chave):
            itens.append((rotulo, rotulos.get(imovel[chave], imovel[chave])))
    if imovel.get("garantia_detalhe"):
        itens.append(("Garantia", imovel["garantia_detalhe"]))
    elif imovel.get("garantias"):
        nomes = {"seguro-fianca": "seguro-fiança", "caucao": "caução", "agua": "água",
                 "condominio": "condomínio", "iptu": "IPTU"}
        itens.append(("Garantias aceitas", ", ".join(
            nomes.get(v, v) for v in imovel["garantias"])))
    if imovel.get("contas_inclusas"):
        nomes = {"seguro-fianca": "seguro-fiança", "caucao": "caução", "agua": "água",
                 "condominio": "condomínio", "iptu": "IPTU"}
        itens.append(("Contas inclusas", ", ".join(
            nomes.get(v, v) for v in imovel["contas_inclusas"])))
    return itens


def resumo(imovel: dict) -> str:
    partes = []
    if imovel.get("area"):
        partes.append(f"{metragem(imovel['area'])} m²")
    if imovel.get("quartos") and imovel.get("finalidade") != "comercial":
        quartos = imovel["quartos"]
        partes.append(f"{quartos} {'quarto' if quartos == 1 else 'quartos'}")
    if imovel.get("suites") and imovel.get("finalidade") != "comercial":
        suites = imovel["suites"]
        partes.append(f"{suites} {'suíte' if suites == 1 else 'suítes'}")
    if imovel.get("vagas"):
        partes.append(f"{imovel['vagas']} {'vaga' if imovel['vagas'] == 1 else 'vagas'}")
    return " · ".join(partes)


# --------------------------------------------------------------------------
# blocos de HTML
# --------------------------------------------------------------------------

def reveal(n: int = 0, passo_ms: int = 80) -> str:
    """Atributo de revelação escalonada: n-ésimo elemento de um grupo visual.
    Sem JS ou com "reduzir movimento", não faz nada (ver script no <head>)."""
    return f'data-reveal style="--atraso:{n * passo_ms}ms"'


def fotos_imovel(imovel: dict) -> list[Path]:
    """Fotos reais exportadas: pasta fotos-tratadas ao lado da ficha."""
    ficha = imovel.get("_arquivo")
    if not ficha:
        return []
    pasta = Path(ficha).parent / "fotos-tratadas"
    if not pasta.is_dir():
        return []
    return [f for f in sorted(pasta.iterdir()) if f.is_file() and not f.is_symlink()
            and f.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]


def dimensoes_imagem(arquivo: Path) -> tuple[int, int] | None:
    """Lê dimensões PNG/JPEG/WebP sem pacote de imagem no build do Netlify."""
    try:
        with arquivo.open("rb") as imagem:
            inicio = imagem.read(32)
            if inicio.startswith(b"\x89PNG\r\n\x1a\n") and len(inicio) >= 24:
                import struct
                return struct.unpack(">II", inicio[16:24])
            if inicio[:4] == b"RIFF" and inicio[8:12] == b"WEBP":
                import struct
                tipo, tamanho = inicio[12:16], int.from_bytes(inicio[16:20], "little")
                dados = inicio[20:20 + min(tamanho, 10)]
                if tipo == b"VP8X" and len(dados) >= 10:
                    largura = 1 + int.from_bytes(dados[4:7], "little")
                    altura = 1 + int.from_bytes(dados[7:10], "little")
                    return largura, altura
                if tipo == b"VP8L" and len(dados) >= 5 and dados[0] == 0x2F:
                    bits = int.from_bytes(dados[1:5], "little")
                    return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
                if tipo == b"VP8 " and len(dados) >= 10 and dados[3:6] == b"\x9d\x01\x2a":
                    largura = int.from_bytes(dados[6:8], "little") & 0x3FFF
                    altura = int.from_bytes(dados[8:10], "little") & 0x3FFF
                    return largura, altura
                return None
            if inicio[:2] != b"\xff\xd8":
                return None
            marcadores_sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6,
                              0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
            imagem.seek(2)
            while True:
                byte = imagem.read(1)
                if not byte:
                    return None
                if byte != b"\xff":
                    continue
                while byte == b"\xff":
                    byte = imagem.read(1)
                if not byte:
                    return None
                marcador = byte[0]
                if marcador in {0xD8, 0xD9}:
                    continue
                tamanho_bytes = imagem.read(2)
                if len(tamanho_bytes) != 2:
                    return None
                tamanho = int.from_bytes(tamanho_bytes, "big")
                if marcador in marcadores_sof:
                    dados = imagem.read(5)
                    if len(dados) != 5:
                        return None
                    altura = int.from_bytes(dados[1:3], "big")
                    largura = int.from_bytes(dados[3:5], "big")
                    return (largura, altura) if largura and altura else None
                if marcador == 0xDA:
                    return None
                imagem.seek(tamanho - 2, 1)
    except OSError:
        return None


def foto_url(imovel: dict, foto: Path, prefixo: str = "") -> str:
    return prefixo + "assets/imoveis/" + quote(imovel["slug"], safe="") + "/" + quote(foto.name)


def foto_card_url(imovel: dict, foto: Path, prefixo: str = "") -> str:
    miniatura = foto.parent / "_miniaturas" / "capa.webp"
    if miniatura.is_file():
        return prefixo + "assets/imoveis/" + quote(imovel["slug"], safe="") + "/capa.webp"
    return foto_url(imovel, foto, prefixo)


def retrato(corretor: dict, classe: str = "sobre-retrato") -> str:
    valor = corretor.get("foto", PENDENTE)
    if not valor or valor == PENDENTE:
        return ""
    arquivo = (ROOT / valor).resolve()
    if not arquivo.is_relative_to(ASSETS.resolve()) or not arquivo.is_file():
        return ""
    url = quote(arquivo.relative_to(ROOT).as_posix(), safe="/")
    dimensoes = dimensoes_imagem(arquivo)
    tamanho_html = (f'width="{dimensoes[0]}" height="{dimensoes[1]}" '
                    if dimensoes else "")
    return (f'<img class="{classe}" src="{e(url)}" {tamanho_html}'
            'alt="Igor Santiago, corretor de imóveis" loading="lazy" />')


def barra_demo(imoveis: list[dict]) -> str:
    if not any(i.get("demo") for i in imoveis):
        return ""
    return ('<div class="barra-demo" role="status">PRÉVIA — imóveis de demonstração. '
            'Nenhum destes imóveis existe. Não publicar.</div>')


def marca_simbolo(prefixo: str = "") -> str:
    return f'<img class="marca-simbolo" src="{prefixo}assets/simbolo-64.png" alt="" width="28" height="32" />'


def cabecalho(corretor: dict, ativo: str, prefixo: str, porta: str = "", sub: str = "") -> str:
    """Topo das duas portas (28/11/2026). Em cima, a marca e a conversa; logo abaixo, a
    placa com Comprar e Alugar, com risco laranja na porta em que a pessoa está, e dentro
    de Alugar a segunda linha (morar ou negócio). A capa não leva placa: ela é a escolha.
    `porta`: "comprar" ou "alugar"; `sub`: "residencial" ou "comercial" (chaves de ROTAS)."""
    wa = e(wa_link(corretor, corretor["mensagem_whatsapp_geral"]))

    def link(chave: str, rotulo: str, marcada: bool) -> str:
        atual = ""
        if marcada:
            atual = ' aria-current="page"' if ativo == ROTAS[chave] else ' aria-current="true"'
        return f'<a href="{prefixo}{ROTAS[chave]}"{atual}>{rotulo}</a>'

    placa = ""
    if ativo != "index.html":
        segunda = ""
        # na pergunta "alugar para quê?" a segunda linha não aparece: a página é a escolha
        if porta == "alugar" and ativo != ROTAS["alugar"]:
            segunda = ('<div class="subportas">'
                       + link("residencial", ALUGAR["residencial"]["rotulo"], sub == "residencial")
                       + link("comercial", ALUGAR["comercial"]["rotulo"], sub == "comercial")
                       + '</div>')
        placa = ('<nav class="placa" aria-label="Principal"><div class="portas">'
                 + link("comprar", "Comprar", porta == "comprar")
                 + link("alugar", "Alugar", porta == "alugar") + f'</div>{segunda}</nav>')
    return f"""<header class="topo">
  <div class="topo-linha">
    <a class="marca" href="{prefixo}index.html">
      {marca_simbolo(prefixo)}
      <span class="marca-nome">Igor Santiago</span>
    </a>
    <a class="falar" href="{wa}" target="_blank" rel="noopener">Falar com Igor</a>
  </div>
  {placa}
</header>"""


def rodape(corretor: dict, prefixo: str) -> str:
    insta = e(corretor["instagram"])
    return f"""<footer class="rodape">
  <div class="wrap rodape-grade">
    <div>
      <p class="rodape-marca">
        {marca_simbolo(prefixo)}
        Igor Santiago
      </p>
      <p class="rodape-pos">{e(corretor['posicionamento'])}</p>
    </div>
    <nav class="rodape-links" aria-label="Rodapé">
      <a href="{prefixo}{ROTAS['comprar']}">Comprar</a>
      <a href="{prefixo}{ROTAS['residencial']}">Alugar para morar</a>
      <a href="{prefixo}{ROTAS['comercial']}">Alugar para o seu negócio</a>
      <a href="{prefixo}administracao.html">Anunciar imóvel</a>
      <a href="{prefixo}sobre.html">Sobre o corretor</a>
      <a href="{prefixo}privacidade.html">Privacidade</a>
    </nav>
    <div class="rodape-contato">
      <a href="{e(wa_link(corretor, corretor['mensagem_whatsapp_geral']))}"
         target="_blank" rel="noopener">{e(corretor['whatsapp_exibicao'])}</a>
      <a href="https://instagram.com/{insta}" target="_blank" rel="noopener">@{insta}</a>
      <p>{e(corretor['atuacao'])}</p>
    </div>
  </div>
  <div class="wrap rodape-legal">
    <p class="assinatura"><span><strong>{e(corretor['nome_pessoa'])}</strong></span><i> · </i><span>{e(corretor['titulo_profissional'])}</span><i> · </i><span><strong>{e(corretor['creci'])}</strong></span></p>
    <p class="mini">Imagens e informações sujeitas a conferência em visita. Valores de
       condomínio e IPTU informados pelo proprietário e confirmados na documentação.</p>
  </div>
</footer>"""


def wa_fixo(corretor: dict, mensagem: str, imovel: dict | None = None, rotulo: str = "") -> str:
    """Barra de conversa presa ao pé da tela do celular. Na ficha leva o valor e a visita;
    com `rotulo` (listas de aluguel) é um botão na largura da tela, com o convite da página."""
    if rotulo and not imovel:
        return (f'<div class="barra-mobile barra-mobile--larga"><a class="btn btn-wa" '
                f'href="{e(wa_link(corretor, mensagem))}" target="_blank" rel="noopener">{e(rotulo)}</a></div>')
    valor = ""
    if imovel:
        locacao = imovel["operacao"] == "locacao"
        total = custo_mensal(imovel) if locacao else imovel["preco"]
        valor = (f'<div class="barra-mobile-custo"><strong>{moeda(total)}{"<small>/mês</small>" if locacao else ""}</strong>'
                 f'<span>{"com os encargos informados" if locacao else "valor de venda"}</span></div>')
        mensagem = (f'Olá, Igor. Vi o imóvel "{imovel["titulo"]}" por {moeda(total)}'
                    + ("/mês com os encargos informados. " if locacao else ". ")
                    + ("Quero ser avisado quando liberar." if imovel.get("situacao") == "reservado"
                       else "Quero agendar uma visita."))
    return (f'<div class="barra-mobile">{valor}<a class="btn btn-wa" '
            f'href="{e(wa_link(corretor, mensagem))}" target="_blank" rel="noopener">'
            f'{("Avisar quando liberar" if imovel.get("situacao") == "reservado" else "Agendar visita") if imovel else "Falar com Igor"}</a></div>')


def pagina(titulo: str, descricao: str, corpo: str, corretor: dict,
           imoveis: list[dict], ativo: str, prefixo: str = "",
           mensagem_wa: str | None = None, extra_js: str = "",
           publicar: bool = False, jsonld: str = "", no_pagina: str | None = None,
           imovel: dict | None = None, preload: str = "",
           social: tuple[str, str] | None = None, pele: str = "",
           porta: str = "", sub: str = "", barra: str | None = "") -> str:
    """`pele`: nome da página que já usa a pele "Marca forte" (classe pagina-capa, que
    nasceu na capa e hoje é a pele do site). Vazio = pele anterior, até a página ser refeita.
    `porta` e `sub`: o que a placa do topo marca (ver cabecalho).
    `barra`: convite do botão preso ao pé da tela no celular; None = página sem barra
    (a capa e as telas de escolha já são o próprio convite)."""
    mensagem_wa = mensagem_wa or corretor["mensagem_whatsapp_geral"]
    no_pagina = no_pagina or ativo or "404.html"
    indexar = publicar and no_pagina not in {"obrigado.html", "404.html"}
    base = corretor["site_url"].rstrip("/")
    caminho_canonico = "" if no_pagina == "index.html" else no_pagina
    canonical = base + "/" + caminho_canonico
    imagem = base + "/assets/simbolo.png"
    imagem_alt = corretor["nome_marca"]
    if imovel:
        fotos = fotos_imovel(imovel)
        if fotos:
            imagem = base + "/" + foto_url(imovel, fotos[0])
            imagem_alt = f"{imovel['tipo']} em {imovel['bairro']}, {imovel['cidade']}"
    if social:
        imagem, imagem_alt = social
    primeira_foto = fotos_imovel(imovel)[:1] if imovel else []
    preload_imagem = (f'<link rel="preload" as="image" href="{e(foto_url(imovel, primeira_foto[0], prefixo))}" fetchpriority="high" />'
                      if primeira_foto else '' if imovel else
                      f'<link rel="preload" as="image" href="{e(prefixo + preload)}" fetchpriority="high" />'
                      if preload else '')
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{e(titulo)}</title>
<meta name="description" content="{e(descricao)}" />
<meta name="theme-color" content="#0a0a0a" />
<meta name="robots" content="{'index, follow' if indexar else 'noindex, nofollow'}" />
{verificacao_busca() if publicar else ''}
<link rel="canonical" href="{e(canonical)}" />
<meta property="og:type" content="website" />
<meta property="og:site_name" content="{e(corretor['nome_marca'])}" />
<meta property="og:locale" content="pt_BR" />
<meta property="og:title" content="{e(titulo)}" />
<meta property="og:description" content="{e(descricao)}" />
<meta property="og:url" content="{e(canonical)}" />
<meta property="og:image" content="{e(imagem)}" />
<meta property="og:image:alt" content="{e(imagem_alt)}" />
<meta name="twitter:card" content="summary_large_image" />
<meta name="twitter:title" content="{e(titulo)}" />
<meta name="twitter:description" content="{e(descricao)}" />
<meta name="twitter:image" content="{e(imagem)}" />
{jsonld}
{preload_imagem}
<link rel="preload" href="{prefixo}assets/fonts/manrope-latin.woff2" as="font" type="font/woff2" crossorigin />
<link rel="preload" href="{prefixo}assets/fonts/fraunces-latin.woff2" as="font" type="font/woff2" crossorigin />
<link rel="preload" href="{prefixo}assets/fonts/archivo-latin.woff2" as="font" type="font/woff2" crossorigin />
<link rel="stylesheet" href="{prefixo}assets/styles.css?v=20261128-duas-portas" />
<link rel="stylesheet" href="{prefixo}assets/duas-portas.css?v=20261128-duas-portas" />
<link rel="icon" href="{prefixo}assets/favicon.png" type="image/png" />
<link rel="apple-touch-icon" href="{prefixo}assets/favicon-512.png" />
<script>
  document.documentElement.className += " na-abertura";
  if (!window.matchMedia || !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {{
    if ("IntersectionObserver" in window) document.documentElement.className += " js";
  }}
</script>
</head>
<body class="{'pagina-home pagina-capa' if ativo == 'index.html' else f'pagina-capa pagina-interna pagina-{pele}' if pele else 'pagina-clara'}">
<a class="skip-link" href="#conteudo">Pular para o conteúdo</a>
<span class="topo-sentinela" aria-hidden="true"></span>
{barra_demo(imoveis)}
{cabecalho(corretor, ativo, prefixo, porta, sub)}
<main id="conteudo">
{corpo}
</main>
{rodape(corretor, prefixo)}
{'' if barra is None else wa_fixo(corretor, mensagem_wa, imovel, barra)}
<script src="{prefixo}assets/script.js?v=20261128-duas-portas"></script>
{extra_js}
</body>
</html>
"""


def card(imovel: dict, corretor: dict, prefixo: str = "",
         numero: int | None = None, atraso: int = 0) -> str:
    marca_reservado = ('<span class="selo selo-reservado">Reservado</span>'
                       if imovel.get("situacao") == "reservado" else "")
    operacao = "Aluguel" if imovel["operacao"] == "locacao" else "Venda"
    venda = '<span class="selo selo-venda">Venda</span>' if imovel.get('preco_venda') else ''
    valor_venda = f'<p class="card-venda">Também à venda: <strong>{moeda(imovel["preco_venda"])}</strong></p>' if venda else ''
    lote = f'<span class="card-lote">{numero:02d}</span>' if numero else ""
    fotos = fotos_imovel(imovel)
    dimensoes = dimensoes_imagem(fotos[0]) if fotos else None
    tamanho_html = (f'width="{dimensoes[0]}" height="{dimensoes[1]}" '
                    if dimensoes else "")
    foto = (f'<div class="card-foto"><img src="{e(foto_card_url(imovel, fotos[0], prefixo))}" '
            f'alt="{e(imovel["tipo"])} em {e(imovel["bairro"])}, foto 1 de {len(fotos)}" '
            f'{tamanho_html}loading="lazy" decoding="async" /></div>') if fotos else ''
    custo = conta(imovel, 'selo') if imovel['operacao'] == 'locacao' else ''
    quando = disponibilidade(imovel)
    quando = f'<p class="disponivel-em">{e(quando)}</p>' if quando else ''
    return f"""<article class="card{' card--sem-foto' if not fotos else ''}" data-operacao="{e(imovel['operacao'])}"
         data-tipo="{e(imovel['tipo'])}" data-bairro="{e(imovel['bairro'])}" data-finalidade="{e(imovel['finalidade'])}"
         data-quartos="{imovel.get('quartos', 0)}" data-preco="{imovel['preco']}"
         data-reveal style="--atraso:{atraso}ms">
  <a class="card-link" href="{prefixo}imovel/{e(imovel['slug'])}.html">
    {foto}
    <div class="card-corpo">
      <div class="card-selos"><span class="selo selo-op">{operacao}</span>{venda}{marca_reservado}</div>
      <h3 class="card-titulo">{e(imovel['titulo'])}</h3>
      <p class="card-local">{e(imovel['bairro'])} · {e(imovel['cidade'])}</p>
      {custo}
      <p class="card-preco{' card-preco--base' if imovel['operacao'] == 'locacao' else ''}">{preco_rotulo(imovel)}</p>
      {valor_venda}
      {quando}
      <p class="card-specs">{e(resumo(imovel))}</p>
    </div>
  </a>
  <a class="card-wa" href="{e(wa_imovel(corretor, imovel))}" target="_blank" rel="noopener">
    {'Avisar quando liberar' if imovel.get('situacao') == 'reservado' else 'Agendar visita pelo WhatsApp'}
  </a>
</article>"""


# --------------------------------------------------------------------------
# paginas
# --------------------------------------------------------------------------

def bio_ou_aviso(corretor: dict, campo: str, fallback: str) -> str:
    valor = corretor.get(campo, PENDENTE)
    if valor == PENDENTE:
        return (f'<span class="pendente-txt" title="Aguardando texto de Igor">'
                f'{e(fallback)}</span>')
    return e(valor)


def anos_mercado(corretor: dict) -> str:
    valor = corretor.get("anos_de_mercado", PENDENTE)
    if valor == PENDENTE:
        return ('<span class="pendente-txt">[anos de mercado — Igor informar]</span>')
    return e(f"{valor} anos de mercado")





def numero_extenso(n: int) -> str:
    pequeno = ('zero', 'um', 'dois', 'três', 'quatro', 'cinco', 'seis', 'sete', 'oito', 'nove', 'dez', 'onze', 'doze', 'treze', 'catorze', 'quinze', 'dezesseis', 'dezessete', 'dezoito', 'dezenove')
    if n < 20:
        return pequeno[n]
    if n < 100:
        dezena = ('', '', 'vinte', 'trinta', 'quarenta', 'cinquenta', 'sessenta', 'setenta', 'oitenta', 'noventa')[n // 10]
        return dezena + (' e ' + numero_extenso(n % 10) if n % 10 else '')
    if n == 100:
        return 'cem'
    if n < 1000:
        centena = ('', 'cento', 'duzentos', 'trezentos', 'quatrocentos', 'quinhentos', 'seiscentos', 'setecentos', 'oitocentos', 'novecentos')[n // 100]
        return centena + (' e ' + numero_extenso(n % 100) if n % 100 else '')
    for limite, singular, plural in [(1000000, 'um milhão', ' milhões'), (1000, 'mil', ' mil')]:
        if n >= limite:
            grupo, resto = divmod(n, limite)
            base = singular if grupo == 1 else numero_extenso(grupo) + plural
            return base + ((' e ' if resto < 100 or resto % 100 == 0 else ' ') + numero_extenso(resto) if resto else '')


def conta(imovel: dict, variante: str = 'cena', atraso_base: int = 0) -> str:
    locacao = imovel['operacao'] == 'locacao'
    total = custo_mensal(imovel) if locacao else imovel['preco']
    if variante == 'selo':
        return (f'<p class="conta--selo"><span>Custo mensal informado</span><strong>{moeda(total)}<small>/mês</small></strong></p>'
                '<p class="conta-nota">Aluguel + encargos informados. Consumos e garantia à parte, quando aplicáveis.</p>')
    inclusas = imovel.get('contas_inclusas', [])
    linhas = [('Aluguel' if locacao else 'Preço de venda', moeda(imovel['preco']))]
    for chave, rotulo, divisor in [('condominio', 'Condomínio', 1), ('iptu', 'IPTU ÷ 12', 12)]:
        valor = ('Incluso no aluguel' if locacao and chave in inclusas else
                 moeda(imovel[chave] // divisor) if chave in imovel else 'Consultar')
        if chave == 'iptu' and chave not in imovel:
            # sem valor informado não há o que dividir por 12
            rotulo = 'IPTU'
            if imovel.get('iptu_nao_incluido') == 'sim':
                valor = 'Não incluído'
        linhas.append((rotulo, valor))
    # parcelas em reais que entram na soma (a ficha só anima a soma quando há mais de uma)
    parcelas = 1 + sum(1 for chave in ('condominio', 'iptu')
                       if locacao and chave not in inclusas and imovel.get(chave))
    iptu_somado = locacao and 'iptu' not in inclusas and imovel.get('iptu')
    def animar(atraso):
        return f'data-reveal style="--atraso:{atraso_base + atraso}ms"' if variante == 'cena' else ''
    # valor escrito em palavra ("Incluso no aluguel") leva classe própria: não pesa como número
    palavra = ' class="em-palavra"'
    itens = ''.join(f'<div class="conta-linha" {animar(n * 130)}><dt>{e(k)}</dt>'
                    f'<dd{"" if any(c.isdigit() for c in v) else palavra}>{e(v)}</dd></div>'
                    for n, (k, v) in enumerate(linhas))
    legenda = 'Você paga por mês' if locacao else 'Valor de venda'
    acessivel = legenda + ': ' + numero_extenso(total) + (' real' if total == 1 else ' reais')
    nota = ('Aluguel + encargos informados. '
            + ('IPTU dividido por 12, arredondado para baixo. ' if iptu_somado else '')
            + 'Consumos e garantia à parte, quando aplicáveis.'
            if locacao else 'Condomínio e IPTU são encargos mensais, além do preço de venda.')
    revelar = 'data-reveal' if variante == 'painel' else ''
    return f'''<div class="conta conta--{variante}" {revelar}>
<p class="conta-imovel">{e(imovel['tipo'])} · {e(imovel['bairro'])}</p>
<dl class="conta-linhas">{itens}</dl>
<div class="conta-regua" aria-hidden="true" {animar(390)}></div>
<p class="conta-total" data-total="{total}" data-parcelas="{parcelas}" aria-label="{e(acessivel)}" {animar(520)}><span class="conta-legenda">{legenda}:</span> <strong>{moeda(total)}</strong></p>
<p class="conta-nota">{nota}</p></div>'''


def secao_percurso(passos: list[tuple[str, str]] | None = None, conta_de: dict | None = None) -> str:
    passos = passos or [
        ('Você me diz o que precisa e quanto cabe', 'Me conte o bairro, o tipo de imóvel e seu orçamento. Começamos pelo que faz sentido para você, por mensagem no WhatsApp.'),
        ('Você conhece os custos antes da visita', 'Aluguel, condomínio e IPTU somados — antes da visita, não depois.'),
        ('Entendemos as opções de garantia', 'Cada imóvel tem suas condições. Eu explico as garantias aceitas e a documentação necessária para a análise, antes de você apresentar uma proposta.'),
        ('Visita marcada e contrato conferido', 'Acompanho a visita e esclareço as condições do contrato com você, para que a assinatura seja uma decisão bem informada.')]
    itens = []
    for n, (titulo, texto) in enumerate(passos, 1):
        cena = conta(conta_de, 'cena') if n == 2 and conta_de else ''
        apoio = ('<p class="sobrelinha">Preço sem letra miúda</p>' if cena else '')
        detalhe = ('<p class="percurso-contexto">Compare o custo mensal informado com seu orçamento. Depois, visitamos as opções que fazem sentido para você.</p>' if cena else '')
        itens.append(f'<li class="passo" data-passo="{n}"><span class="passo-num" aria-hidden="true">{n:02d}</span><div class="passo-conteudo"><div class="passo-texto" {reveal()}>{apoio}<h3>{e(titulo)}</h3><p>{e(texto)}</p>{detalhe}</div>{cena}</div></li>')
    return '<section class="secao secao-percurso"><div class="wrap"><h2>O percurso até a chave</h2><ol class="percurso">' + ''.join(itens) + '</ol></div></section>'


def faq_global(corretor: dict) -> list[dict]:
    return [
        {"pergunta": "Qual é a condição de entrada no aluguel?", "resposta": "Primeiro aluguel mais um mês de caução no ato: dois valores de aluguel no total. Confirmamos os documentos e as condições do contrato antes da proposta."},
        {"pergunta": "É meu primeiro aluguel e não tenho comprovação tradicional. Posso conversar?", "resposta": "Sim. Vamos entender sua situação e conferir os documentos aceitos pelo imóvel de seu interesse. A aprovação depende da análise cadastral e da garantia escolhida."},
        {"pergunta": "Posso levar meu pet?", "resposta": "A ficha de cada imóvel informa se ele aceita pet. Quando a ficha indicar “consultar”, eu verifico as condições do imóvel antes da visita."},
        {"pergunta": "Posso procurar uma sala sem ter CNPJ ainda?", "resposta": "Sim. Podemos agendar uma conversa sobre o espaço e a atividade pretendida. A viabilidade do uso e os documentos precisam ser conferidos antes da contratação."},
        {"pergunta": "Há opções mobiliadas?", "resposta": "As fichas indicam se o imóvel é mobiliado, semimobiliado ou sem mobília. A relação de itens deve ser conferida na vistoria e no contrato."},
        {"pergunta": "Quem paga o quê além do aluguel?", "resposta": "O custo mensal mostrado soma aluguel, condomínio não incluso e IPTU anual dividido por 12, arredondado para baixo. Contas declaradas inclusas não são somadas novamente. Consumos e custos da garantia podem ser adicionais; confirmamos valores e responsabilidades no contrato."}]


def secao_prova(corretor: dict) -> str:
    provas = ''.join(f'<div class="credencial"><h3>{e(p["titulo"])}</h3><p>{e(p["texto"])}</p></div>' for p in corretor['provas'])
    foto = retrato(corretor)
    classe = 'sobre-grade' if foto else 'sobre-grade sobre-grade--sem-foto'
    return f'''<section class="secao" id="quem-acompanha"><div class="wrap {classe}">
{foto}
<div class="sobre-texto"><h2>Experiência para orientar sua escolha</h2>
<p class="sobre-bio">{bio_ou_aviso(corretor, 'bio_curta', 'Bio pendente')}</p>
<p class="sobre-bio">{e(corretor.get('bio_abordagem', ''))}</p>
<div class="credenciais-grade">{provas}</div>
<a class="link-seta" href="sobre.html">Conheça minha trajetória</a></div></div></section>'''


def secao_nao_faco(corretor: dict) -> str:
    wa = e(wa_link(corretor, "Olá, Igor. Quero agendar uma conversa para conferir custos e documentos antes de visitar um imóvel."))
    return f'''<section class="secao"><div class="wrap"><h2>Clareza em cada etapa</h2>
<ul class="lista-destaques lista-nao"><li>Aluguel e encargos apresentados para você comparar o custo mensal.</li>
<li>Condições de cadastro e garantia explicadas antes da proposta.</li>
<li>Fotos que respeitam o tamanho e o estado real do imóvel.</li>
<li>Disponibilidade informada a partir da situação de cada imóvel.</li></ul>
<a class="btn btn-wa" href="{wa}" target="_blank" rel="noopener">Conversar sobre meu aluguel</a></div></section>'''


def formulario_lead(corretor: dict, publicar: bool, fecho: dict | None = None, prefixo: str = "") -> str:
    """Formulário de interesse em aluguel. `fecho`: textos do fecho da pele "Marca forte"
    (título, apoio, alternativa pelo WhatsApp); com ele o formulário é o próprio fecho da
    página. Os campos, o consentimento e o nome do formulário são os mesmos nas duas peles.
    `prefixo`: caminho de volta à raiz, para o link do aviso de privacidade."""
    # B3/B5 não desaparecem apenas porque alguém passou --publicar.
    ativo = publicar and corretor.get('privacidade_revisada') is True and corretor.get('email') not in (None, '', PENDENTE)
    classe = 'form-lead form-pele' if fecho else 'form-lead'
    abertura = (f'<form class="{classe}" name="quero-alugar" method="POST" data-netlify="true" netlify-honeypot="bot-field" action="/obrigado.html">'
                if ativo else f'<div class="{classe}" role="group" aria-label="Formulário de interesse em prévia">')
    fim = '</form>' if ativo else '</div>'
    disabled = '' if ativo else ' disabled'
    opcoes = ['Sala comercial até R$ 2.000', 'Sala comercial R$ 2.000–3.000',
              'Sala comercial acima de R$ 3.000', 'Apartamento ou casa até R$ 2.000',
              'Apartamento ou casa R$ 2.000–3.000',
              'Apartamento ou casa acima de R$ 3.000', 'Outro']
    if fecho and fecho.get('primeiro'):
        opcoes.sort(key=lambda o: (o == 'Outro', not o.startswith(fecho['primeiro'])))
    options = ''.join(f'<option>{e(o)}</option>' for o in opcoes)
    if fecho:
        prazo = corretor['resposta_prometida']
        apoio = " ".join(f"<span>{e(frase.format(prazo=prazo))}</span>" for frase in fecho['apoio'])
        nota = ('Uso seus dados para responder à sua procura por um imóvel.' if ativo
                else 'Formulário indisponível nesta prévia. Você pode conversar comigo pelo WhatsApp.')
        return f'''
<section class="bloco fecho fecho--form" id="quero-alugar" aria-labelledby="t-fecho">
  <div class="fecho-miolo">
  <h2 class="bloco-titulo" id="t-fecho" style="--larg:{larg(fecho['titulo'])}" data-reveal>{titulo_linhas(fecho['titulo'], 1)}</h2>
  <p class="bloco-apoio" {reveal(1, 120)}>{apoio}</p>
  {abertura}
<input type="hidden" name="form-name" value="quero-alugar"{disabled}>
<input type="hidden" name="privacidade-versao" value="2026-10-05-telegram-v1"{disabled}>
<p class="escondido" aria-hidden="true"><label>Deixe este campo vazio<input name="bot-field" tabindex="-1" autocomplete="off"{disabled}></label></p>
<div class="form-campo" {reveal(2, 90)}><label for="lead-nome">Nome</label><input id="lead-nome" name="nome" type="text" required autocomplete="name"{disabled}></div>
<div class="form-campo" {reveal(3, 90)}><label for="lead-whatsapp">WhatsApp</label><input id="lead-whatsapp" name="whatsapp" type="tel" required inputmode="tel" autocomplete="tel" pattern="[+0-9\\(\\) .\\-]{{8,25}}"{disabled}></div>
<div class="form-campo" {reveal(4, 90)}><label for="lead-procura">O que procura?</label><select id="lead-procura" name="procura" required{disabled}><option value="">Selecione</option>{options}</select></div>
<div class="consentimento"><input id="lead-consentimento" type="checkbox" name="consentimento" required{disabled}>
<label for="lead-consentimento">Autorizo Igor Santiago a usar os dados deste formulário para me atender por WhatsApp sobre imóveis para alugar, inclusive em um alerta privado de atendimento no Telegram, conforme o aviso de privacidade. Não há repasse para publicidade de terceiros e posso revogar o consentimento ou pedir exclusão.</label>
<a href="{prefixo}privacidade.html">Como meus dados são tratados</a></div>
<div class="form-acoes"><button class="bt bt-cheio bt-grande" type="{'submit' if ativo else 'button'}"{disabled}>{e(fecho['botao'])}</button>
<a class="rubrica-link" href="{fecho['wa']}" target="_blank" rel="noopener">{e(fecho['alternativa'])}</a></div>
<p class="form-nota">{nota}</p>
  {fim}
  </div>
</section>'''
    return f'''<section class="secao" id="quero-alugar"><div class="wrap">
<h2>Conte o que você quer alugar</h2>{abertura}
<input type="hidden" name="form-name" value="quero-alugar"{disabled}>
<input type="hidden" name="privacidade-versao" value="2026-10-05-telegram-v1"{disabled}>
<p class="escondido" aria-hidden="true"><label>Deixe este campo vazio<input name="bot-field" tabindex="-1" autocomplete="off"{disabled}></label></p>
<div class="form-campo"><label for="lead-nome">Nome</label><input id="lead-nome" name="nome" type="text" required autocomplete="name"{disabled}></div>
<div class="form-campo"><label for="lead-whatsapp">WhatsApp</label><input id="lead-whatsapp" name="whatsapp" type="tel" required inputmode="tel" autocomplete="tel" pattern="[+0-9\\(\\) .\\-]{{8,25}}"{disabled}></div>
<div class="form-campo"><label for="lead-procura">O que procura?</label><select id="lead-procura" name="procura" required{disabled}><option value="">Selecione</option>{options}</select></div>
<div class="consentimento"><input id="lead-consentimento" type="checkbox" name="consentimento" required{disabled}>
<label for="lead-consentimento">Autorizo Igor Santiago a usar os dados deste formulário para me atender por WhatsApp sobre imóveis para alugar, inclusive em um alerta privado de atendimento no Telegram, conforme o aviso de privacidade. Não há repasse para publicidade de terceiros e posso revogar o consentimento ou pedir exclusão.</label>
<a href="{prefixo}privacidade.html">Como meus dados são tratados</a></div>
<p>{e(corretor['resposta_prometida'])} pelo WhatsApp.</p>
<button class="btn btn-principal" type="{'submit' if ativo else 'button'}"{disabled}>Quero falar com Igor</button>
<p class="mini">{'Uso seus dados para responder à sua procura por um imóvel.' if ativo else 'Formulário indisponível nesta prévia. Você pode conversar comigo pelo WhatsApp.'}</p>
<p>{e(corretor['nome_pessoa'])} · {e(corretor['titulo_profissional'])} · {e(corretor['creci'])}</p>{fim}</div></section>'''


def pagina_obrigado(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    # o pedido do formulário chega a Igor por alerta e ele responde pelo WhatsApp: a página
    # confirma o recebimento e não promete prazo (o atendimento imediato é o do WhatsApp)
    texto = 'Obrigado pelo contato. Recebi o seu pedido e respondo pelo WhatsApp.' if publicar else 'Página de confirmação em prévia. Nenhum dado foi enviado por este formulário.'
    corpo = f'<section class="secao"><div class="wrap"><h1>Contato sobre aluguel</h1><p>{e(texto)}</p><a class="btn btn-principal" href="{ROTAS["alugar"]}">Ver imóveis para alugar</a></div></section>'
    return pagina('Contato — Igor Santiago Imóveis', 'Contato sobre aluguel.', corpo, corretor, imoveis, 'obrigado.html', publicar=publicar, porta='alugar', jsonld=jsonld(corretor, imoveis, 'obrigado.html', []))


def pagina_segmento(corretor: dict, imoveis: list[dict], finalidade: str, publicar: bool = False) -> str:
    """As duas páginas de aluguel (residencial e comercial) são a mesma peça, com texto próprio."""
    return pagina_alugar(corretor, imoveis, finalidade, publicar)


def pagina_administracao(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    msg = corretor['mensagem_whatsapp_administracao']
    corpo = f'''<section class="cabeca-pagina"><div class="wrap"><h1>Seu imóvel, com acompanhamento próximo</h1>
<p>Da preparação para alugar ao acompanhamento da locação, conversamos sobre o que seu imóvel precisa e definimos as responsabilidades de cada etapa.</p>
<a class="btn btn-wa" href="{e(wa_link(corretor, msg))}" target="_blank" rel="noopener">Conversar sobre meu imóvel</a></div></section>
<section class="secao"><div class="wrap"><h2>Definimos o serviço antes de começar</h2>
<p>Na conversa, levantamos a situação do imóvel e combinamos o escopo de acompanhamento, a prestação de contas e os honorários por escrito.</p>
<p>Seleção de interessados, contrato, vistoria e acompanhamento da locação entram na proposta conforme a necessidade. Não há promessa de renda garantida ou ausência de vacância.</p>
<p>O atendimento é comigo, Igor Santiago, {e(corretor['creci'])}.</p></div></section>'''
    return pagina('Administração de imóveis — Igor Santiago Imóveis', 'Administração de imóveis para proprietários em Feira de Santana.', corpo, corretor, imoveis, 'administracao.html', mensagem_wa=msg, publicar=publicar, jsonld=jsonld(corretor, imoveis, 'administracao.html', []))


# --------------------------------------------------------------------------
# entrada — as duas portas (28/11/2026; substituiu a capa "Marca forte", IS-42 e IS-43)
# --------------------------------------------------------------------------

# Texto da entrada num lugar só. A entrada das duas portas substituiu a capa "Marca forte"
# em 28/11/2026 (prévia aprovada): duas palavras, Comprar e Alugar, e mais nada na tela.
# IS-41 continua: mudança de texto só vira definitiva depois que Igor aprovar.
ENTRADA = {
    "titulo_pagina": "Comprar e alugar imóvel em Feira de Santana | Igor Santiago Imóveis",
    "descricao": ("Corretor de imóveis em Feira de Santana, CRECI-BA 28.140. Venda e aluguel, "
                  "residencial e comercial. Conheça cada imóvel por dentro antes da visita."),
    "titulo_leitor": "Comprar ou alugar um imóvel em Feira de Santana",
    "comprar": ("Comprar", "Casas de alto padrão em Feira de Santana"),
    "alugar": ("Alugar", "Para morar ou para o seu negócio"),
    "entrar": "Entrar",
    "dono": "Anunciar meu imóvel",
    "faq_titulo": ("Antes de", "você perguntar."),
    "mensagem_dono": "Olá, Igor. Tenho um imóvel e quero saber como você apresenta e anuncia.",
}


def faq_capa(corretor: dict) -> list[dict]:
    return [
        {"pergunta": "Você trabalha com venda e com aluguel?",
         "resposta": "Sim. Venda e aluguel, residencial e comercial, em Feira de Santana. O atendimento é o mesmo nos dois casos: direto comigo, do primeiro contato à assinatura."},
        {"pergunta": "Como funciona o passeio pela casa?",
         "resposta": "É uma página do próprio imóvel que percorre a casa cômodo a cômodo, com fotos reais. Quando há móveis simulados por inteligência artificial, eles aparecem identificados. Você abre no celular e decide pela visita já conhecendo a casa."},
        {"pergunta": "Como agendar uma visita?",
         "resposta": "Pelo WhatsApp. Combinamos o dia e eu acompanho a visita pessoalmente. A localização exata do imóvel é enviada no agendamento."},
        {"pergunta": "O preço aparece no site?",
         "resposta": "Sempre. Na venda, o valor do imóvel. No aluguel, o custo mensal informado: aluguel, condomínio e IPTU."},
        {"pergunta": "Em que região você atende?",
         "resposta": f"{corretor['atuacao']}."},
        {"pergunta": "Tenho um imóvel. Como anunciar com você?",
         "resposta": "Me chame no WhatsApp com o endereço, a metragem e a documentação que já tem. Conversamos sobre o imóvel, o preço e a forma de apresentar antes de qualquer compromisso."},
    ]


def valor_venda(imovel: dict) -> int:
    return imovel["preco"] if imovel["operacao"] == "venda" else imovel.get("preco_venda", 0)


def a_venda(imoveis: list[dict]) -> list[dict]:
    """Imóveis que podem ser comprados: venda pura ou aluguel que também aceita compra."""
    lista = [i for i in imoveis
             if (i["operacao"] == "venda" or i.get("preco_venda"))
             and i.get("situacao") not in {"alugado", "vendido"}]
    return sorted(lista, key=lambda i: -valor_venda(i))


def vitrine_venda(imoveis: list[dict]) -> list[dict]:
    """Imóveis da porta Comprar: anúncio de venda a partir de VITRINE_MINIMO, do maior para
    o menor. Aluguel que também aceita compra fica sempre na lista de aluguel, com a marca
    "também à venda", qualquer que seja o valor: cada imóvel mora numa porta só, e é essa
    porta que o topo e o voltar da ficha dele marcam (ver secao_do_imovel)."""
    return [i for i in a_venda(imoveis)
            if i["operacao"] == "venda" and valor_venda(i) >= VITRINE_MINIMO]


def nome_curto(imovel: dict) -> str:
    return imovel.get("nome_curto") or nome_predio(imovel) or imovel["titulo"]


# Avanço de cada caractere da Archivo 900 em caixa alta, em "em" (medido no
# navegador com a fonte do site, 26/11/2026). Serve para o título ocupar a largura
# exata do recipiente sem quebrar linha: font-size = largura / --larg.
LARGURA_ARCHIVO: dict[str, float] = {
    "A": .778, "B": .778, "C": .778, "D": .778, "E": .722, "F": .667, "G": .833, "H": .833,
    "I": .369, "J": .667, "K": .833, "L": .667, "M": .972, "N": .833, "O": .833, "P": .722,
    "Q": .833, "R": .778, "S": .722, "T": .722, "U": .833, "V": .778, "W": 1.0, "X": .778,
    "Y": .778, "Z": .722, " ": .18, ".": .333, ",": .333, "?": .611, "!": .333, ":": .333,
    ";": .333, "-": .333, "ª": .4, "º": .4, "$": .611, "/": .306, "+": .66, "&": .889,
    **{str(n): .667 for n in range(10)},
}
LARGURA_PADRAO = 0.78
ENTRELETRA = -0.035


def larg(partes: tuple[str, ...]) -> str:
    """Largura, em "em", da linha mais comprida de um título em caixa alta."""
    def linha(texto: str) -> float:
        maiusculas = _sem_acento(texto.upper())   # acento não muda o avanço da letra
        return sum(LARGURA_ARCHIVO.get(c, LARGURA_PADRAO) + ENTRELETRA for c in maiusculas)
    # 3% de folga: arredondamento de subpixel não pode cortar a última letra.
    return f"{max(linha(t) for t in partes) * 1.03:.3f}"


def titulo_linhas(partes: tuple[str, str], acento: int | None = None, quebra: str = "") -> str:
    """Título em duas linhas; cada linha sobe sozinha. `acento` pinta uma linha de laranja
    (só a abertura e o fecho usam). `quebra` é o trecho final que vira linha própria no celular."""
    saida = []
    for n, texto in enumerate(partes):
        miolo = e(texto)
        if quebra and texto.endswith(quebra) and texto != quebra:
            miolo = f'{e(texto[:-len(quebra)])}<span class="q">{e(quebra)}</span>'
        if n == acento:
            miolo = f"<em>{miolo}</em>"
        saida.append(f'<span class="ln"><b>{miolo}</b></span>')
    return " ".join(saida)


def secao_duvidas(titulo: tuple[str, str], faq: list[dict], sobrelinha: str = "") -> str:
    """Dúvidas visíveis, em forma de pergunta, iguais às do JSON-LD (checklist de GEO)."""
    perguntas = "".join(
        f'<details class="duvida"><summary>{e(d["pergunta"])}</summary><p>{e(d["resposta"])}</p></details>'
        for d in faq)
    sobre = f'<p class="sobre-linha" data-reveal>{e(sobrelinha)}</p>' if sobrelinha else ""
    return f"""
<section class="bloco faq" id="duvidas" aria-labelledby="t-faq">
  <div class="faq-miolo">
    <div class="faq-titulo">{sobre}<h2 class="bloco-titulo bloco-titulo--menor" id="t-faq" style="--larg:{larg(titulo)}" data-reveal>{titulo_linhas(titulo)}</h2></div>
    <div class="duvidas" data-reveal>{perguntas}</div>
  </div>
</section>"""


def bloco_fecho(corretor: dict, titulo: tuple[str, str], apoio: str | tuple[str, ...], botao: str,
                wa: str, assinatura: bool = True, depois: str = "") -> str:
    """Fecho centralizado: toda página termina num convite. A assinatura com CRECI sai
    quando a página já foi assinada pela rubrica (o rodapé repete o CRECI logo abaixo).
    `wa` já chega escapado."""
    assina = (f'<p class="fecho-assinatura assinatura"><span>{e(corretor["nome_pessoa"])}</span><i> · </i>'
              f'<span>{e(corretor["titulo_profissional"])}</span><i> · </i><span>{e(corretor["creci"])}</span></p>'
              if assinatura else "")
    # tupla = uma frase por linha (a quebra nunca separa sujeito e verbo)
    apoio_html = (e(apoio) if isinstance(apoio, str)
                  else " ".join(f"<span>{e(frase)}</span>" for frase in apoio))
    return f"""
<section class="bloco fecho" aria-labelledby="t-fecho">
  <div class="fecho-miolo">
  <h2 class="bloco-titulo" id="t-fecho" style="--larg:{larg(titulo)}" data-reveal>{titulo_linhas(titulo, 1)}</h2>
  <p class="bloco-apoio" {reveal(1, 120)}>{apoio_html}</p>
  <div class="acoes" {reveal(2, 120)}><a class="bt bt-cheio bt-grande" href="{wa}" target="_blank" rel="noopener">{e(botao)}</a></div>
  {depois}
  {assina}
  </div>
</section>"""


def pagina_home(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    """Entrada das duas portas: duas palavras, cada uma em meia tela, com foto real atrás.
    Comprar mostra a casa em destaque da vitrine; Alugar, o primeiro imóvel da lista de
    morar (sem ele, o da lista comercial). Nenhuma lista de imóvel na entrada. Sem foto
    real a metade fica só com a palavra: imagem de demonstração não entra."""
    vitrine = vitrine_venda(imoveis)
    casa = next((i for i in vitrine if i.get("destaque") and fotos_imovel(i)),
                next((i for i in vitrine if fotos_imovel(i)), None))
    aluguel = next((i for finalidade in ("residencial", "comercial")
                    for i in para_alugar(imoveis, finalidade) if fotos_imovel(i)), None)
    wa_dono = e(wa_link(corretor, ENTRADA["mensagem_dono"]))

    def metade(chave: str, imovel: dict | None, primeira: bool) -> str:
        palavra, apoio = ENTRADA[chave]
        foto = ""
        if imovel:
            arquivo = fotos_imovel(imovel)[0]
            largura, altura = dimensoes_imagem(arquivo) or (1600, 1200)
            foco = e(imovel.get("foco_capa", "50% 50%"))
            carga = 'fetchpriority="high" ' if primeira else ''
            foto = (f'<img src="{e(foto_url(imovel, arquivo))}" alt="" width="{largura}" height="{altura}" '
                    f'style="object-position:{foco}" {carga}decoding="async" />')
        classe = f"metade metade--{chave}" + ("" if foto else " metade--sem-foto")
        return f"""<a class="{classe}" href="{ROTAS[chave]}">
    {foto}
    <span class="metade-texto"><span class="palavra">{e(palavra)}</span>
      <span class="metade-apoio">{e(apoio)}</span>
      <span class="entrar">{e(ENTRADA['entrar'])}</span></span>
  </a>"""

    entrada = f"""
<section class="escolha" aria-labelledby="t-pagina">
  <h1 class="so-leitor" id="t-pagina">{e(ENTRADA['titulo_leitor'])}</h1>
  {metade('comprar', casa, True)}
  {metade('alugar', aluguel, False)}
  <p class="escolha-pe"><span>{e(corretor['resposta_prometida'])} · {e(corretor['creci'])}</span>
    <a href="{wa_dono}" target="_blank" rel="noopener">{e(ENTRADA['dono'])}</a></p>
</section>"""

    # abaixo da entrada só as dúvidas (visíveis e iguais às do JSON-LD: checklist de GEO)
    faq = faq_capa(corretor)
    corpo = entrada + secao_duvidas(ENTRADA['faq_titulo'], faq)
    base = corretor["site_url"].rstrip("/")
    foto_capa = foto_url(casa, fotos_imovel(casa)[0]) if casa else ""
    social = ((base + "/" + foto_capa, f"{casa['tipo']} em {casa['bairro']}, {casa['cidade']}")
              if foto_capa else None)
    return pagina(
        titulo=ENTRADA["titulo_pagina"], descricao=ENTRADA["descricao"],
        corpo=corpo, corretor=corretor, imoveis=imoveis,
        ativo="index.html", publicar=publicar, preload=foto_capa, social=social, barra=None,
        jsonld=jsonld(corretor, imoveis, "index.html", faq))


# --------------------------------------------------------------------------
# comprar/ — a vitrine: uma casa por tela (duas portas, 28/11/2026)
# --------------------------------------------------------------------------

# Texto num lugar só. As etapas, as dúvidas e o fecho foram aprovados por Igor em
# 26/11/2026 (IS-48); o texto da tela de casa e da tela do proprietário é da prévia das
# duas portas. IS-41 continua: mudança de texto só vira definitiva depois que ele aprovar.
# Regras de copy em igris-os/clientes/is-imoveis/redesign-2026-11/content-plan.md.
COMPRAR = {
    "titulo_pagina": "Imóveis à venda em Feira de Santana | Igor Santiago Imóveis",
    "descricao": ("Casas e apartamentos à venda em Feira de Santana, com o preço na página. "
                  "Conheça cada imóvel por dentro antes da visita. Igor Santiago, CRECI-BA 28.140."),
    "sobrelinha": "Comprar",
    "titulo_leitor": "Imóveis à venda em Feira de Santana",
    "etiqueta": "À venda",
    "apoio_vazio": ("Nenhum imóvel à venda publicado neste momento. "
                    "Diga o que procura. {prazo} pelo WhatsApp."),
    "ficha_com_fotos": "Ver a ficha · {n} fotos",
    "ficha_link": "Ficha e {n} fotos",
    "agendar": "Agendar visita",
    "role": "role para a próxima",
    "dono_sobrelinha": "Para proprietários",
    "dono_titulo": "A próxima casa daqui pode ser a sua",
    "dono_apoio": "Cada imóvel de alto padrão ganha uma tela inteira e um passeio por dentro.",
    "dono_botao": "Apresentar meu imóvel",
    "como_sobrelinha": "Como funciona",
    "como_titulo": ("Da conversa", "à escritura."),
    "como_apoio": "Quem conduz a compra é uma pessoa\u00a0só. Você fala comigo em todas as etapas.",
    "etapas": [
        ("Conversa", "Você me diz o que procura e quanto pretende investir."),
        ("Página do imóvel", "Preço, medidas e fotos\u00a0reais, antes de sair de casa."),
        ("Visita", "Agendada pelo WhatsApp e acompanhada por mim. A localização exata é enviada no agendamento."),
        ("Proposta", "Matrícula e certidões conferidas antes da proposta. Sigo\u00a0com\u00a0você até a escritura."),
    ],
    "rubrica_link": "Minha trajetória",
    "faq_titulo": ("Antes de", "comprar."),
    "fecho_titulo": ("Outro imóvel?", "Me diga qual."),
    "fecho_apoio": ("Bairro, tamanho e faixa de valor.", "{prazo} pelo WhatsApp."),
    "fecho_botao": "Falar com Igor",
    "mensagem_procura": "Olá, Igor. Procuro um imóvel para comprar em Feira de Santana.",
}


def faq_comprar(corretor: dict, tem_passeio: bool) -> list[dict]:
    antes = ("Pela página do imóvel, com preço, medidas e fotos reais. "
             + ("Onde há passeio, você percorre a casa cômodo a cômodo. " if tem_passeio else "")
             + "A visita é agendada pelo WhatsApp e acompanhada por mim.")
    return [
        {"pergunta": "O preço que aparece é o valor de venda?",
         "resposta": "Sim. O valor de venda de cada imóvel aparece na página. As condições de pagamento são tratadas diretamente comigo."},
        {"pergunta": "Como conhecer o imóvel antes da visita?", "resposta": antes},
        {"pergunta": "Os móveis das fotos fazem parte da venda?",
         "resposta": "Depende do imóvel, e a ficha informa. Quando há móveis simulados por inteligência artificial, eles aparecem identificados."},
        {"pergunta": "A documentação é conferida?",
         "resposta": "Sim. Matrícula e certidões são conferidas antes de a proposta ser apresentada."},
        {"pergunta": "Onde ficam os imóveis?",
         "resposta": f"Em {corretor['cidade']}. O bairro aparece na página de cada imóvel; a localização exata é enviada ao agendar a visita."},
        {"pergunta": "Posso financiar a compra?",
         "resposta": "Depende do imóvel e da análise do banco. Me diga como pretende pagar e eu confirmo as condições antes da visita."},
    ]


def wa_compra(corretor: dict, imovel: dict) -> str:
    return wa_link(corretor, f'Olá, Igor. Vi no seu site o imóvel "{imovel["titulo"]}", à venda por '
                             f'{moeda(valor_venda(imovel))}, e gostaria de agendar uma visita.')


def fotos_cartaz(imovel: dict, fotos: list[Path]) -> list[Path]:
    """Três fotos de dentro para o cartaz: as indicadas em `fotos_cartaz` na ficha
    (início do nome do arquivo) ou, sem isso, três espalhadas pelo acervo."""
    restantes = fotos[1:]
    pedidas = [next((f for f in restantes if f.name.startswith(prefixo)), None)
               for prefixo in imovel.get("fotos_cartaz", [])]
    pedidas = [f for f in pedidas if f]
    if len(pedidas) >= 3:
        return pedidas[:3]
    if len(restantes) < 3:
        return []
    passo = len(restantes) / 3
    return [restantes[int(passo * n + passo / 2)] for n in range(3)]


def imagem_html(imovel: dict, foto: Path, alt: str, prefixo: str = "", primeira: bool = False) -> str:
    largura, altura = dimensoes_imagem(foto) or (900, 1200)
    carga = 'fetchpriority="high"' if primeira else 'loading="lazy"'
    return (f'<img src="{e(foto_url(imovel, foto, prefixo))}" alt="{e(alt)}" '
            f'width="{largura}" height="{altura}" {carga} decoding="async" />')


def tela_casa(corretor: dict, imovel: dict, n: int = 0, prefixo: str = "") -> str:
    """Uma casa por tela (porta Comprar): a foto ocupa a tela e, embaixo, o nome, as
    medidas, o preço e o caminho curto. O botão cheio é o passo mais rico que existe (o
    passeio; sem ele, a ficha); o de contorno é sempre a visita, pelo WhatsApp. Com
    passeio, a ficha continua a um toque, num link discreto."""
    fotos = fotos_imovel(imovel)
    ficha = f'{prefixo}imovel/{e(imovel["slug"])}.html'
    passeio = imovel.get("passeio_url", "")
    reservado = imovel.get("situacao") == "reservado"
    titulo = " ".join(p.strip() for p in imovel.get("titulo_capa", "").split("|") if p.strip()) or nome_curto(imovel)
    medidas = []
    if imovel.get("area"):
        medidas.append(f"{metragem(imovel['area'])} m² construídos")
    if imovel.get("area_terreno"):
        medidas.append(f"terreno de {metragem(imovel['area_terreno'])} m²")
    medidas = medidas or [p for p in resumo(imovel).split(" · ") if p]
    # o bairro só entra quando não é o próprio nome mostrado; a cidade entra sempre
    etiqueta = " · ".join(p for p in (
        "Reservado" if reservado else COMPRAR["etiqueta"],
        "" if imovel["bairro"] in titulo else imovel["bairro"], imovel["cidade"]) if p)

    foto = ""
    if fotos:
        largura, altura = dimensoes_imagem(fotos[0]) or (900, 1200)
        carga = 'fetchpriority="high"' if n == 0 else 'loading="lazy"'
        alt = f"{imovel['tipo']} em {imovel['bairro']}, {imovel['cidade']}"
        foto = (f'<img class="casa-foto" src="{e(foto_url(imovel, fotos[0], prefixo))}" alt="{e(alt)}" '
                f'width="{largura}" height="{altura}" style="object-position:{e(imovel.get("foco_capa", "50% 50%"))}" '
                f'{carga} decoding="async" />')

    wa_visita = wa_imovel(corretor, imovel) if reservado else wa_compra(corretor, imovel)
    visita = (f'<a class="bt bt-fino" href="{e(wa_visita)}" target="_blank" rel="noopener">'
              f'{"Avisar quando liberar" if reservado else COMPRAR["agendar"]}</a>')
    link_ficha = ""
    if passeio:
        cheio = (f'<a class="bt bt-cheio" href="{e(passeio)}" target="_blank" rel="noopener">'
                 f'{e(rotulo_passeio(imovel))}</a>')
        rotulo_ficha = (COMPRAR["ficha_link"].format(n=len(fotos)) if len(fotos) > 1 else "Ver a ficha")
        link_ficha = f'<a href="{ficha}">{e(rotulo_ficha)}</a>'
    else:
        rotulo_ficha = (COMPRAR["ficha_com_fotos"].format(n=len(fotos)) if len(fotos) > 1 else "Ver a ficha")
        cheio = f'<a class="bt bt-cheio" href="{ficha}">{e(rotulo_ficha)}</a>'
    slug = e(imovel["slug"])
    return f"""<article class="casa{'' if foto else ' casa--sem-foto'}" id="v-{slug}" aria-labelledby="c-{slug}">
  {foto}
  <div class="casa-info">
    <p class="sobre-linha">{e(etiqueta)}</p>
    <h2 id="c-{slug}">{e(titulo)}</h2>
    <p class="casa-medidas">{e(' · '.join(medidas))}</p>
    <p class="preco">{moeda(valor_venda(imovel))}</p>
    <div class="acoes">{cheio}{visita}</div>
    <p class="casa-pe">{link_ficha}<span>{e(COMPRAR['role'])}</span></p>
  </div>
</article>"""


def rubrica(corretor: dict, link: str = "", prefixo: str = "", wa: str = "") -> str:
    """Assinatura da página: retrato com corte de telhado, nome e CRECI, conversa e trajetória.
    `wa` já chega escapado."""
    foto = ""
    for campo in ("foto_capa", "foto"):
        valor = corretor.get(campo, PENDENTE)
        if not valor or valor == PENDENTE:
            continue
        arquivo = (ROOT / valor).resolve()
        if arquivo.is_relative_to(ASSETS.resolve()) and arquivo.is_file():
            largura, altura = dimensoes_imagem(arquivo) or (1068, 1600)
            url = prefixo + quote(arquivo.relative_to(ROOT).as_posix(), safe="/")
            foto = (f'<span class="rubrica-foto"><img src="{e(url)}" width="{largura}" height="{altura}" '
                    'alt="Igor Santiago, corretor de imóveis" loading="lazy" decoding="async" /></span>')
            break
    botao = (f'<a class="bt bt-fino" href="{wa}" target="_blank" rel="noopener">Falar com Igor</a>'
             if wa else "")
    botao += f'<a class="rubrica-link" href="{prefixo}sobre.html">{e(link)}</a>' if link else ""
    botao = f'<div class="rubrica-acoes">{botao}</div>' if botao else ""
    return (f'<div class="rubrica" data-reveal style="--atraso:120ms">{foto}<div class="rubrica-texto">'
            f'<p class="rubrica-nome"><b>{e(corretor["nome_pessoa"])}</b>'
            f'<span class="assinatura"><span>{e(corretor["titulo_profissional"])}</span><i> · </i>'
            f'<span>{e(corretor["creci"])}</span></span></p>{botao}</div></div>')


def pagina_comprar(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    """Porta Comprar: uma casa por tela (só a vitrine, ver VITRINE_MINIMO) e, depois da
    última, a tela que chama o proprietário. Abaixo: como funciona, dúvidas e o convite."""
    caminho = ROTAS["comprar"]
    prefixo = prefixo_de(caminho)
    vendas = vitrine_venda(imoveis)
    prazo = corretor["resposta_prometida"]
    tem_passeio = any(i.get("passeio_url") for i in vendas)
    wa_dono = e(wa_link(corretor, ENTRADA["mensagem_dono"]))

    telas = "".join(tela_casa(corretor, i, n, prefixo) for n, i in enumerate(vendas))
    vazio = ("" if vendas else
             f'<div class="casas-vazio"><p class="sobre-linha">{e(COMPRAR["sobrelinha"])}</p>'
             f'<p class="casas-vazio-texto">{e(COMPRAR["apoio_vazio"].format(prazo=prazo))}</p></div>')
    proxima = f"""<section class="casa-proxima" aria-labelledby="t-dono">
  <p class="sobre-linha">{e(COMPRAR['dono_sobrelinha'])}</p>
  <h2 id="t-dono">{e(COMPRAR['dono_titulo'])}</h2>
  <p>{e(COMPRAR['dono_apoio'])}</p>
  <a class="bt bt-cheio" href="{wa_dono}" target="_blank" rel="noopener">{e(COMPRAR['dono_botao'])}</a>
</section>"""
    lista = f"""
<section class="casas" id="a-venda" aria-labelledby="t-pagina">
  <h1 class="so-leitor" id="t-pagina">{e(COMPRAR['titulo_leitor'])}</h1>
  {vazio}{telas}
  {proxima}
</section>"""

    passos = list(COMPRAR["etapas"])
    etapas = "".join(
        f'<li class="etapa" data-reveal style="--atraso:{200 + n * 140}ms"><span class="etapa-n">{n + 1:02d}</span>'
        f'<h3>{e(nome)}</h3><p>{e(texto)}</p></li>'
        for n, (nome, texto) in enumerate(passos))
    base = corretor["site_url"].rstrip("/")
    # as mesmas etapas, visíveis na página, vão para os dados estruturados (checklist de GEO)
    como_fazer = {'@type': 'HowTo', '@id': f'{base}/{caminho}#como-funciona',
                  'name': 'Como comprar um imóvel com ' + corretor['nome_pessoa'],
                  'step': [{'@type': 'HowToStep', 'position': n, 'name': nome, 'text': texto}
                           for n, (nome, texto) in enumerate(passos, 1)]}
    como = f"""
<section class="bloco como" id="como-funciona" aria-labelledby="t-como">
  <header class="bloco-cabeca">
    <div class="cabeca-titulo"><p class="sobre-linha" data-reveal>{e(COMPRAR['como_sobrelinha'])}</p>
    <h2 class="bloco-titulo bloco-titulo--menor" id="t-como" style="--larg:{larg(COMPRAR['como_titulo'])}" data-reveal>{titulo_linhas(COMPRAR['como_titulo'])}</h2></div>
    <div class="como-quem"><p class="bloco-apoio" {reveal(1, 120)}>{e(COMPRAR['como_apoio'])}</p>
    {rubrica(corretor, COMPRAR['rubrica_link'], prefixo=prefixo, wa=e(wa_link(corretor, corretor['mensagem_whatsapp_geral'])))}</div>
  </header>
  <ol class="etapas">{etapas}</ol>
</section>"""

    faq = faq_comprar(corretor, tem_passeio)
    wa = e(wa_link(corretor, COMPRAR["mensagem_procura"]))
    fecho = bloco_fecho(corretor, COMPRAR["fecho_titulo"],
                        tuple(frase.format(prazo=prazo) for frase in COMPRAR["fecho_apoio"]),
                        COMPRAR["fecho_botao"], wa, assinatura=False)
    corpo = lista + como + secao_duvidas(COMPRAR["faq_titulo"], faq) + fecho

    primeiro = next((i for i in vendas if fotos_imovel(i)), None)
    foto_topo = foto_url(primeiro, fotos_imovel(primeiro)[0]) if primeiro else ""
    social = ((base + "/" + foto_topo, f"{primeiro['tipo']} em {primeiro['bairro']}, {primeiro['cidade']}")
              if foto_topo else None)
    return pagina(
        titulo=COMPRAR["titulo_pagina"], descricao=COMPRAR["descricao"],
        corpo=corpo, corretor=corretor, imoveis=imoveis, ativo=caminho, prefixo=prefixo,
        mensagem_wa=COMPRAR["mensagem_procura"], publicar=publicar, preload=foto_topo,
        social=social, pele="comprar", porta="comprar", barra=None,
        jsonld=jsonld(corretor, imoveis, caminho, faq, extra=[como_fazer]))


# --------------------------------------------------------------------------
# alugar/ — a segunda pergunta (morar ou negócio) e as duas listas de aluguel
# Duas portas (28/11/2026): alugar/ pergunta "para quê?"; alugar/morar/ e
# alugar/comercial/ são a mesma peça, com texto próprio. Na lista, cada imóvel é
# foto, nome e custo do mês; a conta do mês mora na ficha e a conta de entrada
# (primeiro aluguel + caução) continua na página, trocando de imóvel no toque.
# Texto novo desta página é proposta até Igor aprovar (IS-41).
# --------------------------------------------------------------------------

ALUGAR = {
    "residencial": {
        # nome da segunda porta: placa do topo, rótulo da lista e da ficha, trilha do JSON-LD
        "rotulo": "Para morar",
        "titulo_pagina": "Aluguel residencial em Feira de Santana | Igor Santiago Imóveis",
        "descricao": ("Imóveis para alugar em Feira de Santana, com a conta do mês na ficha: o aluguel, "
                      "o que está incluso e o que fica à parte. Igor Santiago, CRECI-BA 28.140."),
        # {n} entra por extenso ("Três imóveis para morar")
        "titulo_um": "Um imóvel para morar",
        "titulo_varios": "{n} imóveis para morar",
        "titulo_vazio": "Para morar",
        "apoio": "O custo do mês aparece na ficha de cada um.",
        "apoio_um": "O custo do mês aparece na ficha.",
        "tambem_venda": "Também à venda · {valor}",
        # convite do botão preso ao pé da tela no celular
        "barra": "Diga o que você procura",
        "apoio_vazio": ("Nenhum imóvel para alugar publicado neste momento. "
                        "Diga o que procura. {prazo} pelo WhatsApp."),
        "lista_rotulo": "Imóveis para alugar",
        "como_sobrelinha": "Como funciona",
        "como_titulo": ("Da conversa", "às chaves."),
        "como_apoio": "Quem conduz o aluguel é uma pessoa só. Você fala comigo em todas as etapas.",
        "etapas": [
            ("Conversa", "Você me diz o bairro, o tipo de imóvel e quanto cabe no mês."),
            ("Conta do mês", "O aluguel e o que está incluso aparecem na página, antes de você sair de\u00a0casa."),
            ("Visita", "Agendada pelo WhatsApp e acompanhada por mim. A localização exata é enviada no agendamento."),
            ("Contrato", "Garantia e documentos explicados antes da proposta. Sigo com você até a entrega das chaves."),
        ],
        "entrada_sobrelinha": "Para entrar",
        "entrada_titulo": ("A conta", "de entrada."),
        "entrada_apoio": "Primeiro aluguel e caução, pagos no ato. Escolha o imóvel e veja o valor antes da\u00a0visita.",
        "entrada_apoio_um": "Primeiro aluguel e caução, pagos no ato. O valor aparece aqui, antes da visita.",
        "entrada_primeiro": "Primeiro aluguel",
        "entrada_caucao": "Caução · {n}",
        "entrada_total": "Você paga no ato",
        "entrada_depois": "Depois, {valor} por mês{inclusos}.{iptu}",
        "entrada_iptu_fora": " IPTU à parte.",
        "entrada_iptu_consultar": " IPTU a confirmar.",
        "entrada_ficha": "Ver a ficha",
        "faq_titulo": ("Antes de", "alugar."),
        "nota": ("Aluguel, condomínio e IPTU confirmados na documentação antes da proposta. "
                 "Eu esclareço as condições do contrato com você antes da\u00a0assinatura."),
        "rubrica_link": "Minha trajetória",
        "fecho_titulo": ("Conte o que", "quer alugar."),
        "fecho_apoio": ("Bairro, tipo de imóvel e quanto cabe no mês.", "{prazo} pelo WhatsApp."),
        "fecho_botao": "Quero falar com Igor",
        "fecho_alternativa": "Prefiro falar pelo WhatsApp",
        "fecho_primeiro": "Apartamento",
        "mensagem": "Olá, Igor. Quero agendar uma conversa para alugar um apartamento ou casa.",
        # dúvidas de quem procura sala não entram na página de quem procura onde morar
        "faq_fora": ("Posso procurar uma sala sem ter CNPJ ainda?",),
    },
    # a mesma peça do residencial; o que muda é o texto: quem aluga para o negócio lê custo fixo
    "comercial": {
        "rotulo": "Para o seu negócio",
        "titulo_pagina": "Sala comercial para alugar em Feira de Santana | Igor Santiago Imóveis",
        "descricao": ("Sala comercial para alugar em Feira de Santana, com o custo fixo do mês na página: "
                      "o aluguel e o que está incluso nele. Igor Santiago, CRECI-BA 28.140."),
        "titulo_um": "Um lugar para o seu negócio",
        "titulo_varios": "Um lugar para o seu negócio",
        "titulo_vazio": "Para o seu negócio",
        "tambem_venda": "Também à venda · {valor}",
        # quem não achou o tamanho certo diz o que precisa (a linha abre o WhatsApp)
        "outro_titulo": "Precisa de outro tamanho ou de outro ponto?",
        "outro_apoio": "Diga a metragem e a região. {prazo}.",
        "barra": "Diga o que o seu negócio precisa",
        "apoio": "Salas e pontos comerciais em Feira de Santana.",
        "apoio_um": "Salas e pontos comerciais em Feira de Santana.",
        "apoio_vazio": ("Nenhum espaço comercial para alugar publicado neste momento. "
                        "Diga o que procura. {prazo} pelo WhatsApp."),
        "lista_rotulo": "Salas para alugar",
        "como_nome": "Como alugar uma sala comercial com {nome}",
        "como_sobrelinha": "Como funciona",
        "como_titulo": ("Da conversa", "às chaves."),
        "como_apoio": "Quem conduz o aluguel é uma pessoa só. Você fala comigo em todas as etapas.",
        "etapas": [
            ("Conversa", "Você me diz a atividade, a região e quanto cabe no mês."),
            ("Custo fixo", "O aluguel e o que está incluso aparecem na página, antes da visita."),
            ("Visita", "Agendada pelo WhatsApp e acompanhada por mim. A localização exata é enviada no agendamento."),
            ("Contrato", "Atividade pretendida, garantia e documentos conferidos antes da proposta. Sigo com você até a entrega das chaves."),
        ],
        "entrada_sobrelinha": "Para entrar",
        "entrada_titulo": ("A conta", "de entrada."),
        "entrada_apoio": "Primeiro aluguel e caução, pagos no ato. Escolha o imóvel e veja o valor antes da visita.",
        "entrada_apoio_um": "Primeiro aluguel e caução, pagos no ato. O valor aparece aqui, antes da visita.",
        "entrada_primeiro": "Primeiro aluguel",
        "entrada_caucao": "Caução · {n}",
        "entrada_total": "Você paga no ato",
        "entrada_depois": "Depois, {valor} por mês{inclusos}.{iptu}",
        "entrada_iptu_fora": " IPTU à parte.",
        "entrada_iptu_consultar": " IPTU a confirmar.",
        "entrada_ficha": "Ver a ficha",
        "faq_titulo": ("Antes de", "alugar."),
        "nota": ("Aluguel, condomínio e IPTU confirmados na documentação antes da proposta. "
                 "Eu confiro com você as condições para a atividade pretendida antes da assinatura."),
        "rubrica_link": "Minha trajetória",
        "fecho_titulo": ("Conte como é", "o seu negócio."),
        "fecho_apoio": ("{prazo} pelo WhatsApp.",),
        "fecho_botao": "Quero falar com Igor",
        "fecho_alternativa": "Prefiro falar pelo WhatsApp",
        "fecho_primeiro": "Sala comercial",
        # a mensagem do WhatsApp comercial mora no cadastro do corretor
        "mensagem_do_cadastro": "mensagem_whatsapp_comercial",
        "mensagem": "Olá, Igor. Quero agendar uma conversa para alugar uma sala ou ponto comercial.",
        # dúvidas de quem procura onde morar não entram na página de quem procura sala
        "faq_fora": ("Posso levar meu pet?", "Há opções mobiliadas?"),
    },
}

# A segunda pergunta ("alugar para quê?"): texto da prévia das duas portas (28/11/2026).
ESCOLHA = {
    "titulo_pagina": "Alugar em Feira de Santana: para morar ou para o seu negócio | Igor Santiago Imóveis",
    "descricao": ("Imóveis para alugar em Feira de Santana, para morar ou para o seu negócio. "
                  "Escolha o caminho e veja o custo do mês de cada um. Igor Santiago, CRECI-BA 28.140."),
    "sobrelinha": "Alugar",
    "titulo": "Alugar para quê?",
    "ver": "Ver imóveis",
    "vazio": "Nenhum disponível agora. Diga o que procura.",
}

NOMES_CONTAS = {"condominio": "condomínio", "iptu": "IPTU", "agua": "água", "luz": "luz",
                "gas": "gás", "internet": "internet"}


def juntar_e(itens: list[str]) -> str:
    """['condomínio', 'água', 'luz'] -> 'condomínio, água e luz'."""
    return itens[0] if len(itens) == 1 else ", ".join(itens[:-1]) + " e " + itens[-1]


def para_alugar(imoveis: list[dict], finalidade: str) -> list[dict]:
    """Aluguéis de uma finalidade, do maior para o menor custo do mês (a ordem do comprar.html)."""
    lista = [i for i in imoveis if i["operacao"] == "locacao" and i["finalidade"] == finalidade
             and i.get("situacao") not in {"alugado", "vendido"}]
    return sorted(lista, key=lambda i: -custo_mensal(i))


def linha_aluguel(imovel: dict) -> str:
    """Linha de apoio do imóvel na lista de aluguel: onde fica e o que tem, só com o que
    está na ficha. Para morar: bairro e medidas ("Santa Mônica · 3 quartos, 1 suíte, 2
    vagas"); sem medida informada, o tipo e o bairro. Comercial: quem aluga para o negócio
    lê custo fixo, então a linha diz também o que o aluguel inclui. O bairro sai quando o
    nome do imóvel já diz o lugar ("Av. Getúlio Vargas")."""
    detalhes = [p for p in resumo(imovel).split(" · ") if p]
    if imovel.get("mobiliado") == "sim":
        detalhes.append("mobiliado")
    local = "" if imovel["bairro"] in nome_curto(imovel) else imovel["bairro"]
    if imovel.get("finalidade") == "comercial":
        inclusas = [NOMES_CONTAS.get(c, c) for c in imovel.get("contas_inclusas", [])]
        inclusos = (juntar_e(inclusas) + (" inclusos" if len(inclusas) > 1 else " incluso")
                    if inclusas else "")
        partes = [imovel["tipo"], local, ", ".join(detalhes), inclusos]
    elif detalhes:
        partes = [local, ", ".join(detalhes)]
    else:
        partes = [imovel["tipo"], local]
    return " · ".join(p for p in partes if p)


def item_aluguel(imovel: dict, textos: dict, n: int = 0, prefixo: str = "") -> str:
    """Um imóvel na lista de aluguel: foto real grande, nome, custo do mês e a linha de
    apoio. O item inteiro leva à ficha, onde está a conta. Sem foto real não há bloco de
    imagem."""
    fotos = fotos_imovel(imovel)
    foto = ""
    if fotos:
        miniatura = fotos[0].parent / "_miniaturas" / "capa.webp"
        largura, altura = dimensoes_imagem(miniatura if miniatura.is_file() else fotos[0]) or (1200, 900)
        carga = 'fetchpriority="high"' if n == 0 else 'loading="lazy"'
        foto = (f'<span class="imovel-foto"><img src="{e(foto_card_url(imovel, fotos[0], prefixo))}" '
                f'alt="{e(imovel["tipo"])} em {e(imovel["bairro"])}, {e(imovel["cidade"])}" '
                f'width="{largura}" height="{altura}" style="object-position:{e(imovel.get("foco_capa", "50% 50%"))}" '
                f'{carga} decoding="async" /></span>')
    marcas = []
    if imovel.get("situacao") == "reservado":
        marcas.append("Reservado")
    if imovel.get("preco_venda"):
        marcas.append(textos["tambem_venda"].format(valor=moeda(imovel["preco_venda"])))
    etiqueta = f'<span class="imovel-marca">{e(" · ".join(marcas))}</span>' if marcas else ""
    slug = e(imovel["slug"])
    return f"""<a class="imovel-item{'' if foto else ' imovel-item--sem-foto'}" id="v-{slug}" href="{prefixo}imovel/{slug}.html" {reveal(min(n, 3), 90)}>
  {foto}
  <span class="imovel-linha"><b>{e(nome_curto(imovel))}</b><strong>{moeda(custo_mensal(imovel))}<small>/mês</small></strong></span>
  <span class="imovel-dados">{e(linha_aluguel(imovel))}</span>
  {etiqueta}
</a>"""


def contagem_aluguel(imoveis: list[dict], finalidade: str) -> str:
    """Linha da pergunta "alugar para quê?": quantos imóveis há atrás de cada resposta e a
    partir de quanto ("3 imóveis, a partir de R$ 1.600 por mês"). Valor = custo do mês."""
    lista = para_alugar(imoveis, finalidade)
    if not lista:
        return ESCOLHA["vazio"]
    menor = moeda(min(custo_mensal(i) for i in lista))
    if len(lista) == 1:
        nome = lista[0]["tipo"].lower() if finalidade == "comercial" else "imóvel"
        return f"1 {nome}, {menor} por mês"
    nome = "pontos comerciais" if finalidade == "comercial" else "imóveis"
    return f"{len(lista)} {nome}, a partir de {menor} por mês"


def pagina_alugar_escolha(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    """A segunda pergunta: alugar para morar ou para o negócio. Uma escolha por tela."""
    caminho = ROTAS["alugar"]
    prefixo = prefixo_de(caminho)
    caminhos = "".join(
        f"""<a class="caminho" href="{prefixo}{ROTAS[finalidade]}">
    <strong>{e(ALUGAR[finalidade]['rotulo'])}</strong>
    <small>{e(contagem_aluguel(imoveis, finalidade))}</small>
    <span class="entrar">{e(ESCOLHA['ver'])}</span>
  </a>""" for finalidade in ("residencial", "comercial"))
    corpo = f"""
<section class="pergunta" aria-labelledby="t-pagina">
  <header class="pergunta-cabeca"><p class="sobre-linha">{e(ESCOLHA['sobrelinha'])}</p>
    <h1 id="t-pagina">{e(ESCOLHA['titulo'])}</h1></header>
  {caminhos}
</section>"""
    return pagina(
        titulo=ESCOLHA["titulo_pagina"], descricao=ESCOLHA["descricao"],
        corpo=corpo, corretor=corretor, imoveis=imoveis, ativo=caminho, prefixo=prefixo,
        publicar=publicar, pele="pergunta", porta="alugar", barra=None,
        jsonld=jsonld(corretor, imoveis, caminho, []))


def entrada_aluguel(imovel: dict) -> tuple[int, int, int] | None:
    """(primeiro aluguel, caução, total pago no ato). Só quando a ficha traz `caucao_meses`:
    a conta nunca é deduzida do texto livre da garantia."""
    meses = imovel.get("caucao_meses")
    if imovel["operacao"] != "locacao" or not meses:
        return None
    caucao = imovel["preco"] * meses
    return imovel["preco"], caucao, imovel["preco"] + caucao


def faq_alugar(corretor: dict, finalidade: str) -> list[dict]:
    fora = ALUGAR[finalidade]["faq_fora"]
    return [d for d in faq_global(corretor) if d["pergunta"] not in fora]


def secao_entrada(textos: dict, lista: list[dict], prefixo: str = "") -> str:
    """A conta de entrada: uma conta por imóvel. Sem JS as contas ficam uma abaixo da
    outra, cada uma com o nome do imóvel; com JS a lista da esquerda escolhe qual aparece
    e a conta soma. `prefixo`: caminho de volta à raiz, para o link da ficha."""
    contas, botoes = [], []
    for n, imovel in enumerate(lista):
        entrada = entrada_aluguel(imovel)
        if not entrada:
            continue
        primeiro, caucao, total = entrada
        meses = imovel["caucao_meses"]
        mes = custo_mensal(imovel)
        inclusas = [NOMES_CONTAS.get(c, c) for c in imovel.get("contas_inclusas", [])]
        inclusos = (", com " + juntar_e(inclusas) + (" inclusos" if len(inclusas) > 1 else " incluso")
                    if inclusas and mes == imovel["preco"] else
                    " com os encargos informados" if mes != imovel["preco"] else "")
        # o IPTU que não entra no número não some da frase
        iptu = ("" if "iptu" in imovel.get("contas_inclusas", []) or imovel.get("iptu")
                else textos["entrada_iptu_fora"] if imovel.get("iptu_nao_incluido") == "sim"
                else textos["entrada_iptu_consultar"])
        alvo = f'e-{e(imovel["slug"])}'
        nome = nome_curto(imovel)
        rotulo_caucao = textos["entrada_caucao"].format(n="1 aluguel" if meses == 1 else f"{meses} aluguéis")
        acessivel = (f'{textos["entrada_total"]}: {numero_extenso(total)} '
                     + ("real" if total == 1 else "reais"))
        botoes.append(
            f'<button class="entrada-botao" type="button" aria-pressed="{"true" if not botoes else "false"}" '
            f'aria-controls="{alvo}"><span>{e(nome)}</span><b>{moeda(mes)}<small>/mês</small></b></button>')
        contas.append(f'''<div class="entrada-conta" id="{alvo}">
  <h3 class="folha-h">{e(nome)}</h3>
  <dl class="conta-linhas">
    <div class="conta-linha"><dt>{e(textos["entrada_primeiro"])}</dt><dd>{moeda(primeiro)}</dd></div>
    <div class="conta-linha"><dt>{e(rotulo_caucao)}</dt><dd>{moeda(caucao)}</dd></div>
  </dl>
  <div class="conta-regua" aria-hidden="true"></div>
  <p class="conta-total" data-entrada-total="{total}" aria-label="{e(acessivel)}"><span class="conta-legenda">{e(textos["entrada_total"])}:</span> <strong>{moeda(total)}</strong></p>
  <p class="conta-nota">{e(textos["entrada_depois"].format(valor=moeda(mes), inclusos=inclusos, iptu=iptu))}
    <a class="rubrica-link" href="{prefixo}imovel/{e(imovel["slug"])}.html">{e(textos["entrada_ficha"])}</a></p>
</div>''')
    if not contas:
        return ""
    escolha = (f'<div class="entrada-escolha" role="group" aria-label="Escolha o imóvel" hidden>{"".join(botoes)}</div>'
               if len(contas) > 1 else "")
    apoio = textos["entrada_apoio"] if len(contas) > 1 else textos["entrada_apoio_um"]
    return f"""
  <section class="bloco entrada" id="entrada" aria-labelledby="t-entrada" data-entrada>
    <div class="folha-miolo">
      <div class="folha-conta">
        <div class="cabeca-titulo"><p class="sobre-linha" data-reveal>{e(textos['entrada_sobrelinha'])}</p>
        <h2 class="bloco-titulo bloco-titulo--menor" id="t-entrada" style="--larg:{larg(textos['entrada_titulo'])}" data-reveal>{titulo_linhas(textos['entrada_titulo'])}</h2></div>
        <p class="entrada-apoio" {reveal(1, 120)}>{e(apoio)}</p>
        {escolha}
      </div>
      <div class="folha-leitura entrada-contas" data-reveal>{"".join(contas)}</div>
    </div>
  </section>"""


def pagina_alugar(corretor: dict, imoveis: list[dict], finalidade: str, publicar: bool = False) -> str:
    """Lista de aluguel de uma finalidade (morar ou negócio): foto grande, nome e custo do
    mês de cada imóvel; a conta mora na ficha. Abaixo da lista: como funciona, a conta de
    entrada, as dúvidas e o formulário, que é o fecho da página."""
    textos = ALUGAR[finalidade]
    caminho = ROTAS[finalidade]
    prefixo = prefixo_de(caminho)
    lista_imoveis = para_alugar(imoveis, finalidade)
    prazo = corretor["resposta_prometida"]
    mensagem = corretor.get(textos.get("mensagem_do_cadastro", "")) or textos["mensagem"]
    wa = e(wa_link(corretor, mensagem))
    if not lista_imoveis:
        titulo, apoio = textos["titulo_vazio"], textos["apoio_vazio"].format(prazo=prazo)
    elif len(lista_imoveis) == 1:
        titulo, apoio = textos["titulo_um"], textos["apoio_um"]
    else:
        quantos = numero_extenso(len(lista_imoveis))
        titulo, apoio = textos["titulo_varios"].format(n=quantos[:1].upper() + quantos[1:]), textos["apoio"]
    cabeca = f"""
<section class="lista-cabeca" aria-labelledby="t-pagina">
  <p class="sobre-linha">Alugar · {e(textos['rotulo'])}</p>
  <h1 id="t-pagina">{e(titulo)}</h1>
  <p class="lista-apoio">{e(apoio)}</p>
</section>"""

    lista = ""
    if lista_imoveis:
        outro = ""
        if textos.get("outro_titulo"):
            outro = (f'<a class="outro" href="{wa}" target="_blank" rel="noopener" data-reveal>'
                     f'<b>{e(textos["outro_titulo"])}</b>'
                     f'<small>{e(textos["outro_apoio"].format(prazo=prazo))}</small></a>')
        lista = (f'<section class="imoveis" id="para-alugar" aria-label="{e(textos["lista_rotulo"])}">'
                 + "".join(item_aluguel(i, textos, n, prefixo) for n, i in enumerate(lista_imoveis))
                 + outro + '</section>')

    passos = list(textos["etapas"])
    etapas = "".join(
        f'<li class="etapa" data-reveal style="--atraso:{200 + n * 140}ms"><span class="etapa-n">{n + 1:02d}</span>'
        f'<h3>{e(nome)}</h3><p>{e(texto)}</p></li>'
        for n, (nome, texto) in enumerate(passos))
    base = corretor["site_url"].rstrip("/")
    como_fazer = {'@type': 'HowTo', '@id': f'{base}/{caminho}#como-funciona',
                  'name': textos.get('como_nome', 'Como alugar um imóvel com {nome}').format(nome=corretor['nome_pessoa']),
                  'step': [{'@type': 'HowToStep', 'position': n, 'name': nome, 'text': texto}
                           for n, (nome, texto) in enumerate(passos, 1)]}
    como = f"""
<section class="bloco como como--so" id="como-funciona" aria-labelledby="t-como">
  <header class="bloco-cabeca">
    <div class="cabeca-titulo"><p class="sobre-linha" data-reveal>{e(textos['como_sobrelinha'])}</p>
    <h2 class="bloco-titulo bloco-titulo--menor" id="t-como" style="--larg:{larg(textos['como_titulo'])}" data-reveal>{titulo_linhas(textos['como_titulo'])}</h2></div>
    <div class="como-quem"><p class="bloco-apoio" {reveal(1, 120)}>{e(textos['como_apoio'])}</p></div>
  </header>
  <ol class="etapas">{etapas}</ol>
</section>"""

    faq = faq_alugar(corretor, finalidade)
    folha = f"""
<div class="folha folha--alugar">
  <span class="folha-telhado" data-reveal aria-hidden="true"></span>{secao_entrada(textos, lista_imoveis, prefixo)}
  {secao_duvidas(textos['faq_titulo'], faq)}
  <footer class="folha-pe"><div class="folha-pe-miolo">
    <span class="fio" data-reveal aria-hidden="true"></span>
    <p class="folha-nota" data-reveal style="--atraso:220ms">{e(textos['nota'])}</p>
    {rubrica(corretor, textos['rubrica_link'], prefixo=prefixo, wa=wa)}
  </div></footer>
</div>"""

    fecho = formulario_lead(corretor, publicar, prefixo=prefixo, fecho={
        "titulo": textos["fecho_titulo"], "apoio": textos["fecho_apoio"], "botao": textos["fecho_botao"],
        "alternativa": textos["fecho_alternativa"], "wa": wa, "primeiro": textos["fecho_primeiro"]})
    corpo = cabeca + lista + como + folha + fecho

    primeiro = next((i for i in lista_imoveis if fotos_imovel(i)), None)
    foto_topo = foto_card_url(primeiro, fotos_imovel(primeiro)[0]) if primeiro else ""
    social_foto = foto_url(primeiro, fotos_imovel(primeiro)[0]) if primeiro else ""
    social = ((base + "/" + social_foto, f"{primeiro['tipo']} em {primeiro['bairro']}, {primeiro['cidade']}")
              if social_foto else None)
    return pagina(
        titulo=textos["titulo_pagina"], descricao=textos["descricao"],
        corpo=corpo, corretor=corretor, imoveis=imoveis, ativo=caminho, prefixo=prefixo,
        mensagem_wa=mensagem, publicar=publicar, preload=foto_topo,
        social=social, pele="alugar", porta="alugar", sub=finalidade, barra=textos["barra"],
        jsonld=jsonld(corretor, imoveis, caminho, faq, extra=[como_fazer]))


def secao_mapa_bairros(imoveis: list[dict]) -> str:
    por_bairro: dict[str, list[dict]] = {}
    for i in imoveis:
        por_bairro.setdefault(f"{i['bairro']}|{i['cidade']}", []).append(i)

    cartoes = []
    for n, chave in enumerate(sorted(por_bairro)):
        if len(cartoes) == 6:
            break
        coordenada = COORDENADAS_BAIRRO.get(chave)
        if not coordenada:
            continue
        lista = por_bairro[chave]
        bairro, cidade = lista[0]["bairro"], lista[0]["cidade"]
        lat, lon = coordenada
        delta = 0.012
        bbox = f"{lon - delta},{lat - delta},{lon + delta},{lat + delta}"
        embed = (f"https://www.openstreetmap.org/export/embed.html"
                 f"?bbox={bbox}&layer=mapnik&marker={lat},{lon}")
        rotulo = "1 imóvel" if len(lista) == 1 else f"{len(lista)} imóveis"
        cartoes.append(f"""<a class="bairro-card" href="#lista" data-bairro-card="{e(bairro)}" {reveal(n, 80)}>
  <div class="bairro-frame"><iframe src="{e(embed)}" loading="lazy" tabindex="-1"
       title="Mapa de {e(bairro)}" referrerpolicy="no-referrer-when-downgrade"></iframe></div>
  <p class="bairro-nome">{e(bairro)}</p>
  <p class="bairro-qtd">{rotulo} · {e(cidade)}</p>
</a>""")

    if not cartoes:
        return ""
    return f"""
<section class="secao secao-bairros">
  <div class="wrap">
    <p class="sobrelinha" {reveal(0)}>Onde ficam</p>
    <h2 {reveal(1)}>Escolha pelo bairro, veja no mapa antes de abrir a ficha.</h2>
    <div class="bairros-grade">{"".join(cartoes)}</div>
  </div>
</section>
"""


def pagina_catalogo(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    locacoes = [i for i in imoveis if i['operacao'] == 'locacao'
                and i.get('situacao') not in {'alugado', 'vendido'}]
    cards = "".join(card(i, corretor, numero=n, atraso=min(n - 1, 5) * 70)
                    for n, i in enumerate(locacoes, 1))

    def opcoes(chave: str) -> str:
        vistos = sorted({str(i[chave]) for i in locacoes})
        return "".join(f'<option value="{e(v)}">{e(v)}</option>' for v in vistos)

    corpo = f"""
<section class="cabeca-pagina">
  <div class="wrap">
    <h1>Imóveis para alugar</h1>
    <p>Compare bairro, metragem e custo mensal antes de marcar uma visita.
       Veja opções residenciais e comerciais e confira as condições de cada aluguel.</p>
  </div>
</section>
{secao_mapa_bairros(imoveis)}
<section class="secao">
  <div class="wrap">
    <form class="filtros" id="filtros" aria-label="Filtrar imóveis">
      <label>Tipo
        <select name="tipo"><option value="">Todos</option>{opcoes('tipo')}</select>
      </label>
      <label>Bairro
        <select name="bairro"><option value="">Todos</option>{opcoes('bairro')}</select>
      </label>
      <label>Finalidade
        <select name="finalidade"><option value="">Todas</option><option value="residencial">Residencial</option><option value="comercial">Comercial</option></select>
      </label>
      <label>Faixa de aluguel
        <select name="faixa"><option value="">Qualquer</option><option value="0-2000">Até R$ 2.000</option><option value="2000-3000">R$ 2.000–3.000</option><option value="3000-">Acima de R$ 3.000</option></select><span class="faixa-aviso mini" hidden>só para locação</span>
      </label>
      <label>Ordenar
        <select name="ordem">
          <option value="destaque">Relevância</option>
          <option value="menor">Menor preço</option>
          <option value="maior">Maior preço</option>
        </select>
      </label>
      <button type="button" class="btn btn-limpar" id="limpar">Limpar</button>
    </form>

    <p class="contagem" id="contagem" aria-live="polite"></p>
    <div class="grade-cards" id="lista">{cards}</div>
    <p class="vazio" id="vazio" hidden>Nenhum imóvel com esses filtros.
       <button type="button" class="link-botao" id="limpar2">Limpar filtros</button>
       ou <a href="{ROTAS['residencial']}#quero-alugar">conte o que procura</a>.</p>
  </div>
</section>
"""
    return pagina(
        titulo="Imóveis para alugar em Feira de Santana | Igor Santiago Imóveis",
        descricao="Aluguel residencial e comercial em Feira de Santana. Compare bairros, custos mensais e condições; fale direto com Igor Santiago, CRECI-BA 28.140.",
        corpo=corpo, publicar=publicar, jsonld=jsonld(corretor, imoveis, "imoveis.html", []), corretor=corretor, imoveis=imoveis,
        ativo="imoveis.html", porta="alugar")


# --------------------------------------------------------------------------
# ficha do imóvel — pele "Marca forte"
# A página é o documento do imóvel. Em cima, escuro: nome, preço e a rua de fotos
# que se arrasta de lado (cada foto na proporção em que foi tirada, com corte de
# telhado). Embaixo, uma folha de papel com telhado: a conta, as medidas, a
# descrição e as dúvidas, assinada pela rubrica do corretor.
# Texto novo desta página é proposta até Igor aprovar (IS-41).
# --------------------------------------------------------------------------

FICHA = {
    "contador_fotos": "{n} fotos",
    "contador_videos": "{n} vídeos",
    "fim_sobrelinha": "{n} fotos reais",
    "fim_passeio": ("Agora,", "por dentro."),
    "fim_visita": ("Agora,", "de perto."),
    "videos_titulo": ("Por dentro,", "em vídeo."),
    "videos_apoio": "Assista aos ambientes antes da visita.",
    "video_rotulo": "Vídeo {n}",
    "folha_sobrelinha": "Ficha do imóvel",
    "folha_titulo": "em números.",
    "valor_venda": "Valor de venda",
    "tambem_venda": "Também à venda",
    "tambem_venda_botao": "Conversar sobre a compra",
    "ver_conta": "Ver a conta do mês",
    "sobre": "Sobre o imóvel",
    "destaques": "Destaques",
    "local": "Localização",
    "local_nota": "Localização aproximada do bairro. A exata é enviada ao agendar a visita.",
    "nota": ("Medidas e valores conferidos na documentação antes de qualquer proposta. "
             "Nada aqui substitui a certidão de matrícula, que eu levo na visita."),
    "reservado": "Proposta em análise. Posso registrar seu interesse como segunda opção.",
    "faq_titulo": ("Antes de", "visitar."),
    "rubrica_link": "Minha trajetória",
    "passeio_sobrelinha": "Passeio",
    "passeio_titulo": ("Conheça", "por dentro."),
    "passeio_apoio": ("Uma página só deste imóvel, cômodo a cômodo, com fotos reais. "
                      "Quem chega para a visita já conhece {o_imovel}."),
    "fecho_titulo": ("A visita", "é comigo."),
    "fecho_apoio": ("Agendada pelo WhatsApp e acompanhada por mim.", "{prazo}."),
    "fecho_titulo_reservado": ("Proposta", "em análise."),
    "fecho_apoio_reservado": ("Posso registrar seu interesse como segunda opção.", "{prazo}."),
    # o voltar da ficha leva sempre para a lista do mesmo tipo, nunca para outro
    "voltar": {"comprar": "Ver os imóveis à venda",
               "residencial": "Ver os outros imóveis para morar",
               "comercial": "Ver outros pontos para o seu negócio"},
    # ficha de aluguel que também aceita compra: o título da aba não diz só "Aluguel"
    "titulo_aluguel_ou_venda": "{tipo}{predio} para alugar ou comprar – {bairro}, {cidade}",
}

# (como a folha chama o imóvel, onde o botão do passeio diz que a pessoa entra)
ARTIGO_TIPO = {
    "Casa": ("A casa", "na casa"), "Casa em condomínio": ("A casa", "na casa"),
    "Apartamento": ("O apartamento", "no apartamento"), "Cobertura": ("A cobertura", "na cobertura"),
    "Sala comercial": ("A sala", "na sala"), "Loja": ("A loja", "na loja"),
}


def artigo_tipo(imovel: dict) -> tuple[str, str]:
    return ARTIGO_TIPO.get(imovel.get("tipo", ""), ("O imóvel", "no imóvel"))


def rotulo_passeio(imovel: dict) -> str:
    """Botão do passeio: "Entrar na casa" (o mesmo texto na vitrine e na ficha)."""
    return "Entrar " + artigo_tipo(imovel)[1]


VIDEO_MINIMO = 5  # segundos


def videos_imovel(imovel: dict) -> list[Path]:
    """Vídeos que vão para o site. Trecho com menos de VIDEO_MINIMO segundos fica de fora
    (decisão de Igor em 26/11/2026, IS-52): o arquivo continua na pasta, só não é publicado.
    Vídeo de duração ilegível entra (não dá para dizer que é curto)."""
    ficha = imovel.get('_arquivo')
    if not ficha:
        return []
    pasta = Path(ficha).parent / 'videos-tratados'
    if not pasta.is_dir():
        return []
    return [v for v in sorted(pasta.glob('*.mp4')) if not 0 < duracao_mp4(v) < VIDEO_MINIMO]


def duracao_mp4(arquivo: Path) -> int:
    """Duração do vídeo em segundos, lida do cabeçalho 'mvhd' do MP4 (sem pacote externo).
    Arquivo ilegível ou sem cabeçalho devolve 0 e o rótulo sai sem tempo."""
    try:
        dados = arquivo.read_bytes()
    except OSError:
        return 0
    pos = dados.find(b'mvhd')
    if pos < 0 or len(dados) < pos + 36:
        return 0
    versao = dados[pos + 4]
    if versao == 1:
        escala = int.from_bytes(dados[pos + 24:pos + 28], 'big')
        duracao = int.from_bytes(dados[pos + 28:pos + 36], 'big')
    else:
        escala = int.from_bytes(dados[pos + 16:pos + 20], 'big')
        duracao = int.from_bytes(dados[pos + 20:pos + 24], 'big')
    return round(duracao / escala) if escala else 0


def nome_predio(imovel: dict) -> str:
    if imovel.get('empreendimento'):
        return str(imovel['empreendimento']).strip()
    titulo = imovel.get('titulo', '')
    achado = re.search(r'\bno\s+(.+?)(?:,\s*(?:Santa Mônica|Capuchinhos|Centro|Getúlio Vargas|Feira de Santana)\b|$)',
                       titulo, flags=re.IGNORECASE)
    return achado.group(1).strip() if achado else ''


def nome_ficha(imovel: dict) -> str:
    """Nome grande da ficha: o nome curto do imóvel; sem ele, o tipo (o título inteiro
    vem logo abaixo, dentro do mesmo <h1>)."""
    return imovel.get("nome_curto") or nome_predio(imovel) or imovel["tipo"]


def partir_nome(nome: str) -> tuple[str, ...]:
    """Nome comprido vira duas linhas equilibradas; a quebra nunca deixa palavra
    curta ("das", "de") pendurada no fim da primeira linha."""
    if len(nome) <= 12 or " " not in nome:
        return (nome,)
    cortes = [k for k, c in enumerate(nome) if c == " "]
    firmes = [k for k in cortes if len(nome[:k].rsplit(" ", 1)[-1]) > 3] or cortes
    k = min(firmes, key=lambda k: abs(k - len(nome) / 2))
    return (nome[:k], nome[k + 1:])


def lista_pontos(itens: list[str], classe: str) -> str:
    """Itens separados por ponto. O ponto é desenhado no CSS antes de cada item e o da
    primeira posição de cada linha fica fora da caixa (cortado): linha nenhuma começa
    ou termina em separador."""
    return (f'<p class="{classe} pontos">' + ''.join(f'<span>{e(i)}</span>' for i in itens if i) + '</p>')


def secao_do_imovel(imovel: dict) -> tuple[str, str, list[tuple[str, str]]]:
    """Onde o imóvel mora no site: a porta e a segunda linha que o topo marca, e o caminho
    de volta, do mais largo para a lista do próprio tipo [(rótulo, endereço), ...]. Vale
    para o topo, o rótulo da ficha e a trilha do JSON-LD. Aluguel que também aceita compra
    continua na porta Alugar."""
    if imovel["operacao"] == "venda":
        return "comprar", "", [("Comprar", ROTAS["comprar"])]
    finalidade = "comercial" if imovel.get("finalidade") == "comercial" else "residencial"
    return "alugar", finalidade, [("Alugar", ROTAS["alugar"]),
                                  (ALUGAR[finalidade]["rotulo"], ROTAS[finalidade])]


def _tira(quadros: str, contador: str, rotulo: str, anterior: str, proxima: str) -> str:
    """Tira que se arrasta de lado. Sem JS continua rolando (é rolagem nativa) e o
    contador mostra o total; com JS ganha contagem, o fio de progresso e as setas."""
    return f"""<div class="tira" data-tira>
  <div class="tira-rolo" tabindex="0" role="group" aria-label="{e(rotulo)}: arraste para o lado">
    <ul class="tira-trilho">{quadros}</ul>
  </div>
  <div class="tira-pe">
    <p class="tira-conta">{e(contador)}</p>
    <span class="tira-fio" aria-hidden="true"><i></i></span>
    <div class="tira-setas">
      <button class="tira-seta" type="button" data-anterior aria-label="{e(anterior)}">&#8592;</button>
      <button class="tira-seta" type="button" data-proxima aria-label="{e(proxima)}">&#8594;</button>
    </div>
  </div>
</div>"""


def tira_fim(titulo: tuple[str, str], sobrelinha: str, acao: str, href: str) -> str:
    """Último quadro da tira: quem arrastou até o fim recebe o próximo passo.
    `href` já chega escapado."""
    return (f'<li class="tira-quadro tira-fim" style="--r:.75"><a href="{href}" target="_blank" rel="noopener">'
            f'<span class="tira-fim-sobre">{e(sobrelinha)}</span>'
            f'<b>{e(titulo[0])}<br />{e(titulo[1])}</b>'
            f'<span class="tira-fim-acao">{e(acao)}</span></a></li>')


def tira_fotos(imovel: dict, fim: str = "", prefixo: str = "../") -> str:
    """A rua de fotos da ficha. Cada foto entra na proporção em que foi tirada (--r):
    foto deitada fica mais baixa, e a linha dos telhados sobe e desce como numa rua."""
    fotos = fotos_imovel(imovel)
    if not fotos:
        return ""
    total = len(fotos)
    quadros = []
    for n, foto in enumerate(fotos, 1):
        largura, altura = dimensoes_imagem(foto) or (900, 1200)
        carga = 'fetchpriority="high"' if n == 1 else 'loading="lazy"'
        # as primeiras levantam o telhado em fila, depois do título; as outras, ao chegar
        atraso = 620 + (n - 1) * 110 if n <= 4 else 60
        quadros.append(
            f'<li class="tira-quadro" style="--r:{largura / altura:.4f};--atraso:{atraso}ms" data-reveal>'
            f'<img src="{e(foto_url(imovel, foto, prefixo))}" '
            f'alt="{e(imovel["tipo"])} em {e(imovel["bairro"])}, foto {n} de {total}" '
            f'width="{largura}" height="{altura}" {carga} decoding="async" draggable="false" /></li>')
    contador = FICHA["contador_fotos"].format(n=total) if total > 1 else "1 foto"
    return _tira("".join(quadros) + fim, contador, "Fotos do imóvel", "Foto anterior", "Próxima foto")


def tira_videos(imovel: dict) -> str:
    videos = videos_imovel(imovel)
    if not videos:
        return ""
    total = len(videos)
    quadros = []
    # o mais longo primeiro: quem toca um só vê o passeio inteiro, não um trecho de 2 segundos
    duracoes = {video: duracao_mp4(video) for video in videos}
    videos = sorted(videos, key=lambda v: -duracoes[v])
    for n, video in enumerate(videos, 1):
        segundos = duracoes[video]
        # trecho de poucos segundos não anuncia a duração
        tempo = f' · {segundos // 60}:{segundos % 60:02d}' if segundos >= 10 else ''
        caminho = f'../assets/imoveis/{imovel["slug"]}/videos/{video.name}'
        poster = video.with_suffix('.webp')
        poster_attr = f' poster="{e(caminho[:-4] + ".webp")}"' if poster.exists() else ''
        # sem JS o controle nativo fica (o vídeo continua assistível); com JS ele sai até o toque
        quadros.append(
            f'<li class="tira-quadro tira-quadro--video" style="--r:.5625;--atraso:{min(n - 1, 4) * 110}ms" data-reveal>'
            f'<video controls playsinline preload="none"{poster_attr} '
            f'aria-label="Vídeo {n} de {total}: {e(imovel["tipo"])} em {e(imovel["bairro"])}">'
            f'<source src="{e(caminho)}" type="video/mp4" />Seu navegador não suporta este vídeo. '
            f'<a href="{e(caminho)}">Abrir vídeo {n}</a></video>'
            f'<button class="tira-tocar" type="button" hidden aria-label="Assistir ao vídeo {n} de {total}">'
            f'<i aria-hidden="true"></i><span>{e(FICHA["video_rotulo"].format(n=f"{n:02d}") + tempo)}</span></button></li>')
    contador = FICHA["contador_videos"].format(n=total) if total > 1 else "1 vídeo"
    tira = _tira("".join(quadros), contador, "Vídeos do imóvel", "Vídeo anterior", "Próximo vídeo")
    return f"""
<section class="ficha-videos" aria-labelledby="t-videos">
  <header class="bloco-cabeca">
    <div class="cabeca-titulo"><h2 class="bloco-titulo bloco-titulo--menor" id="t-videos" style="--larg:{larg(FICHA['videos_titulo'])}" data-reveal>{titulo_linhas(FICHA['videos_titulo'])}</h2></div>
    <p class="bloco-apoio" {reveal(1, 120)}>{e(FICHA['videos_apoio'])}</p>
  </header>
  {tira}
</section>"""


def local_ficha(imovel: dict) -> str:
    """Mapa do bairro (nunca o endereço exato: a localização é enviada no agendamento)."""
    # Imagem fixa do bairro, em cinza e com corte de telhado (decisão de Igor, IS-52):
    # nada de quadro vivo de outro site dentro da ficha. A imagem é gerada uma vez por
    # gerar_mapas.py; sem coordenada ou sem imagem, a ficha sai sem mapa.
    chave = f"{imovel['bairro']}|{imovel['cidade']}"
    coordenada = COORDENADAS_BAIRRO.get(chave)
    arquivo = mapa_bairro_arquivo(chave)
    if not coordenada or not arquivo.is_file():
        return ""
    lat, lon = coordenada
    largura, altura = dimensoes_imagem(arquivo) or (1280, 960)
    url = "../" + quote(arquivo.relative_to(ROOT).as_posix(), safe="/")
    rota = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=15/{lat}/{lon}"
    return f"""<h3 class="folha-h">{e(FICHA['local'])}</h3>
<figure class="local-mapa" data-reveal>
  <img src="{e(url)}" width="{largura}" height="{altura}" loading="lazy" decoding="async"
       alt="Mapa do bairro {e(imovel['bairro'])}, em {e(imovel['cidade'])}" />
  <span class="local-alvo" aria-hidden="true"></span>
</figure>
<p class="local-nota">{e(imovel['bairro'])} · {e(imovel['cidade'])}. {e(FICHA['local_nota'])}
  <a href="{e(rota)}" target="_blank" rel="noopener">Ver rota</a></p>
<p class="local-credito">Mapa: © colaboradores do <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a></p>"""


def pagina_imovel(corretor: dict, imovel: dict, imoveis: list[dict], publicar: bool = False) -> str:
    venda = imovel['operacao'] == 'venda'
    reservado = imovel.get('situacao') == 'reservado'
    passeio = imovel.get('passeio_url', '')
    fotos = fotos_imovel(imovel)
    prazo = corretor['resposta_prometida']
    nome = nome_ficha(imovel)
    partes = partir_nome(nome)
    porta, sub, trilha = secao_do_imovel(imovel)
    lista_volta = trilha[-1][1]          # a lista do mesmo tipo do imóvel
    no_pagina = f"imovel/{imovel['slug']}.html"
    rotulo_visita = 'Avisar quando liberar' if reservado else 'Agendar visita'
    wa_visita = e(wa_compra(corretor, imovel) if venda and not reservado else wa_imovel(corretor, imovel))

    # --- em cima: nome, preço e a rua de fotos --------------------------------
    # a placa do topo e o rótulo já dizem a porta (comprar ou alugar): a etiqueta só
    # aparece quando acrescenta algo
    etiqueta = ('Reservado' if reservado else
                'Aluguel ou venda' if imovel.get('preco_venda') and not venda else '')
    etiqueta = f'<span class="etiqueta">{etiqueta}</span>' if etiqueta else ''
    # o bairro só entra quando não é o próprio nome do imóvel; a cidade entra sempre
    locais = [imovel['tipo']] + ([] if imovel['bairro'] in nome else [imovel['bairro']]) + [imovel['cidade']]
    preco_html = moeda(imovel['preco']) + ('' if venda else '<small>/mês</small>')
    notas = [p for p in resumo(imovel).split(' · ') if p]
    if imovel.get('mobiliado') == 'sim':
        notas.append('mobiliado')
    extras = []
    if not venda:
        total_mes = custo_mensal(imovel)
        if total_mes != imovel['preco']:
            extras.append(f"{moeda(total_mes)}/mês com os encargos informados")
        elif 'condominio' in imovel.get('contas_inclusas', []):
            # o IPTU incluso também aparece (caso da sala comercial)
            extras.append('Condomínio e IPTU inclusos no aluguel' if 'iptu' in imovel['contas_inclusas']
                          else 'Condomínio incluso no aluguel')
    if imovel.get('preco_venda'):
        extras.append(f"{FICHA['tambem_venda']} · {moeda(imovel['preco_venda'])}")
    resumo_html = ((lista_pontos(notas, 'ficha-resumo') if notas else '')
                   + (lista_pontos(extras, 'ficha-resumo') if extras else ''))

    # o botão cheio é o passo mais rico que existe (o passeio; sem ele, a visita)
    botao_visita = ('<a class="bt {classe}" href="' + wa_visita + '" target="_blank" rel="noopener">'
                    + rotulo_visita + '</a>')
    if passeio:
        acoes = (f'<a class="bt bt-cheio" href="{e(passeio)}" target="_blank" rel="noopener">'
                 f'{e(rotulo_passeio(imovel))}</a>' + botao_visita.format(classe='bt-fino'))
    else:
        acoes = botao_visita.format(classe='bt-cheio') + (
            '' if venda else f'<a class="bt bt-fino" href="#conta">{e(FICHA["ver_conta"])}</a>')

    fim = ''
    if len(fotos) > 1 and not reservado:
        sobre_fim = FICHA['fim_sobrelinha'].format(n=len(fotos))
        fim = (tira_fim(FICHA['fim_passeio'], sobre_fim, rotulo_passeio(imovel), e(passeio)) if passeio
               else tira_fim(FICHA['fim_visita'], sobre_fim, rotulo_visita, wa_visita))
    tira = tira_fotos(imovel, fim)
    # o rótulo da ficha repete o que a placa do topo marca, e cada parte leva de volta
    caminho_html = '<i aria-hidden="true">·</i>'.join(
        f'<a href="../{endereco}">{e(rotulo)}</a>' for rotulo, endereco in trilha)
    topo = f"""
<section class="ficha-topo{'' if tira else ' ficha-topo--sem-foto'}" aria-labelledby="t-pagina">
  <div class="ficha-id">
    <nav class="trilha" aria-label="Você está em">{caminho_html}</nav>
    <div class="ficha-rotulo">{etiqueta}{lista_pontos(locais, 'ficha-tipo')}</div>
    <h1 class="ficha-h1" id="t-pagina"><span class="pagina-titulo" style="--larg:{larg(partes)}">{titulo_linhas(partes)}</span>
      <span class="so-leitor">{e(imovel['titulo'])}</span></h1>
  </div>
  <div class="ficha-lado">
    <div class="ficha-valor"><p class="ficha-preco">{preco_html}</p>{resumo_html}</div>
    <div class="acoes ficha-acoes">{acoes}</div>
  </div>
  {tira}
</section>"""

    # --- a folha: a conta, as medidas, a descrição e as dúvidas -----------------
    titulo_folha = (artigo_tipo(imovel)[0], FICHA['folha_titulo'])
    if venda:
        valor = (f'<div class="valor" id="conta"><p class="valor-rotulo" data-reveal>{e(FICHA["valor_venda"])}</p>'
                 f'<p class="valor-total" {reveal(1, 120)}>{moeda(imovel["preco"])}</p></div>')
    else:
        valor = f'<div id="conta">{conta(imovel, "cena")}</div>'
    aviso = f'<p class="folha-aviso">{e(FICHA["reservado"])}</p>' if reservado else ''
    medidas = ''.join(
        f'<div class="medida{" medida--longa" if len(v) > 18 else "" if any(c.isdigit() for c in v) else " medida--palavra"}" {reveal(k, 90)}>'
        f'<dt>{e(r)}</dt><dd>{e(v[:1].upper() + v[1:])}</dd></div>' for k, (r, v) in enumerate(specs(imovel)))
    medidas = f'<dl class="medidas">{medidas}</dl>' if medidas else ''
    tambem = ''
    if imovel.get('preco_venda'):
        mensagem = (f'Olá, Igor. Tenho interesse na compra do imóvel "{imovel["titulo"]}", '
                    f'anunciado por {moeda(imovel["preco_venda"])}. Podemos conversar?')
        tambem = (f'<div class="tambem" data-reveal><p><span class="valor-rotulo">{e(FICHA["tambem_venda"])}</span>'
                  f'<b>{moeda(imovel["preco_venda"])}</b></p>'
                  f'<a class="bt bt-fino" href="{e(wa_link(corretor, mensagem))}" target="_blank" rel="noopener">'
                  f'{e(FICHA["tambem_venda_botao"])}</a></div>')
    paragrafos = ''.join(
        ('<p class="folha-abre" data-reveal>' if n == 0 else '<p>') + e(p) + '</p>'
        for n, p in enumerate(imovel['descricao']))
    disponivel = disponibilidade(imovel)
    disponivel = f'<p class="folha-disponivel">{e(disponivel)}</p>' if disponivel else ''
    repetida = f"{metragem(imovel['area'])} m²" if imovel.get('area') else None
    destaques = ''.join(f'<li {reveal(k, 60)}>{e(d)}</li>' for k, d in enumerate(
        d for d in imovel['destaques'] if not (repetida and repetida in d)))
    destaques = (f'<h3 class="folha-h">{e(FICHA["destaques"])}</h3><ul class="folha-lista">{destaques}</ul>'
                 if destaques else '')
    duvidas = secao_duvidas(FICHA['faq_titulo'], imovel['duvidas']) if imovel['duvidas'] else ''
    # uma foto de dentro quebra a sequência de linhas da folha; o toque abre a foto ampliada
    foto_folha = ''
    dentro = fotos_cartaz(imovel, fotos)
    if dentro:
        ordem = fotos.index(dentro[0])
        alt_folha = f"{imovel['tipo']} em {imovel['bairro']}, foto {ordem + 1} de {len(fotos)}"
        foto_folha = (f'<figure class="folha-foto" data-foto="{ordem}" data-reveal>'
                      + imagem_html(imovel, dentro[0], alt_folha, "../") + '</figure>')
    folha = f"""
<div class="folha" id="ficha">
  <span class="folha-telhado" data-reveal aria-hidden="true"></span>
  <section class="bloco ficha-numeros" aria-labelledby="t-folha">
    <div class="folha-miolo">
      <div class="folha-conta">
        <div class="cabeca-titulo"><p class="sobre-linha" data-reveal>{e(FICHA['folha_sobrelinha'])}</p>
        <h2 class="bloco-titulo bloco-titulo--menor" id="t-folha" style="--larg:{larg(titulo_folha)}" data-reveal>{titulo_linhas(titulo_folha)}</h2></div>
        {valor}{aviso}
        {medidas}
        <div class="acoes" data-reveal><a class="bt bt-cheio" href="{wa_visita}" target="_blank" rel="noopener">{rotulo_visita}</a></div>
        {tambem}
      </div>
      <div class="folha-leitura">
        <h3 class="folha-h">{e(FICHA['sobre'])}</h3>
        {disponivel}{paragrafos}
        {foto_folha}
        {destaques}
        {local_ficha(imovel)}
      </div>
    </div>
  </section>
  {duvidas}
  <footer class="folha-pe"><div class="folha-pe-miolo">
    <span class="fio" data-reveal aria-hidden="true"></span>
    <p class="folha-nota" data-reveal style="--atraso:220ms">{e(FICHA['nota'])}</p>
    {rubrica(corretor, FICHA['rubrica_link'], prefixo='../', wa=wa_visita)}
  </div></footer>
</div>"""

    # --- o passeio (quando existe) e o fecho ------------------------------------
    bloco_passeio = ''
    if passeio:
        o_imovel = artigo_tipo(imovel)[0]
        o_imovel = o_imovel[0].lower() + o_imovel[1:]
        bloco_passeio = f"""
<section class="bloco ficha-passeio" id="passeio" aria-labelledby="t-passeio">
  <span class="fio" data-reveal aria-hidden="true"></span>
  <header class="bloco-cabeca">
    <div class="cabeca-titulo"><p class="sobre-linha" data-reveal>{e(FICHA['passeio_sobrelinha'])}</p>
    <h2 class="bloco-titulo bloco-titulo--menor" id="t-passeio" style="--larg:{larg(FICHA['passeio_titulo'])}" data-reveal>{titulo_linhas(FICHA['passeio_titulo'])}</h2></div>
    <div class="passeio-lado"><p class="bloco-apoio" {reveal(1, 120)}>{e(FICHA['passeio_apoio'].format(o_imovel=o_imovel))}</p>
    <div class="acoes" {reveal(2, 120)}><a class="bt bt-cheio" href="{e(passeio)}" target="_blank" rel="noopener">{e(rotulo_passeio(imovel))}</a></div></div>
  </header>
</section>"""
    volta = (f'<p class="fecho-volta"><a class="rubrica-link" href="../{lista_volta}">'
             f'{e(FICHA["voltar"][sub or porta])}</a></p>')
    chave = '_reservado' if reservado else ''
    fecho = bloco_fecho(corretor, FICHA['fecho_titulo' + chave],
                        tuple(frase.format(prazo=prazo) for frase in FICHA['fecho_apoio' + chave]),
                        rotulo_visita, wa_visita, assinatura=False, depois=volta)

    corpo = topo + folha + tira_videos(imovel) + bloco_passeio + fecho

    meta_venda = f' Também à venda por {moeda(imovel["preco_venda"])}.' if imovel.get('preco_venda') else ''
    predio = nome_predio(imovel)
    complemento_predio = f" {predio}" if predio else ""
    titulo_seo = (f"Aluguel {imovel['tipo']}{complemento_predio} – {imovel['bairro']}, "
                  f"{imovel['cidade']} | {moeda(imovel['preco'])}")
    descricao_partes = [f"Aluguel de {imovel['tipo'].lower()}"
                        + (f" no {predio}" if predio else "")
                        + f" – {imovel['bairro']}, {imovel['cidade']}: {moeda(imovel['preco'])}/mês."]
    if imovel.get('preco_venda') and not venda:
        titulo_seo = FICHA["titulo_aluguel_ou_venda"].format(
            tipo=imovel['tipo'], predio=complemento_predio, bairro=imovel['bairro'], cidade=imovel['cidade'])
    if venda:
        no_predio = f" no {predio}" if predio and predio != imovel['bairro'] else ""
        titulo_seo = (f"{imovel['tipo']} à venda{no_predio} – {imovel['bairro']}, "
                      f"{imovel['cidade']} | {moeda(imovel['preco'])}")
        descricao_partes = [f"{imovel['tipo']} à venda{no_predio} – {imovel['bairro']}, "
                            f"{imovel['cidade']}: {moeda(imovel['preco'])}."]
    detalhes = resumo(imovel)
    if detalhes:
        descricao_partes.append(f"{detalhes}.")
    descricao_partes.append(f"{corretor['creci']}.")
    if meta_venda.strip():
        descricao_partes.append(meta_venda.strip())
    descricao_seo = " ".join(descricao_partes)
    return pagina(
        titulo=titulo_seo,
        descricao=descricao_seo,
        corpo=corpo, corretor=corretor, imoveis=imoveis,
        ativo=no_pagina, prefixo=prefixo_de(no_pagina), publicar=publicar, imovel=imovel,
        no_pagina=no_pagina, pele="ficha", porta=porta, sub=sub,
        jsonld=jsonld(corretor, imoveis, no_pagina, imovel["duvidas"]),
        mensagem_wa=(f"Olá, Igor. Vi no seu site o imóvel \"{imovel['titulo']}\" "
                     f"e gostaria de agendar uma visita."))


def pagina_sobre(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    provas = "".join(
        f'<div class="credencial"><h3>{e(p["titulo"])}</h3><p>{e(p["texto"])}</p></div>'
        for p in corretor["provas"])
    bio = bio_ou_aviso(
        corretor, "bio_longa",
        "[bio longa — Igor informar: como começou na corretagem, quantos anos de mercado, "
        "o que os 2 anos nos Estados Unidos mudaram no seu jeito de atender, e o tipo de "
        "cliente que você atende hoje]")

    corpo = f"""
<section class="cabeca-pagina">
  <div class="wrap">
    <h1>Conheça Igor Santiago</h1>
    <p>Experiência local e acompanhamento pessoal para uma decisão que faz parte da sua história.</p>
  </div>
</section>

<section class="secao">
  <div class="wrap sobre-grade{' sobre-grade--sem-foto' if not retrato(corretor) else ''}">
    {retrato(corretor)}
    <div class="sobre-texto">
      <h2>{e(corretor['nome_pessoa'])}</h2>
      <p class="sobre-credencial">{e(corretor['titulo_profissional'])} ·
         <strong>{e(corretor['creci'])}</strong> · {anos_mercado(corretor)}</p>
      <p class="sobre-bio">{bio.replace(chr(10) * 2, '</p><p class="sobre-bio">')}</p>
      <h3>Como eu trabalho</h3>
      <ul class="lista-destaques">
        <li>Você fala diretamente comigo, do primeiro contato à assinatura.</li>
        <li>Você conhece o aluguel e os encargos informados antes de marcar a visita.</li>
        <li>Matrícula e certidões conferidas antes de qualquer proposta ser apresentada.</li>
        <li>Quando uma informação depende de confirmação, eu verifico e explico antes de você decidir.</li>
      </ul>
      <a class="btn btn-wa" target="_blank" rel="noopener"
         href="{e(wa_link(corretor, corretor['mensagem_whatsapp_geral']))}">Falar no WhatsApp</a>
    </div>
  </div>
</section>

<section class="secao secao-credenciais">
  <div class="wrap credenciais-grade">{provas}</div>
</section>
"""
    return pagina(
        titulo="Sobre Igor Santiago — Corretor de Imóveis, CRECI-BA 28.140",
        descricao=("Igor Santiago, corretor de imóveis em Feira de Santana, "
                   "CRECI-BA 28.140. Locação residencial e comercial com atendimento pessoal."),
        corpo=corpo, publicar=publicar, jsonld=jsonld(corretor, imoveis, "sobre.html", []), corretor=corretor, imoveis=imoveis, ativo="sobre.html")


def pagina_vender(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    wa = e(wa_link(corretor, corretor["mensagem_whatsapp_captacao"]))
    passos = [
        ("Você me manda o imóvel",
         "Endereço, metragem, quartos, vagas e o que já tem de documentação. "
         "Pode ser por WhatsApp, em mensagem de voz mesmo."),
        ("Eu levanto os comparáveis",
         "Imóveis parecidos no mesmo bairro, o que pediram e o que de fato saiu. "
         "Ajusto por conservação, andar, vaga e posição."),
        ("Você recebe a avaliação por escrito",
         "Com a faixa de preço, o raciocínio por trás dela e o tempo estimado de venda. "
         "Não é laudo oficial de avaliação — é análise de mercado para decidir o preço."),
        ("Você decide",
         "Se quiser seguir comigo, fechamos a captação. Se não quiser, a avaliação é sua "
         "do mesmo jeito."),
    ]
    corpo = f"""
<section class="cabeca-pagina cabeca-escura">
  <div class="wrap">
    <h1>Vender seu imóvel</h1>
    <p>Um bom preço começa com uma análise do imóvel e do mercado ao redor. Vamos entender os diferenciais, conferir a documentação e definir uma faixa de anúncio com fundamento.</p>
    <p>Você recebe a análise por escrito e entende os critérios usados para chegar ao preço. Assim, pode decidir o próximo passo com mais informação.</p>
    <a class="btn btn-wa" href="{wa}" target="_blank" rel="noopener">Pedir avaliação</a>
  </div>
</section>

{secao_percurso(passos).replace('O percurso até a chave', 'Da análise ao anúncio')}

<section class="secao secao-alt">
  <div class="wrap">
    <h2>Clareza em cada etapa</h2>
    <ul class="lista-destaques lista-nao">
      <li>Não prometo preço acima do mercado para conseguir a exclusividade.</li>
      <li>Não anuncio imóvel sem a documentação conferida.</li>
      <li>Não publico foto editada que mude a percepção de tamanho, luz ou estado do imóvel.
          Quando há edição, ela vem rotulada.</li>
      <li>Não repasso seus dados para lista de terceiros.</li>
    </ul>
    <a class="btn btn-principal" href="{wa}" target="_blank" rel="noopener">
      Falar sobre meu imóvel</a>
  </div>
</section>
"""
    return pagina(
        titulo="Vender meu imóvel — avaliação de mercado | Igor Santiago Imóveis",
        descricao=("Avaliação de mercado do seu imóvel em Feira de Santana, com "
                   "comparáveis reais do bairro. CRECI-BA 28.140."),
        corpo=corpo, publicar=publicar, jsonld=jsonld(corretor, imoveis, "vender.html", []), corretor=corretor, imoveis=imoveis, ativo="vender.html",
        mensagem_wa=corretor["mensagem_whatsapp_captacao"])


def pagina_privacidade(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    ativo = publicar and corretor.get('privacidade_revisada') is True and corretor.get('email') not in (None, '', PENDENTE)
    aviso = ('Aviso de privacidade do atendimento imobiliário.' if ativo else
             'Rascunho — aguarda revisão jurídica e aprovação de Igor antes de o site ir ao ar.')
    estado_form = ('O formulário está disponível mediante seu consentimento.' if ativo else
                   'Nesta prévia ele está desativado: só será ativado após revisão jurídica e configuração do contato de Igor.')
    corpo = f"""
<section class="cabeca-pagina">
  <div class="wrap">
    <h1>Aviso de privacidade</h1>
    <p class="mini">{aviso}</p>
  </div>
</section>

<section class="secao">
  <div class="wrap texto-legal">
    <h2>Quem trata os seus dados</h2>
    <p>{e(corretor['nome_pessoa'])}, {e(corretor['titulo_profissional'])},
       {e(corretor['creci'])}, atuando em {e(corretor['atuacao'])}.
       Contato: {e(corretor['whatsapp_exibicao'])}.</p>

    <h2>Quais dados são coletados</h2>
    <p>O formulário de interesse solicita nome, WhatsApp e o tipo/faixa de imóvel que
       você procura, além do registro do consentimento. {estado_form}
       Você também pode iniciar uma conversa diretamente pelo WhatsApp.</p>

    <h2>Para que os dados são usados</h2>
    <p>Exclusivamente para atender ao seu contato: entender o que você procura, indicar
       imóveis e agendar visita. Para o formulário, a base prevista é o consentimento
       (art. 7º, I, da LGPD), que pode ser revogado. Procedimentos preliminares a contrato
       solicitados por você serão tratados conforme a base aplicável (art. 7º, V),
       sujeita à revisão jurídica deste aviso.</p>

    <h2>Compartilhamento</h2>
    <p>O Netlify Forms processa e armazena os envios, com filtragem de spam, e envia
       uma notificação ao e-mail de Igor. Para organizar o atendimento, uma automação
       executada no GitHub Actions consulta os envios verificados e encaminha ao chat
       privado de Igor no Telegram apenas nome, WhatsApp, tipo/faixa procurada, data e
       hora e registro do consentimento. O alerta não contém o e-mail bruto, IP ou
       outros metadados técnicos. O contato com você é feito manualmente por Igor;
       o cadastro no CRM de atendimento também é manual.
       Netlify, GitHub e Telegram podem processar dados fora do Brasil. Condições,
       papéis desses serviços e mecanismo de transferência internacional devem ser
       validados na revisão jurídica desta atualização antes de ativar a automação.</p>
    <p>Com exceção do Pixel da Meta descrito mais abaixo, seus dados são compartilhados apenas com quem for necessário para a negociação que
       você mesmo pediu: proprietário do imóvel, cartório, banco ou administradora de
       condomínio. Não há venda de dados, não há repasse para lista de terceiros e não há
       disparo de mensagem em massa.</p>

    <h2>Por quanto tempo</h2>
    <p>Prazo proposto para contato que não avança: até 12 meses, sujeito à revisão jurídica.
       A exclusão deve abranger formulário, e-mail, mensagens do Telegram e CRM, salvo obrigação de conservação.
       Dados de negociação concluída são mantidos pelo prazo legal aplicável ao contrato.</p>

    <h2>Seus direitos</h2>
    <p>Você pode pedir a qualquer momento o acesso, a correção ou a exclusão dos seus
       dados, além de pedir para não ser mais contatado. Basta escrever no mesmo WhatsApp
       — o pedido é atendido sem que você precise justificar.</p>
    <p><a href="{e(wa_link(corretor, 'Olá, Igor. Quero solicitar acesso, correção ou exclusão dos meus dados.'))}">Solicitar acesso, correção ou exclusão pelo WhatsApp</a></p>
    <h2>Serviços carregados no navegador</h2>
    <p>Mapas do OpenStreetMap podem receber dados técnicos da conexão,
       como endereço IP. WhatsApp e Instagram têm políticas próprias quando você abre
       seus links. Esses fluxos também integram a revisão de privacidade.</p>

    <h2 id="pixel-meta">Pixel da Meta (somente na página /terra-azul/)</h2>
    <p>A página do passeio da casa do Bosque Terrazzul (<a href="https://igorsantiagoimoveis.com.br/terra-azul/">/terra-azul/</a>)
       usa o Pixel da Meta, empresa dona do Facebook e do Instagram. Isso só acontece depois que você toca
       em &ldquo;Aceitar&rdquo; no aviso do topo. Se tocar em &ldquo;Recusar&rdquo; ou não responder, nada é
       enviado à Meta. As outras páginas do site não usam o Pixel.</p>
    <p><strong>Para que serve:</strong> medir quantas visitas chegam a essa página vindas de anúncios e quais
       botões são tocados, como o de agendar visita pelo WhatsApp, para saber se o anúncio funciona.</p>
    <p><strong>Quem recebe:</strong> a Meta Platforms. Ela pode tratar os dados fora do Brasil, e depois que
       eles chegam lá o tratamento segue a Política de Privacidade da própria Meta
       (<a href="https://www.facebook.com/privacy/policy/" rel="noopener">facebook.com/privacy/policy</a>).</p>
    <p><strong>Quais dados:</strong> os eventos da sua navegação na página (abriu a página, começou e terminou
       o passeio, tocou num botão de WhatsApp e qual botão), um identificador gravado em cookie no seu
       navegador, o código do clique do anúncio quando você chega por um anúncio e dados do navegador, como
       endereço IP, aparelho e navegador. A página não tem formulário: nome, e-mail e telefone não são enviados.</p>
    <p><strong>Por quanto tempo:</strong> segundo os
       <a href="https://www.facebook.com/legal/technology_terms" rel="noopener">Termos das Ferramentas de Negócios da Meta</a>
       (versão de 3 de novembro de 2025), a Meta pode reter os dados de eventos por até dois anos. O cookie
       fica no seu navegador até expirar ou você apagá-lo.</p>
    <p><strong>Base legal:</strong> consentimento (art. 7º, I, da LGPD), dado quando você toca em
       &ldquo;Aceitar&rdquo;.</p>
    <p><strong>Como mudar de ideia:</strong> toque em &ldquo;Rever escolha de privacidade&rdquo; no rodapé da
       página do passeio. O Pixel é desligado, o cookie da Meta é apagado e a página volta a perguntar. Você
       também pode pedir a exclusão pelo WhatsApp, como em &ldquo;Seus direitos&rdquo;.</p>

    <h2>Sobre as imagens dos imóveis</h2>
    <p>Fotos podem receber ajuste de exposição, nitidez e correção de perspectiva. Quando
       a edição for além disso, a imagem vem rotulada como editada digitalmente e a
       original fica disponível a pedido. Não são usados recursos que alterem a percepção
       de tamanho, de luz ou do estado de conservação do imóvel.</p>
  </div>
</section>
"""
    return pagina(
        titulo="Aviso de privacidade — Igor Santiago Imóveis",
        descricao="Como os dados de quem entra em contato são tratados. LGPD.",
        corpo=corpo, publicar=publicar, jsonld=jsonld(corretor, imoveis, "privacidade.html", []), corretor=corretor, imoveis=imoveis, ativo="privacidade.html")


def pagina_404(corretor: dict, imoveis: list[dict], publicar: bool = False) -> str:
    # O servidor entrega esta página em qualquer endereço que não existe, em qualquer
    # profundidade ("/alugar/algo/errado"): os links partem da raiz ("/"), não da pasta.
    raiz = "/"
    corpo = f"""
<section class="cabeca-pagina">
  <div class="wrap">
    <h1>Página não encontrada</h1>
    <p>O endereço não existe ou o imóvel saiu do catálogo.</p>
    <a class="btn btn-principal" href="{raiz}{ROTAS['comprar']}">Ver imóveis à venda</a>
    <a class="btn btn-claro" href="{raiz}{ROTAS['alugar']}">Ver imóveis para alugar</a>
  </div>
</section>
"""
    return pagina(titulo="Página não encontrada — Igor Santiago Imóveis",
                  descricao="Página não encontrada.", corpo=corpo, publicar=publicar, jsonld=jsonld(corretor, imoveis, "404.html", []),
                  corretor=corretor, imoveis=imoveis, ativo="", prefixo=raiz)


# --------------------------------------------------------------------------
# arquivos auxiliares
# --------------------------------------------------------------------------

def jsonld(corretor: dict, imoveis: list[dict], no_pagina: str, faq: list[dict],
           extra: list[dict] | None = None) -> str:
    base = corretor['site_url'].rstrip('/')
    agente, pessoa, site = base + '/#agente', base + '/#pessoa', base + '/#site'
    url = base + '/' + ('' if no_pagina == 'index.html' else no_pagina)
    foto_corretor = corretor.get('foto')
    imagem_corretor = base + '/' + foto_corretor if foto_corretor and foto_corretor != PENDENTE else base + '/assets/simbolo.png'
    redes = [f"https://www.instagram.com/{corretor['instagram']}/"] if corretor.get('instagram') else []
    perfil_google = corretor.get('perfil_google_url', '')
    if isinstance(perfil_google, str) and perfil_google.startswith('https://'):
        redes.append(perfil_google)
    grafo = [
        {'@type': 'RealEstateAgent', '@id': agente, 'name': corretor['nome_marca'],
         'url': base + '/', 'telephone': '+' + corretor['whatsapp_e164'],
         'logo': base + '/assets/simbolo.png', 'image': imagem_corretor,
         'sameAs': redes, 'areaServed': corretor['atuacao'], 'founder': {'@id': pessoa},
         'description': corretor['posicionamento'],
         'knowsAbout': ['Compra e venda de imóveis em Feira de Santana',
                        'Imóveis de alto padrão em Feira de Santana',
                        'Aluguel residencial em Feira de Santana',
                        'Aluguel de sala comercial em Feira de Santana'],
         'contactPoint': {'@type': 'ContactPoint', 'contactType': 'customer service',
                          'telephone': '+' + corretor['whatsapp_e164'],
                          'availableLanguage': 'pt-BR', 'areaServed': 'BR'}},
        {'@type': 'Person', '@id': pessoa, 'name': corretor['nome_pessoa'],
         'jobTitle': corretor['titulo_profissional'], 'identifier': corretor['creci'],
         'description': corretor['bio_longa'], 'worksFor': {'@id': agente}},
        {'@type': 'WebSite', '@id': site, 'name': corretor['nome_marca'], 'url': base + '/',
         'inLanguage': 'pt-BR', 'publisher': {'@id': agente}},
        {'@type': 'WebPage', '@id': url + '#pagina', 'url': url, 'inLanguage': 'pt-BR',
         'isPartOf': {'@id': site}, 'about': {'@id': agente}},
    ]
    for slug, nome, pagina_servico in [('venda', 'Compra e venda de imóveis', ROTAS['comprar']),
                                      ('locacao', 'Locação residencial e comercial', ROTAS['alugar']),
                                      ('administracao', 'Administração de imóveis', 'administracao.html')]:
        grafo.append({'@type': 'Service', '@id': base + '/#' + slug, 'name': nome,
                      'serviceType': nome, 'provider': {'@id': agente},
                      'url': base + '/' + pagina_servico, 'areaServed': corretor['atuacao']})
    if faq:
        grafo.append({'@type': 'FAQPage', '@id': url + '#faq', 'mainEntity': [
            {'@type': 'Question', 'name': d['pergunta'],
             'acceptedAnswer': {'@type': 'Answer', 'text': d['resposta']}} for d in faq]})
    grafo.extend(extra or [])
    # a lista da página, na mesma ordem em que aparece na tela
    listados, nome_lista = (vitrine_venda(imoveis), 'Imóveis à venda') if no_pagina == ROTAS['comprar'] else ([], '')
    for finalidade, textos in ALUGAR.items():
        if no_pagina == ROTAS[finalidade]:
            listados, nome_lista = para_alugar(imoveis, finalidade), textos['lista_rotulo']
    if listados:
        grafo.append({'@type': 'ItemList', '@id': url + '#lista', 'name': nome_lista,
                      'numberOfItems': len(listados), 'itemListElement': [
                          {'@type': 'ListItem', 'position': n, 'name': i['titulo'],
                           'url': f"{base}/imovel/{i['slug']}.html"}
                          for n, i in enumerate(listados, 1)]})
    ficha = next((i for i in imoveis if no_pagina == f"imovel/{i['slug']}.html"), None)
    if ficha:
        fotos = fotos_imovel(ficha)
        imagens = [base + '/' + foto_url(ficha, foto) for foto in fotos]
        tipo_imovel = ('Apartment' if ficha.get('tipo') == 'Apartamento' else
                       'House' if ficha.get('tipo') in {'Casa', 'Casa em condomínio'} else 'Place')
        item = {'@type': tipo_imovel, 'name': ficha['titulo'],
                'address': {'@type': 'PostalAddress', 'addressLocality': ficha['cidade'],
                            'addressRegion': corretor.get('uf', 'BA'),
                            'addressCountry': 'BR'},
                'containedInPlace': {'@type': 'Place', 'name': ficha['bairro']}}
        if imagens:
            item['image'] = imagens
        if ficha.get('finalidade') != 'comercial' and ficha.get('quartos'):
            item['numberOfBedrooms'] = ficha['quartos']
            item['numberOfRooms'] = ficha['quartos']
        if ficha.get('vagas'):
            item['numberOfParkingSpaces'] = ficha['vagas']
        # area só existe no campo confirmado da ficha; area_referencia nunca vira metragem da unidade.
        if ficha.get('area'):
            item['floorSize'] = {'@type': 'QuantitativeValue', 'value': ficha['area'], 'unitCode': 'MTK'}
        offer = {'@type': 'Offer', 'price': str(ficha['preco']), 'priceCurrency': 'BRL',
                 'availability': 'https://schema.org/' + ('InStock' if ficha.get('situacao') == 'disponivel' else 'LimitedAvailability'),
                 'url': url, 'itemOffered': item, 'seller': {'@id': agente}}
        grafo.extend([
            {'@type': 'RealEstateListing', '@id': url + '#anuncio', 'url': url,
             'name': ficha['titulo'], 'description': ' '.join(ficha.get('descricao', [])),
             'image': imagens, 'mainEntity': item, 'offers': offer},
            # a mesma trilha do topo e do rótulo da ficha: início, porta, lista do tipo, imóvel
            {'@type': 'BreadcrumbList', '@id': url + '#breadcrumb', 'itemListElement': [
                {'@type': 'ListItem', 'position': n, 'name': nome, 'item': item_url}
                for n, (nome, item_url) in enumerate(
                    [('Início', base + '/')]
                    + [(rotulo, base + '/' + endereco) for rotulo, endereco in secao_do_imovel(ficha)[2]]
                    + [(nome_ficha(ficha), url)], 1)]},
        ])
    # Escape HTML delimiters without corrupting JSON; no demo Offer is emitted.
    texto = json.dumps({'@context': 'https://schema.org', '@graph': grafo}, ensure_ascii=False).replace('<', '\\u003c')
    return f'<script type="application/ld+json">{texto}</script>'


def escrever_llms_txt(corretor: dict, urls: list[str], publicar: bool) -> None:
    base = corretor['site_url'].rstrip('/')
    linhas = [f"# {corretor['nome_marca']}", '',
              '> ' + ('Site de corretagem.' if publicar else 'Prévia local: imóveis fictícios de demonstração. Não são ofertas reais.'),
              '', corretor['posicionamento'], corretor['creci'], '', '## Páginas', '']
    # a capa tem endereço vazio: o rótulo dela é o nome do site (link sem texto não se lê)
    linhas.extend(f'- [{u or "início"}]({base}/{u})' for u in urls)
    if publicar:
        linhas.extend(['', '## Imóveis disponíveis', ''])
        for imovel in ler_imoveis():
            condicoes = imovel.get('garantia_detalhe') or 'Condições a confirmar com Igor.'
            if imovel.get('passeio_url'):
                condicoes += f" Passeio pela casa: {imovel['passeio_url']}"
            inclusas = imovel.get('contas_inclusas', [])
            if inclusas:
                condicoes += '; ' + ', '.join(inclusas) + ' incluído(s)'
            if imovel.get('iptu_nao_incluido'):
                condicoes += '; IPTU não incluído'
            quartos = (f" {imovel['quartos']} quarto(s);" if imovel.get('quartos') else '')
            vagas = (f" {imovel['vagas']} vaga(s);" if imovel.get('vagas') else '')
            preco = (f"Venda {moeda(imovel['preco'])}" if imovel['operacao'] == 'venda'
                     else f"Aluguel {moeda(imovel['preco'])}/mês")
            if imovel.get('preco_venda'):
                preco += f"; venda {moeda(imovel['preco_venda'])}"
            linhas.append(f"- {imovel['tipo']} em {imovel['bairro']}, {imovel['cidade']}: "
                          f"{preco}.{quartos}{vagas} Condições: {condicoes} "
                          f"[Ficha]({base}/imovel/{imovel['slug']}.html)")
    (SAIDA / 'llms.txt').write_text('\n'.join(linhas) + '\n', encoding='utf-8')


def verificacao_busca() -> str:
    caminho = DADOS / 'busca.json'
    config = json.loads(caminho.read_text(encoding='utf-8')) if caminho.exists() else {}
    return '\n'.join(f'<meta name="{nome}" content="{e(config[campo])}" />'
                     for campo, nome in [('google', 'google-site-verification'),
                                         ('bing', 'msvalidate.01')] if config.get(campo))


def escrever_auxiliares(corretor: dict, imoveis: list[dict], publicar: bool) -> None:
    base = corretor["site_url"].rstrip("/")
    busca = DADOS / 'busca.json'
    if publicar and busca.exists():
        chave = json.loads(busca.read_text(encoding='utf-8')).get('indexnow', '')
        if chave:
            if not re.fullmatch(r'[a-zA-Z0-9-]{8,128}', chave):
                raise ValueError('Chave pública IndexNow inválida')
            (SAIDA / f'{chave}.txt').write_text(chave, encoding='utf-8')

    # Enquanto houver demo, robots.txt proibe tudo. So o build --publicar libera.
    if publicar:
        # Lista do checklist de GEO do método (estudio-de-sites, jul/2026): liberação explícita.
        agentes = ['*', 'GPTBot', 'OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot', 'Claude-User',
                   'Claude-SearchBot', 'anthropic-ai', 'PerplexityBot', 'Perplexity-User',
                   'Google-Extended', 'Applebot-Extended', 'Bingbot', 'Amazonbot',
                   'meta-externalagent', 'cohere-ai']
        robots = ''.join(f'User-agent: {agente}\nAllow: /\n\n' for agente in agentes)
        robots += f"Sitemap: {base}/sitemap.xml\n"
    else:
        robots = "User-agent: *\nDisallow: /\n"
    (SAIDA / "robots.txt").write_text(robots, encoding="utf-8")

    arquivos = sorted(p.relative_to(SAIDA).as_posix() for p in SAIDA.rglob('*.html')
                      if p.name not in {'404.html', 'obrigado.html'})
    # página de pasta (comprar/index.html) é publicada no endereço da pasta (comprar/)
    urls = [u[:-len('index.html')] if u == 'index.html' or u.endswith('/index.html') else u
            for u in arquivos]
    try:
        estado_anterior = json.loads(SITEMAP_STATE.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        estado_anterior = {}
    estado_atual = {}
    hoje = datetime.now(timezone.utc).date().isoformat()
    registros = []
    for url, arquivo in zip(urls, arquivos):
        conteudo_hash = hashlib.sha256((SAIDA / arquivo).read_bytes()).hexdigest()
        anterior = estado_anterior.get(arquivo, {})
        lastmod = (anterior.get('lastmod') if anterior.get('sha256') == conteudo_hash
                   else hoje)
        estado_atual[arquivo] = {'sha256': conteudo_hash, 'lastmod': lastmod}
        registros.append(f'  <url><loc>{e(base + "/" + url)}</loc><lastmod>{lastmod}</lastmod></url>\n')
    SITEMAP_STATE.write_text(json.dumps(estado_atual, ensure_ascii=False, indent=2) + '\n',
                             encoding='utf-8')
    corpo = ''.join(registros)
    escrever_llms_txt(corretor, urls, publicar)
    (SAIDA / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{corpo}</urlset>\n", encoding="utf-8")

    # netlify.toml e' arquivo de fonte na raiz do repositorio (Netlify le antes
    # de rodar o build), nao artefato gerado. Nao recriar aqui.


# --------------------------------------------------------------------------
# verificacao
# --------------------------------------------------------------------------

def pendencias(corretor: dict, imoveis: list[dict]) -> list[str]:
    faltas = [f"corretor.json → {chave}" for chave, valor in corretor.items()
              if valor == PENDENTE]
    if not corretor.get("privacidade_revisada"):
        faltas.append("corretor.json → privacidade_revisada (B3: revisão jurídica antes de ativar formulário)")
    if not corretor.get("creci_confirmado_por_igor"):
        faltas.append("corretor.json → creci_confirmado_por_igor (Igor precisa confirmar "
                      f"que a grafia \"{corretor['creci']}\" bate com a carteirinha)")
    for imovel in imoveis:
        ficha = f"{imovel['_arquivo'].parent.name}/ficha.md"
        if imovel.get("rascunho"):
            faltas.append(f"{ficha} → rascunho — falta revisar ficha")
        for foto in fotos_imovel(imovel):
            medida = dimensoes_imagem(foto)
            if medida and medida[0] / medida[1] < .5:
                faltas.append(f"{ficha} → foto {foto.name} estreita demais ({medida[0]}×{medida[1]}): "
                              "provável faixa preta gravada na imagem; reexportar")
        for campo, valores in ENUMS.items():
            if imovel.get(campo) and imovel[campo] not in valores:
                faltas.append(f"{ficha} → {campo} inválido: {imovel[campo]!r}")
        if imovel.get("operacao") == "locacao" and not imovel.get("garantias"):
            faltas.append(f"{ficha} → garantias (obrigatórias em locação)")
        d = imovel.get("disponivel_a_partir")
        if d and d < date.today():
            faltas.append(f"{ficha} → disponivel_a_partir vencida: {d.isoformat()}")
        bairro = f"{imovel['bairro']}|{imovel['cidade']}"
        if bairro not in COORDENADAS_BAIRRO:
            faltas.append(f"{ficha} → bairro sem coordenadas: {bairro}")
        elif not mapa_bairro_arquivo(bairro).is_file():
            faltas.append(f"{ficha} → bairro sem imagem de mapa: {bairro} (rodar gerar_mapas.py)")
        for campo in OBRIGATORIOS:
            if not imovel.get(campo):
                faltas.append(f"{imovel['_arquivo'].parent.name}/ficha.md → {campo}")
        if not imovel["duvidas"]:
            faltas.append(f"{imovel['_arquivo'].parent.name}/ficha.md → Dúvidas comuns (IS-5)")
        if imovel.get("operacao") == "venda" and imovel.get("preco", 0) < VITRINE_MINIMO:
            faltas.append(f"{ficha} → à venda por menos de {moeda(VITRINE_MINIMO)}: fica fora da porta "
                          "Comprar (a vitrine) e de qualquer lista; só se chega à ficha pelo link direto")
        pasta_fotos = imovel["_arquivo"].parent / "fotos-tratadas"
        if not pasta_fotos.is_dir() or not any(pasta_fotos.iterdir()):
            faltas.append(f"{imovel['_arquivo'].parent.name}/fotos-tratadas/ → vazia")
    return faltas


def main(argv: list[str]) -> int:
    # O console Windows em cp1252 não representa as setas das pendências.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    checar = "--check" in argv
    publicar = "--publicar" in argv

    corretor = ler_corretor()
    imoveis = ler_imoveis(incluir_rascunhos=checar or publicar)

    demos = [i["slug"] for i in imoveis if i.get("demo")]

    if checar:
        faltas = pendencias(corretor, imoveis)
        print(f"{len(imoveis)} imóveis lidos ({len(demos)} de demonstração).")
        if demos:
            print("Demonstração: " + ", ".join(demos))
        print(f"\n{len(faltas)} pendência(s):")
        for f in faltas:
            print("  - " + f)
        return 0

    if publicar and demos:
        print("RECUSADO: build de publicação com imóvel de demonstração.", file=sys.stderr)
        print("Imóveis marcados demo: true — " + ", ".join(demos), file=sys.stderr)
        print("Anunciar imóvel que não existe é risco de CDC e de ética CRECI.",
              file=sys.stderr)
        print("Remova as fichas demo ou marque demo: false antes de publicar.",
              file=sys.stderr)
        return 2

    if publicar and (corretor.get('privacidade_revisada') is not True
                     or corretor.get('email') in (None, '', PENDENTE)):
        print('RECUSADO: B3/B5 — revisão de privacidade e e-mail são necessários para ativar o formulário.', file=sys.stderr)
        return 2

    if publicar:
        retrato_path = corretor.get("foto")
        retrato_ok = False
        if retrato_path not in (None, "", PENDENTE):
            foto = (ROOT / retrato_path).resolve()
            retrato_ok = foto.is_relative_to(ASSETS.resolve()) and foto.is_file()
        liberados = [i for i in imoveis if not i.get("demo") and not i.get("rascunho")]
        bloqueios = []
        if corretor.get("creci_confirmado_por_igor") is not True:
            bloqueios.append("CRECI ainda não confirmado por Igor")
        if corretor.get("regime") in (None, "", PENDENTE):
            bloqueios.append("regime profissional pendente")
        if not retrato_ok:
            bloqueios.append("retrato válido ausente em assets/")
        if not liberados:
            bloqueios.append("nenhum imóvel real fora de rascunho")
        if bloqueios:
            print("RECUSADO: preparação do lançamento incompleta — " + "; ".join(bloqueios) + ".",
                  file=sys.stderr)
            return 2
        # Rascunhos são lidos para que o gate possa explicar o bloqueio,
        # mas nunca entram na saída publicável.
        imoveis = [i for i in imoveis if not i.get("rascunho")]

    if SAIDA.exists():
        if SAIDA.resolve() != (ROOT / 'publico').resolve():
            raise ValueError(f'Saída fora do diretório de build autorizado: {SAIDA}')
        shutil.rmtree(SAIDA)
    (SAIDA / "imovel").mkdir(parents=True)

    shutil.copytree(ASSETS, SAIDA / "assets")
    if PASSEIOS.is_dir():
        for pasta in sorted(p for p in PASSEIOS.iterdir() if p.is_dir() and (p / "index.html").is_file()):
            if (SAIDA / pasta.name).exists():
                raise ValueError(f"Passeio {pasta.name!r} colide com outra rota do site")
            shutil.copytree(pasta, SAIDA / pasta.name)
    for imovel in imoveis:
        fotos = fotos_imovel(imovel)
        if fotos:
            destino = SAIDA / "assets" / "imoveis" / imovel['slug']
            if not destino.resolve().is_relative_to((SAIDA / "assets" / "imoveis").resolve()):
                raise ValueError("Slug inválido para fotos")
            destino.mkdir(parents=True, exist_ok=True)
            for foto in fotos:
                shutil.copy2(foto, destino / foto.name)
            miniatura = fotos[0].parent / "_miniaturas" / "capa.webp"
            if miniatura.is_file():
                shutil.copy2(miniatura, destino / "capa.webp")
        videos = videos_imovel(imovel)
        if videos:
            destino_video = SAIDA / 'assets/imoveis' / imovel['slug'] / 'videos'
            if not destino_video.resolve().is_relative_to((SAIDA / 'assets/imoveis').resolve()):
                raise ValueError('Slug inválido para vídeos')
            destino_video.mkdir(parents=True, exist_ok=True)
            for video in videos:
                shutil.copy2(video, destino_video / video.name)
                poster = video.with_suffix('.webp')
                if poster.exists():
                    shutil.copy2(poster, destino_video / poster.name)

    def gravar(caminho: str, documento: str) -> None:
        destino = SAIDA / arquivo_de(caminho)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(documento, encoding='utf-8')

    paginas = {'index.html': pagina_home, ROTAS['comprar']: pagina_comprar,
               ROTAS['alugar']: pagina_alugar_escolha,
               'imoveis.html': pagina_catalogo,
               'sobre.html': pagina_sobre,
               'privacidade.html': pagina_privacidade, '404.html': pagina_404,
               'obrigado.html': pagina_obrigado, 'administracao.html': pagina_administracao}
    for caminho, render in paginas.items():
        gravar(caminho, render(corretor, imoveis, publicar=publicar))
    for finalidade in ('comercial', 'residencial'):
        gravar(ROTAS[finalidade], pagina_segmento(corretor, imoveis, finalidade, publicar))
    for imovel in imoveis:
        (SAIDA / "imovel" / f"{imovel['slug']}.html").write_text(
            pagina_imovel(corretor, imovel, imoveis, publicar), encoding="utf-8")

    escrever_auxiliares(corretor, imoveis, publicar)

    faltas = pendencias(corretor, imoveis)
    print(f"OK -> {SAIDA / 'index.html'}")
    print(f"{len(imoveis)} imóveis · {len(list(SAIDA.rglob('*.html')))} páginas")
    if demos:
        print(f"AVISO: {len(demos)} imóvel(is) de demonstração no build. "
              "robots.txt está bloqueando tudo. Não publicar.")
    if faltas:
        print(f"{len(faltas)} pendência(s) — rode --check para a lista.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
