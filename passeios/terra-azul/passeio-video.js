/* Passeio tocado: cada ambiente é um vídeo curto que o próprio aparelho toca (liso), um atrás do outro.
   Toque na imagem pausa e continua; os botões levam ao ambiente anterior e ao próximo e voltam 5 segundos; o índice salta.
   Dois <video> se revezam: enquanto um toca, o outro já carrega o ambiente seguinte, e a troca não pisca.
   Parado, aparece "Ver fotos deste ambiente": as fotos reais ligadas ao ambiente em capitulos.json (abre com window.abrirFotos, de pagina.js).
   O passeio fica abaixo da capa: só carrega o primeiro vídeo quando a tela chega perto e só toca enquanto está à vista.
   As versões comandadas pela rolagem foram reprovadas por Igor no iPhone em 09/12/2026. */
(() => {
  const P = document.querySelector('.passeio');
  const palco = P.querySelector('.palco');
  const vids = [...P.querySelectorAll('video')], capa = P.querySelector('.capa-video');
  const legenda = { andar: P.querySelector('.andar'), nome: P.querySelector('.ambiente'), n: P.querySelector('.conta b') };
  const bTocar = P.querySelector('.tocar'), bAnt = P.querySelector('.ant'), bProx = P.querySelector('.prox'), bVolta = P.querySelector('.volta'), bTela = P.querySelector('.tela-toque'), bFotos = P.querySelector('.ver-fotos');
  const folha = document.querySelector('.folha');
  const reduz = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const caps = [...P.querySelectorAll('.tiras i')].map(d => ({ id: d.dataset.id, nome: d.dataset.nome, andar: d.dataset.andar, fotos: d.dataset.fotos ? d.dataset.fotos.split(',') : [], tira: d.firstElementChild }));
  const arq = i => `video/${caps[i].id}.mp4`;

  let atual = 0, frente = 0, quer = false, fora = false, vez = 0, marcado = false, iniciou = false, avisou = false;
  const avisar = nome => document.dispatchEvent(new CustomEvent('passeio:' + nome));   /* pagina.js mede início e fim do passeio */
  vids.forEach(v => { v.muted = true; v.dataset.i = ''; });

  const mostrar = i => {
    const c = caps[i];
    legenda.andar.textContent = c.andar; legenda.nome.textContent = c.nome;
    legenda.n.textContent = String(i + 1).padStart(2, '0');
    document.querySelectorAll('[data-ir]').forEach(a => +a.dataset.ir === i ? a.setAttribute('aria-current', 'true') : a.removeAttribute('aria-current'));
    bAnt.hidden = i === 0;
    bFotos.hidden = !c.fotos.length;
    bProx.textContent = caps[i + 1] ? 'Próximo: ' + caps[i + 1].nome : 'Ver os ambientes';
    caps.forEach((x, k) => { x.tira.style.transform = `scaleX(${k < i ? 1 : 0})`; });
  };
  const por = (v, i) => { if (v.dataset.i !== String(i)) { v.dataset.i = String(i); v.preload = 'auto'; v.src = arq(i); v.load(); } };
  const esperar = texto => { bTocar.textContent = texto; palco.classList.add('espera'); };

  /* toca o que está na frente; se o aparelho recusar (economia de bateria), pede um toque */
  const tocar = () => {
    quer = true; palco.classList.remove('espera', 'acabou');
    const v = vids[frente], minha = vez;
    const p = v.play();
    if (p) p.catch(e => { if (minha === vez && e.name !== 'AbortError') { quer = false; esperar(v.currentTime > .2 ? 'Continuar' : 'Começar o passeio'); } });
    pedir();
  };
  const pausar = texto => { quer = false; vids[frente].pause(); esperar(texto); };

  /* vai para o ambiente i. Se o outro <video> já está com ele carregado, a troca é direta. */
  const ir = (i, tocarJa = true) => {
    iniciou = true; vez++; atual = i; mostrar(i);
    const velho = vids[frente];
    let novo = vids.find(v => v.dataset.i === String(i)) || vids[1 - frente];
    const direto = novo !== velho && novo.dataset.i === String(i) && novo.readyState >= 2;
    if (!direto) { capa.src = `video/${caps[i].id}.webp`; palco.classList.remove('vivo'); }
    por(novo, i);
    try { novo.currentTime = 0; } catch (e) { /* ainda sem dados: começa do zero de qualquer forma */ }
    frente = vids.indexOf(novo);
    if (novo !== velho) velho.pause();
    const minha = vez;
    const trocou = () => {
      if (minha !== vez) return;
      novo.classList.add('frente'); if (novo !== velho) velho.classList.remove('frente');
      palco.classList.add('vivo');
      if (caps[i + 1]) por(vids[1 - frente], i + 1);      // o seguinte já vai carregando atrás
    };
    novo.addEventListener('playing', trocou, { once: true });
    novo.addEventListener('timeupdate', trocou, { once: true });
    if (tocarJa) tocar(); else { quer = false; esperar('Começar o passeio'); }
  };

  vids.forEach(v => {
    v.addEventListener('ended', () => {
      if (v !== vids[frente]) return;
      caps[atual].tira.style.transform = 'scaleX(1)';
      if (caps[atual + 1]) ir(atual + 1);
      else { quer = false; palco.classList.add('acabou'); esperar('Ver de novo'); avisar('fim'); }
    });
    v.addEventListener('playing', () => { if (!avisou) { avisou = true; avisar('inicio'); } });
    v.addEventListener('waiting', () => v === vids[frente] && palco.classList.add('carrega'));
    ['playing', 'pause', 'canplay'].forEach(n => v.addEventListener(n, () => v === vids[frente] && palco.classList.remove('carrega')));
    v.addEventListener('error', () => { if (v === vids[frente] && v.dataset.i !== '') { v.dataset.i = ''; quer = false; esperar('Tentar de novo'); } });
  });

  /* tira de avanço do ambiente atual */
  const quadro = () => {
    marcado = false;
    const v = vids[frente];
    if (v.duration) caps[atual].tira.style.transform = `scaleX(${Math.min(1, v.currentTime / v.duration).toFixed(4)})`;
    if (quer && !fora) pedir();
  };
  const pedir = () => { if (!marcado) { marcado = true; requestAnimationFrame(quadro); } };

  bTocar.addEventListener('click', () => {
    if (palco.classList.contains('acabou')) return ir(0);
    if (vids[frente].dataset.i === '') return ir(atual);
    const b = vids[1 - frente];
    b.play().then(() => b !== vids[frente] && b.pause(), () => {});   // libera o segundo vídeo no mesmo toque
    tocar();
  });
  bTela.addEventListener('click', () => {
    if (palco.classList.contains('espera')) bTocar.click(); else pausar('Continuar');
  });
  bAnt.addEventListener('click', () => ir(Math.max(0, atual - 1)));
  bVolta.addEventListener('click', () => {            // rever os últimos segundos do ambiente
    const v = vids[frente];
    if (v.dataset.i === '' || !v.duration) return;
    v.currentTime = Math.max(0, (v.ended ? v.duration : v.currentTime) - 5);
    tocar();
  });
  bProx.addEventListener('click', () => caps[atual + 1] ? ir(atual + 1)
    : document.getElementById('casa').scrollIntoView({ behavior: reduz ? 'auto' : 'smooth' }));
  bFotos.addEventListener('click', () => window.abrirFotos(caps[atual].fotos, 0, caps[atual].nome));

  /* fora da tela (rolou para o fim da página, trocou de aba): pausa e retoma sozinho na volta */
  const sumiu = s => {
    if (s === fora) return;
    fora = s;
    if (s) vids[frente].pause(); else if (quer) tocar();
  };
  new IntersectionObserver(([e]) => sumiu(e.intersectionRatio < .35 || document.hidden), { threshold: [0, .35, .6] }).observe(palco);
  document.addEventListener('visibilitychange', () => { if (document.hidden) sumiu(true); else if (palco.getBoundingClientRect().bottom > innerHeight * .35) sumiu(false); });

  /* índice dos ambientes */
  document.querySelector('.abre-indice').addEventListener('click', () => folha.showModal());
  folha.querySelector('.fecha').addEventListener('click', () => folha.close());
  folha.addEventListener('click', ev => { if (ev.target === folha) folha.close(); });
  document.querySelectorAll('[data-ir]').forEach(a => a.addEventListener('click', ev => {
    ev.preventDefault();
    if (folha.open) folha.close();
    scrollTo(0, P.offsetTop);
    ir(+a.dataset.ir);
  }));

  /* O primeiro vídeo só começa a baixar quando o passeio está a menos de meia tela de aparecer; toca sozinho ao ficar à vista.
     Como o passeio vem logo abaixo da capa, isso vale desde a abertura: por isso espera a capa (foto e fontes) terminar de carregar,
     para o vídeo não disputar a rede com ela (no Chrome em 4G lento a foto da capa chegava 1 s mais tarde). */
  mostrar(0);
  const armar = () => new IntersectionObserver((es, o) => {
    if (!es.some(e => e.isIntersecting)) return;
    o.disconnect();
    if (iniciou) return;
    ir(0, !reduz && !fora);
    if (!reduz) quer = true;          // fora da tela: fica armado e o observador acima dá a partida
  }, { rootMargin: '50% 0px' }).observe(palco);
  if (document.readyState === 'complete') armar(); else addEventListener('load', armar, { once: true });
})();
