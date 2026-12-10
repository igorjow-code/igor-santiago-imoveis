"""Regressões do gerador; builds e alterações de fichas só em pasta temporária."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from xml.etree import ElementTree

import build_site as b

FIXTURE_IMOVEIS = b.ROOT / 'tests' / 'fixtures' / 'imoveis'


def copiar_dados_teste(destino):
    destino = Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    shutil.copytree(b.DADOS / '_modelo', destino / '_modelo')
    corretor = b.ler_corretor()
    corretor.update(privacidade_revisada=False, email=b.PENDENTE,
                    creci_confirmado_por_igor=False, regime=b.PENDENTE,
                    foto=b.PENDENTE)
    (destino / 'corretor.json').write_text(
        json.dumps(corretor, ensure_ascii=False, indent=2), encoding='utf-8')
    shutil.copytree(FIXTURE_IMOVEIS, destino / 'imoveis')


def ler_imoveis_fixture():
    imoveis = [b.ler_ficha(p) for p in sorted(FIXTURE_IMOVEIS.glob('*/ficha.md'))]
    imoveis.sort(key=lambda i: (i.get('operacao') != 'locacao',
                                i.get('preco', 0) if i.get('operacao') == 'locacao'
                                else -i.get('preco', 0)))
    return imoveis


class SiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Os testes não devem depender dos dados pessoais atuais do perfil local.
        cls.corretor = dict(b.ler_corretor(), foto=b.PENDENTE,
                            creci_confirmado_por_igor=False, regime=b.PENDENTE)
        cls.imoveis = ler_imoveis_fixture()

    def ficha(self, pasta, texto):
        caminho = Path(pasta) / 'caso' / 'ficha.md'
        caminho.parent.mkdir(exist_ok=True)
        caminho.write_text('---\n' + texto + '\n---\n', encoding='utf-8')
        return caminho

    def test_aliases_inferencia_e_erros_nomeados(self):
        with tempfile.TemporaryDirectory() as pasta:
            for alias in ('aluguel', 'valor_aluguel'):
                caminho = self.ficha(pasta, f'{alias}: 1500\ntaxa_condominio: 100\ntipo: Sala comercial\ngarantias: fiador, caucao\ndisponivel_a_partir: 2026-10-01')
                ficha = b.ler_ficha(caminho)
                self.assertEqual((ficha['preco'], ficha['condominio'], ficha['finalidade']), (1500, 100, 'comercial'))
                self.assertEqual(ficha['garantias'], ['fiador', 'caucao'])
                self.assertEqual(ficha['disponivel_a_partir'], date(2026, 10, 1))
            for campo, valor in [('aluguel', 'R$ 1.500'), ('preco', 'R$ 1.500'), ('disponivel_a_partir', '2026-02-30')]:
                caminho = self.ficha(pasta, f'{campo}: {valor}')
                with self.assertRaises(ValueError) as erro:
                    b.ler_ficha(caminho)
                self.assertIn(str(caminho), str(erro.exception))
                self.assertIn(campo, str(erro.exception))
            caminho = self.ficha(pasta, 'preco: 1600\naluguel: 1500')
            with self.assertRaisesRegex(ValueError, 'conflitantes'):
                b.ler_ficha(caminho)

    def test_datas_expiradas_futuras_e_pendencias(self):
        hoje = date.today()
        imovel = dict(self.imoveis[0])
        imovel.update(disponivel_a_partir=hoje - timedelta(days=1))
        self.assertEqual(b.disponibilidade(imovel), '')
        self.assertTrue(any('disponivel_a_partir vencida' in p for p in b.pendencias(self.corretor, [imovel])))
        imovel['disponivel_a_partir'] = hoje + timedelta(days=1)
        self.assertIn(str(imovel['disponivel_a_partir'].year), b.disponibilidade(imovel))
        self.assertFalse(any('disponivel_a_partir vencida' in p for p in b.pendencias(self.corretor, [imovel])))
        for situacao in ('alugado', 'vendido'):
            imovel['situacao'] = situacao
            self.assertEqual(b.disponibilidade(imovel), '')
        self.assertEqual(b.data_br(date(2026, 10, 1)), '1º de outubro')

    def test_enum_invalido_nao_quebra_parser_e_bairro_sem_mapa_avisa(self):
        with tempfile.TemporaryDirectory() as pasta:
            texto = self.imoveis[0]['_arquivo'].read_text(encoding='utf-8')
            texto = texto.replace('situacao: disponivel', 'situacao: typo')
            caminho = Path(pasta) / 'ficha.md'
            caminho.write_text(texto, encoding='utf-8')
            imovel = b.ler_ficha(caminho)
            self.assertEqual(imovel['situacao'], 'typo')
            imovel['bairro'] = 'Bairro sem coordenada'
            faltas = b.pendencias(self.corretor, [imovel])
            self.assertTrue(any('situacao inválido' in p for p in faltas))
            self.assertTrue(any('bairro sem coordenadas' in p for p in faltas))

    def test_custo_sem_duplicar_contas_inclusas(self):
        imovel = {'preco': 1500, 'condominio': 200, 'iptu': 1201}
        for inclusas, esperado in [([], 1800), (['condominio'], 1600), (['iptu'], 1700), (['condominio', 'iptu', 'agua'], 1500)]:
            imovel['contas_inclusas'] = inclusas
            self.assertEqual(b.custo_mensal(imovel), esperado)

    def test_catalogo_ordenacao_e_specs_comerciais(self):
        alugueis = [i for i in self.imoveis if i['operacao'] == 'locacao']
        self.assertEqual(self.imoveis[:len(alugueis)], alugueis)
        self.assertEqual([i['preco'] for i in alugueis], sorted(i['preco'] for i in alugueis))
        vendas = self.imoveis[len(alugueis):]
        self.assertEqual([i['preco'] for i in vendas], sorted((i['preco'] for i in vendas), reverse=True))
        imovel = dict(self.imoveis[0], finalidade='comercial', quartos=3, suites=1)
        self.assertFalse({'Quartos', 'Suítes'} & {rotulo for rotulo, _ in b.specs(imovel)})
        self.assertIn('1 suíte', b.resumo(dict(self.imoveis[0], suites=1, finalidade='residencial')))

    def test_catalogo_publico_e_apenas_de_alugueis(self):
        # IS-42 (26/11/2026) trouxe a venda de volta ao site: o menu e o rodapé falam
        # de venda em toda página. O que continua valendo é a LISTA do catálogo de
        # aluguel não misturar imóvel à venda.
        documento = b.pagina_catalogo(self.corretor, self.imoveis, publicar=True)
        self.assertIn('Imóveis para alugar em Feira de Santana', documento)
        self.assertNotIn('data-operacao="venda"', documento)
        lista = documento.split('id="lista"', 1)[1].split('</section>', 1)[0]
        for imovel in self.imoveis:
            if imovel['operacao'] == 'venda':
                self.assertNotIn(imovel['slug'], lista)
        self.assertIn('Compra e venda de imóveis', b.jsonld(self.corretor, self.imoveis, 'imoveis.html', []))

    def test_entrada_tem_so_as_duas_portas_e_nenhuma_lista(self):
        # Duas portas (28/11/2026): a entrada é uma escolha só, Comprar ou Alugar. Nenhum
        # imóvel é listado nela; as listas moram atrás de cada porta.
        capa = b.pagina_home(self.corretor, self.imoveis)
        self.assertIn('class="pagina-home pagina-capa"', capa)
        self.assertNotIn('class="card', capa)
        self.assertNotIn('quero-alugar', capa)
        self.assertEqual(capa.count('<a class="metade '), 2)
        self.assertIn('<a class="metade metade--comprar metade--sem-foto" href="comprar/">', capa)
        self.assertIn('<a class="metade metade--alugar metade--sem-foto" href="alugar/">', capa)
        for imovel in self.imoveis:
            self.assertNotIn(f'imovel/{imovel["slug"]}.html', capa)
        # a capa é a própria escolha: sem placa no topo e sem botão preso ao pé da tela
        self.assertNotIn('class="placa"', capa)
        self.assertNotIn('barra-mobile', capa)
        self.assertEqual(capa.count('<h1'), 1)
        # a promessa de atendimento e o CRECI ficam no pé da entrada
        self.assertIn(f'{self.corretor["resposta_prometida"]} · {self.corretor["creci"]}', capa)
        # atrás da porta Alugar vem a segunda pergunta: uma escolha por tela, contada dos dados
        escolha = b.pagina_alugar_escolha(self.corretor, self.imoveis)
        self.assertEqual(escolha.count('<a class="caminho"'), 2)
        self.assertIn('<a href="../alugar/" aria-current="page">Alugar</a>', escolha)
        self.assertNotIn('class="subportas"', escolha)   # a página é a escolha: sem segunda linha
        self.assertNotIn('imovel/', escolha)
        self.assertNotIn('barra-mobile', escolha)
        alugueis = [i for i in self.imoveis if i['operacao'] == 'locacao' and not i.get('preco_venda')]
        self.assertTrue(alugueis)
        for finalidade in ('residencial', 'comercial'):
            lista = b.para_alugar(self.imoveis, finalidade)
            contagem = b.contagem_aluguel(self.imoveis, finalidade)
            self.assertIn(f'href="../{b.ROTAS[finalidade]}"', escolha)
            self.assertIn(b.e(contagem), escolha)
            self.assertTrue(contagem.startswith(f'{len(lista)} '))
            self.assertIn(b.moeda(min(b.custo_mensal(i) for i in lista)), contagem)
            segmento = b.pagina_segmento(self.corretor, self.imoveis, finalidade)
            self.assertIn('id="quero-alugar"', segmento)
            for imovel in alugueis:
                self.assertEqual(f'imovel/{imovel["slug"]}.html' in segmento, imovel['finalidade'] == finalidade)
        self.assertEqual(b.contagem_aluguel([], 'residencial'), b.ESCOLHA['vazio'])
        sala = dict(operacao='locacao', finalidade='comercial', tipo='Sala comercial', preco=2400)
        self.assertEqual(b.contagem_aluguel([sala], 'comercial'), '1 sala comercial, R$ 2.400 por mês')
        self.assertEqual(b.contagem_aluguel([sala, dict(sala, preco=1900)], 'comercial'),
                         '2 pontos comerciais, a partir de R$ 1.900 por mês')
        moradia = dict(sala, finalidade='residencial', tipo='Apartamento')
        self.assertEqual(b.contagem_aluguel([moradia, dict(moradia, preco=1600), dict(moradia, preco=3100)], 'residencial'),
                         '3 imóveis, a partir de R$ 1.600 por mês')

    def test_entrada_sem_foto_nao_inventa_imagem(self):
        capa = b.pagina_home(self.corretor, self.imoveis)
        self.assertEqual(capa.count('metade--sem-foto'), 2)
        entrada = capa.split('<section class="escolha"', 1)[1].split('</section>', 1)[0]
        self.assertNotIn('<img', entrada)
        self.assertNotIn('rel="preload" as="image"', capa)
        self.assertIn('<h1 class="so-leitor" id="t-pagina">', capa)

    def test_entrada_com_foto_real_nas_duas_metades_e_tela_sem_movimento(self):
        with tempfile.TemporaryDirectory() as pasta:
            def com_foto(nome):
                ficha = Path(pasta) / nome / 'ficha.md'
                fotos = ficha.parent / 'fotos-tratadas'
                fotos.mkdir(parents=True)
                (fotos / '01-fachada.webp').write_bytes(
                    b'RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00' + b'\x00\x00\x00\x00'
                    + (1209).to_bytes(3, 'little') + (1599).to_bytes(3, 'little'))
                return ficha
            casa = dict(next(i for i in self.imoveis if i['operacao'] == 'venda'),
                        slug='casa-teste', destaque=True, area=236.91, area_terreno=200,
                        passeio_url='https://passeio.example.invalid/', foco_capa='50% 46%',
                        _arquivo=com_foto('casa'))
            # o aluguel de maior custo do mês é o primeiro da lista de morar: é a foto de Alugar
            apto = dict(next(i for i in self.imoveis if i['operacao'] == 'locacao' and i['finalidade'] == 'residencial'),
                        slug='apto-teste', preco=90000, _arquivo=com_foto('apto'))
            capa = b.pagina_home(self.corretor, [casa, apto] + self.imoveis)
            # Comprar: a casa em destaque da vitrine, com o foco da ficha e prioridade de carga
            self.assertIn('<img src="assets/imoveis/casa-teste/01-fachada.webp" alt="" width="1210" height="1600" '
                          'style="object-position:50% 46%" fetchpriority="high" decoding="async" />', capa)
            # Alugar: foto real de um imóvel de aluguel, nunca imagem de demonstração
            self.assertIn('<img src="assets/imoveis/apto-teste/01-fachada.webp" alt="" width="1210" height="1600" '
                          'style="object-position:50% 50%" decoding="async" />', capa)
            self.assertNotIn('metade--sem-foto', capa)
            self.assertEqual(capa.count('fetchpriority="high"'), 2)   # a foto e o preload dela
            self.assertIn('<link rel="preload" as="image" href="assets/imoveis/casa-teste/01-fachada.webp" fetchpriority="high" />', capa)
            # a entrada não leva ao passeio nem à ficha: só às duas portas
            self.assertNotIn('passeio.example.invalid', capa)
            self.assertNotIn('imovel/casa-teste.html', capa)
            pagina_ficha = b.pagina_imovel(self.corretor, casa, [casa])
            self.assertIn('href="https://passeio.example.invalid/"', pagina_ficha)
            self.assertIn('<a href="../comprar/" aria-current="true">Comprar</a>', pagina_ficha)
            self.assertNotIn('Para alugar', pagina_ficha)
            self.assertRegex(pagina_ficha, r'<title>[^<]* à venda[^<]*</title>')
        # nada nasce invisível fora do modo .js (movimento reduzido não recebe .js): vale para a
        # pele "Marca forte" (styles.css) e para a pele das duas portas (duas-portas.css)
        for arquivo, corte, minimo in (('styles.css', 'CAPA — redesenho', 3), ('duas-portas.css', 'DUAS PORTAS', 0)):
            css = (b.ASSETS / arquivo).read_text(encoding='utf-8')
            trecho = re.sub(r'/\*.*?\*/', '', css.split(corte, 1)[1], flags=re.S)
            achadas = 0
            for regra in re.findall(r'([^{}]+)\{([^{}]*opacity:\s*0[;\s}][^{}]*)\}', trecho):
                seletores = [s.strip() for s in regra[0].split(',')]
                if all(re.fullmatch(r'from|to|[\d.]+%', s) for s in seletores):
                    continue  # passo de @keyframes: só roda dentro de regra .js
                achadas += 1
                self.assertTrue(all(s.startswith('.js ') or '.nav' in s or '.topo' in s for s in seletores),
                                f'{arquivo}: {regra[0]}')
            self.assertGreater(achadas, minimo, arquivo)

    def test_comprar_e_a_vitrine_uma_casa_por_tela(self):
        pagina = b.pagina_comprar(self.corretor, self.imoveis)
        self.assertIn('class="pagina-capa pagina-interna pagina-comprar"', pagina)
        self.assertNotIn('class="card', pagina)
        # a placa do topo marca a porta em que a pessoa está
        self.assertIn('<a href="../comprar/" aria-current="page">Comprar</a><a href="../alugar/">Alugar</a>', pagina)
        self.assertNotIn('class="subportas"', pagina)
        self.assertNotIn('barra-mobile', pagina)
        vendas = b.vitrine_venda(self.imoveis)
        alugueis = [i for i in self.imoveis if i['operacao'] == 'locacao' and not i.get('preco_venda')]
        self.assertTrue(vendas and alugueis)
        self.assertEqual(pagina.count('<article class="casa'), len(vendas))
        for imovel in vendas:
            self.assertIn(f'id="v-{imovel["slug"]}"', pagina)
            self.assertIn(f'href="../imovel/{imovel["slug"]}.html"', pagina)
            self.assertIn(b.moeda(b.valor_venda(imovel)), pagina)
        for imovel in alugueis:
            self.assertNotIn(f'imovel/{imovel["slug"]}.html', pagina)
        posicoes = [pagina.index(f'id="v-{i["slug"]}"') for i in vendas]
        self.assertEqual(posicoes, sorted(posicoes))
        # depois da última casa, a tela que chama o proprietário
        self.assertIn('<section class="casa-proxima"', pagina)
        self.assertLess(posicoes[-1], pagina.index('class="casa-proxima"'))
        self.assertIn(b.COMPRAR['dono_botao'], pagina)
        # regra da vitrine: abaixo do valor mínimo o imóvel não entra na porta Comprar
        barato = dict(vendas[-1], slug='venda-barata', preco=b.VITRINE_MINIMO - 1)
        flex = dict(next(i for i in alugueis if i['finalidade'] == 'residencial'),
                    slug='aluguel-ou-venda', preco_venda=370000)
        todos = self.imoveis + [barato, flex]
        com_baratos = b.pagina_comprar(self.corretor, todos)
        self.assertNotIn('venda-barata', com_baratos)
        self.assertNotIn('aluguel-ou-venda', com_baratos)
        self.assertIn(flex, b.a_venda(todos))
        self.assertNotIn(flex, b.vitrine_venda(todos))
        self.assertIn(dict(barato, preco=b.VITRINE_MINIMO), b.vitrine_venda([dict(barato, preco=b.VITRINE_MINIMO)]))
        # cada imóvel mora numa porta só: aluguel que também aceita compra fica em Alugar mesmo
        # acima do valor mínimo (a ficha dele marca Alugar e volta para a lista de morar)
        caro = dict(flex, slug='aluguel-ou-venda-caro', preco_venda=b.VITRINE_MINIMO + 100000)
        self.assertNotIn(caro, b.vitrine_venda(todos + [caro]))
        self.assertNotIn('aluguel-ou-venda-caro', b.pagina_comprar(self.corretor, todos + [caro]))
        self.assertIn('id="v-aluguel-ou-venda-caro"', b.pagina_segmento(self.corretor, todos + [caro], 'residencial'))
        self.assertEqual(b.secao_do_imovel(caro)[:2], ('alugar', 'residencial'))
        # ...o aluguel que também aceita compra fica na lista de morar, com a marca
        morar = b.pagina_segmento(self.corretor, todos, 'residencial')
        self.assertIn('id="v-aluguel-ou-venda"', morar)
        self.assertIn('<span class="imovel-marca">Também à venda · R$ 370.000</span>', morar)
        # ...e a venda abaixo do mínimo, que não tem lista, é avisada no --check
        self.assertTrue(any('fica fora da porta Comprar' in p for p in b.pendencias(self.corretor, [barato])))
        self.assertFalse(any('fica fora da porta Comprar' in p for p in b.pendencias(self.corretor, vendas)))
        # o rodapé de toda página aponta para as portas novas; nenhum endereço antigo sobra
        capa = b.pagina_home(self.corretor, self.imoveis)
        self.assertIn('<a href="comprar/">Comprar</a>', capa)
        for antigo in b.REDIRECIONAMENTOS:
            self.assertNotIn(antigo, capa)
            self.assertNotIn(antigo, pagina)
        # dados estruturados: a lista e o serviço de venda moram em comprar/
        grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', pagina, re.S)[1])['@graph']
        lista = next(no for no in grafo if no['@type'] == 'ItemList')
        self.assertEqual(lista['numberOfItems'], len(vendas))
        self.assertEqual([i['url'].rsplit('/', 1)[1] for i in lista['itemListElement']],
                         [f'{i["slug"]}.html' for i in vendas])
        etapas = next(no for no in grafo if no['@type'] == 'HowTo')
        self.assertTrue(etapas['@id'].endswith('/comprar/#como-funciona'))
        visiveis = re.findall(r'<li class="etapa"[^>]*><span class="etapa-n">\d\d</span><h3>(.*?)</h3><p>(.*?)</p></li>', pagina)
        self.assertEqual([(unescape(n), unescape(x)) for n, x in visiveis], [(s['name'], s['text']) for s in etapas['step']])
        self.assertEqual(len(etapas['step']), 4)
        servico = next(no for no in grafo if no['@id'].endswith('/#venda'))
        self.assertTrue(servico['url'].endswith('/comprar/'))
        self.assertIn('<link rel="canonical" href="https://igorsantiagoimoveis.com.br/comprar/" />', pagina)
        # CRECI na página, além do rodapé
        self.assertGreaterEqual(pagina.count(self.corretor['creci']), 3)

    def test_tela_de_casa_com_passeio_sem_passeio_e_pagina_vazia(self):
        with tempfile.TemporaryDirectory() as pasta:
            ficha = Path(pasta) / 'casa' / 'ficha.md'
            fotos = ficha.parent / 'fotos-tratadas'
            fotos.mkdir(parents=True)
            for nome in ('01-fachada', '02-sala', '03-cozinha', '04-suite', '05-piscina'):
                (fotos / f'{nome}.webp').write_bytes(
                    b'RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00' + b'\x00\x00\x00\x00'
                    + (1209).to_bytes(3, 'little') + (1599).to_bytes(3, 'little'))
            base = next(i for i in self.imoveis if i['operacao'] == 'venda')
            casa = dict(base, slug='casa-teste', tipo='Casa', destaque=True, area=236.91, area_terreno=200,
                        passeio_url='https://passeio.example.invalid/', titulo_capa='Casa de | 4 suítes',
                        foco_capa='50% 46%', _arquivo=ficha)
            tela = b.tela_casa(self.corretor, casa)
            self.assertIn('<article class="casa" id="v-casa-teste" aria-labelledby="c-casa-teste">', tela)
            self.assertIn('<h2 id="c-casa-teste">Casa de 4 suítes</h2>', tela)
            self.assertIn(f'<p class="sobre-linha">À venda · {casa["bairro"]} · {casa["cidade"]}</p>', tela)
            self.assertIn('<p class="casa-medidas">236,91 m² construídos · terreno de 200 m²</p>', tela)
            self.assertIn(f'<p class="preco">{b.moeda(casa["preco"])}</p>', tela)
            self.assertIn('style="object-position:50% 46%"', tela)
            # o botão cheio é o passo mais rico (passeio); o de contorno é sempre a visita;
            # com passeio, a ficha continua a um toque, num link discreto
            self.assertIn('>Entrar na casa</a><a class="bt bt-fino" href="https://wa.me/', tela)
            self.assertEqual(tela.count('href="https://passeio.example.invalid/" target="_blank" rel="noopener"'), 1)
            self.assertIn('>Agendar visita</a>', tela)
            self.assertIn('<a href="imovel/casa-teste.html">Ficha e 5 fotos</a>', tela)
            # a mensagem do WhatsApp diz de qual imóvel a pessoa veio
            self.assertIn(b.e(b.wa_compra(self.corretor, casa)), tela)
            self.assertIn(b.quote(f'"{casa["titulo"]}", à venda por {b.moeda(casa["preco"])}'),
                          b.wa_compra(self.corretor, casa))
            self.assertEqual(tela.count('fetchpriority="high"'), 1)
            self.assertEqual(b.tela_casa(self.corretor, casa, 1).count('fetchpriority="high"'), 0)
            # a página mora numa pasta: foto e ficha saem com o caminho de volta à raiz
            dentro = b.tela_casa(self.corretor, casa, 0, '../')
            self.assertIn('src="../assets/imoveis/casa-teste/01-fachada.webp"', dentro)
            self.assertIn('<a href="../imovel/casa-teste.html">', dentro)
            # sem passeio: a ficha é o passo principal (um caminho só) e a visita vai para o WhatsApp
            sem = b.tela_casa(self.corretor, dict(casa, passeio_url=''))
            self.assertIn('<a class="bt bt-cheio" href="imovel/casa-teste.html">Ver a ficha · 5 fotos</a>'
                          '<a class="bt bt-fino" href="https://wa.me/', sem)
            self.assertNotIn('Ficha e 5 fotos', sem)
            self.assertIn('>Agendar visita</a>', sem)
            # sem titulo_capa o nome da tela é o nome curto, e o bairro não se repete
            self.assertIn('<h2 id="c-casa-teste">Vila Teste</h2>',
                          b.tela_casa(self.corretor, dict(casa, titulo_capa='', nome_curto='Vila Teste')))
            # reservado: nenhum convite de visita; a conversa é para ser avisado
            reservado = b.tela_casa(self.corretor, dict(casa, situacao='reservado'))
            self.assertIn('Reservado · ', reservado)
            self.assertIn('>Avisar quando liberar</a>', reservado)
            self.assertNotIn('Agendar visita', reservado)
            pagina = b.pagina_comprar(self.corretor, [casa] + self.imoveis)
            self.assertIn('Onde há passeio', pagina)
            self.assertIn('<link rel="preload" as="image" href="../assets/imoveis/casa-teste/01-fachada.webp" fetchpriority="high" />', pagina)
        # imóvel sem foto não reserva bloco de imagem
        sem_foto = b.tela_casa(self.corretor, dict(base, _arquivo=None))
        self.assertIn('casa--sem-foto', sem_foto)
        self.assertNotIn('<img', sem_foto)
        # catálogo sem nada à venda: a página existe, diz isso e mantém os convites
        alugueis = [i for i in self.imoveis if i['operacao'] == 'locacao' and not i.get('preco_venda')]
        vazia = b.pagina_comprar(self.corretor, alugueis)
        self.assertIn('Nenhum imóvel à venda publicado', vazia)
        self.assertNotIn('<article class="casa', vazia)
        self.assertNotIn('"ItemList"', vazia)
        self.assertNotIn('Onde há passeio', vazia)
        self.assertIn('<section class="casa-proxima"', vazia)
        self.assertIn('class="bloco fecho"', vazia)

    def test_ficha_com_a_pele_nova_tira_folha_e_passeio(self):
        with tempfile.TemporaryDirectory() as pasta:
            ficha = Path(pasta) / 'casa' / 'ficha.md'
            fotos = ficha.parent / 'fotos-tratadas'
            fotos.mkdir(parents=True)
            for nome, (largura, altura) in (('01-fachada', (1210, 1600)), ('02-sala', (1448, 1086)),
                                            ('03-cozinha', (900, 1600)), ('04-suite', (1200, 1600))):
                (fotos / f'{nome}.webp').write_bytes(
                    b'RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00' + b'\x00\x00\x00\x00'
                    + (largura - 1).to_bytes(3, 'little') + (altura - 1).to_bytes(3, 'little'))
            base = next(i for i in self.imoveis if i['operacao'] == 'venda')
            casa = dict(base, slug='casa-teste', tipo='Casa', titulo='Casa de 4 suítes no Jardim Teste',
                        nome_curto='Jardim Teste', passeio_url='https://passeio.example.invalid/',
                        fotos_cartaz=['04', '03', '02'], _arquivo=ficha)
            pagina = b.pagina_imovel(self.corretor, casa, [casa])
            self.assertIn('class="pagina-capa pagina-interna pagina-ficha"', pagina)
            for antiga in ('imovel-carrossel', 'recibo-ficha', 'class="selo', 'class="btn btn-principal"'):
                self.assertNotIn(antiga, pagina)
            # menu, trilha visível e trilha dos dados estruturados apontam para a mesma lista
            # placa do topo, rótulo da ficha e trilha dos dados estruturados apontam para a mesma lista
            self.assertIn('<a href="../comprar/" aria-current="true">Comprar</a><a href="../alugar/">Alugar</a>', pagina)
            self.assertNotIn('class="subportas"', pagina)
            self.assertIn('<nav class="trilha" aria-label="Você está em"><a href="../comprar/">Comprar</a></nav>', pagina)
            # a placa e o rótulo já dizem "comprar": a etiqueta só aparece quando acrescenta algo
            self.assertNotIn('class="etiqueta"', pagina)
            self.assertIn('<a class="rubrica-link" href="../comprar/">Ver os imóveis à venda</a>', pagina)
            grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', pagina, re.S)[1])['@graph']
            trilha = next(no for no in grafo if no['@type'] == 'BreadcrumbList')['itemListElement']
            self.assertEqual([t['name'] for t in trilha], ['Início', 'Comprar', 'Jardim Teste'])
            self.assertTrue(trilha[1]['item'].endswith('/comprar/'))
            self.assertEqual(trilha[2]['name'], 'Jardim Teste')
            # o nome grande e o título inteiro moram no mesmo <h1>
            h1 = re.search(r'<h1 class="ficha-h1"[^>]*>(.*?)</h1>', pagina, re.S)[1]
            self.assertIn('Jardim Teste', h1)
            self.assertIn('Casa de 4 suítes no Jardim Teste', h1)
            self.assertEqual(pagina.count('<h1'), 1)
            # a tira: cada foto na proporção em que foi tirada, a primeira com prioridade
            tira = pagina.split('data-tira', 1)[1].split('class="tira-pe"', 1)[0]
            self.assertEqual(re.findall(r'--r:([\d.]+)', tira), ['0.7562', '1.3333', '0.5625', '0.7500', '.75'])
            self.assertEqual(tira.count('fetchpriority="high"'), 1)
            self.assertEqual(tira.count('loading="lazy"'), 3)
            self.assertIn('foto 4 de 4', tira)
            self.assertIn('<link rel="preload" as="image" href="../assets/imoveis/casa-teste/01-fachada.webp" fetchpriority="high" />', pagina)
            # o botão cheio é o passo mais rico (passeio); o fim da tira e a faixa levam ao mesmo lugar
            self.assertIn('>Entrar na casa</a><a class="bt bt-fino" href="https://wa.me/', pagina)
            self.assertEqual(pagina.count('href="https://passeio.example.invalid/" target="_blank" rel="noopener"'), 3)
            self.assertIn('class="tira-quadro tira-fim"', tira)
            # a faixa do passeio não repete as fotos que a pessoa acabou de ver na tira
            self.assertIn('id="passeio"', pagina)
            self.assertNotIn('vitrine-quadro', pagina)
            # uma foto de dentro quebra a sequência de linhas da folha (a primeira pedida na ficha)
            self.assertIn('<figure class="folha-foto" data-foto="3" data-reveal><img src="../assets/imoveis/casa-teste/04-suite.webp"', pagina)
            # venda: a folha mostra o valor, não uma conta de aluguel
            self.assertIn('<p class="valor-rotulo" data-reveal>Valor de venda</p>', pagina)
            self.assertNotIn('conta-linha', pagina)
            self.assertIn(b.moeda(casa['preco']), pagina)
            # dúvidas visíveis iguais às dos dados estruturados; CRECI além do rodapé
            faq = next(no for no in grafo if no['@type'] == 'FAQPage')['mainEntity']
            visiveis = re.findall(r'<details class="duvida"><summary>(.*?)</summary><p>(.*?)</p></details>', pagina, re.S)
            self.assertEqual([(unescape(p), unescape(r)) for p, r in visiveis],
                             [(p['name'], p['acceptedAnswer']['text']) for p in faq])
            self.assertGreaterEqual(pagina.count(self.corretor['creci']), 3)
            # sem passeio: a visita é o passo principal, no topo e no fim da tira
            sem = b.pagina_imovel(self.corretor, dict(casa, passeio_url=''), [casa])
            self.assertNotIn('passeio.example.invalid', sem)
            self.assertNotIn('id="passeio"', sem)
            self.assertIn('<div class="acoes ficha-acoes"><a class="bt bt-cheio" href="https://wa.me/', sem)
            self.assertIn('Agora,<br />de perto.', sem)
            # reservado: nenhum convite de visita; a conversa é para ser avisado
            reservado = b.pagina_imovel(self.corretor, dict(casa, passeio_url='', situacao='reservado'), [casa])
            self.assertIn('<span class="etiqueta">Reservado</span>', reservado)
            self.assertNotIn('tira-fim', reservado)
            self.assertNotIn('Agendar visita', reservado)
            self.assertIn('quando%20liberar', reservado)
        # aluguel: a conta soma até o custo mensal, e a barra do celular diz o que acontece
        aluguel = dict(next(i for i in self.imoveis if i['operacao'] == 'locacao' and i['finalidade'] == 'residencial'),
                       preco=1700, condominio=240, iptu=840, contas_inclusas=[], _arquivo=None)
        pagina = b.pagina_imovel(self.corretor, aluguel, [aluguel])
        # a placa marca Alugar e, na segunda linha, Para morar; o rótulo da ficha repete o caminho
        self.assertIn('<a href="../comprar/">Comprar</a><a href="../alugar/" aria-current="true">Alugar</a>', pagina)
        self.assertIn('<div class="subportas"><a href="../alugar/morar/" aria-current="true">Para morar</a>'
                      '<a href="../alugar/comercial/">Para o seu negócio</a></div>', pagina)
        self.assertIn('<nav class="trilha" aria-label="Você está em"><a href="../alugar/">Alugar</a>'
                      '<i aria-hidden="true">·</i><a href="../alugar/morar/">Para morar</a></nav>', pagina)
        self.assertNotIn('class="etiqueta"', pagina)
        # o voltar da ficha leva para a lista do mesmo tipo, nunca para outro
        self.assertIn('<a class="rubrica-link" href="../alugar/morar/">Ver os outros imóveis para morar</a>', pagina)
        grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', pagina, re.S)[1])['@graph']
        trilha = next(no for no in grafo if no['@type'] == 'BreadcrumbList')['itemListElement']
        self.assertEqual([t['name'] for t in trilha][:3], ['Início', 'Alugar', 'Para morar'])
        self.assertEqual([t['position'] for t in trilha], [1, 2, 3, 4])
        self.assertTrue(trilha[2]['item'].endswith('/alugar/morar/'))
        # aluguel que também aceita compra: continua na porta Alugar, a etiqueta diz as duas
        # coisas e o título da aba não começa por "Aluguel"
        duplo = b.pagina_imovel(self.corretor, dict(aluguel, preco_venda=370000, tipo='Apartamento',
                                                    titulo='Apartamento mobiliado de 1 quarto no Santana Flex, Capuchinhos',
                                                    bairro='Capuchinhos'), [aluguel])
        self.assertIn('<span class="etiqueta">Aluguel ou venda</span>', duplo)
        self.assertIn('<a href="../alugar/" aria-current="true">Alugar</a>', duplo)
        self.assertIn('<title>Apartamento Santana Flex para alugar ou comprar – Capuchinhos, Feira de Santana</title>', duplo)
        self.assertIn('Também à venda por R$ 370.000.', duplo)
        self.assertIn('data-total="2010" data-parcelas="3"', pagina)
        self.assertIn('IPTU dividido por 12', pagina)
        # sem parcela além do aluguel não há soma para animar nem nota sobre IPTU dividido
        so_aluguel = b.conta(dict(aluguel, contas_inclusas=['condominio'], iptu=0, iptu_nao_incluido='sim'))
        self.assertIn('data-parcelas="1"', so_aluguel)
        self.assertNotIn('IPTU dividido por 12', so_aluguel)
        self.assertIn('R$ 2.010/mês com os encargos informados', pagina)
        self.assertIn('<a class="bt bt-fino" href="#conta">Ver a conta do mês</a>', pagina)
        self.assertIn('>Agendar visita</a></div>', pagina.split('class="barra-mobile"', 1)[1])
        # sem foto não existe tira nem imagem de imóvel reservada
        self.assertIn('ficha-topo--sem-foto', pagina)
        self.assertNotIn('data-tira', pagina)
        self.assertNotIn('folha-foto', pagina)
        # vídeo de poucos segundos não vai para o site; o longo e o de duração ilegível vão
        with tempfile.TemporaryDirectory() as pasta:
            videos = Path(pasta) / 'videos-tratados'
            videos.mkdir()

            def mp4(segundos):
                return (b'\x00' * 8 + b'mvhd' + b'\x00' * 12 + (1000).to_bytes(4, 'big')
                        + (segundos * 1000).to_bytes(4, 'big') + b'\x00' * 16)
            (videos / '01-curto.mp4').write_bytes(mp4(3))
            (videos / '02-longo.mp4').write_bytes(mp4(47))
            (videos / '03-ilegivel.mp4').write_bytes(b'fixture')
            self.assertEqual((b.duracao_mp4(videos / '01-curto.mp4'), b.duracao_mp4(videos / '02-longo.mp4'),
                              b.duracao_mp4(videos / '03-ilegivel.mp4')), (3, 47, 0))
            com_videos = dict(aluguel, _arquivo=Path(pasta) / 'ficha.md')
            self.assertEqual([v.name for v in b.videos_imovel(com_videos)], ['02-longo.mp4', '03-ilegivel.mp4'])
            tira = b.tira_videos(com_videos)
            self.assertNotIn('01-curto', tira)
            self.assertIn('Vídeo 01 · 0:47', tira)
            self.assertIn('2 vídeos', tira)
        comercial = dict(next(i for i in self.imoveis if i['finalidade'] == 'comercial'), _arquivo=None)
        ficha_comercial = b.pagina_imovel(self.corretor, comercial, [comercial])
        self.assertIn('<a href="../alugar/comercial/" aria-current="true">Para o seu negócio</a>', ficha_comercial)
        self.assertIn('<a class="rubrica-link" href="../alugar/comercial/">Ver outros pontos para o seu negócio</a>',
                      ficha_comercial)
        self.assertEqual(b.partir_nome('Parque Fonte das Águas'), ('Parque Fonte', 'das Águas'))
        self.assertEqual(b.partir_nome('Terra Azul'), ('Terra Azul',))
        # nada da ficha nasce invisível fora do modo .js (movimento reduzido não recebe .js)
        css = (b.ASSETS / 'styles.css').read_text(encoding='utf-8')
        ficha_css = re.sub(r'/\*.*?\*/', '', css.split('FICHA DO IMÓVEL', 1)[1], flags=re.S)
        achadas = 0
        for regra in re.findall(r'([^{}]+)\{([^{}]*(?:opacity:\s*0[;\s}]|scale[XY]\(0\))[^{}]*)\}', ficha_css):
            seletores = [s.strip() for s in regra[0].split(',')]
            if all(re.fullmatch(r'from|to|[\d.]+%', s) for s in seletores):
                continue
            achadas += 1
            # fora do .js só começam recolhidos os fundos laranja que enchem no toque: o do último
            # quadro da tira e o da linha escolhida na conta de entrada (conteúdo nenhum)
            fundos = {'.tira-fim a::before', '.entrada-botao::before'}
            self.assertTrue(all(s.startswith('.js ') or s in fundos for s in seletores), regra[0])
        self.assertGreater(achadas, 3)

    def test_alugar_com_a_pele_nova_conta_do_mes_e_conta_de_entrada(self):
        imoveis = [dict(i) for i in self.imoveis]
        lista = b.para_alugar(imoveis, 'residencial')
        self.assertGreaterEqual(len(lista), 2)
        # a conta de entrada só existe para quem traz caucao_meses na ficha
        lista[0]['caucao_meses'] = 2
        pagina = b.pagina_segmento(self.corretor, imoveis, 'residencial')
        self.assertIn('class="pagina-capa pagina-interna pagina-alugar"', pagina)
        self.assertNotIn('class="card', pagina)
        # a placa marca Alugar e, na segunda linha, Para morar (a página em que a pessoa está)
        self.assertIn('<a href="../../comprar/">Comprar</a><a href="../../alugar/" aria-current="true">Alugar</a>', pagina)
        self.assertIn('<div class="subportas"><a href="../../alugar/morar/" aria-current="page">Para morar</a>'
                      '<a href="../../alugar/comercial/">Para o seu negócio</a></div>', pagina)
        self.assertIn('<link rel="canonical" href="https://igorsantiagoimoveis.com.br/alugar/morar/"', pagina)
        self.assertIn(f'<p class="sobre-linha">Alugar · {b.ALUGAR["residencial"]["rotulo"]}</p>', pagina)
        # o título conta os imóveis por extenso
        quantos = b.numero_extenso(len(lista))
        self.assertIn(f'<h1 id="t-pagina">{quantos[:1].upper() + quantos[1:]} imóveis para morar</h1>', pagina)
        self.assertEqual(pagina.count('<h1'), 1)
        # no celular, o convite da página fica preso ao pé da tela, na largura
        self.assertIn('<div class="barra-mobile barra-mobile--larga">', pagina)
        self.assertIn(f'>{b.ALUGAR["residencial"]["barra"]}</a></div>', pagina)
        # só aluguel residencial, do maior para o menor custo do mês
        for imovel in imoveis:
            self.assertEqual(f'id="v-{imovel["slug"]}"' in pagina, imovel in lista)
        custos = [b.custo_mensal(i) for i in lista]
        self.assertEqual(custos, sorted(custos, reverse=True))
        posicoes = [pagina.index(f'id="v-{i["slug"]}"') for i in lista]
        self.assertEqual(posicoes, sorted(posicoes))
        # cada imóvel é um item só: nome, custo do mês e a linha de apoio, e o item leva à ficha
        self.assertEqual(pagina.count('<a class="imovel-item'), len(lista))
        for imovel in lista:
            self.assertIn(f'{b.moeda(b.custo_mensal(imovel))}<small>/mês</small>', pagina)
            self.assertIn(f'id="v-{imovel["slug"]}" href="../../imovel/{imovel["slug"]}.html"', pagina)
            self.assertIn(f'<span class="imovel-dados">{b.e(b.linha_aluguel(imovel))}</span>', pagina)
        # sem foto real não há bloco de imagem (nada de demonstração)
        self.assertNotIn('class="imovel-foto"', pagina)
        # com foto real, o item mostra a foto com o caminho de volta à raiz; só o primeiro tem prioridade
        with tempfile.TemporaryDirectory() as pasta:
            ficha = Path(pasta) / 'apto' / 'ficha.md'
            fotos = ficha.parent / 'fotos-tratadas'
            fotos.mkdir(parents=True)
            (fotos / '01-sala.webp').write_bytes(
                b'RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00' + b'\x00\x00\x00\x00'
                + (799).to_bytes(3, 'little') + (599).to_bytes(3, 'little'))
            com_foto = dict(lista[0], slug='apto-com-foto', _arquivo=ficha)
            item = b.item_aluguel(com_foto, b.ALUGAR['residencial'], 0, '../../')
            self.assertIn('<span class="imovel-foto"><img src="../../assets/imoveis/apto-com-foto/01-sala.webp" ', item)
            self.assertIn('width="800" height="600"', item)
            self.assertIn('fetchpriority="high"', item)
            self.assertNotIn('imovel-item--sem-foto', item)
            segundo = b.item_aluguel(com_foto, b.ALUGAR['residencial'], 1, '../../')
            self.assertIn('loading="lazy"', segundo)
            self.assertNotIn('fetchpriority', segundo)
        self.assertNotIn('class="outro"', pagina)   # a linha "outro tamanho" é só do comercial
        # conta de entrada: primeiro aluguel + caução, só do imóvel que informou
        primeiro = lista[0]
        total = primeiro['preco'] * 3
        self.assertEqual(b.entrada_aluguel(primeiro), (primeiro['preco'], primeiro['preco'] * 2, total))
        self.assertIsNone(b.entrada_aluguel(lista[1]))
        self.assertIn(f'data-entrada-total="{total}"', pagina)
        self.assertEqual(pagina.count('class="entrada-conta"'), 1)
        self.assertNotIn('entrada-escolha', pagina)            # um imóvel só: não há o que escolher
        lista[1]['caucao_meses'] = 1
        pagina_dois = b.pagina_segmento(self.corretor, imoveis, 'residencial')
        self.assertEqual(pagina_dois.count('class="entrada-conta"'), 2)
        self.assertEqual(pagina_dois.count('class="entrada-botao"'), 2)
        self.assertIn('Caução · 1 aluguel<', pagina_dois)
        self.assertIn('class="entrada-escolha" role="group" aria-label="Escolha o imóvel" hidden', pagina_dois)
        # a conta de entrada leva à ficha com o caminho de volta à raiz (a página mora numa pasta)
        self.assertIn(f'<a class="rubrica-link" href="../../imovel/{primeiro["slug"]}.html">', pagina)
        self.assertIn('<a href="../../privacidade.html">Como meus dados são tratados</a>', pagina)
        # sem caucao_meses em nenhuma ficha a seção não aparece (nada é deduzido de texto livre)
        self.assertNotIn('data-entrada', b.pagina_segmento(self.corretor, self.imoveis, 'residencial'))
        # o formulário é o fecho da página; a página é assinada
        self.assertIn('id="quero-alugar"', pagina)
        self.assertIn('fecho--form', pagina)
        self.assertIn('class="rubrica"', pagina)
        self.assertGreaterEqual(pagina.count(self.corretor['creci']), 3)
        # dados estruturados: lista na ordem da tela e etapas iguais às visíveis
        grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', pagina, re.S)[1])['@graph']
        itens = next(no for no in grafo if no['@type'] == 'ItemList')
        self.assertEqual([i['url'].rsplit('/', 1)[1] for i in itens['itemListElement']],
                         [f'{i["slug"]}.html' for i in lista])
        etapas = next(no for no in grafo if no['@type'] == 'HowTo')['step']
        visiveis = re.findall(r'<li class="etapa"[^>]*><span class="etapa-n">\d\d</span><h3>(.*?)</h3><p>(.*?)</p></li>', pagina)
        self.assertEqual([(unescape(n), unescape(x)) for n, x in visiveis], [(e['name'], e['text']) for e in etapas])
        self.assertEqual(len(etapas), 4)
        # dúvida de sala comercial não entra na página de quem procura onde morar
        self.assertNotIn('CNPJ', pagina)

    def test_alugar_comercial_e_a_mesma_peca_com_texto_proprio(self):
        todos = [dict(i) for i in self.imoveis]
        sala = b.para_alugar(todos, 'comercial')[0]
        # o caso do site hoje: uma sala só
        imoveis = [i for i in todos if i['finalidade'] != 'comercial' or i is sala]
        sala['caucao_meses'] = 1
        pagina = b.pagina_segmento(self.corretor, imoveis, 'comercial')
        self.assertIn('class="pagina-capa pagina-interna pagina-alugar"', pagina)
        self.assertNotIn('class="card', pagina)
        self.assertIn('<div class="subportas"><a href="../../alugar/morar/">Para morar</a>'
                      '<a href="../../alugar/comercial/" aria-current="page">Para o seu negócio</a></div>', pagina)
        self.assertIn('<link rel="canonical" href="https://igorsantiagoimoveis.com.br/alugar/comercial/"', pagina)
        # só o aluguel comercial entra; um imóvel só não tem lista de escolha
        for imovel in imoveis:
            self.assertEqual(f'id="v-{imovel["slug"]}"' in pagina, imovel is sala)
        self.assertIn('<p class="sobre-linha">Alugar · Para o seu negócio</p>', pagina)
        self.assertIn(f'<h1 id="t-pagina">{b.ALUGAR["comercial"]["titulo_um"]}</h1>', pagina)
        self.assertEqual(pagina.count('<a class="imovel-item'), 1)
        self.assertIn(f'{b.moeda(b.custo_mensal(sala))}<small>/mês</small>', pagina)
        # quem não achou o tamanho certo diz o que precisa: a linha abre o WhatsApp comercial
        self.assertIn('<a class="outro" href="https://wa.me/', pagina)
        self.assertIn(b.ALUGAR['comercial']['outro_titulo'], pagina)
        self.assertIn(f'>{b.ALUGAR["comercial"]["barra"]}</a></div>', pagina)
        self.assertIn(f'data-entrada-total="{sala["preco"] * 2}"', pagina)
        self.assertNotIn('entrada-escolha', pagina)
        self.assertIn(b.ALUGAR['comercial']['entrada_apoio_um'], unescape(pagina))
        # dúvidas: a de CNPJ entra; as de quem procura onde morar ficam de fora
        self.assertIn('CNPJ', pagina)
        self.assertNotIn('pet', pagina)
        self.assertNotIn('mobiliadas', pagina)
        # formulário no fecho, com a opção de sala primeiro, e a mensagem comercial do cadastro
        self.assertIn('fecho--form', pagina)
        self.assertLess(pagina.index('<option>Sala comercial até'), pagina.index('<option>Apartamento ou casa até'))
        self.assertIn(b.e(b.wa_link(self.corretor, self.corretor['mensagem_whatsapp_comercial'])), pagina)
        # dados estruturados: lista, etapas iguais às visíveis e o nome próprio do passo a passo
        grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', pagina, re.S)[1])['@graph']
        itens = next(no for no in grafo if no['@type'] == 'ItemList')
        self.assertEqual([i['url'].rsplit('/', 1)[1] for i in itens['itemListElement']], [f'{sala["slug"]}.html'])
        como = next(no for no in grafo if no['@type'] == 'HowTo')
        self.assertIn('sala comercial', como['name'])
        visiveis = re.findall(r'<li class="etapa"[^>]*><span class="etapa-n">\d\d</span><h3>(.*?)</h3><p>(.*?)</p></li>', pagina)
        self.assertEqual([(unescape(n), unescape(x)) for n, x in visiveis], [(p['name'], p['text']) for p in como['step']])
        # sem sala publicada a página continua de pé, com o estado vazio
        vazia = b.pagina_segmento(self.corretor, [i for i in imoveis if i is not sala], 'comercial')
        self.assertIn('Nenhum espaço comercial para alugar publicado', vazia)
        self.assertIn('id="quero-alugar"', vazia)
        self.assertIn(f'<h1 id="t-pagina">{b.ALUGAR["comercial"]["titulo_vazio"]}</h1>', vazia)
        self.assertNotIn('class="outro"', vazia)

    def test_linha_da_lista_de_aluguel_diz_onde_fica_e_o_que_tem(self):
        # (a lista de aluguel substituiu o cartaz em 28/11/2026: a conta do mês mora na ficha
        # e a lista mostra, de cada imóvel, uma linha só)
        base = dict(operacao='locacao', finalidade='residencial', preco=2000, tipo='Apartamento',
                    titulo='Apartamento de 3 quartos no Edifício Teste, Santa Mônica', bairro='Santa Mônica')
        # para morar: bairro e medidas
        self.assertEqual(b.linha_aluguel(dict(base, quartos=3, suites=1, vagas=2)),
                         'Santa Mônica · 3 quartos, 1 suíte, 2 vagas')
        self.assertEqual(b.linha_aluguel(dict(base, quartos=1, vagas=1, mobiliado='sim', preco_venda=370000)),
                         'Santa Mônica · 1 quarto, 1 vaga, mobiliado')
        # sem medida informada na ficha: o tipo e o bairro (nada é inventado)
        self.assertEqual(b.linha_aluguel(dict(base, contas_inclusas=['condominio', 'agua', 'luz'])),
                         'Apartamento · Santa Mônica')
        # comercial: quem aluga para o negócio lê custo fixo, então a linha diz o que o aluguel
        # inclui; o bairro sai quando o nome do imóvel já diz o lugar
        sala = dict(operacao='locacao', finalidade='comercial', preco=2400, tipo='Sala comercial', area=33,
                    titulo='Sala comercial de 33 m² em Feira de Santana', nome_curto='Av. Getúlio Vargas',
                    bairro='Getúlio Vargas', contas_inclusas=['condominio', 'iptu'])
        self.assertEqual(b.linha_aluguel(sala), 'Sala comercial · 33 m² · condomínio e IPTU inclusos')
        self.assertEqual(b.linha_aluguel(dict(sala, nome_curto='', bairro='Centro', contas_inclusas=['condominio'])),
                         'Sala comercial · Centro · 33 m² · condomínio incluso')
        self.assertEqual(b.linha_aluguel(dict(sala, contas_inclusas=[])), 'Sala comercial · 33 m²')
        # o número da lista é o custo do mês: com encargo fora do aluguel, ele entra na soma
        com_encargos = dict(base, condominio=300, iptu=1200, slug='com-encargos', cidade='Feira de Santana')
        self.assertEqual(b.custo_mensal(com_encargos), 2400)
        self.assertIn('<strong>R$ 2.400<small>/mês</small></strong>',
                      b.item_aluguel(com_encargos, b.ALUGAR['residencial']))
        reservado = b.item_aluguel(dict(com_encargos, situacao='reservado', preco_venda=370000), b.ALUGAR['residencial'])
        self.assertIn('<span class="imovel-marca">Reservado · Também à venda · R$ 370.000</span>', reservado)
        self.assertEqual(b.juntar_e(['condomínio']), 'condomínio')
        self.assertEqual(b.juntar_e(['condomínio', 'IPTU']), 'condomínio e IPTU')

    def test_metragem_com_virgula_e_valor_de_venda(self):
        with tempfile.TemporaryDirectory() as pasta:
            ficha = b.ler_ficha(self.ficha(pasta, 'area: 236,91\narea_terreno: 200\npreco: 1600000\noperacao: venda\ntipo: Casa'))
            self.assertEqual((ficha['area'], ficha['area_terreno']), (236.91, 200))
            self.assertEqual(b.metragem(ficha['area']), '236,91')
            self.assertEqual(b.metragem(ficha['area_terreno']), '200')
            self.assertIn(('Área construída', '236,91 m²'), b.specs(ficha))
            self.assertEqual(b.valor_venda(ficha), 1600000)
            with self.assertRaises(ValueError):
                b.ler_ficha(self.ficha(pasta, 'preco: 1600,50'))

    def test_mapa_da_ficha_e_imagem_fixa_do_bairro(self):
        imovel = dict(self.imoveis[0], bairro='Santa Mônica', cidade='Feira de Santana')
        mapa = b.local_ficha(imovel)
        self.assertIn('<figure class="local-mapa"', mapa)
        self.assertIn('src="../assets/mapas/santa-monica-feira-de-santana.webp"', mapa)
        self.assertIn('alt="Mapa do bairro Santa Mônica, em Feira de Santana"', mapa)
        self.assertNotIn('<iframe', mapa)
        self.assertNotIn('export/embed', mapa)
        # o crédito do mapa fica visível na página
        self.assertIn('openstreetmap.org/copyright', mapa)
        # bairro sem coordenada continua sem mapa: nada é adivinhado
        self.assertEqual(b.local_ficha(dict(imovel, bairro='Bairro Sem Ponto')), '')
        # todo bairro com coordenada tem a imagem gerada
        for chave in b.COORDENADAS_BAIRRO:
            self.assertTrue(b.mapa_bairro_arquivo(chave).is_file(), chave)
        pagina = b.pagina_imovel(self.corretor, imovel, self.imoveis)
        self.assertNotIn('<iframe', pagina)

    def test_metadata_social_e_canonical_da_home(self):
        home = b.pagina_home(self.corretor, self.imoveis, publicar=True)
        self.assertIn('<link rel="canonical" href="https://igorsantiagoimoveis.com.br/" />', home)
        self.assertIn('<meta property="og:url" content="https://igorsantiagoimoveis.com.br/" />', home)
        self.assertIn('<meta name="twitter:card" content="summary_large_image" />', home)
        self.assertNotIn('fonts.googleapis.com', home)
        self.assertIn('Apartamento ou casa acima de R$ 3.000', b.formulario_lead(
            dict(self.corretor, privacidade_revisada=True, email='qa@example.invalid'), True))

    def test_dimensoes_png_jpeg_webp_e_reserva_de_layout(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            png = raiz / 'foto.png'
            png.write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR'
                            + (565).to_bytes(4, 'big') + (640).to_bytes(4, 'big'))
            jpeg = raiz / 'foto.jpg'
            jpeg.write_bytes(b'\xff\xd8\xff\xc0\x00\x07\x08\x02\x58\x03\x20')
            webp = raiz / 'foto.webp'
            webp.write_bytes(b'RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00'
                             + b'\x00\x00\x00\x00' + (799).to_bytes(3, 'little')
                             + (599).to_bytes(3, 'little'))
            self.assertEqual(b.dimensoes_imagem(png), (565, 640))
            self.assertEqual(b.dimensoes_imagem(jpeg), (800, 600))
            self.assertEqual(b.dimensoes_imagem(webp), (800, 600))

            pasta_fotos = raiz / 'imovel' / 'fotos-tratadas'
            pasta_fotos.mkdir(parents=True)
            shutil.copy2(png, pasta_fotos / '01-capa.png')
            ficha = dict(self.imoveis[0], _arquivo=pasta_fotos.parent / 'ficha.md')
            html = b.card(ficha, self.corretor)
            self.assertIn('width="565" height="640"', html)
            miniaturas = pasta_fotos / '_miniaturas'
            miniaturas.mkdir()
            (miniaturas / 'capa.webp').write_bytes(b'capa otimizada')
            html = b.card(ficha, self.corretor)
            self.assertIn('assets/imoveis/' + ficha['slug'] + '/capa.webp', html)

    def test_rascunhos_fora_do_build_e_listados_no_check(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            copiar_dados_teste(raiz / 'dados')
            ficha = raiz / 'dados' / 'imoveis' / 'novo-imovel' / 'ficha.md'
            ficha.parent.mkdir()
            shutil.copy2(b.DADOS / '_modelo' / 'ficha.md', ficha)
            shutil.copy2(b.ROOT / 'build_site.py', raiz / 'build_site.py')
            imoveis = b.ler_imoveis()
            self.assertNotIn('novo-imovel', [i['slug'] for i in imoveis])
            check = subprocess.run([sys.executable, str(raiz / 'build_site.py'), '--check'],
                                   capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertIn('novo-imovel/ficha.md → rascunho — falta revisar ficha', check.stdout)
            # A leitura do modo --check inclui o rascunho para explicar o bloqueio.
            orig_dados = b.DADOS
            try:
                b.DADOS = raiz / 'dados'
                lidos = b.ler_imoveis(incluir_rascunhos=True)
                self.assertNotIn('__modelo__', [i['slug'] for i in lidos])
                self.assertTrue(any('rascunho — falta revisar ficha' in p
                                    for p in b.pendencias(self.corretor, lidos)))
            finally:
                b.DADOS = orig_dados

    def test_previa_compila_sem_imoveis_publicaveis(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            shutil.copy2(b.ROOT / 'build_site.py', raiz / 'build_site.py')
            shutil.copytree(b.ASSETS, raiz / 'assets')
            (raiz / 'dados' / '_modelo').mkdir(parents=True)
            shutil.copy2(b.DADOS / '_modelo' / 'ficha.md', raiz / 'dados' / '_modelo' / 'ficha.md')
            shutil.copy2(b.DADOS / 'corretor.json', raiz / 'dados' / 'corretor.json')
            ficha = raiz / 'dados' / 'imoveis' / 'unico-rascunho' / 'ficha.md'
            ficha.parent.mkdir(parents=True)
            ficha.write_text(
                (raiz / 'dados' / '_modelo' / 'ficha.md').read_text(encoding='utf-8')
                .replace('slug: __PREENCHER__', 'slug: unico-rascunho'),
                encoding='utf-8')

            resultado = subprocess.run([sys.executable, str(raiz / 'build_site.py')],
                                       capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(resultado.returncode, 0, resultado.stderr)
            self.assertTrue((raiz / 'publico' / 'index.html').is_file())
            self.assertFalse((raiz / 'publico' / 'imovel' / 'unico-rascunho.html').exists())

    def test_formulario_exige_tres_gates(self):
        for publicar in (False, True):
            for revisada in (False, True, 'true'):
                for email in ('', b.PENDENTE, 'teste@example.invalid'):
                    corretor = dict(self.corretor, privacidade_revisada=revisada, email=email)
                    documento = b.formulario_lead(corretor, publicar)
                    ativo = publicar and revisada is True and email == 'teste@example.invalid'
                    self.assertEqual('<form ' in documento, ativo)
                    self.assertEqual('data-netlify=' in documento, ativo)
                    campos = re.findall(r'<(?:input|select|button)\b[^>]*>', documento)
                    self.assertTrue(campos)
                    self.assertTrue(all(('disabled' in campo) != ativo for campo in campos))
                    if ativo:
                        self.assertIn('name="form-name" value="quero-alugar"', documento)
                        self.assertIn('netlify-honeypot="bot-field"', documento)
                        self.assertIn('action="/obrigado.html"', documento)

    def test_faq_visivel_igual_jsonld(self):
        documentos = [b.pagina_home(self.corretor, self.imoveis), b.pagina_comprar(self.corretor, self.imoveis)] + [b.pagina_segmento(self.corretor, self.imoveis, segmento) for segmento in ('comercial', 'residencial')]
        for documento in documentos:
            grafo = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', documento, re.S)[1])['@graph']
            faq = next(no for no in grafo if no['@type'] == 'FAQPage')['mainEntity']
            visiveis = re.findall(r'<details class="duvida"><summary>(.*?)</summary><p>(.*?)</p></details>', documento, re.S)
            self.assertEqual([(unescape(p), unescape(r)) for p, r in visiveis], [(p['name'], p['acceptedAnswer']['text']) for p in faq])

    def test_privacidade_descreve_o_estado_real_do_formulario(self):
        for publicar in (False, True):
            c = dict(self.corretor, privacidade_revisada=True, email='qa@example.invalid')
            documento = b.pagina_privacidade(c, self.imoveis, publicar=publicar)
            self.assertEqual('Nesta prévia ele está desativado' in documento, not publicar)
            self.assertEqual('Rascunho — aguarda revisão jurídica' in documento, not publicar)

    def test_consentimento_alerta_privado_e_versao_registrada(self):
        c = dict(self.corretor, privacidade_revisada=True, email='qa@example.invalid')
        documento = b.formulario_lead(c, publicar=True)
        self.assertIn('name="privacidade-versao" value="2026-10-05-telegram-v1"', documento)
        self.assertIn('name="consentimento" required', documento)
        self.assertIn('alerta privado de atendimento no Telegram', documento)
        policy = b.pagina_privacidade(c, self.imoveis, publicar=True)
        self.assertIn('GitHub Actions', policy)
        self.assertIn('mensagens do Telegram', policy)
        self.assertIn('O alerta não contém o e-mail bruto, IP', policy)

    def test_passeio_vira_pagina_do_site_e_entra_no_sitemap(self):
        """passeios/<nome>/ (com index.html) é copiado para /<nome>/ e listado no sitemap; pasta sem index.html é ignorada."""
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            shutil.copy2(b.ROOT / 'build_site.py', raiz)
            copiar_dados_teste(raiz / 'dados')
            shutil.copytree(b.ASSETS, raiz / 'assets')
            (raiz / 'passeios' / 'casa-exemplo' / 'fotos').mkdir(parents=True)
            (raiz / 'passeios' / 'casa-exemplo' / 'index.html').write_text('<html>passeio</html>', encoding='utf-8')
            (raiz / 'passeios' / 'casa-exemplo' / 'fotos' / 'a.webp').write_bytes(b'x')
            (raiz / 'passeios' / 'sem-pagina').mkdir()
            (raiz / 'passeios' / 'sem-pagina' / 'nota.txt').write_text('rascunho', encoding='utf-8')

            def executar():
                return subprocess.run([sys.executable, str(raiz / 'build_site.py')], capture_output=True, text=True, encoding='utf-8')

            resultado = executar()
            self.assertEqual(resultado.returncode, 0, resultado.stderr)
            saida = raiz / 'publico'
            self.assertTrue((saida / 'casa-exemplo' / 'index.html').is_file())
            self.assertTrue((saida / 'casa-exemplo' / 'fotos' / 'a.webp').is_file())
            self.assertFalse((saida / 'sem-pagina').exists())
            locs = [l.text for l in ElementTree.parse(saida / 'sitemap.xml').getroot().iter('{http://www.sitemaps.org/schemas/sitemap/0.9}loc')]
            self.assertTrue(any(u.endswith('/casa-exemplo/') for u in locs), locs)
            # passeio com o nome de uma rota existente é recusado, nunca sobrescreve a página do site
            (raiz / 'passeios' / 'imovel').mkdir()
            (raiz / 'passeios' / 'imovel' / 'index.html').write_text('<html>colisão</html>', encoding='utf-8')
            colisao = executar()
            self.assertNotEqual(colisao.returncode, 0)
            self.assertIn('colide', colisao.stderr)

    def test_builds_isolados_gates_seo_e_sitemap(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            shutil.copy2(b.ROOT / 'build_site.py', raiz)
            copiar_dados_teste(raiz / 'dados')
            shutil.copytree(b.ASSETS, raiz / 'assets')
            rascunho = raiz / 'dados' / 'imoveis' / 'rascunho-interno' / 'ficha.md'
            rascunho.parent.mkdir()
            shutil.copy2(raiz / 'dados' / '_modelo' / 'ficha.md', rascunho)
            rascunho.write_text(rascunho.read_text(encoding='utf-8').replace(
                'slug: __PREENCHER__', 'slug: rascunho-interno'), encoding='utf-8')

            def executar(*args):
                return subprocess.run([sys.executable, str(raiz / 'build_site.py'), *args], capture_output=True, text=True, encoding='utf-8')

            def hashes():
                return {p.relative_to(raiz).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in (raiz / 'publico').rglob('*') if p.is_file()}

            resultado = executar()
            self.assertEqual(resultado.returncode, 0, resultado.stderr)
            saida = raiz / 'publico'
            for p in saida.rglob('*.html'):
                documento = p.read_text(encoding='utf-8')
                self.assertIn('noindex, nofollow', documento, str(p))
                self.assertIn('CRECI-BA 28.140', documento, str(p))
                for bloco in re.findall(r'<script type="application/ld\+json">(.*?)</script>', documento, re.S):
                    self.assertTrue(json.loads(bloco)['@graph'])
            self.assertEqual((saida / 'robots.txt').read_text(), 'User-agent: *\nDisallow: /\n')
            antes = hashes()
            recusado = executar('--publicar')
            self.assertEqual(recusado.returncode, 2)
            self.assertIn('RECUSADO', recusado.stderr)
            self.assertEqual(hashes(), antes)

            # Simulação de dados reais exclusivamente na cópia temporária.
            for p in (raiz / 'dados' / 'imoveis').glob('*/ficha.md'):
                p.write_text(p.read_text(encoding='utf-8').replace('demo: true', 'demo: false'), encoding='utf-8')
            recusado = executar('--publicar')
            self.assertEqual(recusado.returncode, 2)
            self.assertIn('B3/B5', recusado.stderr)
            self.assertEqual(hashes(), antes)
            corretor = dict(self.corretor, privacidade_revisada=True, email='teste@example.invalid',
                            creci_confirmado_por_igor=True, regime='autônomo', foto='assets/retrato.jpg')
            (raiz / 'dados' / 'corretor.json').write_text(json.dumps(corretor), encoding='utf-8')
            (raiz / 'assets' / 'retrato.jpg').write_bytes(b'retrato de teste')
            # A publicação só passa quando existe ao menos uma ficha real revisada.
            ficha_real = next((raiz / 'dados' / 'imoveis').glob('*/ficha.md'))
            ficha_real.write_text(ficha_real.read_text(encoding='utf-8').replace('demo: true', 'demo: false'), encoding='utf-8')
            resultado = executar('--publicar')
            self.assertEqual(resultado.returncode, 0, resultado.stderr)
            for p in saida.rglob('*.html'):
                documento = p.read_text(encoding='utf-8')
                self.assertIn('noindex, nofollow' if p.name in {'404.html', 'obrigado.html'} else 'content="index, follow"', documento, str(p))
                self.assertIn('<link rel="canonical"', documento)
                self.assertNotIn('fonts.googleapis.com', documento)
                # o prazo antigo saiu do site inteiro, e nenhuma página atribui o atendimento a máquina
                self.assertNotIn('dia útil', documento, str(p))
                self.assertIsNone(re.search(r'atendimento[^.<]{0,80}(?:intelig[êe]ncia artificial|\bIA\b|rob[ôo])',
                                            documento, re.I), str(p))
            # o formulário de aluguel não mora na capa (IS-43): mora nas listas de aluguel
            self.assertIn('data-netlify="true"', (saida / 'alugar' / 'morar' / 'index.html').read_text(encoding='utf-8'))
            self.assertIn('data-netlify="true"', (saida / 'alugar' / 'comercial' / 'index.html').read_text(encoding='utf-8'))
            home = (saida / 'index.html').read_text(encoding='utf-8')
            self.assertNotIn('data-netlify', home)
            self.assertIn('Atendimento imediato', home)
            # duas portas: cada seção é uma pasta com index.html
            for rota in b.ROTAS.values():
                self.assertTrue((saida / rota / 'index.html').is_file(), rota)
            # todo endereço que existia antes continua valendo: ou a página segue lá, ou o
            # netlify.toml redireciona o endereço antigo (com e sem ".html") para o novo
            regras = {r['from']: r for r in tomllib.loads(
                (b.ROOT / 'netlify.toml').read_text(encoding='utf-8'))['redirects']}
            for antiga in ('index.html', 'imoveis.html', 'comprar.html', 'alugar-residencial.html',
                           'alugar-sala-comercial.html', 'administracao.html', 'sobre.html', 'privacidade.html',
                           'obrigado.html', '404.html'):
                if antiga in b.REDIRECIONAMENTOS:
                    # página antiga no ar esconderia o redirecionamento (o Netlify serve o arquivo)
                    self.assertFalse((saida / antiga).exists(), antiga)
                    destino = '/' + b.REDIRECIONAMENTOS[antiga]
                    self.assertTrue((saida / b.REDIRECIONAMENTOS[antiga] / 'index.html').is_file(), destino)
                    formas = ['/' + antiga] + ([] if (saida / antiga[:-5]).is_dir() else ['/' + antiga[:-5]])
                    for forma in formas:
                        self.assertEqual((regras[forma]['to'], regras[forma]['status']), (destino, 301), forma)
                else:
                    self.assertTrue((saida / antiga).is_file(), antiga)
            # nenhum link interno, de página nenhuma, aponta para o que o build não gerou (as
            # páginas moram em pastas de profundidades diferentes: o caminho de volta à raiz conta)
            for p in saida.rglob('*.html'):
                documento = p.read_text(encoding='utf-8')
                for href in re.findall(r'\s(?:href|src)="([^"#]+)(?:#[^"]*)?"', documento):
                    if re.match(r'[a-z][a-z0-9+.-]*:', href) or href.startswith('//'):
                        continue
                    caminho = href.split('?', 1)[0]
                    alvo = (saida / caminho.lstrip('/')) if caminho.startswith('/') else (p.parent / caminho)
                    alvo = alvo / 'index.html' if caminho.endswith('/') else alvo
                    self.assertTrue(alvo.resolve().is_file(), f'{p.relative_to(saida).as_posix()} -> {href}')
            self.assertIn('<link rel="canonical" href="https://igorsantiagoimoveis.com.br/" />', home)
            self.assertIn('<meta property="og:image"', home)
            catalogo = (saida / 'imoveis.html').read_text(encoding='utf-8')
            self.assertIn('Imóveis para alugar em Feira de Santana', catalogo)
            self.assertNotIn('Vender meu imóvel', catalogo)
            self.assertFalse((saida / 'vender.html').exists())
            robots = (saida / 'robots.txt').read_text()
            for agente in ('*', 'GPTBot', 'OAI-SearchBot', 'ClaudeBot', 'PerplexityBot', 'Google-Extended'):
                self.assertIn(f'User-agent: {agente}\nAllow: /', robots)
            sitemap = ElementTree.parse(saida / 'sitemap.xml')
            ns = {'s': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
            base = corretor['site_url'].rstrip('/') + '/'
            urls = {n.text.removeprefix(base) for n in sitemap.findall('.//s:loc', ns)}
            # página de pasta entra no sitemap com o endereço da pasta ("comprar/"), nunca "index.html"
            paginas = {p.relative_to(saida).as_posix().removesuffix('index.html')
                       for p in saida.rglob('*.html') if p.name not in {'404.html', 'obrigado.html'}}
            self.assertEqual(urls, paginas)
            self.assertLessEqual({''} | set(b.ROTAS.values()), urls)
            self.assertFalse(any(u.endswith('index.html') for u in urls))
            self.assertFalse(set(b.REDIRECIONAMENTOS) & urls)
            # o llms.txt lista as mesmas páginas, com os endereços novos
            llms = (saida / 'llms.txt').read_text(encoding='utf-8')
            for rota in b.ROTAS.values():
                self.assertIn(f'- [{rota}]({base}{rota})', llms)
            self.assertIn(f'- [início]({base})', llms)
            for antiga in b.REDIRECIONAMENTOS:
                self.assertNotIn(antiga, llms)
            self.assertNotIn('imovel/rascunho-interno/index.html', paginas)
            self.assertEqual(len(sitemap.findall('.//s:lastmod', ns)), len(paginas))
            lastmods = {url.find('s:loc', ns).text: url.find('s:lastmod', ns).text
                        for url in sitemap.findall('.//s:url', ns)}
            for p in (saida / 'imovel').glob('*.html'):
                documento = p.read_text(encoding='utf-8')
                dados_jsonld = [json.loads(bloco) for bloco in re.findall(
                    r'<script type="application/ld\+json">(.*?)</script>', documento, re.S)]
                grafo = [obj for dados in dados_jsonld for obj in dados['@graph']]
                anuncio = next(obj for obj in grafo if obj.get('@type') == 'RealEstateListing')
                self.assertEqual(anuncio['offers']['@type'], 'Offer')
                self.assertEqual(anuncio['offers']['priceCurrency'], 'BRL')
                self.assertEqual(anuncio['offers']['itemOffered']['address']['addressLocality'], 'Feira de Santana')
                self.assertNotIn('streetAddress', json.dumps(anuncio, ensure_ascii=False))
                self.assertTrue(any(obj.get('@type') == 'BreadcrumbList' for obj in grafo))
            repetido = executar()
            self.assertEqual(repetido.returncode, 0, repetido.stderr)
            sitemap_repetido = ElementTree.parse(saida / 'sitemap.xml')
            lastmods_repetidos = {url.find('s:loc', ns).text: url.find('s:lastmod', ns).text
                                  for url in sitemap_repetido.findall('.//s:url', ns)}
            self.assertEqual(lastmods_repetidos, lastmods)

    def test_jsonld_agent_area_sameas_listing_sem_area_referencial(self):
        imovel = dict(self.imoveis[0], slug='santana-flex', titulo='Apartamento no Santana Flex',
                      bairro='Capuchinhos', cidade='Feira de Santana', area=None,
                      area_referencia='48,98 m² de planta padrão', quartos=1, vagas=1,
                      _arquivo=Path('ficha.md'))
        dados = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>',
                                    b.jsonld(self.corretor, [imovel], 'imovel/santana-flex.html', []), re.S).group(1))
        agente = next(item for item in dados['@graph'] if item['@type'] == 'RealEstateAgent')
        self.assertEqual(agente['areaServed'], self.corretor['atuacao'])
        self.assertIn('https://www.instagram.com/igorsantiagoimoveis/', agente['sameAs'])
        anuncio = next(item for item in dados['@graph'] if item['@type'] == 'RealEstateListing')
        self.assertNotIn('floorSize', anuncio['mainEntity'])
        self.assertNotIn('streetAddress', json.dumps(dados, ensure_ascii=False))
        self.assertIn('logo', agente)
        self.assertIn('image', agente)

    def test_titulo_ficha_usa_predio_bairro_cidade_e_preco(self):
        imovel = dict(self.imoveis[0], tipo='Apartamento',
                      titulo='Apartamento mobiliado de 1 quarto no Santana Flex, Capuchinhos',
                      bairro='Capuchinhos', cidade='Feira de Santana', preco=3100,
                      slug='santana-flex', _arquivo=Path('ficha.md'))
        html = b.pagina_imovel(self.corretor, imovel, [imovel])
        self.assertIn('<title>Aluguel Apartamento Santana Flex – Capuchinhos, Feira de Santana | R$ 3.100</title>', html)

    def test_fontes_locais_e_preload_da_capa(self):
        css = (b.ASSETS / 'styles.css').read_text(encoding='utf-8')
        self.assertIn('url("fonts/manrope-latin.woff2")', css)
        self.assertIn('url("fonts/archivo-latin.woff2")', css)
        # a pele das duas portas também só carrega fonte local: todo url() do arquivo aponta
        # para assets/fonts/ e o arquivo existe (a licença da fonte vai junto)
        pele = (b.ASSETS / 'duas-portas.css').read_text(encoding='utf-8')
        enderecos = re.findall(r'url\(\s*["\']?([^"\')]+)', pele)
        self.assertIn('fonts/fraunces-latin.woff2', enderecos)
        for endereco in enderecos:
            self.assertTrue(endereco.startswith('fonts/'), endereco)
            self.assertTrue((b.ASSETS / endereco).is_file(), endereco)
        self.assertNotIn('@import', pele)
        self.assertTrue((b.ASSETS / 'fonts' / 'OFL-fraunces.txt').is_file())
        with tempfile.TemporaryDirectory() as pasta:
            ficha = Path(pasta) / 'apartamento' / 'ficha.md'
            fotos = ficha.parent / 'fotos-tratadas'
            fotos.mkdir(parents=True)
            (fotos / '01-capa.webp').write_bytes(b'capa')
            imovel = dict(self.imoveis[0], slug='santana-flex', _arquivo=ficha)
            documento = b.pagina('Teste', 'Descrição', '', self.corretor, [imovel],
                                 ativo='imoveis.html', imovel=imovel,
                                 no_pagina='imovel/santana-flex.html')
            self.assertIn('rel="preload" as="image"', documento)
            self.assertIn('assets/fonts/manrope-latin.woff2', documento)
            self.assertIn('assets/fonts/archivo-latin.woff2', documento)
            self.assertIn('assets/fonts/fraunces-latin.woff2', documento)
            self.assertIn('assets/duas-portas.css', documento)

    def test_gate_adicional_de_lancamento(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            shutil.copy2(b.ROOT / 'build_site.py', raiz)
            copiar_dados_teste(raiz / 'dados')
            shutil.copytree(b.ASSETS, raiz / 'assets')
            for caminho in (raiz / 'dados' / 'imoveis').glob('*/ficha.md'):
                caminho.write_text(caminho.read_text(encoding='utf-8').replace('demo: true', 'demo: false'), encoding='utf-8')
            corretor = json.loads((raiz / 'dados' / 'corretor.json').read_text(encoding='utf-8'))
            corretor.update(privacidade_revisada=True, email='teste@example.invalid',
                            creci_confirmado_por_igor=False, regime=b.PENDENTE,
                            foto=b.PENDENTE)
            (raiz / 'dados' / 'corretor.json').write_text(json.dumps(corretor), encoding='utf-8')
            resultado = subprocess.run([sys.executable, str(raiz / 'build_site.py'), '--publicar'],
                                       capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(resultado.returncode, 2)
            self.assertIn('preparação do lançamento incompleta', resultado.stderr)
            self.assertIn('CRECI ainda não confirmado', resultado.stderr)
            self.assertIn('regime profissional pendente', resultado.stderr)
            self.assertIn('retrato válido ausente', resultado.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
