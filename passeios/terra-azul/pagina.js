/* Página da casa: fotos em tela cheia (galeria e "Ver fotos deste ambiente"), grade da galeria, mapa, barra fixa de WhatsApp,
   menu de atalhos e a medição de anúncio (Pixel da Meta, só depois do aceite e só quando cenas.json traz pixel.id).
   O passeio em si fica em passeio-video.js, que chama window.abrirFotos. */
(() => {
  const D = JSON.parse(document.getElementById('dados').textContent);
  const reduz = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const el = (tag, cls, texto) => { const x = document.createElement(tag); if (cls) x.className = cls; if (texto) x.textContent = texto; return x; };

  /* ----- fotos em tela cheia: desliza para o lado ----- */
  const dlg = document.querySelector('.fotos'), faixa = dlg.querySelector('.fotos-faixa');
  const titulo = dlg.querySelector('.fotos-titulo'), conta = dlg.querySelector('.fotos-conta');
  let total = 0, tituloFixo = '';
  const foto = (src, alt, cls) => { const i = el('img', cls); i.src = src; i.alt = alt; i.decoding = 'async'; return i; };
  const slide = id => {
    const f = D.fotos[id], fig = el('figure', 'slide'), q = el('div', 'quadro'), cap = el('figcaption'), nome = el('span', '', f.leg);
    fig.dataset.leg = f.leg;
    q.append(foto(f.src, f.leg + (f.real ? ' com móveis simulados por IA' : f.selo ? ' (' + f.selo.toLowerCase() + ')' : ''), 'ia'));
    cap.append(nome);
    if (f.selo) nome.append(el('small', '', f.selo));   // imagem 3D do projeto de interiores: selo sempre à vista
    if (f.planta) { fig.classList.add('planta'); nome.append(el('small', '', 'Arraste para ver a planta inteira')); }
    if (f.real) {                       // simulada por IA: selo sempre à vista e a foto real a um toque
      fig.dataset.estado = 'ia';
      const aviso = el('small', '', D.selo), b = el('button', 'alternar', 'Ver como está hoje');
      b.type = 'button';
      nome.append(aviso);
      q.append(foto(f.real, f.leg + ' como está hoje, sem móveis', 'real'));
      b.addEventListener('click', () => {
        const ia = fig.dataset.estado === 'ia';
        fig.dataset.estado = ia ? 'real' : 'ia';
        aviso.textContent = ia ? 'Como está hoje, sem móveis' : D.selo;
        b.textContent = ia ? 'Ver com móveis simulados' : 'Ver como está hoje';
      });
      cap.append(b);
    }
    fig.append(q, cap);
    return fig;
  };
  const qual = () => Math.max(0, Math.min(total - 1, Math.round(faixa.scrollLeft / (faixa.clientWidth || 1))));
  const marcar = () => {
    const i = qual();
    conta.textContent = `${i + 1} / ${total}`;
    titulo.textContent = tituloFixo || faixa.children[i].dataset.leg;
  };
  window.abrirFotos = (ids, i = 0, nome = '') => {
    faixa.replaceChildren(...ids.map(slide));
    total = ids.length; tituloFixo = nome;
    dlg.classList.toggle('uma', total < 2);
    dlg.showModal();
    faixa.scrollLeft = i * faixa.clientWidth;
    marcar();
  };
  faixa.addEventListener('scroll', marcar, { passive: true });
  dlg.querySelector('.fecha').addEventListener('click', () => dlg.close());
  dlg.addEventListener('close', () => faixa.replaceChildren());
  dlg.querySelectorAll('.seta').forEach(b => b.addEventListener('click', () =>
    faixa.scrollBy({ left: (b.classList.contains('prox') ? 1 : -1) * faixa.clientWidth, behavior: reduz ? 'auto' : 'smooth' })));
  dlg.addEventListener('keydown', ev => {
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') faixa.scrollBy({ left: (ev.key === 'ArrowRight' ? 1 : -1) * faixa.clientWidth, behavior: reduz ? 'auto' : 'smooth' });
  });

  /* ----- galeria ----- */
  document.querySelectorAll('.grade').forEach(grade => {      // fotos da casa e imagens 3D do projeto de interiores
    const todas = grade.parentElement.querySelector('.ver-todas'), lista = D[grade.dataset.lista];
    grade.addEventListener('click', ev => { const b = ev.target.closest('[data-foto]'); if (b) window.abrirFotos(lista, +b.dataset.foto); });
    todas.addEventListener('click', () => { grade.classList.remove('recolhida'); todas.hidden = true; });
  });
  document.querySelectorAll('[data-planta]').forEach(b => b.addEventListener('click', () => window.abrirFotos(D.plantas, +b.dataset.planta)));

  /* ----- vídeo do lazer do condomínio: toca quando aparece, para quando sai da tela; o toque pausa ----- */
  const lz = document.querySelector('.lazer');
  if (lz) {
    const v = lz.querySelector('video'), leg = lz.querySelector('.lazer-legenda'), M = D.lazer;
    let quer = !reduz;                    // quem pausou com o dedo continua pausado ao voltar
    const tocar = () => { const p = v.play(); if (p) p.catch(() => {}); };
    v.addEventListener('playing', () => lz.classList.remove('espera'));
    v.addEventListener('pause', () => lz.classList.add('espera'));
    v.addEventListener('timeupdate', () => {
      let t = M[0][1];
      for (const [s, nome] of M) if (v.currentTime >= s) t = nome;
      if (leg.textContent !== t) leg.textContent = t;
    });
    lz.querySelector('.lazer-toque').addEventListener('click', () => { quer = v.paused; quer ? tocar() : v.pause(); });
    new IntersectionObserver(([e]) => { e.isIntersecting && quer && !document.hidden ? tocar() : v.pause(); }, { threshold: .6 }).observe(lz);
    document.addEventListener('visibilitychange', () => { if (document.hidden) v.pause(); });
  }

  /* ----- mapa: a portaria (nunca a casa) e os lugares do entorno, por grupo. O Leaflet (site/mapa/) só é baixado quando a seção chega perto.
     As fichas filtram o mapa e a lista; tocar num nome da lista acende o ponto no mapa. No celular um dedo rola a página e dois movem o mapa. ----- */
  const cx = document.querySelector('.mapa');
  if (cx && D.mapa) {
    const M = D.mapa, bloco = cx.closest('.local'), info = bloco.querySelector('.mapa-info');
    const fichas = bloco.querySelectorAll('.mapa-botoes button'), secoes = bloco.querySelectorAll('.mapa-lista section'), linhas = bloco.querySelectorAll('.mapa-lista button');
    const aqui = [M.portaria.lat, M.portaria.lon], marcas = {};
    /* escreve um texto fechando o vão da vírgula decimal (classe .vg, como no HTML montado) */
    const numero = (alvo, t) => { alvo.textContent = ''; t.split(/,(?=\d)/).forEach((s, i) => { if (i) alvo.append(el('span', 'vg', ',')); alvo.append(s); }); };
    let mapa = null, ativo = null, grupo = '0';     /* abre no primeiro grupo; "Tudo" é a última ficha */
    const folga = { paddingTopLeft: [46, 46], paddingBottomRight: [46, 62] };   /* o pino da portaria tem 70 px e o crédito do mapa fica embaixo */
    const filtrar = g => {
      grupo = g;
      fichas.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.g === g)));
      secoes.forEach(s => { s.hidden = g !== 'tudo' && s.dataset.g !== g; });
      if (!mapa) return;
      const visiveis = [aqui];
      M.grupos.forEach((gr, i) => gr.pontos.forEach((p, j) => {
        const mk = marcas[`${i}-${j}`];
        if (g === 'tudo' || +g === i) { mk.addTo(mapa); visiveis.push([p.lat, p.lon]); } else mk.remove();
      }));
      mapa.fitBounds(visiveis, { ...folga, maxZoom: 15.5, animate: !reduz });
    };
    const escolher = (chave, daLista) => {
      const [i, j] = chave.split('-'), p = chave === 'portaria' ? null : M.grupos[i].pontos[j];
      linhas.forEach(b => b.classList.toggle('ativo', b.dataset.p === chave));
      info.firstElementChild.textContent = p ? p.nome : M.portaria.nome;
      numero(info.lastElementChild, p ? p.dist : M.portaria.linha);
      if (!mapa) return;
      if (ativo) { ativo.setZIndexOffset(ativo === marcas.portaria ? -1000 : 0); const e0 = ativo.getElement(); if (e0) e0.classList.remove('ativo'); }
      ativo = marcas[chave]; ativo.setZIndexOffset(900);
      const e1 = ativo.getElement(); if (e1) e1.classList.add('ativo');
      if (!daLista) return;
      /* enquadra a portaria e o lugar tocado juntos: a portaria nunca fica cortada na borda */
      mapa.fitBounds([aqui, ativo.getLatLng()], { ...folga, maxZoom: 16, animate: !reduz });
      const r = cx.getBoundingClientRect();
      if (r.top < 0 || r.bottom > innerHeight) cx.scrollIntoView({ behavior: reduz ? 'auto' : 'smooth', block: 'center' });
    };
    fichas.forEach(b => b.addEventListener('click', () => { filtrar(b.dataset.g); b.scrollIntoView({ behavior: reduz ? 'auto' : 'smooth', block: 'nearest', inline: 'center' }); }));
    linhas.forEach(b => b.addEventListener('click', () => escolher(b.dataset.p, true)));
    const iniciar = () => {
      const L = window.L, dedo = matchMedia('(pointer: coarse)').matches;
      const todos = [aqui, ...M.grupos.flatMap(g => g.pontos.map(p => [p.lat, p.lon]))];
      mapa = L.map(cx, { center: aqui, zoom: 15, fadeAnimation: false, scrollWheelZoom: false, dragging: !dedo, minZoom: 12, maxZoom: 18, zoomSnap: .25,
        maxBounds: L.latLngBounds(todos).pad(.6), maxBoundsViscosity: 1 });
      mapa.attributionControl.setPrefix(false);
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>' }).addTo(mapa);
      const marcar = (chave, pos, cls, lado, nome, linha, miolo) => {
        const mk = marcas[chave] = L.marker(pos, { icon: L.divIcon({ className: cls, html: miolo, iconSize: [lado, lado] }), title: nome, keyboard: true,
          zIndexOffset: cls === 'pino' ? -1000 : 0 });
        mk.on('add', () => { const e = mk.getElement(); e.setAttribute('aria-label', `${nome}: ${linha}`); e.classList.toggle('ativo', ativo === mk); }); /* o Leaflet refaz as classes a cada entrada */
        mk.on('click', () => escolher(chave, false));
        return mk;
      };
      M.grupos.forEach((g, i) => g.pontos.forEach((p, j) => marcar(`${i}-${j}`, [p.lat, p.lon], 'ponto', 40, p.nome, p.dist, '<i></i>')));
      marcar('portaria', aqui, 'pino', 70, M.portaria.nome, M.portaria.linha, `<i style="background-image:url(${M.portaria.foto})"></i>`).addTo(mapa);
      mapa.on('zoomend', () => cx.classList.toggle('longe', mapa.getZoom() < 14.5));
      filtrar(grupo);
      cx.previousElementSibling.hidden = true;
    };
    const baixar = () => {
      const css = el('link'); css.rel = 'stylesheet'; css.href = 'mapa/leaflet.css';
      const js = el('script'); js.src = 'mapa/leaflet.js'; js.onload = iniciar;
      document.head.append(css, js);
    };
    new IntersectionObserver((es, o) => { if (es.some(e => e.isIntersecting)) { o.disconnect(); baixar(); } }, { rootMargin: '900px 0px' }).observe(cx);
  }

  /* ----- barra fixa de WhatsApp e menu de atalhos: só entre a capa e o fecho, e nunca por cima do passeio ----- */
  const acao = document.querySelector('.acao'), atalhos = document.querySelector('.atalhos'), tapam = new Set();
  acao.classList.add('some'); acao.hidden = false;
  const io = new IntersectionObserver(es => {
    es.forEach(e => e.isIntersecting ? tapam.add(e.target) : tapam.delete(e.target));
    acao.classList.toggle('some', tapam.size > 0);
    atalhos.classList.toggle('some', tapam.size > 0);
  }, { threshold: .08 });
  document.querySelectorAll('.capa, .palco, .fim, .rodape').forEach(s => io.observe(s));

  /* ----- medição de anúncio: Pixel da Meta. Nada é baixado sem o número do pixel (D.pixel) e sem o "Aceitar" do visitante.
     Gatilhos: abriu a página (PageView e ViewContent), começou o passeio, viu o passeio até o fim e tocou num botão de WhatsApp
     (Contact, com o botão de origem). O que acontece antes do aceite fica na fila e sai quando a pessoa aceita. ----- */
  if (D.pixel) {
    const aviso = document.querySelector('.aviso-pixel'), fila = [];
    let ligado = false, escolha = null;
    try { escolha = localStorage.getItem('pixel'); } catch (e) { /* navegação privada: pergunta de novo */ }
    const enviar = ([nome, dados, proprio]) => window.fbq(proprio ? 'trackCustom' : 'track', nome, dados);
    const medir = (nome, dados, proprio) => { const ev = [nome, { content_name: D.casa, ...dados }, proprio]; if (ligado) enviar(ev); else if (escolha !== 'nao') fila.push(ev); };
    const ligar = () => {
      if (ligado) return;
      const f = window.fbq = function () { f.callMethod ? f.callMethod.apply(f, arguments) : f.queue.push(arguments); };
      window._fbq = f; f.push = f; f.loaded = true; f.version = '2.0'; f.queue = [];
      const s = el('script'); s.async = true; s.src = 'https://connect.facebook.net/en_US/fbevents.js'; document.head.append(s);
      window.fbq('init', D.pixel);
      window.fbq('track', 'PageView');
      ligado = true;
      fila.splice(0).forEach(enviar);
    };
    const decidir = sim => {
      escolha = sim ? 'sim' : 'nao';
      try { localStorage.setItem('pixel', escolha); } catch (e) { /* sem armazenamento: vale só nesta visita */ }
      aviso.hidden = true;
      if (sim) ligar(); else fila.length = 0;
    };
    medir('ViewContent', { content_type: 'home_listing' });
    document.addEventListener('click', ev => { const a = ev.target.closest('a[data-origem]'); if (a) medir('Contact', { origem: a.dataset.origem }); });
    document.addEventListener('passeio:inicio', () => medir('PasseioInicio', {}, true));
    document.addEventListener('passeio:fim', () => medir('PasseioFim', {}, true));
    aviso.querySelectorAll('[data-pixel]').forEach(b => b.addEventListener('click', () => decidir(b.dataset.pixel === 'sim')));
    if (escolha === 'sim') ligar(); else if (escolha !== 'nao') aviso.hidden = false;
    /* Rever a escolha (LGPD: revogar tão fácil quanto aceitar): esquece o aceite/recusa, apaga os cookies da Meta e recarrega;
       a página volta a perguntar e nada da Meta carrega até um novo "Aceitar". */
    const rever = document.querySelector('.rever-pixel');
    if (rever) rever.addEventListener('click', () => {
      try { localStorage.removeItem('pixel'); } catch (e) { /* sem armazenamento: nada a esquecer */ }
      const partes = location.hostname.split('.'), dominios = [''];
      for (let i = 0; i < partes.length - 1; i++) dominios.push('.' + partes.slice(i).join('.'));
      ['_fbp', '_fbc'].forEach(n => dominios.forEach(d => { document.cookie = n + '=; Max-Age=0; path=/' + (d ? '; domain=' + d : ''); }));
      location.reload();
    });
  }
})();
