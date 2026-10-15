/* Device runtime shared by the POS terminal and the kiosk: scales the drawn scene to the
   window, powers the screen on and off, flips the POS to its customer display, animates the
   card reader, the receipt printer and the cash drawer, and makes the small sounds. All of it
   is a simulation on the page; nothing talks to a real reader or printer.

   Pages use it through window.device:
     device.focus(on)                 screen only / whole device
     device.cardPay({method, fail})   -> Promise (resolves on approval, rejects on decline)
     device.print(html, opts)         prints a receipt (POS) or a ticket (kiosk); resolves when out
     device.openDrawer()              cash drawer
     device.customer.order(ticket) / .paying(amount, method) / .done(info) / .idle()   (POS only)
     device.beep(kind)                'tap' | 'ok' | 'error' | 'print' | 'drawer'
*/
(function () {
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var body = document.body;
  var scene = $('.scene'), stage = $('.dev-stage');
  var kind = body.dataset.device || 'pos';
  var SCENE = {w: 1560, h: 960};
  // where the screen sits inside the scene, for focus mode
  var SCREEN = kind === 'kiosk' ? {x: 582, y: 54, w: 396, h: 704} : {x: 334, y: 122, w: 1050, h: 656};
  var store = function (k, v) { try { if (v === undefined) return sessionStorage.getItem(k); sessionStorage.setItem(k, v); } catch (e) { return null; } };
  var pref = function (k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } };

  // ── layout ────────────────────────────────────────────────────────────
  var small = function () { return window.innerWidth <= 820; };
  function layout() {
    if (!scene) return;
    var vw = window.innerWidth, vh = window.innerHeight, focus = body.classList.contains('focus');
    var s, tx, ty;
    if (focus) {
      s = Math.min(vw / SCREEN.w, vh / SCREEN.h);
      tx = (vw - SCREEN.w * s) / 2 - SCREEN.x * s; ty = (vh - SCREEN.h * s) / 2 - SCREEN.y * s;
    } else {
      s = Math.min(vw / SCENE.w, (vh - 10) / SCENE.h);
      tx = (vw - SCENE.w * s) / 2; ty = (vh - SCENE.h * s) / 2;
    }
    scene.style.transform = 'translate(' + tx + 'px,' + ty + 'px) scale(' + s + ')';
  }
  function setFocus(on, remember) {
    body.classList.toggle('focus', !!on);
    var b = $('#dev-focus'); if (b) { b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = on ? '기기 보기' : '화면만 보기'; }
    if (remember !== false) store('dev-focus-' + kind, on ? '1' : '0');
    layout();
  }
  window.addEventListener('resize', layout);
  var wantFocus = store('dev-focus-' + kind);
  setFocus(small() || wantFocus === '1', false);

  // ── sounds (generated, off until the user turns them on) ────────────────
  var ctx = null, soundOn = pref('dev-sound') === '1';
  function tone(freq, ms, type, gain, when) {
    if (!ctx) return;
    var o = ctx.createOscillator(), g = ctx.createGain();
    o.type = type || 'square'; o.frequency.value = freq;
    g.gain.setValueAtTime(gain || .08, ctx.currentTime + (when || 0));
    g.gain.exponentialRampToValueAtTime(.0001, ctx.currentTime + (when || 0) + ms / 1000);
    o.connect(g); g.connect(ctx.destination); o.start(ctx.currentTime + (when || 0)); o.stop(ctx.currentTime + (when || 0) + ms / 1000 + .02);
  }
  function noise(ms, gain) {
    if (!ctx) return;
    var buf = ctx.createBuffer(1, ctx.sampleRate * ms / 1000, ctx.sampleRate), d = buf.getChannelData(0);
    for (var i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / d.length);
    var src = ctx.createBufferSource(), g = ctx.createGain(), f = ctx.createBiquadFilter();
    f.type = 'bandpass'; f.frequency.value = 2400; g.gain.value = gain || .05;
    src.buffer = buf; src.connect(f); f.connect(g); g.connect(ctx.destination); src.start();
  }
  function beep(k) {
    if (!soundOn) return;
    if (!ctx) { try { ctx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { return; } }
    if (ctx.state === 'suspended') ctx.resume();
    if (k === 'tap') tone(1400, 35, 'square', .05);
    else if (k === 'ok') { tone(1046, 90, 'sine', .09); tone(1568, 160, 'sine', .09, .1); }
    else if (k === 'error') { tone(220, 220, 'sawtooth', .07); tone(180, 260, 'sawtooth', .07, .22); }
    else if (k === 'print') { for (var i = 0; i < 14; i++) noise(60, .035 + (i % 3) * .01), tone(90 + (i % 2) * 20, 50, 'square', .015, i * .1); }
    else if (k === 'drawer') { tone(140, 120, 'triangle', .12); noise(120, .06); }
  }
  function setSound(on) {
    soundOn = !!on; pref('dev-sound', on ? '1' : '0');
    var b = $('#dev-sound'); if (b) { b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.textContent = on ? '소리 켜짐' : '소리 끄기'; }
    if (on) beep('tap');
  }

  // ── power / boot ───────────────────────────────────────────────────────
  var off = $('.dev-off'), boot = $('.dev-boot'), ledPower = $('.led-power');
  function powerOn() {
    if (!off) return;
    off.hidden = true;
    if (store('dev-booted-' + kind) === '1') { if (ledPower) ledPower.classList.add('on'); return; }
    boot.hidden = false; boot.classList.remove('go');
    var steps = boot.querySelectorAll('li'); steps.forEach(function (li) { li.classList.remove('ok'); });
    if (ledPower) { ledPower.classList.add('amber'); }
    requestAnimationFrame(function () { boot.classList.add('go'); });
    steps.forEach(function (li, i) { setTimeout(function () { li.classList.add('ok'); }, 350 + i * 380); });
    setTimeout(function () { boot.hidden = true; if (ledPower) { ledPower.classList.remove('amber'); ledPower.classList.add('on'); } store('dev-booted-' + kind, '1'); beep('ok'); }, 1900);
  }
  function powerOff() {
    if (!off) return;
    off.hidden = false; boot.hidden = true; if (ledPower) ledPower.className = 'led led-power';
    store('dev-booted-' + kind, '0');
  }
  var isOff = function () { return off && !off.hidden; };
  document.querySelectorAll('.pos-power, [data-power]').forEach(function (b) {
    b.addEventListener('click', function (e) { e.stopPropagation(); beep('tap'); if (isOff()) powerOn(); else powerOff(); });
  });
  if (off) { off.addEventListener('click', function () { powerOn(); }); powerOn(); }
  if (boot) boot.addEventListener('click', function () { boot.hidden = true; if (ledPower) { ledPower.classList.remove('amber'); ledPower.classList.add('on'); } store('dev-booted-' + kind, '1'); });

  // ── hints ───────────────────────────────────────────────────────────────
  var hint = document.createElement('div'); hint.className = 'dev-hint'; hint.hidden = true; document.body.appendChild(hint);
  document.addEventListener('mouseover', function (e) {
    var el = e.target.closest && e.target.closest('[data-hint]');
    if (!el || body.classList.contains('focus')) { hint.hidden = true; return; }
    hint.textContent = el.dataset.hint; hint.hidden = false;
    var r = el.getBoundingClientRect(); hint.style.left = (r.left + r.width / 2) + 'px'; hint.style.top = (r.top - 8) + 'px';
  });
  document.addEventListener('mouseout', function (e) { if (e.target.closest && e.target.closest('[data-hint]')) hint.hidden = true; });

  // ── card reader ───────────────────────────────────────────────────────────
  var reader = $('.pos-reader, .k-reader'), card = $('.pos-card, .k-card'), phone = $('.pos-phone, .k-phone'), rled = $('.r-led');
  var paying = null;
  function cardPay(opts) {
    opts = opts || {};
    return new Promise(function (resolve, reject) {
      if (paying) return reject(new Error('busy'));
      var tool = opts.method === 'easy' ? phone : card;
      paying = {resolve: resolve, reject: reject};
      if (rled) { rled.className = (rled.className.replace(/\b(on|amber|red|blink)\b/g, '')) + ' amber blink'; }
      if (tool) { tool.classList.remove('out'); tool.classList.add('in'); }
      beep('tap');
      setTimeout(function () {
        if (!paying) return;
        var fail = !!opts.fail;
        if (rled) rled.className = rled.className.replace(/\b(amber|blink)\b/g, '') + (fail ? ' red' : ' on');
        beep(fail ? 'error' : 'ok');
        setTimeout(function () {
          if (tool) { tool.classList.remove('in'); tool.classList.add('out'); setTimeout(function () { tool.classList.remove('out'); }, 600); }
          if (rled) setTimeout(function () { rled.className = rled.className.replace(/\b(on|red)\b/g, ''); }, 1200);
          var p = paying; paying = null;
          if (fail) p.reject(new Error('declined')); else p.resolve({approval: String(Math.floor(10000000 + Math.random() * 89999999))});
        }, fail ? 900 : 600);
      }, opts.ms || 1400);
    });
  }
  if (reader) reader.addEventListener('click', function () { if (window.device && device.onReaderTap) device.onReaderTap(); });

  // ── printer ────────────────────────────────────────────────────────────────
  var paper = $('.pos-paper, .kiosk-paper'), pled = $('.p-led'), printer = $('.pos-printer, .k-printer');
  var lastPrint = null, printModal = $('#dev-print-modal');
  function print(html, opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      if (!paper) { resolve(); return; }
      lastPrint = {html: html, opts: opts};
      paper.classList.remove('printed', 'torn', 'printing');
      paper.style.height = '0px';
      var inner = paper.querySelector('.paper-inner'); inner.innerHTML = html;
      // the paper is as long as the printed content (a scaled copy of the receipt), within the printer's reach
      var small = inner.querySelector('.receipt-sm'), content = small ? small.firstElementChild : inner.firstElementChild;
      var measured = content ? content.scrollHeight * (small ? .62 : 1) + 10 : 0;
      var h = Math.min(Math.max(measured, opts.height || 0, 80), kind === 'kiosk' ? 170 : 470);
      paper.style.setProperty('--paper-h', h + 'px');
      if (pled) pled.className = pled.className.replace(/\b(on|amber|blink)\b/g, '') + ' amber blink';
      beep('print');
      requestAnimationFrame(function () { paper.style.height = ''; paper.classList.add('printing'); });
      setTimeout(function () {
        paper.classList.remove('printing'); paper.classList.add('printed');
        if (pled) pled.className = pled.className.replace(/\b(amber|blink)\b/g, '') + ' on';
        resolve();
      }, 1700);
    });
  }
  function tear() {
    if (!paper || !paper.classList.contains('printed')) return;
    paper.classList.add('torn'); beep('tap');
    setTimeout(function () { paper.classList.remove('printed', 'torn'); paper.style.height = '0px'; }, 400);
    if (printModal && lastPrint) {
      var sheet = printModal.querySelector('.print-sheet'); sheet.innerHTML = lastPrint.html; printModal.hidden = false;
    }
  }
  if (paper) paper.addEventListener('click', tear);
  if (printer) printer.addEventListener('click', function (e) { if (e.target.closest('.pos-paper, .kiosk-paper')) return; if (paper && paper.classList.contains('printed')) tear(); else if (lastPrint) print(lastPrint.html, lastPrint.opts); });
  if (printModal) {
    printModal.addEventListener('click', function (e) { if (e.target === printModal) printModal.hidden = true; });
    var again = $('#dev-print-again'); if (again) again.addEventListener('click', function () { printModal.hidden = true; if (lastPrint) print(lastPrint.html, lastPrint.opts); });
    var close = $('#dev-print-close'); if (close) close.addEventListener('click', function () { printModal.hidden = true; });
  }

  // ── cash drawer ───────────────────────────────────────────────────────────
  var drawer = $('.pos-drawer');
  function openDrawer() {
    if (!drawer) return;
    drawer.classList.add('open'); beep('drawer');
    setTimeout(function () { drawer.classList.remove('open'); }, 2600);
  }
  if (drawer) drawer.addEventListener('click', function () { drawer.classList.toggle('open'); beep('drawer'); });

  // ── customer display (POS rear) ───────────────────────────────────────────
  var terminal = $('.pos-terminal'), cd = $('.cd-screen');
  var won = function (n) { return (n || 0).toLocaleString('ko-KR') + '원'; };
  var esc = function (s) { var d = document.createElement('div'); d.textContent = s == null ? '' : s; return d.innerHTML; };
  var customer = {
    _store: body.dataset.store || '',
    _render: function (cls, html) { if (cd) cd.innerHTML = '<div class="cd ' + cls + '"><header><b>' + esc(this._store) + '</b><span>고객용 화면</span></header>' + html + '</div>'; },
    idle: function (picks) {
      var items = (picks || []).slice(0, 3).map(function (m) { return '<li>' + (m.photo ? '<img src="' + m.photo + '" alt="">' : '') + '<span>' + esc(m.title) + '</span><b>' + won(m.price) + '</b></li>'; }).join('');
      this._render('idle', '<p class="cd-hello">어서 오세요</p>' + (items ? '<p class="cd-sub">오늘 많이 찾는 메뉴</p><ul class="cd-picks">' + items + '</ul>' : ''));
    },
    order: function (t) {
      var lines = (t.lines || []).filter(function (l) { return !l.voided_at; });
      var rows = lines.map(function (l) { return '<li><span>' + esc(l.title) + '</span><em>' + l.quantity + '</em><b>' + won(l.total) + '</b></li>'; }).join('');
      this._render('order', '<ul class="cd-lines">' + (rows || '<li class="cd-empty">주문을 담고 있습니다</li>') + '</ul>' +
        '<div class="cd-total"><span>' + (t.discount_minor ? '할인 −' + won(t.discount_minor) + ' · ' : '') + '합계</span><b>' + won(t.total) + '</b></div>' +
        (t.member ? '<p class="cd-member">적립 ' + esc(t.member.label) + ' · 포인트 ' + (t.member.points || 0).toLocaleString('ko-KR') + 'P</p>' : ''));
    },
    paying: function (amount, method) {
      var how = {card: '카드를 리더기에 꽂아 주세요', easy: '휴대폰을 리더기에 대 주세요', cash: '현금으로 계산합니다', transfer: '계좌이체로 계산합니다', points: '포인트로 계산합니다'}[method] || '결제 중';
      this._render('paying', '<p class="cd-amount-label">결제 금액</p><p class="cd-amount">' + won(amount) + '</p><p class="cd-how"><i class="cd-pulse"></i>' + how + '</p>');
    },
    done: function (info) {
      info = info || {};
      this._render('done', '<p class="cd-check">✓</p><p class="cd-hello">결제가 끝났습니다</p><p class="cd-sub">' + won(info.amount) + (info.points ? ' · 적립 ' + info.points.toLocaleString('ko-KR') + 'P' : '') + '</p><p class="cd-thanks">맛있게 드세요</p>');
    },
    declined: function () { this._render('declined', '<p class="cd-check bad">!</p><p class="cd-hello">승인이 안 됐습니다</p><p class="cd-sub">다른 카드로 다시 시도해 주세요</p>'); }
  };
  function flip(on) {
    if (!terminal) return;
    var want = on === undefined ? !terminal.classList.contains('flipped') : !!on;
    terminal.classList.toggle('flipped', want);
    var b = $('#dev-flip'); if (b) { b.setAttribute('aria-pressed', want ? 'true' : 'false'); b.textContent = want ? '직원 화면' : '고객 화면'; }
  }
  var cdisp = $('.pos-cdisplay'); if (cdisp) cdisp.addEventListener('click', function () { flip(false); });

  // ── toolbar ──────────────────────────────────────────────────────────────
  var bf = $('#dev-focus'); if (bf) bf.addEventListener('click', function () { setFocus(!body.classList.contains('focus')); });
  var bs = $('#dev-sound'); if (bs) { bs.addEventListener('click', function () { setSound(!soundOn); }); setSound(soundOn); }
  var bfl = $('#dev-flip'); if (bfl) bfl.addEventListener('click', function () { flip(); });
  var bp = $('#dev-print'); if (bp) bp.addEventListener('click', function () { if (lastPrint) print(lastPrint.html, lastPrint.opts); });
  document.addEventListener('keydown', function (e) {
    if (/INPUT|SELECT|TEXTAREA/.test(e.target.tagName || '')) return;
    if (e.key === 'f' || e.key === 'F') setFocus(!body.classList.contains('focus'));
  });
  // the screen itself makes a small tap sound on buttons
  document.addEventListener('click', function (e) { if (e.target.closest && e.target.closest('.pos-screen-content button, .kiosk-screen-content button')) beep('tap'); }, true);

  window.device = {focus: setFocus, cardPay: cardPay, print: print, openDrawer: openDrawer, customer: customer, beep: beep, flip: flip,
    isOff: isOff, onReaderTap: null};
  layout();
})();
